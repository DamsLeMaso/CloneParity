"""Suggested fixes for each required local item.

These are suggestions derived from the kind and name of the item, not
diagnoses: CloneParity proves *that* a fresh clone needs the item, not *why*.
"""

from __future__ import annotations

DEPENDENCY_DIRS = {
    "node_modules": "npm ci (or pnpm install / yarn install)",
    "bower_components": "bower install",
    ".venv": "python -m venv .venv && pip install -r requirements.txt (or uv sync / poetry install)",
    "venv": "python -m venv venv && pip install -r requirements.txt",
    "vendor": "composer install / bundle install / go mod vendor",
    "Pods": "pod install",
    ".gradle": "./gradlew build",
    "target": "cargo build / mvn package",
    "packages": "dotnet restore / nuget restore",
}
BUILD_DIRS = {"dist", "build", "out", "bin", "obj", "lib", "generated", "gen", ".next", ".nuxt", "coverage"}
CONFIG_EXT = (".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".xml", ".env")
FIXTURE_HINTS = ("fixture", "testdata", "test_data", "tests/data", "snapshots", "__snapshots__", "golden")


def recommend(kind: str, path: str) -> str:
    parts = path.split("/")
    name = parts[-1]
    lower = path.lower()
    if kind == "env":
        return (f"Document `{name}` (README or `.env.example`), give it a safe default, "
                "or set it in CI; the test should not rely on a value only your shell has.")
    if kind == "untracked":
        return f"Commit it (`git add {path}`) if it belongs to the project, or generate it in a setup step."
    if kind == "modified":
        return "Commit the local modification (the committed version is not enough), or make the code not need it."
    if kind == "deleted":
        return ("The committed version breaks the command while your local deletion fixes it: "
                f"commit the deletion (`git rm {path}`).")
    for part in parts:
        if part in DEPENDENCY_DIRS:
            return (f"Installed dependencies live in `{part}`: run `{DEPENDENCY_DIRS[part]}` in a setup step "
                    "(CloneParity `--setup`, CI) instead of relying on the local copy.")
    if any(h in lower for h in FIXTURE_HINTS):
        return (f"Test data is ignored by a `.gitignore` rule: commit it, e.g. add `!{path}` after the "
                "matching rule (check with `git check-ignore -v`).")
    if any(part in BUILD_DIRS for part in parts):
        return "Generated output is ignored: add the build or generation step before the command (setup script, CI step)."
    if name.endswith(CONFIG_EXT) or name.startswith("."):
        return (f"Local configuration: commit a template (e.g. `{name}.example`) and create the real file "
                "from it in setup, or give the code a default when it is missing.")
    return (f"Ignored local file: commit it if it is source or data (`git check-ignore -v {path}` shows the rule), "
            "or produce it in a setup step.")
