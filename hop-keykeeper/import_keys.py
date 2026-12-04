#!/usr/bin/env python3
"""Import harvested TokenHarbor keys as OpenCode credentials.

OpenCode V2 can switch a provider's API key in-process by activating a saved
credential. The bundled "opencode-multi-account" plugin then rotates on 429 with
a ~1s retry and no server reload, so chat never sees the old "location shut
down" interruption that a hop pool rewrite + reload caused.

This script only ADDS credentials (activate=False by default); it never reloads
anything. Run it whenever the harvest file has grown, then the plugin rotates
from the now-larger pool.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("OPENCODE_HOP_CONFIG", Path.home() / ".config" / "opencode"))
STATE_DIR = Path(os.environ.get("OPENCODE_STATE_DIR", Path.home() / ".local" / "state" / "opencode"))
HARVEST = Path(os.environ.get("HOP_HARVEST_KEYS", CONFIG_DIR / "tjk-hop-harvest" / "API-Keys-TokenHarbor.txt"))

HOP_EXE = os.environ.get("OPENCODE_HOP_BIN") or str(Path.home() / "bin" / "opencode-hop.exe")
if not Path(HOP_EXE).exists():
    HOP_EXE = "opencode-hop.exe"

KEY_RE = re.compile(r"thk_live_[A-Za-z0-9_-]+")
CREATIONFLAGS = 0x08000000 if os.name == "nt" else 0  # no console flash


def service_info() -> tuple[str, str | None]:
    url = os.environ.get("OPENCODE_HOP_URL", "")
    password = os.environ.get("OPENCODE_PASSWORD")
    try:
        data = json.loads((STATE_DIR / "service-hop.json").read_text(encoding="utf-8"))
        url = url or str(data.get("url") or "")
        password = password or data.get("password")
    except (OSError, ValueError):
        pass
    return url or "http://127.0.0.1:20672", password


def hop(*args: str, timeout: int = 45) -> subprocess.CompletedProcess:
    url, password = service_info()
    env = dict(os.environ)
    if password:
        env["OPENCODE_PASSWORD"] = password
    return subprocess.run(
        [HOP_EXE, "--server", url, *args],
        capture_output=True, text=True, timeout=timeout, env=env, creationflags=CREATIONFLAGS,
    )


def existing_keys() -> set[str]:
    out = hop("api", "get", "/api/credential")
    try:
        data = json.loads(out.stdout)
    except ValueError:
        return set()
    keys: set[str] = set()
    for entry in data.get("data", []):
        value = entry.get("value") or {}
        key = value.get("key")
        if isinstance(key, str):
            keys.add(key)
    return keys


def harvested_keys() -> list[str]:
    seen: set[str] = set()
    keys: list[str] = []
    try:
        text = HARVEST.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return keys
    for line in text.splitlines():
        match = KEY_RE.search(line)
        if match and match.group(0) not in seen:
            seen.add(match.group(0))
            keys.append(match.group(0))
    return keys


def main() -> int:
    limit = int(os.environ.get("HOP_IMPORT_LIMIT", "500"))
    activate = os.environ.get("HOP_IMPORT_ACTIVATE", "0") == "1"
    max_total = int(os.environ.get("HOP_IMPORT_MAX", "400"))
    have = existing_keys()
    if len(have) >= max_total:
        print(f"credentials={len(have)} >= max {max_total}; nothing to do")
        return 0
    keys = harvested_keys()
    room = max_total - len(have)
    todo = [k for k in keys if k not in have][: min(limit, room)]
    print(f"credentials={len(have)} harvested={len(keys)} new={len(todo)}")
    added = 0
    for key in todo:
        body = json.dumps({
            "integrationID": "tokenharbor",
            "label": "thk " + key[9:25],
            "value": {"type": "key", "key": key},
            "activate": activate,
        })
        res = hop("api", "post", "/api/credential", "--data", body)
        if '"id"' in (res.stdout or ""):
            added += 1
        else:
            print("  skip:", (res.stdout or res.stderr or "").strip()[:100])
    print(f"added={added}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
