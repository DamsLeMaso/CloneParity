"""Command line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .engine import Analyzer, Options, stderr_logger
from .gitutil import GitError
from .report import to_json, to_markdown

EPILOG = """\
examples:
  cloneparity check -- python -m pytest -q
  cloneparity check --repo ../app --json report.json --markdown report.md -- npm test
  cloneparity check "make test"
  cloneparity list

exit codes: 0 parity, 1 broken (causes found), 2 inconclusive, 3 baseline fails, 4 usage/git error
"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cloneparity",
        description="Your project works. But does a fresh clone? Finds the git-ignored "
        "local files your build or tests silently depend on.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"cloneparity {__version__}")
    sub = p.add_subparsers(dest="action", required=True)

    def common(sp):
        sp.add_argument("--repo", default=".", help="repository to analyze (default: .)")
        sp.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                        help="ignore matching paths (repeatable)")
        sp.add_argument("--no-default-excludes", action="store_true",
                        help="also consider caches such as __pycache__ or .pytest_cache")
        sp.add_argument("--allow-secrets", action="store_true",
                        help="allow copying files that look like secrets (.env, *.pem, ...)")

    check = sub.add_parser("check", help="run the analysis", epilog=EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    common(check)
    check.add_argument("--timeout", type=float, default=600, help="seconds per run (default 600)")
    check.add_argument("--max-experiments", type=int, default=200)
    check.add_argument("--verify-runs", type=int, default=2)
    check.add_argument("--no-refine", action="store_true",
                       help="do not narrow required directories down to their contents")
    check.add_argument("--skip-baseline", action="store_true",
                       help="do not run the command in the original working tree first")
    check.add_argument("--keep-workdir", action="store_true", help="keep the clones for inspection")
    check.add_argument("--workdir", help="directory for clones (default: a temp directory)")
    check.add_argument("--json", metavar="FILE", help="write a JSON report")
    check.add_argument("--markdown", metavar="FILE", help="write a Markdown report")
    check.add_argument("--quiet", action="store_true", help="no progress on stderr")
    check.add_argument("command", nargs=argparse.REMAINDER,
                       help="command to run, after '--' (a single argument is run by the shell)")

    lst = sub.add_parser("list", help="list candidate ignored paths without running anything")
    common(lst)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.action == "list":
            analyzer = Analyzer(args.repo, Options(
                command="", excludes=args.exclude, allow_secrets=args.allow_secrets,
                use_default_excludes=not args.no_default_excludes))
            candidates, secrets, excluded = analyzer.discover()
            for c in candidates:
                print(f"candidate  {c}")
            for s in secrets:
                print(f"secret     {s}  (protected)")
            for e in excluded:
                print(f"excluded   {e}")
            return 0

        command = list(args.command)
        if command and command[0] == "--":
            command = command[1:]
        if not command:
            print("cloneparity: error: missing command, e.g. cloneparity check -- pytest", file=sys.stderr)
            return 4
        opts = Options(
            command=command[0] if len(command) == 1 else command,
            timeout=args.timeout,
            max_experiments=args.max_experiments,
            verify_runs=args.verify_runs,
            allow_secrets=args.allow_secrets,
            excludes=args.exclude,
            use_default_excludes=not args.no_default_excludes,
            refine=not args.no_refine,
            skip_baseline=args.skip_baseline,
            keep_workdir=args.keep_workdir,
            workdir=args.workdir,
            log=None if args.quiet else stderr_logger,
        )
        result = Analyzer(args.repo, opts).analyze()
    except GitError as exc:
        print(f"cloneparity: {exc}", file=sys.stderr)
        return 4

    if args.json:
        Path(args.json).write_text(to_json(result) + "\n", encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(to_markdown(result), encoding="utf-8")
    print(f"\n{result.status.upper()}: {result.message}")
    for cause in result.causes:
        print(f"  required: {cause}")
    for warning in result.warnings:
        print(f"  warning: {warning}")
    return result.exit_code
