"""Command line interface."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .engine import Analyzer, Options, UsageError, stderr_logger
from .gitutil import GitError
from .report import write_reports

EPILOG = """\
examples:
  cloneparity check -- python -m pytest -q
  cloneparity check --setup "npm ci" --html report.html -- npm test
  cloneparity check --isolate-env --json report.json -- make test
  cloneparity list
  cloneparity mcp            (Model Context Protocol server on stdio)

exit codes: 0 parity, 1 broken (causes found), 2 inconclusive, 3 baseline fails,
            4 usage or git error, 130 interrupted
"""


def _common(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--repo", default=".", help="repository to analyze (default: .)")
    sp.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="never consider matching paths (repeatable)")
    sp.add_argument("--no-default-excludes", action="store_true",
                    help="also consider caches such as __pycache__ or .pytest_cache")
    sp.add_argument("--allow-secret", action="append", default=[], metavar="GLOB",
                    help="copy matching paths even if they look like secrets (repeatable)")
    sp.add_argument("--allow-secrets", action="store_true",
                    help="disable secret protection entirely (not recommended)")
    sp.add_argument("--no-content-scan", action="store_true",
                    help="detect secrets by file name only")
    sp.add_argument("--only", choices=["ignored", "untracked", "changes"], action="append", default=[],
                    help="restrict candidates to these kinds of local state (repeatable)")
    sp.add_argument("--env", action="append", default=[], metavar="NAME",
                    help="also test whether the command needs this environment variable (repeatable)")
    sp.add_argument("--isolate-env", action="store_true",
                    help="run with a minimal environment; every other variable becomes a candidate")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cloneparity",
        description="Your project works. Does a fresh clone? CloneParity finds the minimal set of local, "
                    "uncommitted things (ignored files, untracked files, local edits, environment "
                    "variables) your build or tests silently depend on.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"cloneparity {__version__}")
    sub = p.add_subparsers(dest="action", required=True)

    check = sub.add_parser("check", help="run the analysis", epilog=EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    _common(check)
    check.add_argument("--setup", metavar="CMD",
                       help="command run in each checkout before the command (shell string)")
    check.add_argument("--timeout", type=float, default=600, help="seconds per run (default 600)")
    check.add_argument("--max-experiments", type=int, default=200)
    check.add_argument("--verify-runs", type=int, default=2,
                       help="extra runs of the final set to detect flaky results (default 2)")
    check.add_argument("--repeat", type=int, default=1,
                       help="run the command N times per experiment; it passes only if every run passes")
    check.add_argument("--layout", choices=["clone", "worktree"], default="clone",
                       help="checkout type for experiments: independent clone (default) or linked worktree")
    check.add_argument("--fresh-checkouts", action="store_true",
                       help="create a new checkout for every experiment instead of resetting one in place")
    check.add_argument("--allow-external-links", action="store_true",
                       help="recreate symlinks that point outside the repository")
    check.add_argument("--no-refine", action="store_true",
                       help="do not narrow required directories down to their contents")
    check.add_argument("--no-alternatives", action="store_true",
                       help="skip the extra run that looks for alternative (OR) sources")
    check.add_argument("--skip-baseline", action="store_true",
                       help="do not first check that the command passes with all local state")
    check.add_argument("--baseline-in-place", action="store_true",
                       help="also run the command once in the original working tree (it may modify it)")
    check.add_argument("--cache-dir", metavar="DIR",
                       help="reuse experiment results across runs (outside the repository)")
    check.add_argument("--keep-workdir", action="store_true", help="keep checkouts and logs for inspection")
    check.add_argument("--workdir", help="directory for checkouts (default: a new temp directory)")
    check.add_argument("--json", metavar="FILE", help="write a JSON report")
    check.add_argument("--markdown", metavar="FILE", help="write a Markdown report")
    check.add_argument("--html", metavar="FILE", help="write a self-contained HTML report")
    check.add_argument("--no-output", action="store_true", help="leave command output out of reports")
    check.add_argument("--quiet", action="store_true", help="no progress on stderr")
    check.add_argument("command", nargs=argparse.REMAINDER,
                       help="command to run, after '--' (a single argument is run by the shell)")

    lst = sub.add_parser("list", help="list candidate local state without running anything")
    _common(lst)
    sub.add_parser("mcp", help="run the Model Context Protocol server on stdio")
    return p


def options_from(args, command="") -> Options:
    only = set(getattr(args, "only", []) or [])
    return Options(
        command=command,
        setup=getattr(args, "setup", None),
        timeout=getattr(args, "timeout", 600),
        max_experiments=getattr(args, "max_experiments", 200),
        verify_runs=getattr(args, "verify_runs", 2),
        repeat=getattr(args, "repeat", 1),
        allow_secrets=args.allow_secrets,
        allow_secret_globs=args.allow_secret,
        scan_content=not args.no_content_scan,
        allow_external_links=getattr(args, "allow_external_links", False),
        excludes=args.exclude,
        use_default_excludes=not args.no_default_excludes,
        include_ignored=not only or "ignored" in only,
        include_untracked=not only or "untracked" in only,
        include_changes=not only or "changes" in only,
        env_names=args.env,
        isolate_env=args.isolate_env,
        refine=not getattr(args, "no_refine", False),
        check_alternatives=not getattr(args, "no_alternatives", False),
        skip_baseline=getattr(args, "skip_baseline", False),
        baseline_in_place=getattr(args, "baseline_in_place", False),
        layout=getattr(args, "layout", "clone"),
        reuse_checkouts=not getattr(args, "fresh_checkouts", False),
        keep_workdir=getattr(args, "keep_workdir", False),
        workdir=getattr(args, "workdir", None),
        cache_dir=getattr(args, "cache_dir", None),
        log=None if getattr(args, "quiet", True) else stderr_logger,
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.action == "mcp":
        from .mcp import serve
        return serve()
    try:
        if args.action == "list":
            found = Analyzer(args.repo, options_from(args)).discover()
            for c in found.candidates:
                print(f"{c.kind:<10} {c.path}")
            for rel, reason in found.withheld.items():
                print(f"{'withheld':<10} {rel}  ({reason})")
            for rel in found.excluded:
                print(f"{'excluded':<10} {rel}")
            for rel, reason in found.skipped.items():
                print(f"{'skipped':<10} {rel}  ({reason})")
            return 0

        command = list(args.command)
        if command and command[0] == "--":
            command = command[1:]
        if not command:
            print("cloneparity: error: missing command, e.g. cloneparity check -- pytest", file=sys.stderr)
            return 4
        opts = options_from(args, command[0] if len(command) == 1 else command)
        result = Analyzer(args.repo, opts).analyze()
    except (GitError, UsageError) as exc:
        print(f"cloneparity: {exc}", file=sys.stderr)
        return 4

    write_reports(result, args.json, args.markdown, args.html, include_output=not args.no_output)
    print(f"\n{result.status.upper()}: {result.message}")
    for cause in result.causes:
        print(f"  required {cause['kind']}: {cause['path']}")
        print(f"    suggestion: {cause['recommendation']}")
    for warning in result.warnings:
        print(f"  warning: {warning}")
    return result.exit_code
