#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

from text_prose import InputError, Sample, VoiceArgs

logger = logging.getLogger(__name__)

REGISTER_NAME_RE = re.compile(r"[a-z][a-z0-9-]*")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="text_checks.py", description="Deterministic checks for prose rewrites"
    )
    commands = result.add_subparsers(dest="command", required=True)
    facts = commands.add_parser("facts", help="inventory fact units, or diff them against OUTPUT")
    facts.add_argument("input", type=Path)
    facts.add_argument("output", type=Path, nargs="?")
    facts.add_argument("--out", type=Path)
    scan = commands.add_parser("scan", help="find pattern tells and measure rhythm and style")
    scan.add_argument("file", type=Path)
    scan.add_argument("--out", type=Path, required=True)
    scan.add_argument("--patterns", type=Path, action="append", default=[])
    scan.add_argument("--baseline", type=Path)
    scan.add_argument("--profile", type=Path)
    scan.add_argument("--register")
    copy = commands.add_parser("copy", help="find runs copied from voice exemplars")
    copy.add_argument("output", type=Path)
    copy.add_argument("--against", type=Path, nargs="+", required=True)
    copy.add_argument("--input", type=Path)
    profile = commands.add_parser("profile", help="measure writing samples per register")
    profile.add_argument(
        "--sample", action="extend", nargs="+", required=True, metavar="REGISTER=PATH"
    )
    profile.add_argument("--out", type=Path, required=True)
    return result


def parse_sample(spec: str) -> Sample:
    register, separator, path = spec.partition("=")
    if not separator or not path:
        raise InputError(f"bad --sample '{spec}' (expected REGISTER=PATH)")
    if not REGISTER_NAME_RE.fullmatch(register):
        raise InputError(f"bad register name '{register}'")
    return Sample(register, Path(path))


def voice_args(args: argparse.Namespace) -> VoiceArgs | None:
    if args.profile is None:
        if args.register is not None:
            raise InputError("--register needs --profile")
        return None
    return VoiceArgs(args.profile, args.register)


def dispatch(args: argparse.Namespace) -> int:
    # Subcommand modules load on demand, so `facts` never compiles the pattern table.
    if args.command == "facts":
        import text_facts

        return text_facts.run(args.input, args.output, args.out)
    if args.command == "scan":
        voice = voice_args(args)
        import text_scan

        return text_scan.run(args.file, args.patterns, args.baseline, args.out, voice)
    if args.command == "copy":
        import text_voice

        return text_voice.run_copy(args.output, args.against, args.input)
    samples = [parse_sample(spec) for spec in args.sample]
    import text_voice

    return text_voice.run_profile(samples, args.out)


def main() -> int:
    logging.basicConfig(format="text_checks.py: %(message)s", level=logging.WARNING)
    args = parser().parse_args()
    logger.debug("running %s", args.command)
    try:
        return dispatch(args)
    except InputError as error:
        logger.error("%s", error)
        return 2
    # Exit 1 means a check found problems, so environment and input-depth failures exit 2 too.
    except (OSError, RecursionError) as error:
        logger.error("%s", error)
        return 2
    # A crash must not exit 1 with no finding lines, which callers read as a clean check.
    except Exception:
        logger.exception("unexpected error")
        return 2


if __name__ == "__main__":
    sys.exit(main())
