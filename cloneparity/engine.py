"""Core analysis.

CloneParity runs a command in disposable checkouts of HEAD and restores
subsets of the local state that a fresh clone does not have: git-ignored
files, untracked files, uncommitted modifications and deletions, and
(optionally) environment variables. Delta debugging then isolates a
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
import posixpath
import re
import shutil
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence, Union

from . import __version__
from .gitutil import GIT_LOCAL_ENV, without_git_locals, stat_change_ns
from .gitutil import (
    GitError, changed_paths, checkout, git, git_returncode, git_version, gitlinks, head_commit, is_linked_worktree,
    git_state, ignored_among, is_shallow, local_checkout_config, make_seed, remove_tree, repo_root, reusable_tree,
    reset_checkout, tracked_changes, untracked_paths, uses_lfs,
)
from .process import NOT_STARTED, RunOutcome, _tail, run_command
from .recommend import classify, fix_plan, is_installed_dir, recommend, suspect_advice, suspect_link
from .reduce import _split, minimize
from .secretscan import SecretGuard, redact, secret_env_values
from .workspace import Parking, Transfer, change_time_ns, TransferLog, _within, is_link, matches, safe_rel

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


MAX_CACHE_FILE_BYTES = 64 * 1024 * 1024


def _read_regular(path, limit, allow_larger=False):
    """Read a regular file through one handle that matches its lstat identity."""
    path = Path(path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode)
            or (not allow_larger and before.st_size > limit)
            or getattr(before, "st_file_attributes", 0) & 0x400):
        raise ValueError("unsafe cache file")
    before_change = stat_change_ns(before, path=path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_size != before.st_size
                or getattr(opened, "st_file_attributes", 0) & 0x400):
            raise ValueError("cache file changed while reading")
        chunks = []
        remaining = limit if allow_larger else limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda st, change: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, change, st.st_mode)
    if not allow_larger and len(raw) > limit:
        raise ValueError("oversized cache file")
    if stamp(before, before_change) != stamp(after, after_change):
        raise ValueError("cache file changed while reading")
    if not allow_larger and len(raw) != before.st_size:
        raise ValueError("cache file changed while reading")
    return raw


def _atomic_write(cache, name, text):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=cache)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(tmp, cache / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# Environment variables that select or configure toolchains; their values are
# part of the persistent cache key (hashed, never stored).
TOOLCHAIN_VARS = frozenset({
    "PATH", "PATHEXT", "VIRTUAL_ENV", "CONDA_PREFIX", "JAVA_HOME", "GOPATH", "GOROOT", "GOFLAGS",
    "CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "LANG", "TZ", "NODE_OPTIONS", "NODE_ENV",
    "MAVEN_OPTS", "GRADLE_OPTS", "RUSTFLAGS", "RUSTUP_TOOLCHAIN", "CARGO_HOME", "CARGO_TARGET_DIR",
})
TOOLCHAIN_PREFIXES = ("PYTHON", "PIP_", "UV_", "NPM_CONFIG_", "YARN_", "PNPM_", "DOTNET_", "NUGET_", "LC_")


# Above this many required items, alternatives are checked with one global
# experiment instead of one per item.
MAX_ALTERNATIVE_CHECKS = 8
# Absolute-path scan of required files: per file and in total.
SCAN_FILE_BYTES = 2 << 20
SCAN_TOTAL_BYTES = 64 << 20
# Copying local state into one checkout for longer than this (seconds) is
# reported, with the items that took longest: they can be excluded.
SLOW_COPY_SECONDS = 60.0
# Files restored one error after the other before falling back to a blind search.
MAX_NAMED_ROUNDS = 8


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
    cwd: str = ""  # folder where the commands run, relative to the root of each checkout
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
    diagnose: bool = True  # False: only say whether a fresh checkout passes (verify)
    skip_baseline: bool = False
    baseline_in_place: bool = False
    layout: str = "clone"
    reuse_checkouts: bool = True
    keep_workdir: bool = False
    workdir: str | None = None
    siblings: Sequence[str] = ()  # "NAME" or "NAME=PATH": other repositories the command reads at ../NAME
    cache_dir: str | None = None
    output_lines: int = 40
    log: Callable[[str], None] | None = None
    cancel: object = None  # threading.Event-like: set() stops the analysis as an interruption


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
    absolute_paths: list[str] = field(default_factory=list)
    fixes: dict = field(default_factory=dict)
    withheld: dict = field(default_factory=dict)
    suspects: list[dict] = field(default_factory=list)  # withheld files the failing output names (never tested)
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


def _given_root(given: str | os.PathLike, root: Path) -> str:
    """The repository root spelled the way the user reached it: the given
    path made absolute, but with its links and short names kept."""
    path = os.path.abspath(given)
    while True:
        try:
            if os.path.samefile(path, root):
                return path
        except OSError:
            pass
        parent = os.path.dirname(path)
        if parent == path:
            return str(root)
        path = parent


class Analyzer:
    def __init__(self, repo: str | os.PathLike, options: Options):
        if options.layout not in ("clone", "worktree"):
            raise UsageError("layout must be 'clone' or 'worktree'")
        self.repo = repo_root(repo)
        self.given_root = _given_root(repo, self.repo)
        self.opts = options
        self.patterns = list(options.excludes) + (list(DEFAULT_EXCLUDES) if options.use_default_excludes else [])
        self.guard = SecretGuard(allow=options.allow_secrets, scan_content=options.scan_content,
                                 allow_globs=options.allow_secret_globs)
        self.transfer = Transfer(self.repo, self.guard, self.patterns, options.allow_external_links)
        self.tlog = TransferLog()
        self._slow_copy_warned = False
        self.experiments: list[Experiment] = []
        self._cache: dict[frozenset, Experiment] = {}
        self._fingerprints: dict[Candidate, str] = {}
        self._mkdir_origin: dict[str, str] = {}
        self._memo: dict[str, str] | None = None  # content digests by path|size|mtime|inode
        self._memo_used: dict[str, str] = {}
        self._memo_time = 0
        self._secret_values = secret_env_values()
        self._env_candidates: list[Candidate] = []
        self._candidate_paths: frozenset = frozenset()
        self._all_candidates: list[Candidate] = []
        self._reuse = options.reuse_checkouts and not options.keep_workdir
        self._slot: Path | None = None
        self._parking: Parking | None = None
        self._slot_state = ""
        self._seed_state = ""
        self._seeds = 0
        self._gitlinks: set[str] = set()
        self._warned: set[str] = set()
        self.warnings: list[str] = []
        self.workroot: Path | None = None
        self._siblings: list[tuple[str, Path, str]] = []  # name, original repository, commit
        self._sibling_state: dict[str, str] = {}  # name -> git_state right after its checkout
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


    def _cause(self, c: Candidate, replaceable: bool = False) -> dict:
        item = {"kind": c.kind, "path": c.path, "fix": classify(c.kind, c.path),
                "recommendation": recommend(c.kind, c.path)}
        if c.kind == "mkdir":
            item["kind"] = self._mkdir_origin.get(c.path, "ignored")
        if c.kind == "mkdir" or (c.kind in ("ignored", "untracked")
                                 and _empty_tree(self.repo.joinpath(*c.path.split("/")))):
            item["fix"] = "mkdir"
            item["recommendation"] = ("Only an empty directory is needed. Git does not store empty directories, so "
                                      "neither a clone nor `.worktreeinclude` will create it: create it in the code "
                                      f"or a setup step (`mkdir -p {c.path}`).")
        if c.kind == "ignored" and self._ignored_only_by_case(c.path):
            item["case_insensitive_ignore"] = True
            item["fix"] = "commit"
            rule = git(["check-ignore", "-v", "--", c.path], self.repo, check=False).split("\t")[0].strip()
            item["recommendation"] = (f"Ignored only because git matches ignore rules case-insensitively here "
                                      f"(core.ignorecase=true; rule {rule or '?'}). On Linux CI the same rule does "
                                      "not match, so behaviour differs by OS. Anchor or fix the rule's case and "
                                      "commit the file.")
        elif c.kind == "ignored" and item["fix"] in ("commit", "copy"):
            folder = self._ignored_folder(c.path)
            if folder:
                rule = git(["check-ignore", "-v", "--", folder + "/"], self.repo, check=False).split("\t")[0].strip()
                item["ignored_folder"], item["ignore_rule"] = folder, rule
                if item["fix"] == "commit":
                    item["recommendation"] = (
                        f"The whole folder `{folder}` is ignored (rule {rule or '?'}), so clones and CI lack it, "
                        "and a `!` exception cannot re-include a file under an ignored folder: remove or narrow "
                        f"the rule, then commit `{folder}`.")
        if replaceable:
            item["replaceable"] = True
        return item

    def _ignored_folder(self, path: str) -> str | None:
        """The topmost ancestor directory of ``path`` that an ignore rule
        matches, or None when only the item itself is ignored."""
        parts = path.split("/")
        ancestors = ["/".join(parts[:i]) + "/" for i in range(1, len(parts))]
        ignored = {a.rstrip("/") for a in ignored_among(self.repo, ancestors)}
        return next((a.rstrip("/") for a in ancestors if a.rstrip("/") in ignored), None)

    def _ignored_only_by_case(self, rel: str) -> bool:
        if git(["config", "--bool", "core.ignorecase"], self.repo, check=False).strip() != "true":
            return False
        # check-ignore -q exits 0 when ignored, 1 when not, 128 on error: an
        # error must not read as "not ignored".
        return (git_returncode(["-c", "core.ignorecase=true", "check-ignore", "-q", "--", rel], self.repo) == 0
                and git_returncode(["-c", "core.ignorecase=false", "check-ignore", "-q", "--", rel], self.repo) == 1)

    def _best_passing(self) -> list[Candidate] | None:
        """Smallest set of candidates seen passing in a checkout, if any."""
        by_key = {c.key: c for c in self._all_candidates}
        passing = [e for e in self.experiments if e.passed and e.location != "original working tree"
                   and all(k in by_key for k in e.included)]
        if not passing:
            return None
        best = min(passing, key=lambda e: (len(e.included), e.id))
        return [by_key[k] for k in best.included]

    def _repo_spellings(self) -> list[bytes]:
        # The resolved root and the root as the user reached it: they differ
        # through a symlink (/var -> /private/var on macOS) or a Windows 8.3
        # short name (C:\Users\RUNNER~1), and files hold either form.
        forms: set[str] = set()
        for root in {str(self.repo), self.given_root}:
            forms |= {root, root.replace("\\", "/"), root.replace("\\", "\\\\")}
        return sorted({f.lower().encode("utf-8") for f in forms if len(f) > 3}, key=len, reverse=True)

    def _env_leaks(self) -> list[str]:
        """Environment variables whose value points into the repository: a
        checkout runs with the same value, so it still uses the original tree."""
        spellings = [s.decode() for s in self._repo_spellings()]
        # The repository path itself or a path under it, not /srv/app-tools for /srv/app.
        pattern = re.compile("|".join(re.escape(s) + r"(?=$|[\\/;:\s\"'])" for s in spellings))
        # PWD and OLDPWD are the shell's own record of directories, not settings a tool reads.
        return sorted(n for n, v in os.environ.items()
                      if n.upper() not in ("PWD", "OLDPWD") and pattern.search(v.lower()))

    def _absolute_path_check(self, result: Result, causes: list[Candidate]) -> None:
        """Required files that contain this repository's absolute path: copied
        to another place (a clone, a worktree, CI), they still point here."""
        spellings = self._repo_spellings()
        budget = SCAN_TOTAL_BYTES
        found: list[str] = []
        for c in causes:
            if not c.is_path or c.kind in ("deleted", "mkdir") or is_installed_dir(c.kind, c.path):
                continue  # installed again rather than copied
            root = self.repo.joinpath(*c.path.split("/"))
            files = [root] if os.path.isfile(root) else []
            if os.path.isdir(root) and not is_link(root):
                for dirpath, dirnames, filenames in os.walk(root):
                    dirnames[:] = sorted(d for d in dirnames if not is_link(os.path.join(dirpath, d)))
                    files.extend(Path(dirpath, f) for f in sorted(filenames))
            for f in files:
                if budget <= 0 or len(found) >= 50:
                    break
                try:
                    if self.guard.reason(f.relative_to(self.repo).as_posix(), f):
                        continue
                    data = _read_regular(f, SCAN_FILE_BYTES, allow_larger=True).lower()
                except (OSError, ValueError):
                    continue
                budget -= len(data)
                if any(s in data for s in spellings):
                    found.append(f.relative_to(self.repo).as_posix())
        if found:
            result.absolute_paths = found
            shown = ", ".join(found[:5]) + (" ..." if len(found) > 5 else "")
            self.warn(f"{len(found)} required file(s) contain the absolute path of this repository ({shown}): "
                      "copied anywhere else they still point here, so regenerate them (install or build step) "
                      "rather than copying them.")

    # -------------------------------------------------------------- discovery
    def discover(self) -> Discovery:
        head_commit(self.repo)  # a clear error for a repository without commits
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
        if os.name == "nt":  # names are case-insensitive: use the key os.environ holds
            actual = {n.upper(): n for n in os.environ}
            names = {actual.get(n.upper(), n) for n in names}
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
        env = without_git_locals(dict(os.environ))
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

    def _run_phases(self, cwd: Path, env: dict, n: int, setup: bool = True) -> tuple[str, RunOutcome]:
        logs = self.workroot / "logs"
        logs.mkdir(exist_ok=True)
        if self.opts.cwd:
            root, cwd = cwd.resolve(), cwd.joinpath(*self.opts.cwd.split("/"))
            if not cwd.is_dir():
                return "command", RunOutcome(None, False, 0.0, "", f"{NOT_STARTED}: the folder `{self.opts.cwd}` "
                                                                   "does not exist in this checkout")
            if not _within(cwd.resolve(), root):  # through a link: the command would work on the original files
                raise UsageError(f"--cwd: {self.opts.cwd} leads outside the checkout")
        if self.opts.setup and setup:
            out = run_command(self.opts.setup, cwd, env, self.opts.timeout, logs / f"{n:03d}-setup.log",
                              self.opts.output_lines, self.opts.cancel)
            if not out.passed:
                return "setup", out
        out = None
        for i in range(max(1, self.opts.repeat)):
            out = run_command(self.opts.command, cwd, env, self.opts.timeout,
                              logs / f"{n:03d}-run{i + 1}.log", self.opts.output_lines, self.opts.cancel)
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
        if self.opts.cancel is not None and self.opts.cancel.is_set():
            raise KeyboardInterrupt
        n = len(self.experiments) + 1
        dest = self._acquire(n)
        try:
            log = TransferLog()
            copy_times: dict[str, float] = {}
            for c in sorted(key):
                started = time.monotonic()
                if c.kind == "deleted":
                    self.transfer.delete(c.path, dest, log)
                elif c.kind == "mkdir":
                    self.transfer.make_dir(c.path, dest, log)
                elif c.is_path:
                    copier = self._parking or self.transfer
                    copier.copy(c.path, dest, log, self._candidate_paths)
                    copy_times[c.path] = time.monotonic() - started
            self.tlog.merge(log)
            self._note_slow_copy(copy_times)
            phase, out = self._run_phases(dest, self._env(key), n)
            if watch_changes:
                changed = [p for p in tracked_changes(dest)
                           if not any(c.is_path and (p == c.path or p.startswith(c.path + "/")) for c in key)]
                if changed:
                    shown = ", ".join(changed[:5]) + (" ..." if len(changed) > 5 else "")
                    self.warn(f"The command modifies {len(changed)} tracked file(s) in a clean checkout "
                              f"({shown}); generated files committed to the repository can hide or cause drift.")
        except BaseException:  # interruption or error: no reuse analysis, just clean up
            if self._parking:
                self._parking.forget()
            if not self.opts.keep_workdir:
                self._discard(dest)
            raise
        if self._parking:
            self._parking.take_back(dest)
        self._release(dest)
        exp = self._record(label, f"{self.opts.layout} checkout", key, phase, out)
        self._cache[key] = exp
        self._disk_put(key, phase, out)
        return exp

    def _note_slow_copy(self, copy_times: dict[str, float]) -> None:
        """Warn once when restoring local state dominates the run time: large
        data or report folders are copied into every checkout that needs them,
        and a data folder is rarely what a fresh clone lacks for a build."""
        total = sum(copy_times.values())
        if total < SLOW_COPY_SECONDS or self._slow_copy_warned:
            return
        self._slow_copy_warned = True
        top = sorted(copy_times, key=copy_times.get, reverse=True)[:3]
        shown = ", ".join(f"{p} ({copy_times[p]:.0f} s)" for p in top)
        self.warn(f"Copying local state into one checkout took {total:.0f} s, mostly {shown}. If these "
                  f"cannot be what the command needs, leave them out with --exclude (one per path) to shorten the analysis.")

    # ------------------------------------------------------------ checkouts
    def _acquire(self, n: int) -> Path:
        """A clean checkout of the commit: the reusable one, reset, or a new one."""
        slot, self._slot = self._slot, None
        self._reset_siblings()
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
    def _memo_path(self) -> Path:
        return Path(self.opts.cache_dir) / "digests.json"

    def _file_digest(self, p: Path, st: os.stat_result) -> str:
        """SHA-256 of a file's content, remembered between runs by path, size,
        modification time, change time and inode. The change time is updated by
        every write and cannot be set back by tools that restore modification
        times. Like git's index, an entry is trusted only if the file changed
        well before the entry was written, so a same-timestamp rewrite is never
        missed. Without a readable change time, the file is read again."""
        if self._memo is None:
            self._memo = {}
            try:
                data = json.loads(_read_regular(self._memo_path(), MAX_CACHE_FILE_BYTES))
                self._memo, self._memo_time = dict(data["entries"]), int(data["time"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        changed = change_time_ns(p, st)
        k = f"{p}|{st.st_size}|{st.st_mtime_ns}|{changed}|{getattr(st, 'st_ino', 0)}"
        digest = self._memo.get(k)
        if (digest is None or changed is None
                or max(st.st_mtime_ns, changed) >= self._memo_time - 2_000_000_000):
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            fd = os.open(p, flags)
            try:
                opened = os.fstat(fd)
                if ((opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino)
                        or not stat.S_ISREG(opened.st_mode) or opened.st_size != st.st_size
                        or getattr(opened, "st_file_attributes", 0) & 0x400):
                    raise ValueError("file changed while reading")
                h = hashlib.sha256()
                total = 0
                while True:
                    block = os.read(fd, 1 << 20)
                    if not block:
                        break
                    total += len(block)
                    h.update(block)
                after = os.fstat(fd)
                after_change = stat_change_ns(after, fd=fd)
            finally:
                os.close(fd)
            stamp = lambda s, change: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, change, s.st_mode)
            if total != st.st_size or stamp(st, changed) != stamp(after, after_change):
                raise ValueError("file changed while reading")
            digest = h.hexdigest()
        self._memo_used[k] = digest
        return digest

    def _save_memo(self) -> None:
        if self.opts.cache_dir and self._memo_used:
            try:
                _atomic_write(self.opts.cache_dir, self._memo_path().name,
                              json.dumps({"time": time.time_ns(), "entries": self._memo_used}))
            except OSError:
                pass

    def _fingerprint(self, c: Candidate) -> str:
        if c in self._fingerprints:
            return self._fingerprints[c]
        h = hashlib.sha256()
        if c.kind == "env":
            h.update(os.environ.get(c.path, "").encode("utf-8", "replace"))
        elif c.kind == "mkdir":
            h.update(b"empty directory")
        else:
            root = self.repo.joinpath(*c.path.split("/"))
            # Content of every file, permission bits of every entry, and the target
            # of every link (links to directories are not followed).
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
                    if is_link(p):
                        detail = "link:" + os.readlink(p)
                    elif stat.S_ISREG(st.st_mode):
                        detail = self._file_digest(p, st)
                    else:
                        detail = "dir" if stat.S_ISDIR(st.st_mode) else "other"
                    h.update(f"{p.relative_to(self.repo).as_posix()}|{stat.S_IMODE(st.st_mode)}|{detail}\n"
                             .encode("utf-8", "replace"))
                except (OSError, ValueError):
                    h.update(f"{p}|missing\n".encode("utf-8", "replace"))
        self._fingerprints[c] = h.hexdigest()
        return self._fingerprints[c]

    def _toolchain(self) -> list:
        """What the command's behaviour depends on outside the repository and is
        cheap to observe: toolchain-related environment variables and the
        program that runs first. Not part of the key: other variables (unless
        given with --env), system libraries, global configuration files."""
        names = sorted(n for n in os.environ if n.upper() in TOOLCHAIN_VARS
                       or n.upper().startswith(TOOLCHAIN_PREFIXES))
        values = [[n, hashlib.sha256(os.environ[n].encode("utf-8", "replace")).hexdigest()] for n in names
                  if not any(c.path == n for c in self._env_candidates)]
        programs = []
        for cmd in (self.opts.command, self.opts.setup):
            if not cmd:
                continue
            first = (cmd.split() or [""])[0] if isinstance(cmd, str) else str(list(cmd)[0])
            found = shutil.which(first.strip("\"'")) if first else None
            try:
                st = os.stat(found) if found else None
            except OSError:
                st = None
            programs.append([first, found, st.st_size if st else None, st.st_mtime_ns if st else None])
        return [values, programs]

    def _disk_key(self, key: frozenset) -> str:
        o = self.opts
        payload = {
            "v": __version__, "commit": self.commit, "command": _cmd_key(o.command), "setup": _cmd_key(o.setup),
            "cwd": o.cwd, "timeout": o.timeout, "output_lines": o.output_lines,
            "layout": o.layout, "repeat": o.repeat, "isolate_env": o.isolate_env,
            "env_universe": sorted(c.path for c in self._env_candidates),
            "allow_secrets": o.allow_secrets, "allow_secret_globs": sorted(o.allow_secret_globs),
            "scan_content": o.scan_content, "allow_external_links": o.allow_external_links,
            "patterns": sorted(self.patterns), "toolchain": self._toolchain_key(),
            "siblings": [[name, commit] for name, _, commit in self._siblings],
            "items": sorted(f"{c.key}|{self._fingerprint(c)}" for c in key),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _toolchain_key(self) -> list:
        if not hasattr(self, "_toolchain_cached"):
            self._toolchain_cached = self._toolchain()
        return self._toolchain_cached

    def _disk_get(self, key: frozenset):
        if not self.opts.cache_dir:
            return None
        path = Path(self.opts.cache_dir) / f"{self._disk_key(key)}.json"
        try:
            data = json.loads(_read_regular(path, MAX_CACHE_FILE_BYTES))
            return data["phase"], RunOutcome(data["returncode"], data["timed_out"], data["duration"],
                                             data["output_tail"], data.get("error", ""))
        except (OSError, ValueError, KeyError):
            return None

    def _disk_put(self, key: frozenset, phase: str, out: RunOutcome) -> None:
        # A command that could not start or timed out says more about the
        # machine at that moment than about the state under test.
        if not self.opts.cache_dir or out.error or out.timed_out:
            return
        cache = Path(self.opts.cache_dir)
        try:
            data = {"phase": phase, "returncode": out.returncode, "timed_out": out.timed_out,
                    "duration": out.duration, "output_tail": redact(out.output_tail, self._secret_values),
                    "error": out.error}
            target = cache / f"{self._disk_key(key)}.json"
            _atomic_write(cache, target.name, json.dumps(data))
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
            if matches(rel, self.patterns) or rel in self._candidate_paths:
                continue  # excluded, or a candidate of its own
            child = path / name
            if not is_link(child) and not child.is_dir():
                if self.guard.reason(rel, child):
                    continue  # never copied anyway
            elif self.guard.reason(rel):
                continue
            children.append(Candidate(c.kind, rel))
        if not children or len(children) > self.opts.refine_max_children:
            return None
        if c.kind == "untracked":  # an ignored file in an untracked directory needs `git add -f`
            names = {ch.path + ("/" if (self.repo / ch.path).is_dir() and not is_link(self.repo / ch.path) else ""):
                     ch for ch in children}
            ignored = {p.rstrip("/") for p in ignored_among(self.repo, list(names))}
            children = [Candidate("ignored", ch.path) if ch.path in ignored else ch for ch in children]
        return children

    def _directory_only(self, causes: list[Candidate]) -> list[Candidate]:
        """Output folders: a required file or directory that lives in a folder
        a fresh clone lacks may be needed only for that folder to exist (a
        script writes there, then reads its own output). One experiment per
        such item tests the empty folder instead; the fix is then `mkdir`, not
        copying files that the command regenerates anyway."""
        result = list(causes)
        for c in causes:
            if c.kind not in ("ignored", "untracked") or is_installed_dir(c.kind, c.path):
                continue
            src = self.repo.joinpath(*c.path.split("/"))
            if os.path.isdir(src) and not is_link(src):
                folder = c.path
                if _empty_tree(src):
                    continue  # already the folder alone
            elif "/" in c.path:
                folder = c.path.rsplit("/", 1)[0]
            else:
                continue
            if git(["ls-tree", "-d", "--name-only", self.commit, "--", folder], self.repo, check=False).strip():
                continue  # the folder exists in a fresh clone: its content is what matters
            probe = Candidate("mkdir", folder)
            trial = [x for x in result if x != c] + ([] if probe in result else [probe])
            if self.experiment(trial, f"refine: only the folder {folder}").passed:
                self._mkdir_origin[folder] = c.kind
                result = trial
        return result

    def _failed_without(self, unit: Candidate) -> list[Experiment]:
        """The last runs that failed for want of ``unit``, among others."""
        return [e for e in self.experiments if not e.passed and unit.key not in e.included][-MAX_NAMED_ROUNDS:]

    def _reduce(self, items: list[Candidate], run, *failures: Experiment) -> list[Candidate]:
        """Reduce ``items``, started from the few that failing output names.

        A program usually stops at the first file it misses and names it:
        restore the named items, read the next error, and so on. The names only
        choose what to try. If the named items pass together, they are reduced
        as it would the whole list, with the same guarantee; if the trail ends
        first, the whole list is reduced."""
        named: list[Candidate] = []
        text = "\n".join(self._full_output(e) for e in failures)
        for _ in range(MAX_NAMED_ROUNDS):
            text = _plain_output(text, self.workroot)
            new = [c for c in items if c not in named and _mentions(text, c)]
            if not new or len(named) + len(new) == len(items):
                break
            named = [c for c in items if c in named or c in new]
            trial = run(named, "reduce: named by the error")
            if trial.passed:
                items = named
                break
            text = self._full_output(trial)
        return minimize(items, lambda s: run(s).passed)

    def _refine(self, units: list[Candidate], want_pass: bool = True, base=()) -> list[Candidate]:
        """Replace each required directory by a 1-minimal subset of its entries.
        The set ``others + children`` copies exactly what ``others + [unit]``
        copies, so its outcome is known and it is not re-run. ``want_pass``
        False refines a set that makes the command fail, and keeps the
        directory whole when its other entries also make it fail; ``base`` is
        restored in every run but not refined."""
        base = list(base)
        result = sorted(units)
        done: set[Candidate] = set()
        while True:
            unit = next((u for u in result if u not in done), None)
            if unit is None:
                return result
            done.add(unit)
            if self._nested_checkout(unit) is not None:
                continue  # a nested repository or worktree is one unit: its files are not the fix
            if want_pass and unit.is_path and is_installed_dir(unit.kind, unit.path):
                continue  # the fix is to install, whichever packages are needed
            children = self._children(unit)
            if children is None:
                continue
            others = [u for u in result if u != unit]
            known = self._cache.get(frozenset(base + result))
            if known is not None:
                self._cache.setdefault(frozenset(base + others + children), known)
            def run(s, label=f"refine {unit.path}/"):
                return self.experiment(base + others + list(s), label)

            if want_pass:
                kept = self._reduce(children, run, *self._failed_without(unit))
            else:
                kept = minimize(children, lambda s: not run(s).passed)
            rest = [c for c in children if c not in kept]
            if not want_pass and rest and not self.experiment(base + others + rest,
                                                              f"refine {unit.path}/: the other entries").passed:
                # Other entries break it as well (a build folder full of stale
                # files): removing only the entries found would not fix it.
                continue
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
        if _within(self.workroot.resolve(), self.repo):  # TMPDIR set inside the repository
            self.workroot.rmdir()
            raise UsageError(f"the temporary directory must be outside the repository ({self.workroot}); "
                             "set --workdir")
        if o.keep_workdir:
            result.environment["workdir"] = str(self.workroot)
        self._make_seed()
        if self._reuse:
            self._parking = Parking(self.workroot / "kept", self.transfer)
        self._make_siblings(result)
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

    # ------------------------------------------------------------- siblings
    def _resolve_siblings(self) -> list[tuple[str, Path, str]]:
        """Repositories the command reads next to this one (../NAME). PATH
        defaults to NAME; a relative PATH is relative to the repository's parent."""
        found, names = [], set()
        for spec in self.opts.siblings:
            name, sep, path = spec.partition("=")
            name = name.strip()
            if not _SIBLING_NAME.fullmatch(name) or _RESERVED_NAME.fullmatch(name):
                raise UsageError(f"invalid sibling name {name!r}: give the directory name the command expects "
                                 "next to the repository, e.g. --sibling shared-lib or --sibling lib=../my-lib")
            if name.lower() in names:
                raise UsageError(f"sibling {name} is given twice")
            names.add(name.lower())
            target = Path(path.strip() if sep and path.strip() else name)
            target = (target if target.is_absolute() else self.repo.parent / target).resolve()
            if not target.is_dir():
                raise UsageError(f"sibling {name}: {target} is not a directory")
            if _within(target, self.repo) or _within(self.repo, target):
                raise UsageError(f"sibling {name}: {target} contains or is inside the repository")
            try:
                if repo_root(target) != target:
                    raise UsageError(f"sibling {name}: {target} is not the top level of a git repository")
                commit = head_commit(target)
            except GitError as e:
                raise UsageError(f"sibling {name}: {target}: {e}") from None
            found.append((name, target, commit))
        return found

    def _make_siblings(self, result: Result) -> None:
        """A clean checkout of each sibling's HEAD at ../NAME from every
        checkout, as a CI job that checks out both repositories would have."""
        if not self._siblings:
            return
        info = {}
        for name, src, commit in self._siblings:
            self._clone_sibling(name, src, commit)
            local = len(_z(git(["status", "--porcelain", "-z", "--ignored"], src, check=False)))
            info[name] = {"path": str(src), "commit": commit}
            if local:
                info[name]["local_items"] = local
                self.warn(f"Sibling {name}: checkouts get its commit {commit[:12]} only; {local} local item(s) "
                          "of the original (uncommitted changes, untracked or ignored files) are left out.")
        result.environment["siblings"] = info

    def _clone_sibling(self, name: str, src: Path, commit: str) -> None:
        dest = self.workroot / name
        git(["clone", "--quiet", "--shared", "--no-checkout", str(src), str(dest)], self.workroot)
        git(["remote", "remove", "origin"], dest, check=False)  # a push cannot reach the original
        git(["-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", commit], dest)
        self._sibling_state[name] = git_state(dest)

    def _reset_siblings(self) -> None:
        """Undo what the previous experiment changed in the sibling checkouts."""
        for name, src, commit in self._siblings:
            dest = self.workroot / name
            # As for the main checkout: `git status` misses empty directories,
            # write bits and git state (config, refs, hooks), and `git clean`
            # must not run through a link the command created.
            try:
                if reusable_tree(dest) and reset_checkout(dest, commit) and \
                        git_state(dest) == self._sibling_state.get(name):
                    continue
            except (GitError, OSError):
                pass
            if not remove_tree(dest):
                raise OSError(f"cannot reset the checkout of sibling {name} at {dest}")
            self._clone_sibling(name, src, commit)

    def _outside_references(self) -> list[str]:
        """Directories next to the repository that the command or its output
        names (../NAME, or NAME next to a checkout) and that are not siblings yet."""
        texts = [" ".join(c) if isinstance(c, (list, tuple)) else (c or "")
                 for c in (self.opts.command, self.opts.setup)]
        texts += [e.output_tail for e in self.experiments]
        prefixes = [r"\.\.[/\\]+"]
        if self.workroot is not None:
            prefixes.append(re.escape(str(self.workroot)).replace(r"\\", r"[/\\]+") + r"[/\\]+")
        pattern = re.compile("(?:" + "|".join(prefixes) + r")([A-Za-z0-9][A-Za-z0-9._-]*)", re.IGNORECASE)
        known = {n.lower() for n, _, _ in self._siblings}
        found = []
        for text in texts:
            for name in pattern.findall(text):
                if (name.lower() not in known and name not in found and not _RESERVED_NAME.fullmatch(name)
                        and (self.repo.parent / name).is_dir() and not _same_path(self.repo.parent / name, self.repo)):
                    found.append(name)
        return found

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
        if o.cwd and not self.repo.joinpath(*o.cwd.split("/")).is_dir():
            raise UsageError(f"--cwd: no folder {o.cwd} in {self.repo}")
        self.commit = head_commit(self.repo)
        self._siblings = self._resolve_siblings()
        result = Result(status=INCONCLUSIVE, message="", repo=str(self.repo), commit=self.commit,
                        command=o.command if isinstance(o.command, str) else list(o.command),
                        setup=o.setup if (o.setup is None or isinstance(o.setup, str)) else list(o.setup))
        result.environment = {
            "python": platform.python_version(), "platform": platform.platform(terse=True),
            "git": git_version(), "layout": o.layout, "isolate_env": o.isolate_env,
            "checkout_reuse": self._reuse, "cwd": o.cwd or ".",
        }
        found = self.discover()
        self._env_candidates = [c for c in found.candidates if c.kind == "env"]
        self._candidate_paths = frozenset(c.path for c in found.candidates if c.is_path)
        self._all_candidates = list(found.candidates)
        leaks = self._env_leaks()
        if leaks:
            result.environment["env_pointing_into_repo"] = leaks
            self.warn("Environment variable(s) pointing into this repository: " + ", ".join(leaks)
                      + ". Experiments inherit them, so checkouts may still use tools or files from the original "
                      "tree, and a pass may not hold on another machine (--isolate-env tests this).")
        # Values of the variables under test are redacted from reports like secrets.
        self._secret_values += [os.environ[c.path] for c in self._env_candidates if len(os.environ[c.path]) >= 6]
        leaked = sorted(n for n in os.environ if n.upper() in {v.upper() for v in GIT_LOCAL_ENV})
        if leaked:
            self.warn("Git variables that tie commands to one repository were removed from experiments: "
                      + ", ".join(leaked) + ".")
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
            self._name_suspects(result)
        except BudgetExceeded:
            result.status = INCONCLUSIVE
            result.message = (f"Experiment budget ({o.max_experiments}) exhausted before a conclusion. "
                              "Raise --max-experiments or narrow the candidates with --exclude.")
            best = self._best_passing()
            if best is not None:
                result.causes = [self._cause(c) for c in best]
                result.message += (f" The smallest passing set found so far ({len(best)} item(s)) is listed as "
                                   "a partial result: it is sufficient but neither minimal nor verified.")
            self._name_suspects(result)
        except KeyboardInterrupt:
            result.status = INTERRUPTED
            result.message = "Interrupted; the report covers the experiments finished so far."
        finally:
            self._save_memo()
            if self.workroot is not None and not o.keep_workdir and not remove_tree(self.workroot):
                self.warn(f"Could not fully remove the work directory {self.workroot}.")
        result.withheld = dict(sorted(self.tlog.withheld.items()))
        result.external_links = sorted(self.tlog.external_links)
        result.unreadable = dict(sorted(self.tlog.unreadable.items()))
        if self.tlog.unsafe:
            self.warn("Refused to write through a link or outside the checkout for: "
                      + ", ".join(sorted(self.tlog.unsafe)[:10]))
        if result.status == BASELINE_FAILED and not result.causes:
            outside = self._outside_references()
            if outside:
                result.environment["sibling_references"] = outside
                self.warn("The command refers to " + ", ".join(f"../{n}" for n in outside) + ", outside the "
                          "repository: checkouts have no such directory, and a CI checkout would not have it "
                          "either. If it is another repository, --sibling " + outside[0] + " places a clean "
                          "checkout of it next to each checkout.")
            shadowed = shadowed_programs([o.command, o.setup])
            if shadowed:
                result.environment["shadowed_programs"] = shadowed
                for name, paths in shadowed.items():
                    self.warn(f"`{name}` resolves to {paths[0]}, but {len(paths) - 1} other `{name}` come later on "
                              f"PATH ({', '.join(paths[1:3])}): a version mismatch between tools can explain a "
                              "failure that does not depend on the repository.")
            mixed = mixed_installations([o.command, o.setup])
            if mixed:
                result.environment["mixed_installations"] = mixed
                for note in mixed:
                    self.warn(f"Tools from different installations: {note}. Fix PATH, JAVA_HOME or the tool "
                              "version manager, not the repository.")
        if result.causes:
            result.fixes = fix_plan(result.causes, lambda rel: os.path.isdir(self.repo.joinpath(*rel.split("/"))), self.repo,
                                    o.cwd)
        result.warnings = self.warnings
        result.experiments = self.experiments
        result.duration = round(time.monotonic() - started, 2)
        return result

    def _find_breaking(self, result: Result, candidates: list[Candidate]) -> bool:
        """The command fails with all local state. If a fresh checkout passes,
        some local items break it (stale build output, a leftover file, a local
        edit, a variable): find a 1-minimal set of them with the outcome
        reversed, and verify it. Returns False when a fresh checkout fails too."""
        o = self.opts
        if not self.experiment([], "fresh checkout, no local state").passed:
            return False
        try:
            culprits = minimize(candidates, lambda s: not self.experiment(s, "reduce: what breaks it").passed)
            if o.refine:
                culprits = self._refine(culprits, want_pass=False)
            confirmed = True
            for i in range(o.verify_runs):
                confirmed &= not self.experiment(culprits, f"verify: breaking set alone (run {i + 1})",
                                                 use_cache=False).passed
            for c in culprits:
                rest = [x for x in culprits if x != c]
                confirmed &= self.experiment(rest, f"verify: without {c.key}", use_cache=False).passed
        except BudgetExceeded:
            result.message = ("A fresh checkout passes, but the command fails with all local state: some local "
                              f"item breaks it. The experiment budget ({o.max_experiments}) ran out before it "
                              "was isolated; raise --max-experiments or narrow the candidates with --exclude.")
            return True
        result.confirmed = confirmed
        result.causes = [self._breaking_cause(c) for c in culprits]
        result.minimality = ("1-minimal: without any single item the command passes. It is one sufficient set, "
                             "not necessarily the smallest possible one.")
        word = ("Verified: the set breaks it on its own and every item is necessary." if confirmed else
                "NOT confirmed: repeated runs disagreed, so the test may be flaky; treat the list as a hypothesis.")
        result.message = (f"A fresh checkout passes, but your local state breaks the command: "
                          f"{len(culprits)} local item(s) make it fail. {word}")
        self._other_breakers(result, candidates, culprits)
        return True

    def _find_mixed(self, result: Result, candidates: list[Candidate]) -> bool:
        """The command fails with all local state and with none. Some local items
        may be needed while others break it. Look for a passing subset by leaving
        out a half, a quarter, then an eighth of the candidates (at most 14
        runs). From there, reduce what is needed, then what breaks it, and
        verify both. Returns False if no passing subset was found."""
        o = self.opts
        passing = left_out = None
        try:
            for n in (2, 4, 8):
                for chunk in _split(candidates, min(n, len(candidates))):
                    rest = [c for c in candidates if c not in chunk]
                    if self.experiment(rest, "mixed: leave out a part of the local state").passed:
                        passing, left_out = rest, chunk
                        break
                if passing is not None or n >= len(candidates):
                    break
            if passing is None:
                return False
            required = minimize(passing, lambda s: self.experiment(s, "reduce: what is needed").passed)
            if o.refine:
                required = self._directory_only(self._refine(required))
            base = required
            if self.experiment(required + left_out, "mixed: needed set + left-out items").passed:
                base = passing  # the breakage involves other items of the passing set
            breaking = minimize(left_out, lambda s: not self.experiment(base + s, "reduce: what breaks it").passed)
            if o.refine:
                breaking = self._refine(breaking, want_pass=False, base=base)
            confirmed = True
            for i in range(o.verify_runs):
                confirmed &= self.experiment(required, f"verify: needed set alone (run {i + 1})",
                                             use_cache=False).passed
                confirmed &= not self.experiment(base + breaking, f"verify: with the breaking set (run {i + 1})",
                                                 use_cache=False).passed
            for c in required:
                confirmed &= not self.experiment([x for x in required if x != c], f"verify: without {c.key}",
                                                 use_cache=False).passed
            for c in breaking:
                confirmed &= self.experiment(base + [x for x in breaking if x != c], f"verify: without {c.key}",
                                             use_cache=False).passed
        except BudgetExceeded:
            found = ("Leaving out part of the local state makes it pass: some local items are needed and others "
                     "break it, but" if passing is not None else "No part of the local state was isolated yet:")
            result.message = (f"The command fails with all local state and with none. {found} the experiment budget "
                              f"({o.max_experiments}) ran out; raise --max-experiments or narrow the candidates "
                              "with --exclude.")
            return True
        result.confirmed = confirmed
        result.causes = [self._cause(c, False) for c in required] + [self._breaking_cause(c) for c in breaking]
        self._absolute_path_check(result, required)
        result.minimality = ("1-minimal: each needed item is necessary for a pass and each breaking item for the "
                             "failure. These are sufficient sets, not necessarily the smallest possible ones.")
        word = ("Verified: both sets hold on repeated runs and every item is necessary." if confirmed else
                "NOT confirmed: repeated runs disagreed, so the test may be flaky; treat the lists as hypotheses.")
        result.message = (f"A fresh checkout fails, and so does one with all local state: restoring {len(required)} "
                          f"local item(s) makes it pass, and {len(breaking)} other local item(s) break it. {word}")
        self._other_breakers(result, candidates, breaking)
        return True

    def _nested_checkout(self, c: Candidate) -> str | None:
        """"worktree" or "repository" when ``c`` is a nested Git checkout (a
        folder with its own `.git`), else None."""
        if not c.is_path or c.kind == "mkdir":
            return None
        dot_git = self.repo.joinpath(*c.path.split("/"), ".git")
        if os.path.isfile(dot_git):
            return "worktree"
        return "repository" if os.path.isdir(dot_git) else None

    def _breaking_cause(self, c: Candidate) -> dict:
        nested = self._nested_checkout(c)
        if nested:
            how = ("remove it with `git worktree remove` once its work is merged, or create agent worktrees outside "
                   "the repository" if nested == "worktree" else "move it out of the repository")
            return {"kind": c.kind, "path": c.path, "effect": "breaks", "fix": nested,
                    "recommendation": (f"A nested Git {nested} inside this checkout. Tools that walk the tree (test "
                                       "discovery, scanners, linters) pick up its files. Make the tool skip the "
                                       f"folder, or {how}. Do not delete files inside it.")}
        fix = {"ignored": "clean", "untracked": "clean", "modified": "restore", "deleted": "restore"}.get(c.kind, "unset")
        rec = {
            "clean": (f"Present in your tree, absent from a fresh clone, and it makes the command fail: often stale "
                      f"build output, a leftover or generated file, or a nested checkout. Delete or regenerate it "
                      f"(`git clean -n -- {c.path}` previews), or make the command ignore it."),
            "restore": (f"Your uncommitted {'deletion' if c.kind == 'deleted' else 'change'} breaks the command; the "
                        f"committed version passes. Review it (`git diff -- {c.path}`) or undo it "
                        f"(`git restore -- {c.path}`)."),
            "unset": (f"`{c.path}` is set in your environment and makes the command fail; without it the command "
                      "passes. Unset it or fix its value, and make the code robust to it if users may set it."),
        }[fix]
        return {"kind": c.kind, "path": c.path, "effect": "breaks", "fix": fix, "recommendation": rec}

    def _name_suspects(self, result: Result) -> None:
        """Withheld files that the output of a failing checkout names. They were
        never copied, so this is a lead, not a tested cause: the status stays.
        Called while the work directory still holds the complete logs."""
        if result.causes or result.status not in (BASELINE_FAILED, INCONCLUSIVE) or not self.tlog.withheld:
            return
        runs = [e for e in self.experiments if e.location != "original working tree"]
        if not runs or any(e.passed for e in runs):
            return  # a checkout passed without them, so they are not what is missing
        outputs = [(e.id, _plain_output(self._full_output(e), self.workroot)) for e in runs]
        for rel in sorted(self.tlog.withheld):
            seen = next((n for n, text in outputs if _names_path(text, rel)
                         or self.opts.cwd and _names_path(text, posixpath.relpath(rel, self.opts.cwd))), None)
            variables: list[str] = []
            if seen is None:
                names = self._template_variables(rel)
                seen, variables = next(((n, v) for n, text in outputs if (v := _missing_variables(text, names))),
                                       (None, []))
            if seen is None or not os.path.lexists(self.repo.joinpath(*rel.split("/"))):
                continue
            state = ("tracked" if git(["ls-files", "-z", "--", ":(literal)" + rel], self.repo, check=False) else
                     "ignored" if git_returncode(["check-ignore", "-q", "--", rel], self.repo) == 0 else "untracked")
            result.suspects.append({"path": rel, "state": state, "experiment": seen, "variables": variables,
                                    "recommendation": suspect_advice(rel, state)})
        if result.suspects:
            shown = ", ".join(f"`{s['path']}`" + suspect_link(s) for s in result.suspects[:3])
            more = len(result.suspects) - 3
            result.message += (" Probable cause (not tested): the failing output points to "
                               + shown + (f" and {more} more" if more > 0 else "") + ", present in your working tree but "
                               "withheld from the checkouts as secret-looking.")

    def _template_variables(self, rel: str) -> list[str]:
        """Variables that the committed template of an env file (`.env.example`
        for `.env`) lists and the environment lacks. The env file is not read."""
        folder, _, name = rel.rpartition("/")
        if not re.match(r"\.env(\.|$)", name):
            return []
        found: set[str] = set()
        for base in {name, ".env"}:
            for suffix in (".example", ".sample", ".template", ".dist"):
                path = f"{folder}/{base}{suffix}" if folder else base + suffix
                text = git(["show", f"{self.commit}:{path}"], self.repo, check=False)
                found.update(re.findall(r"^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=", text, re.M))
        return sorted(v for v in found if v not in os.environ)

    def _full_output(self, e: Experiment) -> str:
        """The end of the logs of ``e`` (64 KiB each), well beyond the lines kept in reports."""
        logs = sorted(self.workroot.joinpath("logs").glob(f"{e.id:03d}-*.log")) if self.workroot else []
        return "\n".join(_tail(log, 1_000_000) for log in logs) or e.output_tail

    def _not_copied_note(self) -> str:
        parts = []
        if self.tlog.withheld:
            names = sorted(self.tlog.withheld, key=lambda rel: (rel.count("/"), rel))
            shown = ", ".join(f"`{n}`" for n in names[:3]) + (", ..." if len(names) > 3 else "")
            parts.append(f"{len(names)} secret-looking path(s) withheld: {shown} (--allow-secret GLOB copies matching "
                         "files into the temporary checkouts)")
        if self.tlog.external_links:
            parts.append(f"{len(self.tlog.external_links)} link(s) pointing outside the repository not copied")
        if self.tlog.unreadable:
            parts.append(f"{len(self.tlog.unreadable)} unreadable path(s)")
        return ("; ".join(parts) + ".") if parts else ""

    def _baseline_in_place(self) -> Experiment:
        before = git(["status", "--porcelain", "-z", "--ignored"], self.repo, check=False)
        self.workroot.joinpath("logs").mkdir(exist_ok=True)
        # The setup command is not run here: an install step such as `npm ci`
        # would rewrite the original dependencies.
        phase, out = self._run_phases(self.repo, dict(without_git_locals(dict(os.environ)), CLONEPARITY="1"), 0,
                                      setup=False)
        after = git(["status", "--porcelain", "-z", "--ignored"], self.repo, check=False)
        if before != after:
            self.warn("The in-place baseline changed the repository's working tree (git status differs).")
        return self._record("baseline in the original working tree", "original working tree", (), phase, out)

    def _excluding(self, items: list[Candidate], causes: list[Candidate]) -> list[Candidate]:
        """``items`` without ``causes``. A folder that contains a cause is
        replaced by its other entries, so the rest of the folder still counts;
        it is left out whole when its entries cannot be listed."""
        out = []
        for x in items:
            if not any(_overlap(x, c) for c in causes):
                out.append(x)
            elif any(c.is_path and c.path.startswith(x.path + "/") for c in causes):
                out += self._excluding(self._children(x) or [], causes)
        return out

    def _other_breakers(self, result: Result, candidates: list[Candidate], breaking: list[Candidate]) -> None:
        """Do other local items break the command as well? One run with all the
        local state except the breaking set: if it still fails, removing the
        listed items is not the whole fix."""
        if not self.opts.check_alternatives:
            return
        rest = self._excluding(candidates, breaking)
        try:
            if not rest or self.experiment(rest, "alternatives: everything except the breaking set").passed:
                return
        except BudgetExceeded:
            self.warn("Other breaking items were not looked for: the experiment budget ran out.")
            return
        result.message += (" Other local items break it too: fixing only the listed ones is not enough; "
                           "run the check again once they are fixed.")
        self.warn("Other local items also break the command without the listed breaking set; "
                  "they were not isolated.")

    def _alternatives(self, result: Result, candidates: list[Candidate], causes: list[Candidate],
                      replaceable: set) -> None:
        """Is each required item indispensable, or could other local items
        stand in for it (an OR dependency)? Fills ``replaceable``."""
        if not self.opts.check_alternatives:
            return
        if len(causes) <= MAX_ALTERNATIVE_CHECKS:
            # Is each item indispensable? Everything else that was found, with
            # this item left out.
            for c in causes:
                rest = self._excluding(candidates, [c])
                rest += [y for y in causes if y != c and y not in rest and not _overlap(y, c)]
                if rest and self.experiment(rest, f"alternatives: everything except {c.key}").passed:
                    replaceable.add(c)
            result.alternative = bool(replaceable)
        else:
            others = self._excluding(candidates, causes)
            if others:
                result.alternative = self.experiment(others, "alternatives: other candidates without the required set").passed

    def _verify(self, result: Result, candidates: list[Candidate]) -> None:
        """Fast gate: one run in a fresh checkout; on failure, one more with all
        local state to tell a clone-only failure from a failing command."""
        fresh = self.experiment([], "fresh checkout, no local state", watch_changes=True)
        if fresh.passed:
            result.status = PARITY
            result.message = "A fresh checkout of HEAD passes." + self._env_note()
            return
        full = self.experiment(candidates, "checkout + all local state") if candidates else None
        if full is None or not full.passed:
            result.status = BASELINE_FAILED
            if full is not None and self._not_started(result, full) or self._module_missing(result, full or fresh):
                return
            note = self._not_copied_note()
            if note:  # do not claim that no local state is missing: some of it was not copied
                result.message = ("A fresh checkout fails, " + ("and so does a checkout with all the local state "
                                  "CloneParity can copy." if full is not None else
                                  "and there is no local state CloneParity can copy.") + f" Not tested: {note}")
                return
            result.message = ("A fresh checkout fails, and so does a checkout with all local state: the command "
                              "fails for another reason (see its output)." if full is not None else
                              "A fresh checkout fails, and there is no local state it lacks: the command fails "
                              "for another reason (see its output).")
            return
        result.status = BROKEN
        result.message = ("A fresh checkout fails but passes with your local state: the command depends on "
                          f"something not committed (among {len(candidates)} local item(s)). "
                          "Run `cloneparity check` to find which.")

    def _env_note(self) -> str:
        return "" if self.opts.isolate_env else (
            " It ran with your environment variables; to test them too: check --isolate-env.")

    def _not_started(self, result: Result, run: Experiment) -> bool:
        """With all the local state, the program itself was not found or could not run."""
        if not run.error.startswith(NOT_STARTED):
            return False
        fresh = self.experiment([], "fresh checkout, no local state")
        if not fresh.error.startswith(NOT_STARTED):
            return False  # some local state, such as a deleted script, prevents it
        result.message = f"The command never ran: {run.error}." + (
            "" if "the folder `" in run.error else " Check its name and that it is installed. "
            "Shell syntax and aliases need the whole command as one quoted string.")
        note = self._not_copied_note()
        if note:
            result.message += f" Not tested: {note}"
        return True

    def _module_missing(self, result: Result, run: Experiment) -> bool:
        """`python -m pytest` with a Python that has no pytest, with and without
        the local state: no part of that state can change it."""
        def missing(e: Experiment) -> str:
            # As printed by `python -m`; an import that fails in the project quotes the name.
            found = re.findall(r"(?m)^\S.*: No module named (\w+)\s*$", self._full_output(e))
            return found[-1] if found else ""
        name, command = missing(run), self.opts.command
        text = command if isinstance(command, str) else " ".join(command)
        folder = self.repo.joinpath(*self.opts.cwd.split("/")) if self.opts.cwd else self.repo
        if (not name or not re.search(rf"-m\s+{name}\b", text)
                or missing(self.experiment([], "fresh checkout, no local state")) != name
                or any(os.path.lexists(folder / n) for n in (name, f"{name}.py"))):
            return False
        env = next((n for n in (".venv", "venv") if (folder / n / "pyvenv.cfg").is_file()), None)
        result.message = (f"The command never ran: the Python it uses has no module `{name}`. " + (
            f"Use the project's own environment: `uv run {text}`." if (folder / "uv.lock").is_file()
            and not text.startswith("uv ") else
            f"Activate `{env}` first, then run this again." if env else
            f"Install `{name}` there, or activate the environment that has it."))
        return True

    def _analyze(self, result: Result, candidates: list[Candidate]) -> None:
        o = self.opts
        if not o.diagnose:
            return self._verify(result, candidates)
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
                if self._not_started(result, full):
                    return
                if candidates and self._find_breaking(result, candidates):
                    return
                if self._module_missing(result, full):
                    return
                if len(candidates) >= 2 and self._find_mixed(result, candidates):
                    return
                note = self._not_copied_note()
                result.message = ("The command fails even in a checkout that holds all the local state CloneParity "
                                  "can copy, and a fresh checkout fails too, so there is nothing to compare."
                                  + (f" Possible reasons (unverified): {note}" if note else
                                     " The command may depend on something outside the repository "
                                     "(absolute paths, global tools, services) or be flaky."))
                return

        fresh = self.experiment([], "fresh checkout, no local state", watch_changes=full is None)
        if fresh.passed:
            result.status = PARITY
            result.message = ("A fresh checkout of HEAD passes on its own: no hidden dependency on local state was found."
                              + self._env_note())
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

        causes = self._reduce(candidates, lambda s, label="reduce": self.experiment(s, label), fresh)
        if o.refine:
            causes = self._refine(causes)
            causes = self._directory_only(causes)

        confirmed = True
        for i in range(o.verify_runs):
            confirmed &= self.experiment(causes, f"verify: required set alone (run {i + 1})", use_cache=False).passed
        for c in causes:
            rest = [x for x in causes if x != c]
            confirmed &= not self.experiment(rest, f"verify: without {c.key}", use_cache=False).passed

        replaceable: set = set()
        try:
            self._alternatives(result, candidates, causes, replaceable)
        except BudgetExceeded:  # the verdict above is complete; only the OR check is missing
            result.alternative = None
            replaceable.clear()
            self.warn("Alternative sources were not checked: the experiment budget ran out.")

        result.status = BROKEN
        result.confirmed = confirmed
        result.causes = [self._cause(c, c in replaceable) for c in causes]
        self._absolute_path_check(result, causes)
        result.minimality = ("1-minimal: removing any single item makes the command fail. It is one sufficient set, "
                             "not necessarily the smallest possible one.")
        if confirmed:
            word = "Verified: the set passes on its own and every item is necessary."
        else:
            word = ("NOT confirmed: repeated runs disagreed, so the test may be flaky or order-dependent; "
                    "treat the list as a hypothesis.")
        result.message = (f"A fresh checkout fails. Restoring {len(causes)} local item(s) makes it pass. {word}")
        if replaceable:
            result.message += (f" There is more than one way to make it pass: {len(replaceable)} item(s) marked "
                               "replaceable could be swapped for other local items. Fixing the listed set is enough.")
        elif result.alternative:
            result.message += (" The remaining candidates also make it pass without this set: the dependency can be "
                               "satisfied in more than one way (OR), so fixing only these items may not be the whole story.")


