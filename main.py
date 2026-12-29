"""Entrypoint for the Zynth Crypto Momentum sandbox run.

The make.fun sandbox executes this file with no network access and no
secrets. Its only job is to hand the bind receipt over to the grader: it
reads PREDICTED.json out of the bot directory and places an identical copy
into the output directory, then checks that the copy is readable JSON so a
truncated or corrupted receipt fails loudly instead of silently.

Configuration comes from the environment:
  MAKEFUN_BOT_DIR     directory holding PREDICTED.json (default: /bot)
  MAKEFUN_OUTPUT_DIR  directory receiving the copy (default: /output)

Exit code 0 means the receipt was copied and validated; 1 means something
went wrong (missing source, unreadable file, invalid JSON, or a failed
write), with the reason printed to stderr.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys

RECEIPT_NAME = "PREDICTED.json"


def _directories() -> tuple[Path, Path]:
    """Return (bot directory, output directory) from the environment."""
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    return bot_dir, output_dir


def _copy_receipt(source: Path, target: Path) -> None:
    """Copy the receipt and confirm the copy parses as JSON.

    Raises OSError on any filesystem failure and ValueError when the
    copied file is not valid JSON.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    with target.open("r", encoding="utf-8") as handle:
        json.load(handle)
    print(f"Copied {source} -> {target} (valid JSON)")


def main() -> int:
    bot_dir, output_dir = _directories()
    source = bot_dir / RECEIPT_NAME
    target = output_dir / RECEIPT_NAME
    try:
        _copy_receipt(source, target)
    except OSError as exc:
        print(f"Could not copy {RECEIPT_NAME} from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Copied {RECEIPT_NAME} is not valid JSON: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
