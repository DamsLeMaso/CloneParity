"""Read-only preflight, worktree comparison and explicit verification workflows.

Discovery does not run project commands. Execution is always explicitly requested.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from .engine import Analyzer, Options, UsageError
from .gitutil import git, gitlinks, head_commit, ignored_among, is_linked_worktree, is_shallow, local_checkout_config, repo_root, uses_lfs, stat_change_ns
from .report import clean_text, to_dict
from .engine import stderr_logger
from .workspace import is_link, safe_rel
from .projectconfig import initialize, install_guidance, load_config

MANIFEST_LIMIT = 1024 * 1024
COMPARE_LIMIT = 8 * 1024 * 1024
HEAVY_DIRS = {"node_modules", ".venv", "venv", "target", "dist", "build", "bin", "obj", ".gradle"}
TOOLS = ("python", "node", "npm", "pnpm", "yarn", "dotnet", "cargo", "java", "mvn", "gradle", "git")


def _safe_path(root, relative):
    """Do not follow links or junctions, including intermediate directories."""
    try:
        relative = safe_rel(relative)
        p = root
        for part in relative.split("/"):
            if part == ".git" or ":" in part:
                return None
            p = p / part
            if is_link(p):
                return None
        return p
    except (OSError, ValueError):
        return None


def _read_regular(p, limit, before=None, before_change=None):
    """Read a bounded regular file, checking the opened handle matches ``before``."""
    if before is None:
        before = p.lstat()
    if before_change is None:
        before_change = stat_change_ns(before, path=p)
    if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
            or getattr(before, "st_file_attributes", 0) & 0x400):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(p, flags)
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_size != before.st_size):
            return None
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda s, change: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, change, s.st_mode)
    if (len(data) > limit or len(data) != before.st_size
            or stamp(before, before_change) != stamp(after, after_change)):
        return None
    return data, after


def _read_manifest(root, name):
    p = _safe_path(root, name)
    try:
        if p is None:
            return None
        result = _read_regular(p, MANIFEST_LIMIT)
        if result is None:
            return None
        return result[0].decode("utf-8")
    except (OSError, UnicodeError):
        return None


def _present(root, name):
    p = _safe_path(root, name)
    return p is not None and p.is_file()


def detect_projects(root):
    """Return conventional root-level test commands; never run manifests or scripts."""
    root = Path(root)
    plans = []
    # A lock file that .gitignore leaves out (usual for a library) is not in a clone.
    found = [n for n in ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
                         "bun.lockb", "Cargo.lock", "uv.lock") if _present(root, n)]
    committed = set(found) - ignored_among(root, found)

    def add(name, command, setup, evidence):
        plans.append({"id": name, "command": command, "setup": setup, "evidence": evidence})

    package = _read_manifest(root, "package.json")
    if package is not None:
        try:
            meta = json.loads(package)
        except ValueError:
            meta = {}
        scripts = meta.get("scripts", {}) if isinstance(meta, dict) else {}
        if isinstance(scripts, dict) and isinstance(scripts.get("test"), str) and scripts["test"].strip():
            locks = [(lock, manager, setup) for lock, manager, setup in (
                ("package-lock.json", "npm", "npm ci"),
                ("npm-shrinkwrap.json", "npm", "npm ci"),
                ("pnpm-lock.yaml", "pnpm", "pnpm install --frozen-lockfile"),
                ("yarn.lock", "yarn", None),
                ("bun.lock", "bun", "bun install --frozen-lockfile"),
                ("bun.lockb", "bun", "bun install --frozen-lockfile"),
            ) if lock in committed]
            by_manager = {}
            for lock, manager, setup in locks:
                by_manager.setdefault(manager, (lock, setup))
            declared = meta.get("packageManager", "") if isinstance(meta, dict) else ""
            declared = declared.split("@", 1)[0] if isinstance(declared, str) else ""
            if declared in {"npm", "pnpm", "yarn", "bun"}:
                by_manager = {declared: by_manager.get(declared, ("packageManager", None))}
            if not by_manager:
                by_manager = {"npm": ("package.json", None)}
            for manager, (lock, setup) in by_manager.items():
                add("node-" + manager, [manager, "test"], setup, ["package.json", lock])

    markers = [n for n in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "pytest.ini", "tox.ini")
               if _present(root, n)]
    if markers:
        config = "\n".join(_read_manifest(root, n) or "" for n in markers if n != "setup.py")
        # `uv run` uses the project's environment, whichever `python` is first on PATH.
        python = ["uv", "run", "python"] if "uv.lock" in committed else ["python"]
        if "pytest.ini" in markers or re.search(r"\bpytest\b", config, re.I):
            add("python-pytest", [*python, "-m", "pytest", "-q"], None, markers)
        else:
            tests = _safe_path(root, "tests")
            if tests is not None and tests.is_dir():
                # Conventional discovery is a suggestion, not proof of a usable suite.
                add("python-unittest", [*python, "-m", "unittest", "discover", "-s", "tests"], None, markers)

    if _present(root, "Cargo.toml"):
        add("rust", ["cargo", "test"] + (["--locked"] if "Cargo.lock" in committed else []), None, ["Cargo.toml"])

    solutions = sorted(p.name for p in root.iterdir()
                       if p.suffix.lower() in {".sln", ".slnx"} and _present(root, p.name))
    for index, name in enumerate(solutions):
        add("dotnet" if len(solutions) == 1 else "dotnet-" + str(index + 1),
            ["dotnet", "test", "./" + name], None, [name])
    if not solutions:
        projects = sorted(p.name for p in root.iterdir()
                          if p.suffix.lower() in {".csproj", ".fsproj", ".vbproj"} and _present(root, p.name))
        for index, name in enumerate(projects):
            add("dotnet" if len(projects) == 1 else "dotnet-" + str(index + 1),
                ["dotnet", "test", "./" + name], None, [name])

    if _present(root, "pom.xml"):
        add("java-maven", ["mvn", "test"], None, ["pom.xml"])
    if any(_present(root, n) for n in ("build.gradle", "build.gradle.kts")):
        add("java-gradle", ["gradle", "test"], None, ["build.gradle or build.gradle.kts"])
    if _present(root, "go.mod"):
        add("go", ["go", "test", "./..."], None, ["go.mod"])
    if _present(root, "composer.json"):
        manifest = _read_manifest(root, "composer.json")
        try:
            scripts = json.loads(manifest or "{}").get("scripts", {})
        except (ValueError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict) and "test" in scripts:
            add("php-composer", ["composer", "test"], None, ["composer.json"])
    return plans


def _inventory(analyzer):
    found = analyzer.discover()
    return {
        "candidates": [{"kind": c.kind, "path": c.path} for c in found.candidates],
        "withheld": found.withheld, "excluded": found.excluded, "skipped": found.skipped,
    }


def doctor(repo=".", excludes=(), env_names=(), isolate_env=False):
    analyzer = Analyzer(repo, Options(command="", excludes=excludes, env_names=env_names, isolate_env=isolate_env))
    root = analyzer.repo
    state = _inventory(analyzer)
    plans = detect_projects(root)
    tools = {name: shutil.which(name) is not None for name in
             sorted(set(TOOLS) | {p["command"][0] for p in plans})}
    # Some Git config key names embed a URL. Never return those URLs.
    config = sorted({"url.<redacted>" if key.lower().startswith("url.") else key
                     for key in local_checkout_config(root)})
    env_into_repo = []
    needle = os.path.normcase(str(root)).replace("\\", "/").rstrip("/") + "/"
    for name, value in os.environ.items():
        normalized = os.path.normcase(value).replace("\\", "/")
        if needle in normalized or normalized == needle[:-1]:
            env_into_repo.append(name)
    absolute_config_paths = []
    # Only flag file names, never show values or matching text.
    for name in ("package.json", "pyproject.toml", "setup.cfg", "Cargo.toml", "pom.xml",
                 "build.gradle", "build.gradle.kts", "global.json", ".gitmodules", ".npmrc"):
        p = _safe_path(root, name)
        if p is None or not p.is_file() or analyzer.guard.reason(name, p):
            continue
        data = _read_manifest(root, name)
        if data and re.search(r'(?:[A-Za-z]:[\\/]|/(?:home|Users|mnt|opt)/)', data):
            absolute_config_paths.append(name)
    expensive = []
    for c in state["candidates"]:
        if c["kind"] == "env":
            continue
        path = _safe_path(root, c["path"])
        if path is None:
            continue
        try:
            st = path.lstat()
        except OSError:
            continue
        if ((stat.S_ISDIR(st.st_mode) and path.name.lower() in HEAVY_DIRS)
                or (stat.S_ISREG(st.st_mode) and st.st_size >= 32 * 1024 * 1024)):
            expensive.append(c["path"])
    return {"repo": str(root), "commit": head_commit(root), "projects": plans,
            "tools_available": tools, "inventory": state,
            "portability": {"shallow": is_shallow(root), "linked_worktree": is_linked_worktree(root),
                            "uses_lfs": uses_lfs(root), "submodules": _submodules(root),
                            "checkout_config_keys": config,
                            "environment_names_pointing_into_repo": sorted(env_into_repo),
                            "possible_absolute_path_manifests": absolute_config_paths,
                            "potentially_expensive_candidates": sorted(expensive)},
            "limitations": ["Static preflight only; no build or test was run.",
                            "Root-level project detection is heuristic; review commands, setup and test discovery.",
                            "Submodules and external dependencies are not restored automatically.",
                            "Potentially expensive candidates are hints, not measured directory sizes."]}


def _tree(root):
    result = {}
    for entry in git(["ls-tree", "-r", "-z", "HEAD"], root).split("\0"):
        if "\t" in entry:
            meta, path = entry.split("\t", 1)
            result[path] = meta
    return result


def _submodules(root):
    """Report only local state; never initialize or fetch a submodule."""
    output = []
    for path, meta in sorted(_tree(root).items()):
        if not meta.startswith("160000 "):
            continue
        p = _safe_path(root, path)
        expected = meta.split()[-1]
        entry = {"path": path, "expected_commit": expected, "state": "not_initialized"}
        try:
            if p is not None and p.is_dir() and repo_root(p) == p.resolve():
                actual = head_commit(p)
                entry["actual_commit"] = actual
                entry["state"] = "matches_head" if actual == expected else "different_commit"
                entry["dirty"] = bool(git(["status", "--porcelain", "--untracked-files=normal"], p))
        except (OSError, RuntimeError):
            entry["state"] = "unavailable"
        output.append(entry)
    return output


def _signature(analyzer, relative):
    p = _safe_path(analyzer.repo, relative)
    if p is None:
        return None
    try:
        st = p.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_size > COMPARE_LIMIT
                or getattr(st, "st_file_attributes", 0) & 0x400):
            return None
        before_change = stat_change_ns(st, path=p)
        if analyzer.guard.reason(relative, p):
            return None
        result = _read_regular(p, COMPARE_LIMIT, st, before_change)
        if result is None:
            return None
        data, after = result
        return (hashlib.sha256(data).digest(), bool(after.st_mode & stat.S_IXUSR))
    except OSError:
        return None


def compare(left, right):
    """Compare committed trees and local-only inventories without running commands."""
    a, b = (Analyzer(path, Options(command="")) for path in (left, right))
    if a.repo == b.repo:
        raise UsageError("compare requires two different repository roots")
    left_head, right_head = head_commit(a.repo), head_commit(b.repo)
    x, y = _tree(a.repo), _tree(b.repo)
    i, j = _inventory(a), _inventory(b)
    l = {c["path"]: c["kind"] for c in i["candidates"] if c["kind"] != "env"}
    r = {c["path"]: c["kind"] for c in j["candidates"] if c["kind"] != "env"}
    different, equal, unknown = [], [], []
    for path in sorted(l.keys() & r.keys()):
        if path in i["withheld"] or path in j["withheld"]:
            unknown.append(path)
            continue
        ls, rs = _signature(a, path), _signature(b, path)
        if ls is None or rs is None:
            unknown.append(path)
        elif ls != rs or l[path] != r[path]:
            different.append(path)
        else:
            equal.append(path)
    return {"left": {"repo": str(a.repo), "commit": left_head, "inventory": i},
            "right": {"repo": str(b.repo), "commit": right_head, "inventory": j},
            "same_head": left_head == right_head,
            "committed_differences": sorted(p for p in x.keys() | y.keys() if x.get(p) != y.get(p)),
            "local_only_left": sorted(l.keys() - r.keys()), "local_only_right": sorted(r.keys() - l.keys()),
            "local_same_path_different": different, "local_same_path_equal": equal,
            "local_same_path_uncompared": unknown,
            "limitations": ["Not a causal diagnosis; no tests executed.",
                            "Directories, links, missing files, secret-looking files and files over 8 MiB are not content-compared.",
                            "Committed and local differences are separate; external state is not compared."]}


def _command(args, use_config=True):
    cmd = list(getattr(args, "command", []) or [])
    if cmd and cmd[0] == "--":
        cmd.pop(0)
    if cmd:
        return (cmd[0] if len(cmd) == 1 else cmd), args.setup
    root = repo_root(args.repo)
    if use_config and not args.project:
        config = load_config(root)
        if config is not None:
            return config["command"], args.setup if args.setup is not None else config["setup"]
    plans = detect_projects(root)
    selected = [p for p in plans if not args.project or p["id"] == args.project]
    if len(selected) != 1:
        names = ", ".join(p["id"] for p in plans) or "none"
        raise UsageError("choose a unique detected project with --project or provide a trusted command after -- "
                         f"(detected: {names})")
    plan = selected[0]
    return plan["command"], args.setup if args.setup is not None else plan["setup"]


def _analyze(args, cmd, setup, diagnose, clean_only=False):
    return Analyzer(args.repo, Options(command=cmd, setup=setup, diagnose=diagnose,
                    timeout=args.timeout, max_experiments=args.max_experiments,
                    excludes=args.exclude, layout=args.layout, reuse_checkouts=not clean_only,
                    include_ignored=not clean_only, include_untracked=not clean_only,
                    include_changes=not clean_only,
                    env_names=() if clean_only else args.env,
                    isolate_env=False if clean_only else args.isolate_env,
                    log=lambda message: stderr_logger(clean_text(message)))).analyze()


def gate(args):
    """Fast check first, then full diagnosis if not passing; never commits fixes."""
    cmd, setup = _command(args)
    root = repo_root(args.repo)
    before = git(["status", "--porcelain", "--untracked-files=normal", "-z"], root)
    fast = _analyze(args, cmd, setup, False)
    data = {"verify": to_dict(fast, include_output=False), "diagnosis": None,
            "acceptance": "not_passed"}
    if fast.exit_code == 130:
        return data, 130
    code = fast.exit_code
    if fast.status != "parity":
        full = _analyze(args, cmd, setup, True)
        if full.commit != fast.commit:
            raise UsageError("HEAD changed during gate; results cannot be combined")
        data["diagnosis"] = to_dict(full, include_output=False)
        code = full.exit_code if full.exit_code != 0 else 2
        if code == 130:
            return data, code
    after = git(["status", "--porcelain", "--untracked-files=normal", "-z"], root)
    if head_commit(root) != fast.commit or after != before:
        data["acceptance"] = "source_changed_during_gate"
        return data, 2
    data["uncommitted_or_untracked"] = bool(after)
    if code == 0:
        if after:
            data["acceptance"] = "fresh_head_passed_but_uncommitted_work_not_validated"
            return data, 2
        data["acceptance"] = "fresh_head_passed"
    return data, code


def verify_fix(args):
    """Test a proposed replacement setup on fresh HEAD; no files are applied."""
    if not args.proposed_setup or not args.proposed_setup.strip():
        raise UsageError("--proposed-setup must be a nonempty trusted shell command")
    cmd, setup = _command(args)
    # Separate Analyzer instances, no persistent cache or checkout reuse.
    if args.env or args.isolate_env:
        raise UsageError("verify-fix tests setup only; omit environment-candidate options")
    before, after = [], []
    for target, setup_cmd in ((before, setup), (after, args.proposed_setup)):
        for _ in range(2):
            result = _analyze(args, cmd, setup_cmd, False, clean_only=True)
            target.append(result)
            if result.exit_code == 130:
                return {"verified": False, "interrupted": True,
                        "before": [to_dict(r, include_output=False) for r in before],
                        "after": [to_dict(r, include_output=False) for r in after]}, 130
    all_runs = before + after
    stable = len({r.commit for r in all_runs}) == 1
    def ordinary_failure(result):
        return (result.status == "baseline_failed" and len(result.experiments) == 1
                and all(not e.passed and not e.timed_out and not e.error and e.returncode is not None
                        and e.phase == "command" for e in result.experiments))
    confirmed = stable and all(ordinary_failure(r) for r in before) and all(r.status == "parity" for r in after)
    return {"verified": confirmed, "same_commit": stable,
            "before": [to_dict(r, include_output=False) for r in before],
            "after": [to_dict(r, include_output=False) for r in after],
            "scope": "Two independent clean-HEAD failures before and two passes after replacing setup. "
                     "No source patch was applied; does not prove external reproducibility."}, 0 if confirmed else 2


def _redact(value):
    if isinstance(value, dict):
        return {clean_text(str(k)): _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return clean_text(value) if isinstance(value, str) else value


def _line(value):
    return "".join(ch if ch.isprintable() else " " for ch in str(value))


def _summary(data):
    if "snapshot_status" in data:
        lines = ["CloneParity working snapshot: " + data["snapshot_status"].upper(),
                 "HEAD: " + data["source_head"][:12],
                 "Snapshot SHA-256: " + data["snapshot_sha256"],
                 "Changed paths: " + str(len(data["captured_files"]))]
        if data.get("expected_snapshot_matches") is not None:
            lines.append("Previous snapshot matches: " + str(data["expected_snapshot_matches"]))
        if data["comparison"]:
            lines.append("Comparison: " + data["comparison"].replace("_", " "))
        for group in ("candidate_runs", "head_runs"):
            for i, result in enumerate(data[group], 1):
                lines.append(group + " " + str(i) + ": " + result["status"] +
                             " (" + str(result["duration_seconds"]) + "s; " + result["phase"] + ")")
        if data["source_unchanged"] is False:
            lines.append("Source changed during verification; do not treat this report as acceptance.")
        if data["environment_names_pointing_into_source"]:
            lines.append("Warning: environment points into the source tree; portability is not proven.")
        reuse = data.get("checkout_reuse", {})
        if reuse.get("enabled"):
            lines.append("Checkouts: " + str(reuse["created"]) + " created, " +
                         str(reuse["reused"]) + " reused, " + str(reuse["rejected"]) +
                         " reuse attempts rejected; repeats may not be independent fresh clones.")
        if data.get("cleanup_ok") is True:
            lines.append("Temporary proof directory removed.")
        if data.get("cleanup_warning"):
            lines.append(data["cleanup_warning"])
        lines.append("Scope: working snapshot, not a future commit or an OS sandbox.")
        return "\n".join(_line(line) for line in lines)
    if "verify" in data:
        report = data["diagnosis"] or data["verify"]
        lines = ["CloneParity: " + data["acceptance"].replace("_", " ").upper(),
                 report["status"].upper() + ": " + report["message"]]
        for cause in report.get("causes", [])[:10]:
            lines.append("  " + str(cause.get("kind", "")) + " " + str(cause.get("path", "")) +
                         " (suggested fix: " + str(cause.get("fix", "?")) + ")")
        for suspect in report.get("suspects", [])[:10]:
            lines.append("  suspected, not tested: " + str(suspect.get("path", "")) + ". " +
                         str(suspect.get("recommendation", "")))
        if report.get("causes"):
            lines.append("Cause verification: " + ("confirmed" if report.get("confirmed") else "not confirmed"))
        if report.get("warnings"):
            lines.extend("Warning: " + str(note) for note in report["warnings"][:5])
        if data.get("uncommitted_or_untracked"):
            lines.append("Commit only if authorized; an old passing HEAD does not validate uncommitted work.")
        fixes = report.get("fixes") or {}
        if fixes:
            lines.append("Suggested actions (not automatically applied or verified):")
            for key, items in fixes.items():
                lines.extend("  " + key + ": " + str(item) for item in items[:5])
        lines.append("Use --report PATH to save JSON while keeping this summary on future runs.")
        return "\n".join(_line(line) for line in lines)
    if "projects" in data:
        lines = ["CloneParity doctor: no tests executed."]
        for project in data["projects"]:
            lines.append("  " + project["id"] + ": " + json.dumps(project["command"]))
            if project["setup"]:
                lines.append("    setup: " + project["setup"])
        if not data["projects"]:
            lines.append("No conventional root-level test command detected.")
        lines.append("Local candidates: " + str(len(data["inventory"]["candidates"])))
        for key, value in data["portability"].items():
            if value:
                lines.append("  " + key + ": " + _line(json.dumps(value)))
        lines.append("Next: cloneparity init --dry-run (select --project or supply a command if needed).")
        return "\n".join(_line(line) for line in lines)
    if "same_head" in data:
        lines = ["CloneParity compare: " + ("same HEAD" if data["same_head"] else "different HEAD"),
                 "No project commands executed; differences are not proven causes."]
        for key in ("committed_differences", "local_only_left", "local_only_right",
                    "local_same_path_different", "local_same_path_uncompared"):
            paths = data[key]
            lines.append(key.replace("_", " ") + ": " + str(len(paths)))
            lines.extend("  " + str(path) for path in paths[:10])
        return "\n".join(_line(line) for line in lines)
    return json.dumps(data, indent=2, ensure_ascii=True)


def add_parsers(sub, seconds):
    def exec_args(p):
        p.add_argument("--project", help="select a detected project ID")
        p.add_argument("--setup", help="trusted setup shell command; overrides detected setup")
        p.add_argument("--timeout", type=seconds, default=600)
        p.add_argument("--max-experiments", type=int, default=200)
        p.add_argument("--exclude", action="append", default=[])
        p.add_argument("--env", action="append", default=[], metavar="NAME")
        p.add_argument("--isolate-env", action="store_true")
        p.add_argument("--layout", choices=["clone", "worktree"], default="clone")
    p = sub.add_parser("doctor", help="inspect project, local state and portability; no execution by default")
    p.add_argument("--repo", default=".")
    p.add_argument("--run", action="store_true", help="explicitly authorize running the chosen project command")
    p.add_argument("--summary", action="store_true", help="human-readable overview rather than JSON")
    exec_args(p)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("compare", help="compare two worktree inventories and committed trees without executing tests")
    p.add_argument("left")
    p.add_argument("right")
    p.add_argument("--summary", action="store_true", help="short human-readable comparison")
    p = sub.add_parser("gate", help="run a fresh-checkout gate, diagnose failures automatically")
    p.add_argument("--repo", default=".")
    exec_args(p)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("verify-fix", help="test a proposed setup twice before and after on clean HEAD")
    p.add_argument("--repo", default=".")
    exec_args(p)
    p.add_argument("--proposed-setup", required=True)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("init", help="save a reviewed project test command; no tests are executed")
    p.add_argument("--repo", default=".")
    p.add_argument("--project", help="select a detected project ID")
    p.add_argument("--setup", help="trusted setup shell command")
    p.add_argument("--dry-run", action="store_true", help="preview without writing configuration")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("run", help="run the configured gate with a readable verdict")
    p.add_argument("--repo", default=".")
    p.add_argument("--plan", action="store_true", help="show the chosen command without executing")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.add_argument("--report", metavar="PATH", help="also save JSON to a new file outside the repository")
    exec_args(p)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("prove", help="test current uncommitted changes in an independent clean checkout")
    p.add_argument("--repo", default=".")
    p.add_argument("--project", help="select a detected project ID")
    p.add_argument("--setup", help="trusted setup shell command")
    p.add_argument("--timeout", type=seconds, default=600)
    p.add_argument("--max-mib", type=int, default=512, help="cap changed file bytes (default 512 MiB)")
    p.add_argument("--repeat", type=int, default=1, help="runs per snapshot (1 to 3); fresh clones by default")
    p.add_argument("--reuse-checkout", action="store_true",
                   help="reuse an unchanged private checkout for repeats (not independent fresh clones)")
    checkout = p.add_mutually_exclusive_group()
    checkout.add_argument("--copy-objects", dest="copy_objects", action="store_true",
                          help="copy private Git objects with transport fallback (default)")
    checkout.add_argument("--transport-checkout", dest="copy_objects", action="store_false",
                          help="force the historical independent Git transport method")
    p.set_defaults(copy_objects=True)
    p.add_argument("--against-head", action="store_true", help="also test unchanged HEAD separately")
    p.add_argument("--expect-snapshot", metavar="SHA256", help="refuse to run if current working snapshot differs from previous evidence")
    p.add_argument("--isolate-env", action="store_true")
    p.add_argument("--plan", action="store_true", help="inspect and fingerprint without executing tests")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.add_argument("--report", metavar="PATH", help="save JSON to a new file outside the repository")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("agents", help="preview or install optional project-level agent instructions")
    p.add_argument("--repo", default=".")
    p.add_argument("--target", choices=["codex", "claude", "both"], default="both")
    p.add_argument("--install", action="store_true", help="explicitly authorize writing AGENTS.md or CLAUDE.md")
    from .advanced import add_parsers as add_advanced_parsers
    add_advanced_parsers(sub, seconds)
    from .assurance import add_parsers as add_assurance_parsers
    add_assurance_parsers(sub, seconds)
    from .infer_workflow import add_parser as add_infer_parser
    add_infer_parser(sub)
    from .commit_gate import add_parser as add_commit_gate_parser
    add_commit_gate_parser(sub, seconds)
    from .test_impact import add_parser as add_coverage_parser
    add_coverage_parser(sub)
    p = sub.add_parser("gui", help="open an optional local graphical preflight and comparison")
    p.add_argument("--repo", default=".")


def run(args):
    if args.action == "coverage-plan":
        from .test_impact import run as run_coverage
        return run_coverage(args)
    if args.action == "commit-gate":
        from .assurance import run as run_assurance
        return run_assurance(args)
    if args.action == "infer":
        from .infer_workflow import run as run_infer
        return run_infer(args)
    if args.action in {"assure", "hunt", "perf"}:
        from .assurance import run as run_assurance
        return run_assurance(args)
    if args.action in {"guardian", "guardian-hook", "verify-patch", "repair-missing", "battle"}:
        from .advanced import run as run_advanced
        return run_advanced(args)
    if args.action == "init":
        cmd, setup = _command(args, use_config=False)
        data = initialize(repo_root(args.repo), cmd, setup, args.dry_run)
        print(json.dumps(_redact(data), indent=2, ensure_ascii=True))
        print("Review the configuration; run cloneparity run --plan before executing.", file=sys.stderr)
        return 0
    if args.action == "agents":
        targets = {"codex": ["AGENTS.md"], "claude": ["CLAUDE.md"],
                   "both": ["AGENTS.md", "CLAUDE.md"]}[args.target]
        data = install_guidance(repo_root(args.repo), targets, args.install)
        print(json.dumps(_redact(data), indent=2, ensure_ascii=True))
        return 0
    if args.action == "run" and args.plan:
        if args.report:
            raise UsageError("--report is only available for execution, not --plan")
        cmd, setup = _command(args)
        print(json.dumps(_redact({"command": cmd, "setup": setup, "executed": False}),
                         indent=2, ensure_ascii=True))
        return 0
    if args.action == "gui":
        from .gui import launch
        return launch(args.repo)
    report_path = None
    if args.action in {"run", "prove"} and args.report:
        target = Path(args.report).absolute()
        if target.is_symlink() or target.exists():
            raise UsageError("--report must name a new file; no existing file is overwritten")
        report_path = target.resolve()
        if report_path.is_relative_to(repo_root(args.repo)) or not report_path.parent.is_dir():
            raise UsageError("--report requires an existing parent outside the repository")
    if args.action == "prove":
        from .proof import prove
        cmd, setup = _command(args)
        data, code = prove(args, cmd, setup)
    elif args.action == "compare":
        data, code = compare(args.left, args.right), 0
    elif args.action == "doctor" and not args.run:
        if args.command:
            raise UsageError("doctor only executes commands with --run")
        data, code = doctor(args.repo, args.exclude, args.env, args.isolate_env), 0
    else:
        if args.max_experiments < 2:
            raise UsageError("--max-experiments must be at least 2")
        data, code = verify_fix(args) if args.action == "verify-fix" else gate(args)
    data = _redact(data)
    if report_path is not None:
        with report_path.open("x", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=True)
            f.write("\n")
        print("Saved report: " + clean_text(str(report_path)), file=sys.stderr)
    if getattr(args, "summary", False) or (args.action in {"run", "prove"} and not args.json):
        print(_summary(data))
    else:
        print(json.dumps(data, indent=2, ensure_ascii=True))
    return code
