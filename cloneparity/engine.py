"""Core analysis: compare the working tree with fresh clones and isolate the
git-ignored local files a project silently depends on."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable, Sequence, Union

from . import __version__
from .gitutil import clone, dirty_state, head_commit, ignored_paths, remove_tree, repo_root
from .reduce import ddmin
from .secretscan import is_secret

Command = Union[str, Sequence[str]]

# Caches and OS litter: never the cause of a broken clone, often large.
DEFAULT_EXCLUDES = (
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    ".idea",
    ".vscode",
)

PARITY = "parity"
BROKEN = "broken"
INCONCLUSIVE = "inconclusive"
BASELINE_FAILED = "baseline_failed"


class BudgetExceeded(Exception):
    pass


@dataclass
class Options:
    command: Command
    timeout: float = 600.0
    max_experiments: int = 200
    verify_runs: int = 2
    allow_secrets: bool = False
    excludes: Sequence[str] = ()
    use_default_excludes: bool = True
    refine: bool = True
    refine_max_children: int = 200
    skip_baseline: bool = False
    keep_workdir: bool = False
    workdir: str | None = None
    output_lines: int = 20
    log: Callable[[str], None] | None = None


@dataclass
class Experiment:
    id: int
    label: str
    location: str
    included: list[str]
    passed: bool
    returncode: int | None
    timed_out: bool
    duration: float
    output_tail: str


@dataclass
class Result:
    status: str
    message: str
    repo: str
    commit: str
    command: Command
    candidates: list[str] = field(default_factory=list)
    skipped_secrets: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    causes: list[str] = field(default_factory=list)
    confirmed: bool = False
    warnings: list[str] = field(default_factory=list)
    experiments: list[Experiment] = field(default_factory=list)
    version: str = __version__

    @property
    def exit_code(self) -> int:
        return {PARITY: 0, BROKEN: 1, INCONCLUSIVE: 2, BASELINE_FAILED: 3}[self.status]


def _matches(path: str, patterns: Sequence[str]) -> bool:
    clean = path.rstrip("/")
    parts = clean.split("/")
    for pattern in patterns:
        pattern = pattern.rstrip("/")
        if fnmatchcase(clean, pattern) or any(fnmatchcase(part, pattern) for part in parts):
            return True
    return False


class Analyzer:
    def __init__(self, repo: str | os.PathLike, options: Options):
        self.repo = repo_root(repo)
        self.opts = options
        self.patterns = list(options.excludes) + (
            list(DEFAULT_EXCLUDES) if options.use_default_excludes else []
        )
        self.experiments: list[Experiment] = []
        self._cache: dict[frozenset, Experiment] = {}
        self.skipped_secrets: set[str] = set()
        self._workroot: Path | None = None

    # ------------------------------------------------------------------ utils
    def log(self, message: str) -> None:
        if self.opts.log:
            self.opts.log(message)

    def _blocked(self, rel: str) -> bool:
        return not self.opts.allow_secrets and is_secret(rel)

    def discover(self) -> tuple[list[str], list[str], list[str]]:
        candidates, secrets, excluded = [], [], []
        for raw in ignored_paths(self.repo):
            rel = raw.rstrip("/")
            if _matches(rel, self.patterns):
                excluded.append(rel)
            elif self._blocked(rel):
                secrets.append(rel)
            else:
                candidates.append(rel)
        return candidates, secrets, excluded

    def _run(self, cwd: Path) -> tuple[bool, int | None, bool, str, float]:
        cmd = self.opts.command
        shell = isinstance(cmd, str)
        env = dict(os.environ, CLONEPARITY="1")
        start = time.monotonic()
        try:
            proc = subprocess.run(
                cmd if shell else list(cmd),
                shell=shell,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.opts.timeout,
            )
            output, code, timed_out = proc.stdout or "", proc.returncode, False
        except subprocess.TimeoutExpired as exc:
            out = exc.output or ""
            if isinstance(out, bytes):
                out = out.decode("utf-8", "replace")
            output, code, timed_out = out, None, True
        except OSError as exc:
            output, code, timed_out = f"could not start command: {exc}", None, False
        duration = time.monotonic() - start
        tail = "\n".join(output.rstrip().splitlines()[-self.opts.output_lines :])
        return code == 0, code, timed_out, tail, duration

    def _record(self, label, location, included, run) -> Experiment:
        passed, code, timed_out, tail, duration = run
        exp = Experiment(
            id=len(self.experiments) + 1,
            label=label,
            location=location,
            included=sorted(included),
            passed=passed,
            returncode=code,
            timed_out=timed_out,
            duration=round(duration, 3),
            output_tail=tail,
        )
        self.experiments.append(exp)
        verdict = "PASS" if passed else ("TIMEOUT" if timed_out else "FAIL")
        self.log(f"[{exp.id:>3}] {verdict:<7} {label} ({len(included)} file(s), {duration:.1f}s)")
        return exp

    def _copy_into(self, rel: str, dest_root: Path) -> None:
        if self._blocked(rel):
            self.skipped_secrets.add(rel)
            return
        src = self.repo.joinpath(*rel.split("/"))
        dst = dest_root.joinpath(*rel.split("/"))
        if src.is_symlink() or src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)
            return
        if src.is_dir():

            def ignore(directory, names):
                skipped = []
                for name in names:
                    child = Path(directory, name).relative_to(self.repo).as_posix()
                    if _matches(child, self.patterns):
                        skipped.append(name)
                    elif self._blocked(child):
                        self.skipped_secrets.add(child)
                        skipped.append(name)
                return skipped

            shutil.copytree(src, dst, symlinks=True, ignore=ignore, dirs_exist_ok=True)

    def experiment(self, included: Sequence[str], label: str, use_cache: bool = True) -> Experiment:
        key = frozenset(included)
        if use_cache and key in self._cache:
            return self._cache[key]
        if len(self.experiments) >= self.opts.max_experiments:
            raise BudgetExceeded()
        assert self._workroot is not None
        dest = self._workroot / f"clone-{len(self.experiments) + 1:03d}"
        clone(self.repo, dest)
        for rel in included:
            self._copy_into(rel, dest)
        try:
            exp = self._record(label, "fresh clone", included, self._run(dest))
        finally:
            if not self.opts.keep_workdir:
                remove_tree(dest)
        self._cache[key] = exp
        return exp

    # --------------------------------------------------------------- analysis
    def _refine(self, units: list[str]) -> list[str]:
        """Hierarchical step: replace a required directory by its required children."""
        result = sorted(units)
        changed = True
        while changed:
            changed = False
            for unit in result:
                path = self.repo.joinpath(*unit.split("/"))
                if path.is_symlink() or not path.is_dir():
                    continue
                children = []
                for name in sorted(os.listdir(path)):
                    child = f"{unit}/{name}"
                    if _matches(child, self.patterns):
                        continue
                    if self._blocked(child):
                        self.skipped_secrets.add(child)
                        continue
                    children.append(child)
                if not children or len(children) > self.opts.refine_max_children:
                    continue
                if len(children) == 1 and not path.joinpath(children[0].rsplit("/", 1)[-1]).is_dir():
                    result = sorted([u for u in result if u != unit] + children)
                    changed = True
                    break
                others = [u for u in result if u != unit]

                def passes(subset, others=others):
                    return self.experiment(others + list(subset), "refine directory").passed

                if not passes(children):
                    continue
                kept = ddmin(children, passes)
                result = sorted(others + kept)
                changed = True
                break
        return result

    def analyze(self) -> Result:
        opts = self.opts
        result = Result(
            status=INCONCLUSIVE,
            message="",
            repo=str(self.repo),
            commit=head_commit(self.repo),
            command=opts.command if isinstance(opts.command, str) else list(opts.command),
        )
        dirty = dirty_state(self.repo)
        if dirty:
            result.warnings.append(
                f"{len(dirty)} uncommitted or untracked (non-ignored) path(s) are not part of HEAD "
                "and will be missing from every clone; commit or stash them for a clean comparison."
            )
        candidates, secrets, excluded = self.discover()
        result.candidates, result.excluded = candidates, excluded
        self.skipped_secrets.update(secrets)

        self._workroot = Path(opts.workdir or tempfile.mkdtemp(prefix="cloneparity-"))
        self._workroot.mkdir(parents=True, exist_ok=True)
        self.log(f"CloneParity {__version__}: {self.repo} @ {result.commit[:12]}")
        self.log(f"{len(candidates)} candidate(s), {len(secrets)} secret(s) protected, {len(excluded)} excluded")
        try:
            self._analyze(result, candidates)
        except BudgetExceeded:
            result.status = INCONCLUSIVE
            result.message = (
                f"Experiment budget ({opts.max_experiments}) exhausted before a conclusion. "
                "Raise --max-experiments or narrow candidates with --exclude."
            )
        finally:
            if not opts.keep_workdir and not opts.workdir:
                remove_tree(self._workroot)
        result.skipped_secrets = sorted(self.skipped_secrets)
        result.experiments = self.experiments
        return result

    def _analyze(self, result: Result, candidates: list[str]) -> None:
        opts = self.opts
        if not opts.skip_baseline:
            base = self._record("baseline (original working tree)", "working tree", [], self._run(self.repo))
            if not base.passed:
                result.status = BASELINE_FAILED
                result.message = "The command fails in the original working tree; nothing to compare."
                return

        fresh = self.experiment([], "fresh clone, no ignored files")
        if fresh.passed:
            result.status = PARITY
            result.message = "A fresh clone passes on its own: no hidden dependency on ignored files."
            return

        if not candidates:
            result.message = "A fresh clone fails, and there is no ignored file that could explain it."
            if self.skipped_secrets:
                result.message += " Protected secret files were not tested (see --allow-secrets)."
            return

        full = self.experiment(candidates, "fresh clone + all ignored candidates")
        if not full.passed:
            result.message = (
                "A fresh clone fails even with every ignored candidate restored: the difference "
                "lies elsewhere (uncommitted changes, environment, absolute paths, network...)."
            )
            if self.skipped_secrets:
                result.message += (
                    f" {len(self.skipped_secrets)} protected secret file(s) were not copied; "
                    "they may be required (rerun with --allow-secrets to test them)."
                )
            return

        causes = ddmin(candidates, lambda s: self.experiment(s, "reduce").passed)
        if opts.refine:
            causes = self._refine(causes)

        confirmed = True
        for i in range(opts.verify_runs):
            exp = self.experiment(causes, f"verify minimal set (run {i + 1})", use_cache=False)
            confirmed &= exp.passed
        for rel in causes:
            rest = [c for c in causes if c != rel]
            exp = self.experiment(rest, f"verify necessity of {rel}", use_cache=False)
            confirmed &= not exp.passed

        result.status = BROKEN
        result.causes = causes
        result.confirmed = confirmed
        word = "confirmed" if confirmed else "NOT reproducible (flaky test?)"
        result.message = (
            f"A fresh clone fails. {len(causes)} ignored path(s) are required to make it pass; "
            f"result {word}."
        )


def analyze(repo: str | os.PathLike, options: Options) -> Result:
    return Analyzer(repo, options).analyze()


def stderr_logger(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
