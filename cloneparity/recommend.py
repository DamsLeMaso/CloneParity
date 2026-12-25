"""Suggested fixes for each required local item.

These are suggestions derived from the kind and name of the item, not
diagnoses: CloneParity proves *that* a fresh clone needs the item, not *why*.

``classify`` routes an item to one kind of fix:
- ``commit``: source or test data that belongs in the repository;
- ``copy``: local-only configuration that agent worktrees can copy
  (`.worktreeinclude`), with a committed template for fresh clones and CI;
- ``install``: installed dependencies, to recreate with an install step;
- ``build``: generated output, to recreate with a build step;
- ``env``: an environment variable to document or set.
"""

from __future__ import annotations

import json
from pathlib import Path

from .gitutil import ignored_among

DEPENDENCY_DIRS = {
    "node_modules": "npm ci (or npm install without a lock file, pnpm install, yarn install)",
    "bower_components": "bower install",
    ".venv": "python -m venv .venv && pip install -r requirements.txt (or uv sync / poetry install)",
    "venv": "python -m venv venv && pip install -r requirements.txt",
    "vendor": "composer install / bundle install / go mod vendor",
    "Pods": "pod install",
    ".gradle": "./gradlew build",
    "target": "cargo build / mvn package",
}
INSTALLERS = {  # by lock file
    "node_modules": {"package-lock.json": "npm ci", "pnpm-lock.yaml": "pnpm install --frozen-lockfile",
                     "yarn.lock": "yarn install", "bun.lock": "bun install --frozen-lockfile",
                     "bun.lockb": "bun install --frozen-lockfile"},
    ".venv": {"uv.lock": "uv sync", "poetry.lock": "poetry install"},
}
WITHOUT_LOCK = {name: f"{name} install" for name in ("npm", "pnpm", "yarn", "bun")}
BUILD = "npm run build"
RUNNABLE = {BUILD, *WITHOUT_LOCK.values(), *(step for steps in INSTALLERS.values() for step in steps.values())}  # as they are, in `--setup`
# Filled only by an installer: which packages inside are needed is not the question.
INSTALLED_DIRS = {"node_modules", "bower_components", ".venv", "venv", "Pods"}
BUILD_DIRS = {"dist", "build", "out", "bin", "obj", "generated", "gen", ".next", ".nuxt", ".svelte-kit",
              "coverage", "cmake-build-debug", "cmake-build-release", ".angular", ".turbo"}