def _plain_output(text: str, workroot: Path | None) -> str:
    """Output without colours, with `/` separators and each checkout path
    replaced by a NUL, so what follows it is relative to the repository."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]|\x00", "", text)
    text = re.sub(r"\\+", "/", text)
    if workroot is not None:
        text = re.sub(r"[^\s'\"]*/" + re.escape(workroot.name) + r"/[^/\s]+/", "\0", text)
    return re.sub(r"(?<![\w./-])\./", "", text)


def _names_path(text: str, rel: str) -> bool:
    """Does ``text`` name exactly ``rel``: not `.env.example` or `other/.env` for `.env`?

    A name that is also a word (`credentials`) counts only as a path in the
    checkout, or quoted on a line about a missing file."""
    name = re.escape(rel) + r"(?![\w-]|\.\w)"
    if not rel.isalpha():
        return re.search(r"(?<![\w./-])" + name, text) is not None
    return (re.search("\0" + name, text) is not None
            or any(re.search(r"no such file|enoent|not found|cannot find|can't open|does not exist", line, re.I)
                   and re.search(r"['\"`]" + name + r"['\"`]", line) for line in text.splitlines()))


def _missing_variables(text: str, names: Sequence[str]) -> list[str]:
    """Those of ``names`` that a line of ``text`` reports as missing."""
    lines = [line for line in text.splitlines()
             if re.search(r"KeyError|missing|required|undefined|unset|unbound|not (been )?(set|defined|found|provided)|"
                          r"must be (set|defined|provided)", line, re.I)]
    return [v for v in names if any(re.search(r"(?<!\w)" + re.escape(v) + r"(?!\w)", line) for line in lines)]


def _mentions(text: str, c: Candidate) -> bool:
    """Is ``c`` worth trying first, given this (plain) output? Looser than
    `_names_path`: also what lies inside a folder, and a quoted module name
    without its extension. A wrong guess costs one experiment, not the result."""
    if not c.is_path:
        return re.search(r"(?<!\w)" + re.escape(c.path) + r"(?!\w)", text) is not None
    stem = re.sub(r"(?<=[^/])\.\w+$", "", c.path)
    names = [name for name in {stem, stem.replace("/", ".")} if name in text]
    if not names:
        return False  # the usual case, much faster than the expressions below
    if _names_path(text, c.path) or re.search(r"(?<![\w./-])" + re.escape(c.path) + "/", text):
        return True
    return any(re.search(r"['\"`]" + re.escape(name) + r"['\"`./]", text) for name in names)


def _empty_tree(path: Path) -> bool:
    """A real directory holding no file and no link, at any depth."""
    if not os.path.isdir(path) or is_link(path):
        return False
    for dirpath, dirnames, filenames in os.walk(path):
        if filenames or any(is_link(os.path.join(dirpath, d)) for d in dirnames):
            return False
    return True


def _programs(command) -> list[str]:
    """Programs a command starts first: the first word of each shell segment."""
    if not command:
        return []
    if not isinstance(command, str):
        return [str(list(command)[0])] if list(command) else []
    names = []
    for segment in re.split(r"&&|\|\||[;|&\n]", command):
        words = segment.strip().split()
        while words and "=" in words[0] and not words[0].startswith(("'", '"')):
            words.pop(0)  # VAR=value prefix
        if words:
            name = words[0].strip("\"'")
            if name and name not in names:
                names.append(name)
    return names


# Portable names only: no trailing dot (Windows drops it) and no device name
# (`nul`, `com1.txt`): each name must be one directory on every system.
_SIBLING_NAME = re.compile(r"(?!(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?$)[A-Za-z0-9][A-Za-z0-9._-]*(?<!\.)",
                           re.IGNORECASE)
_RESERVED_NAME = re.compile(r"x\d+|seed(-\d+)?\.git|logs", re.IGNORECASE)


def _z(out: str) -> list[str]:
    return [e for e in out.split("\0") if e]


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b))


def drop_tool_env_from_path(environ=os.environ) -> str:
    """Remove from PATH the scripts directory of the environment CloneParity
    runs from, when uv put it there without activating it: `uvx` prepends
    its throwaway environment and sets `UV`, so `python` or `pytest` in the
    checked command would run from it instead of the user's. An activated
    environment (VIRTUAL_ENV), or one put on PATH by hand (a Docker image's
    `ENV PATH=/opt/venv/bin:$PATH`), is the user's choice and stays. Only
    the first PATH entry is removed. Returns the removed directory, or ""
    when PATH is unchanged."""
    if sys.prefix == sys.base_prefix:
        return ""
    norm = lambda p: os.path.normcase(os.path.abspath(p))  # noqa: E731
    if environ.get("VIRTUAL_ENV") and norm(environ["VIRTUAL_ENV"]) == norm(sys.prefix):
        return ""
    import sysconfig
    scripts = norm(sysconfig.get_path("scripts"))
    parts = environ.get("PATH", "").split(os.pathsep)
    if not environ.get("UV") or not parts[0] or norm(parts[0]) != scripts:
        return ""
    environ["PATH"] = os.pathsep.join(parts[1:])
    return sysconfig.get_path("scripts")


def shadowed_programs(commands) -> dict:
    """Programs found more than once on PATH, first match first. A java,
    python or node earlier on PATH than the one a developer expects is a
    common cause of failures that do not depend on the repository."""
    exts = [""]
    if os.name == "nt":
        exts = [e.lower() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e] + [""]
    out = {}
    for cmd in commands:
        for name in _programs(cmd):
            if os.sep in name or (os.altsep and os.altsep in name):
                continue
            seen, matches = set(), []
            for d in os.environ.get("PATH", "").split(os.pathsep):
                for ext in exts:
                    cand = os.path.join(d.strip('"'), name + ext) if d else ""
                    if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
                        real = os.path.normcase(os.path.realpath(cand))
                        if real not in seen:
                            seen.add(real)
                            matches.append(cand)
                        break
            if len(matches) > 1:
                out[name] = matches
    return out


def mixed_installations(commands) -> list[str]:
    """Programs of one command that come from different installations although
    the first one's directory has the other too (javac from JDK 21, java
    from a Java 8 earlier on PATH)."""
    names = [n for cmd in commands for n in _programs(cmd)]
    where = {n: shutil.which(n) for n in names}
    notes = []
    for a in names:
        for b in names:
            pa, pb = where.get(a), where.get(b)
            if a == b or not pa or not pb or os.path.dirname(pa) == os.path.dirname(pb):
                continue
            sibling = shutil.which(b, path=os.path.dirname(pa))
            if sibling and os.path.normcase(os.path.realpath(sibling)) != os.path.normcase(os.path.realpath(pb)):
                notes.append(f"`{a}` comes from {os.path.dirname(pa)} but `{b}` from {os.path.dirname(pb)}, "
                             f"although {os.path.dirname(pa)} has its own `{b}`")
    return notes


def _overlap(a: Candidate, b: Candidate) -> bool:
    """Same item, or one path contains the other."""
    if a == b:
        return True
    if not (a.is_path and b.is_path):
        return False
    return a.path == b.path or a.path.startswith(b.path + "/") or b.path.startswith(a.path + "/")


def analyze(repo: str | os.PathLike, options: Options) -> Result:
    return Analyzer(repo, options).analyze()


def stderr_logger(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
