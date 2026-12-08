import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from . import __version__
from .core import inspect


def port_number(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("port must be an integer from 1 to 65535")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="setup-doctor", description="Find common reasons a local repo will not start.")
    parser.add_argument("project", nargs="?", default=".", help="Repository directory (default: current directory).")
    parser.add_argument("--port", action="append", type=port_number, default=[], help="Check a localhost TCP port; repeat to check several.")
    parser.add_argument("--json", action="store_true", help="Print a structured report.")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as blockers.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    try:
        root = Path(args.project).resolve(strict=True)
    except (OSError, RuntimeError):
        return usage_error("Project directory is not accessible.", args.json)
    if not root.is_dir():
        return usage_error("Project path is not a directory.", args.json)
    if len(args.port) > 20:
        return usage_error("Supply up to 20 explicit ports.", args.json)
    results = inspect(root, args.port)
    counts = {k: sum(r.status == k for r in results) for k in ("pass", "warn", "fail", "info")}
    code = int(bool(counts["fail"] or (args.strict and counts["warn"])))
    if args.json:
        print(json.dumps({"schema_version": 1, "summary": counts, "exit_code": code,
                          "findings": [asdict(r) for r in results]}, indent=2))
    else:
        print("SETUP DOCTOR / repository preflight\n")
        for finding in results:
            print(f"  [{finding.status.upper():4}] {finding.message}")
            if finding.next_step and finding.status != "pass":
                print(f"         {finding.next_step}")
        print(f"\n{counts['pass']} passed  |  {counts['warn']} warning(s)  |  {counts['fail']} blocker(s)")
    return code


def usage_error(message: str, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"schema_version": 1, "error": message, "exit_code": 2}))
    else:
        print(f"setup-doctor: {message}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
