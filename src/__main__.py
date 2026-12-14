"""Command line entry point."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, init_config, load


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="applyemall", description=__doc__)
    ap.add_argument("--config", type=Path, help="config file (default: ~/.applyemall.toml)")
    ap.add_argument("--dry-run", action="store_true",
                    help="do not change patchwork, send mail or push upstream")
    ap.add_argument("--init-config", type=Path, metavar="PATH",
                    help="write an example config to PATH and exit")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)
    if args.init_config:
        try:
            p = init_config(args.init_config)
        except ConfigError as e:
            print(f"applyemall: {e}", file=sys.stderr)
            return 2
        print(f"wrote {p}; edit it, then run: applyemall --config {p}")
        return 0
    try:
        cfg = load(args.config, dry_run=args.dry_run or None)
    except ConfigError as e:
        print(f"applyemall: {e}", file=sys.stderr)
        return 2
    from .ui.app import ApplyEmAllApp
    ApplyEmAllApp(cfg).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
