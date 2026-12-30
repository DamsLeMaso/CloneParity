"""Command line interface."""

from __future__ import annotations

import argparse
import difflib
import json
import math
import os
import signal
import sys
import textwrap
from pathlib import Path

from . import __version__
from .engine import Analyzer, Options, UsageError, drop_tool_env_from_path, stderr_logger
from .fix import apply_fixes, describe, shell_text, write_worktreeinclude
from .gitutil import GitError, git
from .secretscan import redact, secret_env_values
from .workspace import safe_rel
from . import screen
from .report import clean_text, to_text, write_reports

# The four commands most people need. Everything else is listed after them.
MAIN_COMMANDS = ("check", "verify", "list", "mcp")

QUICK_START = """\
Tests pass here but fail in CI, a fresh clone or an agent's worktree?

  {short}
      find the local files and variables that a fresh clone is missing
  cloneparity check --fix -- {command}
      the same, then stage or list what can be fixed (nothing is committed)
  cloneparity verify -- {command}
      quick yes or no: does a fresh clone pass?

{note}
The command runs several times, in temporary checkouts. More commands: cloneparity --help
"""

EPILOG = """\
examples:
  cloneparity check          (runs the test command that the project seems to use)
  cloneparity -- python -m pytest -q     (short for `cloneparity check -- ...`)
  cloneparity check --fix -- pytest      (also stage or list what can be fixed)
  cloneparity verify -- npm test     (fast gate: does a fresh checkout pass?)
  cloneparity check --setup "npm ci" --html report.html -- npm test
  cloneparity check --isolate-env --json report.json -- make test
  cloneparity list
  cloneparity mcp            (Model Context Protocol server on stdio)

exit codes: 0 parity, 1 broken (causes found), 2 inconclusive, 3 baseline fails,
            4 usage, git or output error, 130 interrupted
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


class _TopParser(argparse.ArgumentParser):
    """Lists the main commands, and the others with --help-all."""

    show_all = False

    def format_help(self) -> str:
        sub = next(a for a in self._actions if isinstance(a, argparse._SubParsersAction))
        about = {a.dest: a.help or "" for a in sub._choices_actions}

        def table(names):
            return "".join(f"  {name:<16}" + textwrap.fill(about[name], 78, subsequent_indent=" " * 18,
                                                            initial_indent=" " * 18).lstrip() + "\n" for name in names)

        others = [name for name in about if name not in MAIN_COMMANDS]
        more = ("\nadvanced and experimental commands:\n" + table(others) if self.show_all else
                f"\n{len(others)} advanced and experimental commands: cloneparity --help-all\n")
        return ("usage: cloneparity [--version] [COMMAND] [options] -- YOUR TEST COMMAND\n\n"
                + textwrap.fill(self.description, 80) + "\n\nmain commands:\n" + table(MAIN_COMMANDS)
                + more
                + "\nOptions of a command: cloneparity COMMAND --help\n\n" + self.epilog)


class _HelpAll(argparse.Action):
    def __call__(self, parser, *_):
        parser.show_all = True
        parser.print_help()
        parser.exit()


def _guess_command(args) -> list[str] | str:
    """The saved command (`cloneparity init`) or the only conventional test
    command of the folder where it will run. Always announced; never a choice
    between several."""
    from .gitutil import repo_root
    from .projectconfig import load_config
    from .workflow import detect_projects
    root, folder = repo_root(args.repo), _run_folder(args)
    config = None if folder else load_config(root)
    if config is not None:
        command, source = config["command"], "saved in cloneparity.json"
        if args.setup is None:
            args.setup = config["setup"]
    else:
        where = root / folder
        plans = detect_projects(where) if where.is_dir() else []
        if len(plans) != 1:
            found = "".join("\n  cloneparity " + args.action + " -- " + " ".join(p["command"]) for p in plans)
            raise UsageError("several test commands are possible here, choose one:" + found if plans else
                             f"no test command found here. Give yours: cloneparity {args.action} -- YOUR TEST COMMAND")
        command, source = plans[0]["command"], "guessed from " + plans[0]["evidence"][0]
        if plans[0]["setup"] and args.setup is None:
            source += f"; to install dependencies in each clone, add --setup \"{plans[0]['setup']}\""
    text = command if isinstance(command, str) else " ".join(map(shell_text, command))
    print(clean_text(f"Running `{text}` ({source})"), file=sys.stderr)
    return command


def _quick_start() -> str:
    """Short guide with the test command that the project seems to use. Runs nothing."""
    from .gitutil import repo_root
    from .workflow import detect_projects
    command, short, note = "npm test", "", "Replace `npm test` with your own test or build command."
    try:
        plans = detect_projects(repo_root(".") and Path.cwd())
    except (GitError, UsageError, OSError):
        plans = []
        note = "Run it inside a Git repository. " + note
    if plans:
        command = " ".join(plans[0]["command"])
        note = f"`{command}` was guessed from {plans[0]['evidence'][0]}: replace it if it is not your test command."
        if len(plans) == 1:
            short = "cloneparity check"
            note = f"`{command}` was guessed from {plans[0]['evidence'][0]}. For another command: cloneparity -- COMMAND"
        if plans[0]["setup"]:
            note += f"\nDependencies: add --setup \"{plans[0]['setup']}\" after check or verify."
    return QUICK_START.format(command=command, short=short or f"cloneparity -- {command}", note=note)


def _parser() -> argparse.ArgumentParser:
    p = _TopParser(
        prog="cloneparity",
        description="Your project works. Does a fresh clone? CloneParity finds the minimal set of local, "
                    "uncommitted things (ignored files, untracked files, local edits, environment "
                    "variables) your build or tests silently depend on.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"cloneparity {__version__}")
    p.add_argument("--help-all", action=_HelpAll, nargs=0, help="also list the advanced and experimental commands")
    sub = p.add_subparsers(dest="action", required=True, metavar="COMMAND", parser_class=argparse.ArgumentParser)

    check = sub.add_parser("check", help="find the local items a fresh clone is missing", epilog=EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    verify = sub.add_parser("verify", help="fast gate: does the command pass in a fresh checkout of HEAD?",
                            epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    for sp in (check, verify):
        _run_options(sp)
    check.add_argument("--max-experiments", type=int, default=200)
    check.add_argument("--verify-runs", type=int, default=2,
                       help="extra runs of the final set to detect flaky results (default 2)")
    check.add_argument("--no-refine", action="store_true",
                       help="do not narrow required directories down to their contents")
    check.add_argument("--no-alternatives", action="store_true",
                       help="skip the extra runs that look for alternative (OR) sources")
    check.add_argument("--skip-baseline", action="store_true",
                       help="do not first check that the command passes with all local state")
    check.add_argument("--baseline-in-place", action="store_true",
                       help="also run the command (not the setup) once in the original working tree")
    check.add_argument("--write-worktreeinclude", action="store_true",
                       help="append the suggested patterns to the repository's .worktreeinclude")
    check.add_argument("--fix", action="store_true",
                       help="after a confirmed result, stage the required files that belong in the repository and "
                            "list local ones in .worktreeinclude; never commits, deletes or stages secrets")
    for sp in (check, verify):
        sp.add_argument("command", nargs=argparse.REMAINDER,
                        help="command to run, after '--' (a single argument is run by the shell; default: the "
                             "project's usual test command, when there is only one)")

    lst = sub.add_parser("list", help="list candidate local state without running anything")
    _common(lst)
    lst.add_argument("--json", action="store_true", help="print the list as JSON")
    sub.add_parser("mcp", help="run the Model Context Protocol server on stdio")
    from .workflow import add_parsers
    add_parsers(sub, _seconds)
    from .codecli import add_parsers as add_code_parsers
    add_code_parsers(sub)
    return p


def _run_options(check: argparse.ArgumentParser) -> None:
    _common(check)
    check.add_argument("--setup", metavar="CMD",
                       help="command run in each checkout before the command (shell string)")
    check.add_argument("--cwd", metavar="DIR",
                       help="folder where the commands run, relative to the repository root (default: the folder you "
                            "are in, or the root with --repo)")
    check.add_argument("--sibling", metavar="NAME[=PATH]", action="append", default=[],
                       help="another repository the command reads at ../NAME: each checkout gets a clean checkout "
                            "of its HEAD there (PATH defaults to ../NAME; repeatable)")
    check.add_argument("--timeout", type=_seconds, default=600, help="seconds per run (default 600)")
    check.add_argument("--repeat", type=int, default=1,
                       help="run the command N times per experiment; it passes only if every run passes")
    check.add_argument("--layout", choices=["clone", "worktree"], default="clone",
                       help="checkout type for experiments: independent clone (default) or linked worktree")
    check.add_argument("--fresh-checkouts", action="store_true",
                       help="create a new checkout for every experiment instead of resetting one in place")
    check.add_argument("--allow-external-links", action="store_true",
                       help="recreate symlinks that point outside the repository")
    check.add_argument("--cache-dir", metavar="DIR",
                       help="reuse experiment results across runs (outside the repository)")
    check.add_argument("--keep-workdir", action="store_true", help="keep checkouts and logs for inspection")
    check.add_argument("--workdir", help="directory for checkouts (default: a new temp directory)")
    check.add_argument("--json", metavar="FILE", help="write a JSON report")
    check.add_argument("--markdown", metavar="FILE", help="write a Markdown report")
    check.add_argument("--html", metavar="FILE", help="write a self-contained HTML report")
    check.add_argument("--no-output", action="store_true", help="leave command output out of reports")
    check.add_argument("--quiet", action="store_true", help="no progress on stderr")


def _run_folder(args) -> str:
    """Where the commands run in a checkout: `--cwd`, else the folder of the
    repository from which the user launched us, as for any test command."""
    if not hasattr(args, "cwd"):
        return ""
    if args.cwd is None:
        return git(["rev-parse", "--show-prefix"], ".").strip("\n").rstrip("/") if args.repo == "." else ""
    try:
        parts = [p for p in args.cwd.replace(os.sep, "/").split("/") if p not in ("", ".")]
        if os.name == "nt" and any(":" in p for p in parts):  # another drive
            raise ValueError(args.cwd)
        return safe_rel("/".join(parts)) if parts and not os.path.isabs(args.cwd) else _root_only(args.cwd)
    except ValueError:
        raise UsageError(f"--cwd must be a folder inside the repository, relative to its root: {args.cwd}") from None


def _root_only(given: str) -> str:
    if os.path.isabs(given) or given.startswith("/"):
        raise ValueError(given)
    return ""


def options_from(args, command="") -> Options:
    only = set(getattr(args, "only", []) or [])
    return Options(
        command=command,
        setup=getattr(args, "setup", None),
        cwd=_run_folder(args),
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
        siblings=getattr(args, "sibling", []) or [],
        cache_dir=getattr(args, "cache_dir", None),
        diagnose=getattr(args, "action", "check") != "verify",
        log=None if getattr(args, "quiet", True) else (
            screen.Progress(sys.stderr, clean_text)
            if getattr(args, "action", "") in ("check", "verify") and screen.wanted(sys.stderr) else _progress),
    )


def _progress(message: str) -> None:
    # Same redaction as MCP progress: the home directory as ~, secret values hidden.
    stderr_logger(clean_text(message))


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return value


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # never die on a character the console cannot show
        except (AttributeError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(_quick_start(), end="", file=sys.stderr)
        return 4  # nothing was checked: never 0, which means parity
    if argv[0] == "--":
        argv.insert(0, "check")
    parser = _parser()
    known = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    if not argv[0].startswith("-") and argv[0] not in known:
        close = difflib.get_close_matches(argv[0], known, 1)
        print(f"cloneparity: unknown command `{argv[0]}`."
              + (f" Did you mean `{close[0]}`?" if close else "")
              + f" To check your own command: cloneparity -- {' '.join(argv)}", file=sys.stderr)
        return 4
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits 2, which here would mean "inconclusive"
        return 0 if exc.code in (0, None) else 4
    # `check -- $COMMAND` with an empty variable is a mistake, not a request to guess.
    args.guess = "--" not in argv
    # Under uvx, CloneParity's own environment is first on PATH; the checked
    # command must find the user's python, pytest, etc., not this one's.
    drop_tool_env_from_path()
    # A CI cancellation or `kill` ends the analysis like Ctrl+C: processes are
    # stopped and the work directory is removed. A signal that is already
    # ignored (nohup) stays ignored; the previous handlers are restored.
    saved = {}
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            if signal.getsignal(sig) in (signal.SIG_DFL, None):
                saved[sig] = signal.signal(sig, _interrupt)
        except (ValueError, OSError):  # not the main thread
            pass
    try:
        if args.action == "mcp":  # the server also stops its analyses on these signals
            from .mcp import serve
            return serve()
        return _run(args)
    finally:
        for sig, old in saved.items():
            try:
                signal.signal(sig, old if old is not None else signal.SIG_DFL)
            except (ValueError, OSError):
                pass


def _same_run(args, command: list[str]) -> str:
    """The options that choose what is run, then the command, ready to paste."""
    given = [part for name in ("repo", "cwd", "setup") if (value := getattr(args, name, None)) and (name, value) != ("repo", ".")
             for part in ("--" + name, value)]
    return " ".join(map(shell_text, [*given, "--", *command]))


def _run(args) -> int:
    try:
        if args.action in {"map", "search", "symbol", "ast", "context"}:
            from .codecli import run as run_code
            return run_code(args)
        if args.action in {"doctor", "compare", "gate", "verify-fix", "gui", "init", "run", "agents", "prove", "guardian", "guardian-hook", "verify-patch", "repair-missing", "battle", "assure", "hunt", "perf", "infer", "commit-gate", "coverage-plan"}:
            from .workflow import run
            return run(args)
        if args.action == "list":
            found = Analyzer(args.repo, options_from(args)).discover()
            if args.json:
                print(json.dumps({"candidates": [{"kind": c.kind, "path": c.path} for c in found.candidates],
                                  "withheld": found.withheld, "excluded": found.excluded,
                                  "skipped": found.skipped}, indent=2))
                return 0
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
        if not command and args.guess:
            guessed = _guess_command(args)
            command = [guessed] if isinstance(guessed, str) else guessed
        if not command:
            print("cloneparity: error: missing command, e.g. cloneparity check -- pytest", file=sys.stderr)
            return 4
        opts = options_from(args, command[0] if len(command) == 1 else command)
        try:
            result = Analyzer(args.repo, opts).analyze()
        finally:
            if isinstance(opts.log, screen.Progress):
                opts.log.close()
    except (GitError, UsageError) as exc:
        print(f"cloneparity: {exc}", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # never report an internal error as a verdict (exit 1 means broken)
        print(f"cloneparity: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 4

    output_lines = 0 if args.no_output else 8
    if screen.wanted(sys.stdout):
        print(screen.render(result, _same_run(args, command), sys.stdout, output_lines,
                            fixing=getattr(args, "fix", False), untouched=not opts.baseline_in_place))
    else:
        print("\n" + to_text(result, output_lines=output_lines))
    # A report that cannot be written must not exit 1, which means "broken".
    try:
        write_reports(result, args.json, args.markdown, args.html, include_output=not args.no_output)
        if getattr(args, "fix", False):
            if result.status == "broken" and result.confirmed and result.causes:
                root = Path(result.repo)
                elsewhere = "" if root.resolve() == Path.cwd().resolve() else str(root)
                # No `~` for the home folder here: these commands are to be pasted.
                print("\n" + redact(describe(apply_fixes(root, result.causes, opts.cwd),
                                             "cloneparity verify " + _same_run(args, command), elsewhere),
                                    secret_env_values()))
            elif result.status != "parity":
                print("cloneparity: --fix changed nothing: there is no confirmed list of required items",
                      file=sys.stderr)
        elif getattr(args, "write_worktreeinclude", False) and result.fixes.get("worktreeinclude"):
            if not result.confirmed:
                print("cloneparity: .worktreeinclude not written: the result is not confirmed", file=sys.stderr)
                return result.exit_code
            added = write_worktreeinclude(Path(result.repo), result.fixes["worktreeinclude"])
            print(f"{len(added)} pattern(s) added to {Path(result.repo) / '.worktreeinclude'}")
    except (OSError, UnicodeError) as exc:
        print(f"cloneparity: could not write the output: {exc}", file=sys.stderr)
        return 4
    return result.exit_code
