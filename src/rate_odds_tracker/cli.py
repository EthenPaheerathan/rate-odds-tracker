"""Command-line entry point."""

from __future__ import annotations

import argparse

from rate_odds_tracker import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rate-odds-tracker", description="Rate odds tracker")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    build_parser().parse_args(argv)
    print("rate-odds-tracker: nothing to do yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
