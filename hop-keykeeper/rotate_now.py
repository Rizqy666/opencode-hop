#!/usr/bin/env python3
"""Rotate the opencode-hop chat key right now.

Usage:
    python rotate_now.py

Equivalent to `python hop_keykeeper.py --force-rotate`, but also prints the
key that is actually live afterwards.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hop_keykeeper as keeper  # noqa: E402


def main() -> int:
    sys.argv = [sys.argv[0], "--force-rotate"]
    rc = keeper.main()
    key = keeper.provider_key()
    print(f"Active provider key: {key or '(unavailable)'}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
