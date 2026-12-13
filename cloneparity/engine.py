"""Core analysis.

CloneParity runs a command in disposable checkouts of HEAD and restores
subsets of the local state that a fresh clone does not have: git-ignored
files, untracked files, uncommitted modifications and deletions, and
(optionally) environment variables. Delta debugging (ddmin) then isolates a
1-minimal set of local items that the command needs.

Isolation guarantee: the original repository is only read. Every command runs
in a checkout under a work directory that must lie outside the repository,
built from a private bare copy of the repository's objects (no hardlinks).
The exception is ``baseline_in_place``, which the user must ask for.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence, Union

from . import __version__
from .gitutil import (
    GitError, changed_paths, checkout, git, git_version, gitlinks, head_commit, is_linked_worktree,
    git_state, is_shallow, local_checkout_config, make_seed, remove_tree, repo_root, reusable_tree,
    reset_checkout, tracked_changes, untracked_paths, uses_lfs,
)
from .process import RunOutcome, run_command
from .recommend import recommend
from .reduce import ddmin
from .secretscan import SecretGuard, redact, secret_env_values
from .workspace import Transfer, TransferLog, _within, is_link, matches, safe_rel

Command = Union[str, Sequence[str]]

# Caches and OS litter: never the cause of a broken clone, often large.
DEFAULT_EXCLUDES = (
    "__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
    ".DS_Store", "Thumbs.db", "desktop.ini", ".idea", ".vscode", ".vs", "*.swp", "*~",
)

# Variables kept when the environment is isolated (--isolate-env): enough to
# find programs and temporary directories on Windows, macOS and Linux.
BASE_ENV = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "WINDIR", "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS", "OS", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "SHELL", "USER", "USERNAME",
    "LOGNAME", "PWD", "CLONEPARITY",
)

PARITY = "parity"
BROKEN = "broken"
INCONCLUSIVE = "inconclusive"
BASELINE_FAILED = "baseline_failed"
INTERRUPTED = "interrupted"
EXIT_CODES = {PARITY: 0, BROKEN: 1, INCONCLUSIVE: 2, BASELINE_FAILED: 3, INTERRUPTED: 130}

KINDS = ("ignored", "untracked", "modified", "deleted", "env")


class BudgetExceeded(Exception):
    pass


class UsageError(ValueError):
    pass


@dataclass(frozen=True, order=True)
class Candidate:
    kind: str
    path: str  # repository-relative POSIX path, or variable name for kind "env"

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.path}"

    @property
    def is_path(self) -> bool:
        return self.kind != "env"


@dataclass
class Options:
    command: Command
    setup: Command | None = None
    timeout: float = 600.0
    max_experiments: int = 200
    verify_runs: int = 2
    repeat: int = 1
    allow_secrets: bool = False
    allow_secret_globs: Sequence[str] = ()
    scan_content: bool = True
    allow_external_links: bool = False
    excludes: Sequence[str] = ()
    use_default_excludes: bool = True
    include_ignored: bool = True
    include_untracked: bool = True
    include_changes: bool = True
    env_names: Sequence[str] = ()
    isolate_env: bool = False
    refine: bool = True
    refine_max_children: int = 200
    check_alternatives: bool = True
    skip_baseline: bool = False
    baseline_in_place: bool = False
    layout: str = "clone"
    reuse_checkouts: bool = True
    keep_workdir: bool = False
    workdir: str | None = None
    cache_dir: str | None = None
    output_lines: int = 20
    log: Callable[[str], None] | None = None


@dataclass
class Experiment:
    id: int
    label: str
    location: str
    included: list[str]
    passed: bool
    phase: str
    returncode: int | None
    timed_out: bool
    duration: float
    output_tail: str
    cached: bool = False
    error: str = ""


@dataclass
class Discovery:
    candidates: list[Candidate] = field(default_factory=list)
    withheld: dict = field(default_factory=dict)   # path -> reason
    excluded: list[str] = field(default_factory=list)
    skipped: dict = field(default_factory=dict)    # path -> reason (submodules...)


@dataclass
class Result:
    status: str
    message: str
    repo: str
    commit: str
    command: Command
    setup: Command | None = None
    candidates: list[dict] = field(default_factory=list)
    causes: list[dict] = field(default_factory=list)
    confirmed: bool = False
    minimality: str = ""
    alternative: bool | None = None
    withheld: dict = field(default_factory=dict)
    external_links: list[str] = field(default_factory=list)
    unreadable: dict = field(default_factory=dict)
    excluded: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    experiments: list[Experiment] = field(default_factory=list)
    environment: dict = field(default_factory=dict)
    duration: float = 0.0
    version: str = __version__

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]


def _cmd_text(command: Command | None) -> str:
    if command is None:
        return ""
    return command if isinstance(command, str) else " ".join(command)


def _cmd_key(command: Command | None):
    """Exact form of a command for cache keys: a string (run by the shell)
    and an argument list are different commands."""
    if command is None:
        return None
    return ["shell", command] if isinstance(command, str) else ["argv", list(command)]


class Analyzer:
    def __init__(self, repo: str | os.PathLike, options: Options):
        if options.layout not in ("clone", "worktree"):
            raise UsageError("layout must be 'clone' or 'worktree'")
        self.repo = repo_root(repo)
        self.opts = options
        self.patterns = list(options.excludes) + (list(DEFAULT_EXCLUDES) if options.use_default_excludes else [])
        self.guard = SecretGuard(allow=options.allow_secrets, scan_content=options.scan_content,
                                 allow_globs=options.allow_secret_globs)
        self.transfer = Transfer(self.repo, self.guard, self.patterns, options.allow_external_links)
        self.tlog = TransferLog()
        self.experiments: list[Experiment] = []
        self._cache: dict[frozenset, Experiment] = {}
        self._fingerprints: dict[Candidate, str] = {}
        self._secret_values = secret_env_values()
        self._env_candidates: list[Candidate] = []
        self._reuse = options.reuse_checkouts and not options.keep_workdir
        self._slot: Path | None = None
        self._slot_state = ""
        self._seed_state = ""
        self._seeds = 0
        self._gitlinks: set[str] = set()
        self._warned: set[str] = set()
        self.warnings: list[str] = []
        self.workroot: Path | None = None
        self.seed: Path | None = None
        self.commit = ""

    # ------------------------------------------------------------------ utils
    def log(self, message: str) -> None:
        if self.opts.log:
            self.opts.log(message)

    def warn(self, message: str) -> None:
        if message not in self._warned:
            self._warned.add(message)
            self.warnings.append(message)


    # -------------------------------------------------------------- discovery
    def discover(self) -> Discovery:
        d = Discovery()
        submodules = gitlinks(self.repo)
        opts = self.opts

        def add(kind: str, raw: str) -> None:
            rel = raw.rstrip("/")
            try:
                rel = safe_rel(rel)
            except ValueError:
                d.skipped[rel] = "unsafe path"
                return
            if rel in submodules or any(rel.startswith(s + "/") for s in submodules):
                d.skipped[rel] = "inside a submodule"
                return
            if matches(rel, self.patterns):
                d.excluded.append(rel)
                return
            if kind != "deleted":
                src = self.repo.joinpath(*rel.split("/"))
                is_file = os.path.isfile(src) and not is_link(src)
                reason = self.guard.reason(rel, src if is_file else None)
                if reason:
                    d.withheld[rel] = reason
                    return
            d.candidates.append(Candidate(kind, rel))

        if opts.include_ignored:
            for raw in untracked_paths(self.repo, ignored=True):
                add("ignored", raw)
        if opts.include_untracked:
            for raw in untracked_paths(self.repo, ignored=False):
                add("untracked", raw)
        if opts.include_changes:
            for status, path in changed_paths(self.repo):
                if status == "D":
                    add("deleted", path)
                elif status == "A":
                    add("untracked", path)
                else:
                    add("modified", path)
        names = set(opts.env_names)
        if opts.isolate_env:
            base = {n.upper() for n in BASE_ENV}
            names |= {n for n in os.environ if n.upper() not in base}
        for name in sorted(names):
            if name in os.environ:
                d.candidates.append(Candidate("env", name))
        d.candidates.sort()
        return d

    # ------------------------------------------------------------ execution
    def _env(self, included: frozenset) -> dict:
        env = dict(os.environ)
        if self.opts.isolate_env:
            base = {n.upper() for n in BASE_ENV}
            env = {k: v for k, v in env.items() if k.upper() in base}
        for c in self._env_candidates:
            if c in included:
                env[c.path] = os.environ[c.path]
            else:
                env.pop(c.path, None)
        env["CLONEPARITY"] = "1"
        return env

    def _run_phases(self, cwd: Path, env: dict, n: int) -> tuple[str, RunOutcome]:
        logs = self.workroot / "logs"
        logs.mkdir(exist_ok=True)
        if self.opts.setup:
            out = run_command(self.opts.setup, cwd, env, self.opts.timeout, logs / f"{n:03d}-setup.log",
                              self.opts.output_lines)
            if not out.passed:
                return "setup", out
        out = None
        for i in range(max(1, self.opts.repeat)):
            out = run_command(self.opts.command, cwd, env, self.opts.timeout,
                              logs / f"{n:03d}-run{i + 1}.log", self.opts.output_lines)
            if not out.passed:
                break
        return "command", out

    def _record(self, label: str, location: str, included, phase: str, out: RunOutcome,
                cached: bool = False) -> Experiment:
        exp = Experiment(
            id=len(self.experiments) + 1, label=label, location=location,
            included=sorted(c.key for c in included), passed=out.passed, phase=phase,
            returncode=out.returncode, timed_out=out.timed_out, duration=round(out.duration, 3),
            output_tail=redact(out.output_tail, self._secret_values), cached=cached, error=out.error,
        )
        self.experiments.append(exp)
        verdict = "PASS" if exp.passed else ("TIMEOUT" if exp.timed_out else
                                             ("SETUP-FAIL" if phase == "setup" else "FAIL"))
        suffix = ", cached" if cached else f", {exp.duration:.1f}s"
        self.log(f"[{exp.id:>3}] {verdict:<10} {label} ({len(included)} item(s){suffix})")
        return exp

    def experiment(self, items: Sequence[Candidate], label: str, use_cache: bool = True,
                   watch_changes: bool = False) -> Experiment:
        key = frozenset(items)
        if use_cache:
            if key in self._cache:
                return self._cache[key]
            stored = self._disk_get(key)
            if stored is not None:
                phase, out = stored
                exp = self._record(label, "persistent cache", key, phase, out, cached=True)
                self._cache[key] = exp
                return exp
        if len(self.experiments) >= self.opts.max_experiments:
            raise BudgetExceeded()
        n = len(self.experiments) + 1
        dest = self._acquire(n)
        try:
            log = TransferLog()
            for c in sorted(key):
                if c.kind == "deleted":
                    self.transfer.delete(c.path, dest, log)
                elif c.is_path:
                    self.transfer.copy(c.path, dest, log)
            self.tlog.merge(log)
            phase, out = self._run_phases(dest, self._env(key), n)
            if watch_changes:
                changed = [p for p in tracked_changes(dest)
                           if not any(c.is_path and (p == c.path or p.startswith(c.path + "/")) for c in key)]
                if changed:
                    shown = ", ".join(changed[:5]) + (" ..." if len(changed) > 5 else "")
                    self.warn(f"The command modifies {len(changed)} tracked file(s) in a clean checkout "
                              f"({shown}); generated files committed to the repository can hide or cause drift.")
        except BaseException:  # interruption or error: no reuse analysis, just clean up
            if not self.opts.keep_workdir:
                self._discard(dest)
            raise
        self._release(dest)
        exp = self._record(label, f"{self.opts.layout} checkout", key, phase, out)
        self._cache[key] = exp
        self._disk_put(key, phase, out)
        return exp

    # ------------------------------------------------------------ checkouts
    def _acquire(self, n: int) -> Path:
        """A clean checkout of the commit: the reusable one, reset, or a new one."""
        slot, self._slot = self._slot, None
        if slot is not None:
            if reset_checkout(slot, self.commit):
                return slot
            self._discard(slot)
        dest = self.workroot / f"x{n:03d}"
        checkout(self.seed, dest, self.commit, self.opts.layout)
        if self._reuse:
            self._slot_state = git_state(dest)
        return dest

    def _release(self, dest: Path) -> None:
        """Keep the checkout for the next experiment when it is safe to reset it
        in place: no links, junctions or read-only entries, nothing inside a
        submodule path, and git state (HEAD, refs, config, hooks) untouched by
        the command. Otherwise remove it. If the command changed the shared
        seed (a push, or refs and config of a linked worktree), replace the seed
        so that the next experiment starts from the original state."""
        try:
            seed_changed = git_state(self.seed) != self._seed_state
        except (GitError, OSError):
            seed_changed = True
        if self.opts.keep_workdir:
            if seed_changed:  # kept checkouts may still use the old seed
                self._replace_seed(remove_old=False)
            return
        reuse = False
        if self._reuse and not seed_changed:
            try:
                reuse = (reusable_tree(dest) and git_state(dest) == self._slot_state
                         and not self._gitlinks_used(dest))
            except (GitError, OSError):
                reuse = False
        if reuse:
            self._slot = dest
            return
        self._discard(dest)
        if seed_changed:
            self._replace_seed(remove_old=True)

    def _replace_seed(self, remove_old: bool) -> None:
        self.warn("The command changes git state shared by checkouts (refs, config or hooks); "
                  "the private seed repository was rebuilt after each such experiment.")
        old = self.seed
        self._make_seed()
        if remove_old:
            self._discard(old)

    def _gitlinks_used(self, dest: Path) -> bool:
        """True if a submodule path holds anything: git clean and reset skip those."""
        for rel in self._gitlinks:
            try:
                if any(os.scandir(dest.joinpath(*rel.split("/")))):
                    return True
            except OSError:
                continue
        return False

    def _discard(self, dest: Path) -> None:
        if not remove_tree(dest):
            self.warn(f"Could not fully remove {dest} (a process may still hold a file open).")

    # --------------------------------------------------------- persistent cache
    def _fingerprint(self, c: Candidate) -> str:
        if c in self._fingerprints:
            return self._fingerprints[c]
        h = hashlib.sha256()
        if c.kind == "env":
            h.update(os.environ.get(c.path, "").encode("utf-8", "replace"))
        else:
            root = self.repo.joinpath(*c.path.split("/"))
            # Size, modification time and permission bits of every entry, and the
            # target of every link (links to directories are not followed).
            entries = [root]
            if os.path.isdir(root) and not is_link(root):
                for dirpath, dirnames, filenames in os.walk(root):
                    links = sorted(x for x in dirnames if is_link(os.path.join(dirpath, x)))
                    dirnames[:] = sorted(x for x in dirnames if x not in links)
                    entries.extend(Path(dirpath, f) for f in sorted(filenames) + links)
                    entries.extend(Path(dirpath, x) for x in dirnames)
            for p in entries:
                try:
                    st = os.lstat(p)
                    target = os.readlink(p) if is_link(p) else ""
                    h.update(f"{p.relative_to(self.repo).as_posix()}|{st.st_size}|{st.st_mtime_ns}|"
                             f"{stat.S_IMODE(st.st_mode)}|{target}\n".encode("utf-8", "replace"))
                except (OSError, ValueError):
                    h.update(f"{p}|missing\n".encode("utf-8", "replace"))
        self._fingerprints[c] = h.hexdigest()
        return self._fingerprints[c]

    def _disk_key(self, key: frozenset) -> str:
        o = self.opts
        payload = {
            "v": __version__, "commit": self.commit, "command": _cmd_key(o.command), "setup": _cmd_key(o.setup),
            "timeout": o.timeout, "output_lines": o.output_lines,
            "layout": o.layout, "repeat": o.repeat, "isolate_env": o.isolate_env,
            "env_universe": sorted(c.path for c in self._env_candidates),
            "allow_secrets": o.allow_secrets, "allow_secret_globs": sorted(o.allow_secret_globs),
            "scan_content": o.scan_content, "allow_external_links": o.allow_external_links,
            "patterns": sorted(self.patterns),
            "items": sorted(f"{c.key}|{self._fingerprint(c)}" for c in key),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _disk_get(self, key: frozenset):
        if not self.opts.cache_dir:
            return None
        path = Path(self.opts.cache_dir) / f"{self._disk_key(key)}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data["phase"], RunOutcome(data["returncode"], data["timed_out"], data["duration"],
                                             data["output_tail"], data.get("error", ""))
        except (OSError, ValueError, KeyError):
            return None

    def _disk_put(self, key: frozenset, phase: str, out: RunOutcome) -> None:
        if not self.opts.cache_dir:
            return
        cache = Path(self.opts.cache_dir)
        try:
            cache.mkdir(parents=True, exist_ok=True)
            data = {"phase": phase, "returncode": out.returncode, "timed_out": out.timed_out,
                    "duration": out.duration, "output_tail": redact(out.output_tail, self._secret_values),
                    "error": out.error}
            (cache / f"{self._disk_key(key)}.json").write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            self.warn("Could not write to the cache directory.")

    # ------------------------------------------------------------ refinement
    def _children(self, c: Candidate) -> list[Candidate] | None:
        if not c.is_path or c.kind == "deleted":
            return None
        path = self.repo.joinpath(*c.path.split("/"))
        if is_link(path) or not path.is_dir():
            return None
        try:
            names = sorted(os.listdir(path))
        except OSError:
            return None
        children = []
        for name in names:
            rel = f"{c.path}/{name}"
            if matches(rel, self.patterns):
                continue
            child = path / name
            if not is_link(child) and not child.is_dir():
                if self.guard.reason(rel, child):
                    continue  # never copied anyway
            elif self.guard.reason(rel):
                continue
            children.append(Candidate(c.kind, rel))
        if not children or len(children) > self.opts.refine_max_children:
            return None
        return children

    def _refine(self, units: list[Candidate]) -> list[Candidate]:
        """Replace each required directory by a 1-minimal subset of its entries.
        The set ``others + children`` copies exactly what ``others + [unit]``
        copies, so it is known to pass and is not re-run."""
        result = sorted(units)
        done: set[Candidate] = set()
        while True:
            unit = next((u for u in result if u not in done), None)
            if unit is None:
                return result
            done.add(unit)
            children = self._children(unit)
            if children is None:
                continue
            others = [u for u in result if u != unit]
            known = self._cache.get(frozenset(result))
            if known is not None:
                self._cache.setdefault(frozenset(others + children), known)
            kept = ddmin(children, lambda s: self.experiment(others + list(s), f"refine {unit.path}/").passed)
            result = sorted(others + kept)

    # -------------------------------------------------------------- analysis
    def _prepare(self, result: Result) -> None:
        o = self.opts
        for path, what in ((Path(o.workdir).resolve() if o.workdir else None, "work directory"),
                           (Path(o.cache_dir).resolve() if o.cache_dir else None, "cache directory")):
            if path is not None and _within(path, self.repo):
                raise UsageError(f"the {what} must be outside the repository ({path})")
        # Always a new private directory, even under --workdir: cleanup removes it
        # and nothing else, so existing content of the work directory is never touched.
        parent = None
        if o.workdir:
            parent = Path(o.workdir).resolve()
            parent.mkdir(parents=True, exist_ok=True)
        self.workroot = Path(tempfile.mkdtemp(prefix="cp-", dir=parent))
        if o.keep_workdir:
            result.environment["workdir"] = str(self.workroot)
        self._make_seed()
        if is_shallow(self.repo):
            self.warn("The repository is shallow: history-dependent commands may behave differently.")
        if is_linked_worktree(self.repo):
            result.environment["source"] = "linked worktree"
        if uses_lfs(self.repo):
            self.warn("Git LFS is used: checkouts contain LFS pointer files, not their content "
                      "(add `git lfs pull` to --setup if the command needs them).")
        subs = self._gitlinks = gitlinks(self.repo)
        if subs:
            self.warn(f"{len(subs)} submodule(s) are not initialized in checkouts; use "
                      "--setup \"git submodule update --init\" if the command needs them.")
        keys = local_checkout_config(self.repo)
        if keys:
            self.warn("Repository-local git config that a fresh clone does not inherit: " + ", ".join(keys))

    def _make_seed(self) -> None:
        """Private bare copy of the repository. Its `origin` remote is removed,
        so a `git push` run by the command cannot reach the original repository."""
        self._seeds += 1
        self.seed = self.workroot / ("seed.git" if self._seeds == 1 else f"seed-{self._seeds}.git")
        make_seed(self.repo, self.seed)
        git(["remote", "remove", "origin"], self.seed, check=False)
        # A detached HEAD may not be reachable from any branch.
        git(["fetch", "--quiet", str(self.repo), "HEAD"], self.seed, check=False)
        self._seed_state = git_state(self.seed)

    def analyze(self) -> Result:
        o = self.opts
        started = time.monotonic()
        self.commit = head_commit(self.repo)
        result = Result(status=INCONCLUSIVE, message="", repo=str(self.repo), commit=self.commit,
                        command=o.command if isinstance(o.command, str) else list(o.command),
                        setup=o.setup if (o.setup is None or isinstance(o.setup, str)) else list(o.setup))
        result.environment = {
            "python": platform.python_version(), "platform": platform.platform(terse=True),
            "git": git_version(), "layout": o.layout, "isolate_env": o.isolate_env,
            "checkout_reuse": self._reuse,
        }
        found = self.discover()
        self._env_candidates = [c for c in found.candidates if c.kind == "env"]
        result.candidates = [{"kind": c.kind, "path": c.path} for c in found.candidates]
        result.excluded = found.excluded
        for rel, reason in found.skipped.items():
            self.warn(f"Skipped {rel}: {reason}.")
        self.tlog.withheld.update(found.withheld)
        by_kind = {k: sum(1 for c in found.candidates if c.kind == k) for k in KINDS}
        self.log(f"CloneParity {__version__}: {self.repo} @ {self.commit[:12]}")
        self.log("candidates: " + ", ".join(f"{v} {k}" for k, v in by_kind.items() if v)
                 + f"; {len(found.withheld)} withheld as secret, {len(found.excluded)} excluded")
        try:
            self._prepare(result)
            self._analyze(result, found.candidates)
        except BudgetExceeded:
            result.status = INCONCLUSIVE
            result.message = (f"Experiment budget ({o.max_experiments}) exhausted before a conclusion. "
                              "Raise --max-experiments or narrow the candidates with --exclude.")
        except KeyboardInterrupt:
            result.status = INTERRUPTED
            result.message = "Interrupted; the report covers the experiments finished so far."
        finally:
            if self.workroot is not None and not o.keep_workdir and not remove_tree(self.workroot):
                self.warn(f"Could not fully remove the work directory {self.workroot}.")
        result.withheld = dict(sorted(self.tlog.withheld.items()))
        result.external_links = sorted(self.tlog.external_links)
        result.unreadable = dict(sorted(self.tlog.unreadable.items()))
        if self.tlog.unsafe:
            self.warn("Refused to write through a link or outside the checkout for: "
                      + ", ".join(sorted(self.tlog.unsafe)[:10]))
        result.warnings = self.warnings
        result.experiments = self.experiments
        result.duration = round(time.monotonic() - started, 2)
        return result

    def _not_copied_note(self) -> str:
        parts = []
        if self.tlog.withheld:
            parts.append(f"{len(self.tlog.withheld)} secret-looking path(s) withheld (--allow-secret GLOB)")
        if self.tlog.external_links:
            parts.append(f"{len(self.tlog.external_links)} link(s) pointing outside the repository not copied")
        if self.tlog.unreadable:
            parts.append(f"{len(self.tlog.unreadable)} unreadable path(s)")
        return ("; ".join(parts) + ".") if parts else ""

    def _baseline_in_place(self) -> Experiment:
        before = git(["status", "--porcelain", "-z", "--ignored"], self.repo, check=False)
        self.workroot.joinpath("logs").mkdir(exist_ok=True)
        phase, out = self._run_phases(self.repo, dict(os.environ, CLONEPARITY="1"), 0)
        after = git(["status", "--porcelain", "-z", "--ignored"], self.repo, check=False)
        if before != after:
            self.warn("The in-place baseline changed the repository's working tree (git status differs).")
        return self._record("baseline in the original working tree", "original working tree", (), phase, out)

    def _analyze(self, result: Result, candidates: list[Candidate]) -> None:
        o = self.opts
        if o.baseline_in_place:
            self.warn("--baseline-in-place ran the command in the original repository.")
            if not self._baseline_in_place().passed:
                result.status = BASELINE_FAILED
                result.message = "The command fails in the original working tree; nothing to compare."
                return

        full = None
        if not o.skip_baseline:
            full = self.experiment(candidates, "baseline: checkout + all local state", watch_changes=True)
            if not full.passed:
                result.status = BASELINE_FAILED
                note = self._not_copied_note()
                result.message = ("The command fails even in a checkout that holds all the local state CloneParity "
                                  "can copy, so there is nothing to compare."
                                  + (f" Possible reasons (unverified): {note}" if note else
                                     " The command may depend on something outside the repository "
                                     "(absolute paths, global tools, services) or be flaky."))
                return

        fresh = self.experiment([], "fresh checkout, no local state", watch_changes=full is None)
        if fresh.passed:
            result.status = PARITY
            result.message = "A fresh checkout of HEAD passes on its own: no hidden dependency on local state was found."
            return
        if not candidates:
            result.message = "A fresh checkout fails, and there is no local item that could explain it."
            note = self._not_copied_note()
            if note:
                result.message += f" Not tested: {note}"
            return
        if full is None:
            full = self.experiment(candidates, "checkout + all local state")
            if not full.passed:
                result.message = ("A fresh checkout fails even with all local state restored: the difference lies "
                                  "elsewhere (environment, absolute paths, network...).")
                note = self._not_copied_note()
                if note:
                    result.message += f" Not tested: {note}"
                return

        causes = ddmin(candidates, lambda s: self.experiment(s, "reduce").passed)
        if o.refine:
            causes = self._refine(causes)

        confirmed = True
        for i in range(o.verify_runs):
            confirmed &= self.experiment(causes, f"verify: required set alone (run {i + 1})", use_cache=False).passed
        for c in causes:
            rest = [x for x in causes if x != c]
            confirmed &= not self.experiment(rest, f"verify: without {c.key}", use_cache=False).passed

        if o.check_alternatives:
            others = [c for c in candidates
                      if not any(x.is_path and c.is_path and (x.path == c.path or x.path.startswith(c.path + "/"))
                                 or x == c for x in causes)]
            if others:
                result.alternative = self.experiment(others, "alternatives: other candidates without the required set").passed

        result.status = BROKEN
        result.confirmed = confirmed
        result.causes = [{"kind": c.kind, "path": c.path, "recommendation": recommend(c.kind, c.path)} for c in causes]
        result.minimality = ("1-minimal: removing any single item makes the command fail. It is one sufficient set, "
                             "not necessarily the smallest possible one.")
        if confirmed:
            word = "Verified: the set passes on its own and every item is necessary."
        else:
            word = ("NOT confirmed: repeated runs disagreed, so the test may be flaky or order-dependent; "
                    "treat the list as a hypothesis.")
        result.message = (f"A fresh checkout fails. Restoring {len(causes)} local item(s) makes it pass. {word}")
        if result.alternative:
            result.message += (" The remaining candidates also make it pass without this set: the dependency can be "
                               "satisfied in more than one way (OR), so fixing only these items may not be the whole story.")


def analyze(repo: str | os.PathLike, options: Options) -> Result:
    return Analyzer(repo, options).analyze()


def stderr_logger(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
