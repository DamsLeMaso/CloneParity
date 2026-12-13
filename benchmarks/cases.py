"""Real-world case studies: CloneParity on public repositories, at the commit
just before a "forgot to commit a file" fix.

Each case names a public repository, the parent commit P where the bug was
present and the fix commit F. The runner checks P out, recreates the local
state the author had (the file from F, left untracked or ignored, or an empty
folder), runs `cloneparity check` with the project's own command and compares
the reported causes with the file the fix actually added. The fresh clone at
P fails for the same reason the project's CI or users saw.

Cases marked ``breaks`` test the reverse search instead: at a commit where a
fresh clone passes, the local files make the command fail, and CloneParity
must name them (status ``baseline_failed``, causes with effect ``breaks``).

Every case also gets decoys: local state the command does not need (an
untracked file, an untracked folder, and an uncommitted edit to the README).
A case passes only if CloneParity reports the expected items and none of the
decoys.

    python benchmarks/cases.py --workdir DIR [--only NAME] [--markdown FILE] [--json FILE]

DIR holds one clone per case (reused when present, created with
`git clone --filter=blob:none` otherwise). Cases whose toolchain is missing
are skipped. Network access is needed for the first clone and for
dependency installs (cargo, npm, uv).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cloneparity import __version__  # noqa: E402
from cloneparity.engine import Options, analyze  # noqa: E402

FROM_FIX = object()  # take the file's content from the fix commit

CASES = [
    {
        "name": "ferrite", "lang": "Rust", "repo": "https://github.com/FerriteFW/ferrite",
        "parent": "79eacb60020bef2990d8baaf066d376073652398", "fix": "86cbc790b0775daacde9975d8324222e7ace908b",
        "link": "https://github.com/FerriteFW/ferrite/pull/601",
        "story": "`include_bytes!` embeds a .bin file ignored by `*.bin`; the author's build passed because the "
                 "file was there, untracked.",
        "needs": ["cargo"], "files": {"tools/aprs-symbols/aprs-symbols.bin": FROM_FIX},
        "command": "cargo check -p ferrite-sim --lib", "exclude": ["target"], "cargo_target": True,
        "expect": ["tools/aprs-symbols/aprs-symbols.bin"],
    },
    {
        "name": "aider", "lang": "Python", "repo": "https://github.com/Aider-AI/aider",
        "parent": "360846320ffbe1376cf4dae1dc5c44a747a15b63", "fix": "0d4b6b6885efde93635644a37613643050e9fcfc",
        "link": "https://github.com/Aider-AI/aider/commit/0d4b6b6885efde93635644a37613643050e9fcfc",
        "story": "Three new modules imported by the package were never added (fix commit: \"added missing files\").",
        "needs": [], "venv": True,
        "files": {"aider/coders/search_replace.py": FROM_FIX, "aider/coders/udiff_coder.py": FROM_FIX,
                  "aider/coders/udiff_prompts.py": FROM_FIX},
        "command": ["{VENV_PY}", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_coder.py"],
        "exclude": [".venv"],
        "expect": ["aider/coders/search_replace.py", "aider/coders/udiff_coder.py", "aider/coders/udiff_prompts.py"],
        "expect_note": "search_replace.py may not be needed by this test file",
    },
    {
        "name": "gpx-utility-analyzer", "lang": "C#", "repo": "https://github.com/jchable/gpx-utility-analyzer",
        "parent": "a7c4f77b3164f13f1e94ddb0a55c32b85113c4c6", "fix": "8f4941762c70d588fdd184a3c21d8ea051cf0f94",
        "link": "https://github.com/jchable/gpx-utility-analyzer/pull/9",
        "story": "A source folder `Data/` is ignored by the rule `api/data/` because git matches case-insensitively "
                 "on Windows (core.ignorecase).",
        "needs": ["dotnet"], "files": {"ui/api/Data/AppDbContext.cs": FROM_FIX},
        "command": "dotnet build ui/api/GpxAnalyzer.Api.csproj --nologo", "exclude": ["bin", "obj"],
        "timeout": 300, "expect": ["ui/api/Data"],
    },
    {
        "name": "siyuan-assetfeed", "lang": "TypeScript", "repo": "https://github.com/assetfeed/siyuan-assetfeed",
        "parent": "16905ad2e63f7395c68c7facd28bb39ae0999051", "fix": "5b25b55d1fabc0a43b4f0246803ae59c31488c0e",
        "link": "https://github.com/assetfeed/siyuan-assetfeed/pull/1",
        "story": "An unanchored `index.css` rule meant for build output also hides `src/index.css`.",
        "needs": ["npm"], "files": {"src/index.css": FROM_FIX},
        "setup": "npm ci --ignore-scripts --no-audit --no-fund", "command": "npm run build",
        "exclude": ["node_modules", "dist"], "timeout": 300, "expect": ["src/index.css"],
    },
    {
        "name": "pqcscan", "lang": "Python", "repo": "https://github.com/kosa8ai/pqcscan",
        "parent": "8968c46cdde66bd617f5ec76ef6fe85305a8fc37", "fix": "f71b1e0167df9a20c9dc14502b76e4af80dd7fa6",
        "link": "https://github.com/kosa8ai/pqcscan/pull/2",
        "story": "A test fixture sits under a nested `.gitignore` (the test checks that ignored files are skipped), "
                 "so it was never committed; the fix generates it at setup.",
        "needs": [],
        "files": {"tests/fixtures/ignored/should_not_scan.py":
                  "k = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"},
        "command": [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        "expect": ["tests/fixtures/ignored/should_not_scan.py"],
    },
    {
        # Reverse mode. Not a reported bug: a synthetic but common local state on a real project.
        "name": "pqcscan-leftover-test", "lang": "Python", "repo": "https://github.com/kosa8ai/pqcscan",
        "clone": "pqcscan", "breaks": True,
        "parent": "f71b1e0167df9a20c9dc14502b76e4af80dd7fa6", "fix": "f71b1e0167df9a20c9dc14502b76e4af80dd7fa6",
        "link": "https://github.com/kosa8ai/pqcscan/commit/f71b1e0167df9a20c9dc14502b76e4af80dd7fa6",
        "story": "Scenario (synthetic local state, real project): a fresh clone passes, but an untracked, "
                 "half-written test left by an abandoned session makes the suite fail locally.",
        "needs": [],
        "files": {"tests/test_wip_tls.py": "import unittest\n\n\nclass WipTlsTests(unittest.TestCase):\n"
                                           "    def test_new_cipher_table(self):\n"
                                           "        from scanner import CIPHERS_V2  # noqa: F401  (not written yet)\n"},
        "command": [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        "expect": ["tests/test_wip_tls.py"],
    },
    {
        "name": "kiss-conformance", "lang": "Rust", "repo": "https://github.com/ThinkersJournal/KISS",
        "parent": "a17b351f2187ca9212ab810c262e296ebc99d364", "fix": "14c585501a9f35cffadd292793e2dd9e85b7cfcb",
        "link": "https://github.com/ThinkersJournal/KISS/pull/810",
        "story": "`Cargo.lock` of a sub-crate is ignored, so `--locked` fails everywhere but on the author's machine.",
        "needs": ["cargo"],
        "files": {"conformance/Cargo.lock": (FROM_FIX, ('version = "0.15.23"', 'version = "0.15.22"', 1))},
        "command": "cargo metadata --locked --format-version 1 --manifest-path conformance/Cargo.toml",
        "exclude": ["target"], "expect": ["conformance/Cargo.lock"],
    },
    {
        "name": "swarmcraft", "lang": "JavaScript", "repo": "https://github.com/mafk21/swarmcraft",
        "parent": "f1f30b86add9bd218a46d0f8b40ec5b1da36de5b", "fix": "4d36efd7b5b5d1f9a4271f7839e815d67913b9f8",
        "link": "https://github.com/mafk21/swarmcraft/pull/6",
        "story": "A script bundles into an ignored `.tmp/` folder, then imports the bundle; the folder only "
                 "existed on the author's machine.",
        "needs": ["npm"], "files": {".tmp/data-test.mjs": "// stale output of an earlier run\n"},
        "setup": "npm ci --ignore-scripts --no-audit --no-fund", "command": "node scripts/data-test.mjs",
        "exclude": ["node_modules"], "timeout": 300, "expect": [".tmp"],
    },
    {
        "name": "herrgeneral", "lang": "C#", "repo": "https://github.com/C0deve/HerrGeneral",
        "parent": "569fe94edf945b7f4824dec9dcc18018bb794a06", "fix": "c31fb76310867a77a8f5d8e4c9fa153b0da69e24",
        "link": "https://github.com/C0deve/HerrGeneral/pull/23",
        "story": "The Visual Studio template rule `[Ll]og/`, meant for build logs, hides the source folder "
                 "`src/HerrGeneral.Testing/Log/`.",
        "needs": ["dotnet"], "files": {"src/HerrGeneral.Testing/Log/TestOutputLoggerProvider.cs": FROM_FIX},
        "command": "dotnet build src/HerrGeneral.Testing/HerrGeneral.Testing.csproj --nologo",
        "exclude": ["bin", "obj"], "timeout": 300, "expect": ["src/HerrGeneral.Testing/Log"],
    },
    {
        "name": "proxymock", "lang": "TypeScript", "repo": "https://github.com/puneetsharma997/proxymock",
        "parent": "37511cf3760ca924d83d758a0aeb44cc86295b3d", "fix": "6e22dddf926fd97987bfd53e4526187807d26afd",
        "link": "https://github.com/puneetsharma997/proxymock/commit/6e22dddf926fd97987bfd53e4526187807d26afd",
        "story": "The Vite template rule `logs` (unanchored) also hides the source folder `src/api/logs/`.",
        "needs": ["npm"],
        "files": {f"frontend/src/api/logs/{n}": FROM_FIX for n in ("index.ts", "useLog.ts", "useLogStream.ts", "useLogs.ts")},
        "setup": "npm --prefix frontend ci --ignore-scripts --no-audit --no-fund",
        "command": "npm --prefix frontend run build",
        "exclude": ["node_modules", "dist"], "timeout": 300, "expect": ["frontend/src/api/logs"],
    },
    {
        "name": "personal-portfolio", "lang": "TypeScript", "repo": "https://github.com/Konstantin-S06/personal-portfolio",
        "parent": "01de1af22db1835381312341879cdb9b6015468a", "fix": "9d371445b4de897b7f10eb5663f59149dc144d0f",
        "link": "https://github.com/Konstantin-S06/personal-portfolio/commit/9d371445b4de897b7f10eb5663f59149dc144d0f",
        "story": "A Python `.gitignore` template in a Vite project: `lib/`, meant for Python packaging, hides `src/lib/`.",
        "needs": ["npm"],
        "files": {f"src/lib/{n}": FROM_FIX for n in ("navigator.ts", "progress.ts", "projects.ts", "quad.ts",
                                                     "signContent.ts", "stops.ts", "timeline.ts", "useMode.ts")},
        "setup": "npm ci --ignore-scripts --no-audit --no-fund", "command": "npm run build",
        "exclude": ["node_modules", "dist"], "timeout": 300, "expect": ["src/lib"],
    },
    {
        "name": "trs398-platform", "lang": "Python", "repo": "https://github.com/kir0000/trs398-platform",
        "parent": "53aae98e738f82bd6bfa29b2d4b3a8bf4f6a1c45", "fix": "2205c2594a80d7fd3221eb013e8d5a991ac1b310",
        "link": "https://github.com/kir0000/trs398-platform/commit/2205c2594a80d7fd3221eb013e8d5a991ac1b310",
        "story": "`data/`, meant for the app's local database folder, also hides `tests/data/`: a migration "
                 "test's reference SQL only existed on the author's machine.",
        "needs": ["uv"], "files": {"tests/data/001_baseline_v2_0_1.sql": FROM_FIX},
        "command": ["uv", "run", "--no-project", "--python", "3.12", "--with-requirements", "requirements.txt",
                    "--with", "pytest", "--with", "httpx", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    "tests/test_migrations.py"],
        "timeout": 600, "expect": ["tests/data/001_baseline_v2_0_1.sql"],
    },
]


def sh(args: list[str], cwd: Path, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, check=True, **kw)


def prepare(case: dict, workdir: Path) -> Path:
    repo = workdir / case.get("clone", case["name"])
    if not (repo / ".git").exists():
        sh(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", case["repo"], str(repo)], workdir)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    if head != case["parent"]:
        sh(["git", "-c", "advice.detachedHead=false", "checkout", "-q", case["parent"]], repo)
    if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo,
                      capture_output=True, text=True).stdout.strip():
        raise RuntimeError(f"{repo} has local modifications to tracked files; refusing to touch it")
    return repo


DECOY_FILES = {
    "cp-decoy-notes.md": "Local notes. Nothing in the build reads this file.\n",
    "cp-decoy-scratch/output.txt": "scratch output from an earlier session\n",
}
DECOY_EDIT = "\n<!-- local edit, not committed -->\n"


def add_decoys(repo: Path) -> tuple[list[Path], dict[Path, bytes]]:
    """Unneeded local state: untracked files and an uncommitted README edit.
    Returns the paths created and the original bytes of the edited files."""
    created, edited = [], {}
    for rel, text in DECOY_FILES.items():
        dest = repo / rel
        if not dest.parent.exists():
            dest.parent.mkdir(parents=True)
            created.append(dest.parent)
        dest.write_text(text, encoding="utf-8")
        created.append(dest)
    for name in ("README.md", "README.rst", "README", "readme.md"):
        readme = repo / name
        if readme.is_file():
            edited[readme] = readme.read_bytes()
            readme.write_bytes(edited[readme] + DECOY_EDIT.encode("utf-8"))
            break
    return created, edited


def restore_local_state(case: dict, repo: Path) -> list[Path]:
    created = []
    for rel, spec in case.get("files", {}).items():
        dest = repo / rel
        if dest.exists():
            continue
        if spec is FROM_FIX or isinstance(spec, tuple):
            data = sh(["git", "show", f"{case['fix']}:{rel}"], repo, capture_output=True).stdout
            if isinstance(spec, tuple):
                old, new, count = spec[1]
                data = data.decode("utf-8").replace(old, new, count).encode("utf-8")
        else:
            data = spec.encode("utf-8")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        created.append(dest)
    for rel in case.get("dirs", []):
        if not (repo / rel).exists():
            (repo / rel).mkdir(parents=True)
            created.append(repo / rel)
    return created


def venv_python(repo: Path, workdir: Path) -> str:
    """aider at P needs Python 3.11 and setuptools<70 (pkg_resources)."""
    venv = workdir / "_venv-aider"
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.exists():
        sh(["uv", "venv", "-q", "--python", "3.11", str(venv)], workdir)
        sh(["uv", "pip", "install", "-q", "--python", str(py), "-r", str(repo / "requirements.txt"),
            "pytest", "setuptools<70"], workdir)
    return str(py)


def _same_items(found: list[str], expected: list[str]) -> bool:
    """Every expected item is found, at its path or below it (a folder holding a single required
    file may be reported as that file), and nothing outside the expected items is reported."""
    def under(path: str, top: str) -> bool:
        return path == top or path.startswith(top.rstrip("/") + "/")
    return (all(any(under(f, e) for f in found) for e in expected)
            and all(any(under(f, e) for e in expected) for f in found))


def run(case: dict, workdir: Path) -> dict:
    row = {"name": case["name"], "lang": case["lang"], "link": case["link"], "story": case["story"]}
    missing = [t for t in case["needs"] + (["uv"] if case.get("venv") else []) if not shutil.which(t)]
    if missing:
        return {**row, "outcome": "skipped", "reason": "missing " + ", ".join(missing)}
    repo = prepare(case, workdir)
    command = case["command"]
    env_backup = dict(os.environ)
    if case.get("venv"):
        py = venv_python(repo, workdir)
        command = [py if part == "{VENV_PY}" else part for part in command]
    if case.get("cargo_target"):
        # Shared, outside the repository: dependencies compile once, not per experiment.
        os.environ["CARGO_TARGET_DIR"] = str(workdir / "_cargo-target")
    created = restore_local_state(case, repo)
    decoys, edited = add_decoys(repo)
    created = decoys[:1] + created + decoys[1:]  # removed in reverse order: files before folders
    try:
        start = time.monotonic()
        result = analyze(repo, Options(command=command, setup=case.get("setup"), excludes=case.get("exclude", []),
                                       timeout=case.get("timeout", 600)))
        elapsed = time.monotonic() - start
    finally:
        os.environ.clear()
        os.environ.update(env_backup)
        for path, data in edited.items():
            path.write_bytes(data)
        for path in reversed(created):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    found = [c["path"] for c in result.causes]
    if case.get("breaks"):  # reverse mode: local items that make the command fail
        ok = (result.status == "baseline_failed" and all(c.get("effect") == "breaks" for c in result.causes)
              and result.confirmed and _same_items(found, case["expect"]))
    else:
        ok = result.status == "broken" and result.confirmed and _same_items(found, case["expect"])
    decoys = sorted(DECOY_FILES) + [p.name for p in edited]
    return {**row, "outcome": "pass" if ok else "fail", "status": result.status, "confirmed": result.confirmed,
            "decoys": decoys,
            "expected": case["expect"], "found": found, "fixes": result.fixes,
            "causes": result.causes, "warnings": result.warnings,
            "experiments": len(result.experiments), "seconds": round(elapsed, 1), "message": result.message}


def markdown(rows: list[dict]) -> str:
    out = [f"# CloneParity {__version__}: real-world cases", "",
           f"{platform.system()} {platform.release()}, Python {platform.python_version()}, "
           f"{time.strftime('%Y-%m-%d')}", "",
           "| Case | Language | Outcome | Items found (fix) | Expected | Experiments | Time |",
           "|---|---|---|---|---|---|---|"]
    for r in rows:
        name = f"[{r['name']}]({r['link']})"
        if r["outcome"] == "skipped":
            out.append(f"| {name} | {r['lang']} | skipped ({r['reason']}) | | | | |")
            continue
        found = ", ".join(f"`{c['path']}` ({c['fix']})" for c in r["causes"]) or r["status"]
        expected = ", ".join(f"`{p}`" for p in r["expected"])
        out.append(f"| {name} | {r['lang']} | {r['outcome']} | {found} | {expected} | {r['experiments']} | "
                   f"{r['seconds']} s |")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--markdown")
    ap.add_argument("--json")
    args = ap.parse_args()
    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    rows = []
    for case in CASES:
        if args.only and case["name"] not in args.only:
            continue
        try:
            row = run(case, workdir)
        except (subprocess.CalledProcessError, RuntimeError, OSError) as exc:
            row = {"name": case["name"], "lang": case["lang"], "link": case["link"], "outcome": "skipped",
                   "reason": f"preparation failed: {exc}"}
        rows.append(row)
        print(f"{row['outcome']:7} {case['name']}: " + (row.get("reason") or
              f"{row['status']} found={row['found']} {row['experiments']} exp {row['seconds']} s"), flush=True)
        if args.json:
            Path(args.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(markdown(rows), encoding="utf-8")
    return 0 if all(r["outcome"] != "fail" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
