"""Command line entry point: python -m prnw {run, kill, verify}."""
import argparse

from .kill import execute_kill
from .supervisor import run_pr
from .verify import verify_file

EXIT_USAGE = 64


def _run(args) -> int:
    return run_pr(args.pr, args.policy, args.out)


def _kill(args) -> int:
    rc, msg = execute_kill(args.out, args.run_id)
    print(msg, flush=True)
    return rc


def _verify(args) -> int:
    verdict = verify_file(args.trace)
    print(verdict.line())
    return 0 if verdict.ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prnw", description="PR Night-Watchman")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="verify one PR fixture")
    run.add_argument("--pr", required=True)
    run.add_argument("--policy", required=True)
    run.add_argument("--out", required=True)
    run.set_defaults(func=_run)

    kill = sub.add_parser("kill", help="cancel a run in flight")
    kill.add_argument("--out", required=True)
    kill.add_argument("run_id")
    kill.set_defaults(func=_kill)

    verify = sub.add_parser("verify", help="check a trace file offline")
    verify.add_argument("trace")
    verify.set_defaults(func=_verify)
    return parser


def main(argv=None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code not in (0, None) else 0
    return args.func(args)
