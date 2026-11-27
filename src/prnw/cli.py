"""Command line entry point: python -m prnw {run, kill, verify}. Only `verify` exists so far."""
import argparse
import sys

from .verify import verify_file

EXIT_USAGE = 64


def _verify(args) -> int:
    verdict = verify_file(args.trace)
    print(verdict.line())
    return 0 if verdict.ok else 1


def _not_built(name):
    def run(_args) -> int:
        print("NOT_IMPLEMENTED: `%s` is not built yet." % name, file=sys.stderr)
        return EXIT_USAGE
    return run


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prnw", description="PR Night-Watchman")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="verify one PR fixture")
    run.add_argument("--pr", required=True)
    run.add_argument("--policy", required=True)
    run.add_argument("--out", required=True)
    run.set_defaults(func=_not_built("run"))

    kill = sub.add_parser("kill", help="cancel a run in flight")
    kill.add_argument("--out", required=True)
    kill.add_argument("run_id")
    kill.set_defaults(func=_not_built("kill"))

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