CONFIG_EXT = (".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".xml", ".env")
FIXTURE_HINTS = ("fixture", "testdata", "test_data", "tests/data", "snapshots", "__snapshots__", "golden")
TEST_DIRS = {"test", "tests", "spec", "specs", "__tests__"}


def _test_code(parts: list[str]) -> bool:
    """A file under a test folder that looks like test code, not local state:
    no dotted segment (`.auth/`, `.env`), no config extension, no `local` name."""
    name = parts[-1].lower()
    return (any(part in TEST_DIRS for part in parts[:-1]) and not any(p.startswith(".") for p in parts)
            and not name.endswith(CONFIG_EXT) and "local" not in name)


def is_installed_dir(kind: str, path: str) -> bool:
    """A whole folder of installed packages: the fix is to install them."""
    return path.rsplit("/", 1)[-1] in INSTALLED_DIRS and classify(kind, path) == "install"


def classify(kind: str, path: str) -> str:
    parts = path.split("/")
    if kind == "env":
        return "env"
    if kind in ("untracked", "modified", "deleted"):
        return "commit"
    if any(part in DEPENDENCY_DIRS for part in parts):
        return "install"
    if any(h in path.lower() for h in FIXTURE_HINTS):
        return "commit"
    if any(part in BUILD_DIRS for part in parts):
        return "build"
    if _test_code(parts):
        return "commit"  # tests and their helpers, not local state
    return "copy"


def recommend(kind: str, path: str) -> str:
    parts = path.split("/")
    name = parts[-1]
    lower = path.lower()
    if kind == "env":
        return (f"Document `{name}` (README or `.env.example`), give it a safe default, "
                "or set it in CI; the test should not rely on a value only your shell has.")
    if kind == "untracked":
        return f"Commit it (`git add -- {_arg(path)}`) if it belongs to the project, or generate it in a setup step."
    if kind == "modified":
        return "Commit the local modification (the committed version is not enough), or make the code not need it."
    if kind == "deleted":
        return ("The committed version breaks the command while your local deletion fixes it: "
                f"commit the deletion (`git rm -- {_arg(path)}`).")
    for part in parts:
        if part in DEPENDENCY_DIRS:
            return (f"`{part}` usually holds installed dependencies: run `{DEPENDENCY_DIRS[part]}` in a setup step "
                    "(CloneParity `--setup`, CI) instead of relying on the local copy.")
    if any(h in lower for h in FIXTURE_HINTS):
        return (f"Test data is ignored by a `.gitignore` rule: commit it, e.g. add `!{path}` after the "
                "matching rule (check with `git check-ignore -v`).")
    if any(part in BUILD_DIRS for part in parts):
        return ("Looks like generated output: add the build or generation step before the command "
                "(setup script, CI step), or commit it if it is hand-written.")
    if _test_code(parts):
        return ("Test code is ignored by a `.gitignore` rule, so clones and CI do not have it: commit it "
                f"(`git check-ignore -v -- {_arg(path)}` shows the rule).")
    if name.endswith(CONFIG_EXT) or name.startswith("."):
        return (f"Local configuration: list it in `.worktreeinclude` so agent worktrees get a copy, and for fresh "
                f"clones and CI commit a template (e.g. `{name}.example`) or give the code a default.")
    return (f"Ignored local file: commit it if it is source or data (`git check-ignore -v -- {_arg(path)}` shows the rule); "
            "if it must stay local, list it in `.worktreeinclude` and produce it in a setup step for CI.")


def _pattern(path: str, is_dir: bool) -> str:
    """Gitignore-style pattern for `.worktreeinclude`, without a leading `/`.

    A path with an inner `/` is anchored to the root anyway. A leading `/` is
    left out because some tools read the lines as relative paths and skip
    absolute-looking ones (Orca); a root-level name then also matches deeper
    ignored entries of the same name in gitignore-syntax tools.
    """
    special = "*?[]!#\\"
    escaped = "".join("\\" + ch if ch in special else ch for ch in path)
    return escaped + ("/" if is_dir else "")


def _arg(path: str) -> str:
    """Quote a path for a shell command line when it needs it.

    Double quotes when nothing in the name is expanded inside them: bash,
    PowerShell and cmd.exe read them the same way, apostrophes included.
    Otherwise POSIX single quotes, so a file named `$(...)` or with a
    backquote is never run by bash (in PowerShell or cmd, quote it by hand;
    cmd also expands `%NAME%` inside double quotes).
    A leading `-` or `@` gets quotes too: PowerShell splits `-a.txt` and
    splats `@a`. Callers put `--` before the path for the leading dash."""
    if path and path[0] not in "-@" and all(ch.isalnum() or ch in "._-/+@=:," for ch in path):
        return path
    if not any(ch in path for ch in '$`"\\!\n\r'):
        return '"' + path + '"'
    return "'" + path.replace("'", "'\\''") + "'"


def suspect_advice(path: str, state: str) -> str:
    """What to do about a withheld secret file that a fresh checkout probably
    lacks. ``state``: "ignored", "untracked" or "tracked" in the original tree."""
    if state == "tracked":
        return ("The checkout had the committed version, not your local one. Move the secret out of the tracked file "
                "before committing anything.")
    shown = "" if "\n" in path or "\r" in path else f" `{_pattern(path, False)}`"
    ignore = "" if state == "ignored" else "add it to `.gitignore` first (it is not ignored), then "
    return (f"Agent worktrees: {ignore}list{shown} in `.worktreeinclude`, so it is copied from your tree. "
            "CI and fresh clones: provide the values as CI secrets or variables and commit a template without "
            "values. Do not commit the file itself.")


def suspect_link(suspect: dict) -> str:
    """How the output led to a suspect that it does not name itself."""
    names = suspect.get("variables") or []
    if not names:
        return ""
    return (" (sets " + ", ".join(f"`{n}`" for n in names[:3]) + (", ..." if len(names) > 3 else "")
            + " according to its committed template)")


def _in_folder(step: str, folder: str, cwd: str) -> str:
    """Setup steps run in ``cwd``: say so when this one belongs elsewhere."""
    return step if folder == cwd else f"{step}   # in {_arg(folder) if folder else 'the repository root'}"


def _install_step(root: Path | None, path: str, cwd: str) -> str:
    parts = path.split("/")
    at = next(i for i, p in enumerate(parts) if p in DEPENDENCY_DIRS)
    known = INSTALLERS.get(parts[at], {})
    folders = list(dict.fromkeys(("/".join(parts[:at]), ""))) if root else []
    ignored = []
    for folder in folders:
        locks = {f"{folder}/{lock}" if folder else lock: step for lock, step in known.items()}
        locks = {lock: step for lock, step in locks.items() if root.joinpath(*lock.split("/")).is_file()}
        left_out = ignored_among(root, list(locks))  # not in a clone, where `npm ci` would fail
        for lock, step in locks.items():
            if lock not in left_out:
                return _in_folder(step, folder, cwd)
            ignored.append(step.split()[0])
    if parts[at] == "node_modules":
        for folder in folders:
            try:
                package = json.loads(root.joinpath(*folder.split("/"), "package.json").read_text(encoding="utf-8"))
                manager = str(package.get("packageManager", "")).split("@")[0]
            except (OSError, ValueError, AttributeError):
                continue
            return _in_folder(WITHOUT_LOCK.get(manager) or WITHOUT_LOCK[(ignored or ["npm"])[0]], folder, cwd)
    return DEPENDENCY_DIRS[parts[at]]


def _build_step(root: Path | None, path: str, cwd: str) -> str:
    """One step for a build folder, however many of its files are needed."""
    parts = path.split("/")
    at = next((i for i, p in enumerate(parts) if p in BUILD_DIRS), len(parts) - 1)
    if root:
        try:
            package = json.loads(root.joinpath(*parts[:at], "package.json").read_text(encoding="utf-8"))
            if "build" in package.get("scripts", {}):
                return _in_folder(BUILD, "/".join(parts[:at]), cwd)
        except (OSError, ValueError, AttributeError, TypeError):
            pass
    return f"<build step that produces {'/'.join(parts[:at + 1])}>"


def fix_plan(causes: list[dict], is_dir, root: Path | None = None, cwd: str = "") -> dict:
    """Concrete, copy-pasteable fixes for a list of required items.

    ``worktreeinclude``: lines for `.worktreeinclude` (read by Claude Code,
    the Codex app, Conductor and similar tools to copy ignored files into new
    worktrees); ``setup``: install or build commands for a setup script or CI;
    ``commit``: git commands; ``env``: variables to document or set.
    Only suggestions: the analysis proves the items are needed, not the fix."""
    plan: dict = {"worktreeinclude": [], "setup": [], "commit": [], "env": [], "cleanup": []}
    # Dependencies first: a build needs them.
    for c in sorted(causes, key=lambda c: (c.get("fix") or classify(c["kind"], c["path"])) == "build"):
        kind, path, fix = c["kind"], c["path"], c.get("fix") or classify(c["kind"], c["path"])
        if fix == "clean":  # items that break the command (effect "breaks")
            plan["cleanup"].append(f"git clean -fd{'X' if kind == 'ignored' else ''} -- {_arg(path)}   # -n to preview")
        elif fix == "restore":
            plan["cleanup"].append(f"git restore -- {_arg(path)}")
        elif fix == "worktree":
            plan["cleanup"].append(f"git worktree remove -- {_arg(path)}   # once merged; or skip it in the tool")
        elif fix == "repository":
            plan["cleanup"].append(f"# nested repository {_arg(path)}: skip it in the tool, or move it out")
        elif fix == "unset":
            plan["cleanup"].append(f"unset {path}")
        elif fix == "env":
            plan["env"].append(path)
        elif fix == "copy":
            if "\n" not in path and "\r" not in path:  # a pattern is one line
                plan["worktreeinclude"].append(_pattern(path, is_dir(path)))
        elif fix == "install":
            plan["setup"].append(_install_step(root, path, cwd))
        elif fix == "build":
            plan["setup"].append(_build_step(root, path, cwd))
        elif fix == "mkdir":
            plan["setup"].append(f"mkdir -p {'-- ' if path.startswith('-') else ''}{_arg(path)}")
        elif kind == "modified":
            plan["commit"].append(f"git add -- {_arg(path)}")
        elif kind == "deleted":
            plan["commit"].append(f"git rm -- {_arg(path)}")
        elif kind == "ignored" and c.get("ignored_folder"):
            plan["commit"].append(f"# remove or narrow the rule {c.get('ignore_rule') or '?'}, then:")
            plan["commit"].append(f"git add -- {_arg(c['ignored_folder'])}")
        elif kind == "ignored":
            plan["commit"].append(f"git add -f -- {_arg(path)}   # and un-ignore it in .gitignore")
        else:
            plan["commit"].append(f"git add -- {_arg(path)}")
    return {k: list(dict.fromkeys(v)) for k, v in plan.items() if v}
