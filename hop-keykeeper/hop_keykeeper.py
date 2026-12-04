#!/usr/bin/env python3
"""Keep the opencode-hop chat provider on a fresh TokenHarbor key.

The hop service resolves its provider apiKey from the first `thk` line of the
pool file. A key that runs out of free-tier quota makes the TUI sit on a
~1 hour retry, so this keeper:

  * rotates to a freshly harvested key before the current one burns out,
  * on a provider.rate-limit retry, rotates and interrupts the stuck session,
  * records cooldowns so a limited key is never picked again.

Run it from Task Scheduler every couple of minutes.

Configuration is env-driven; sensible defaults match a default opencode-hop
install on Windows. Nothing secret is stored in this file: the service URL and
password are read from `service-hop.json`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("OPENCODE_HOP_CONFIG", HOME / ".config" / "opencode"))
SHARE_DIR = Path(os.environ.get("OPENCODE_SHARE_DIR", HOME / ".local" / "share" / "opencode"))
STATE_DIR = Path(os.environ.get("OPENCODE_STATE_DIR", HOME / ".local" / "state" / "opencode"))

POOL = Path(os.environ.get("HOP_POOL_FILE", CONFIG_DIR / "tjk-hop-pool.txt"))
HARVEST = Path(
    os.environ.get("HOP_HARVEST_KEYS", CONFIG_DIR / "tjk-hop-harvest" / "API-Keys-TokenHarbor.txt")
)
DB = Path(os.environ.get("HOP_DB", SHARE_DIR / "opencode-hop.db"))
# Newest assistant-message time, written here so the parallel harvester can
# pause itself whenever the TUI has been quiet for a while (no RAM burned idle).
ACTIVITY = Path(
    os.environ.get("HOP_ACTIVITY_FILE", CONFIG_DIR / "tjk-hop-harvest-par" / "activity.ts")
)
STATE = Path(os.environ.get("HOP_KEEPER_STATE", Path(__file__).with_name("hop_keykeeper_state.json")))
LOG = Path(os.environ.get("HOP_KEEPER_LOG", Path(__file__).with_name("hop_keykeeper.log")))

USAGE_LIMIT = int(os.environ.get("HOP_USAGE_LIMIT", "3"))  # rotate early, before quota runs out
RATE_WINDOW_MS = int(os.environ.get("HOP_RATE_WINDOW_MS", str(30 * 60_000)))
STALE_RETRY_MS = int(os.environ.get("HOP_STALE_RETRY_MS", str(10 * 60_000)))
# After a usage-triggered rotation, keep the outgoing key out of the picker for
# a while so it spreads across the whole fresh pool instead of ping-ponging
# between the same two newest keys (which burns them out fast -> 429s).
ROTATE_AWAY_COOLDOWN_MS = int(os.environ.get("HOP_ROTATE_AWAY_COOLDOWN_MS", str(10 * 60_000)))
# HOP_KEEPER_INTERRUPT=0 makes the keeper rotate the key but never interrupt a
# session that is waiting out a rate-limit retry. The running turn is then left
# to OpenCode's own retry instead of being cancelled mid-answer.
INTERRUPT_ON_LIMIT = os.environ.get("HOP_KEEPER_INTERRUPT", "1").strip() != "0"
KEY_RE = re.compile(r"thk_live_[A-Za-z0-9_-]+")


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE)


def service_info() -> tuple[str, str | None]:
    """URL/password of the running hop service, from service-hop.json when present."""
    url = os.environ.get("OPENCODE_HOP_URL", "")
    password = os.environ.get("OPENCODE_PASSWORD")
    candidate = STATE_DIR / "service-hop.json"
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
        url = url or str(data.get("url") or "")
        password = password or data.get("password")
    except (OSError, ValueError):
        pass
    return url or "http://127.0.0.1:20672", password


def find_hop_exe() -> str:
    override = os.environ.get("OPENCODE_HOP_BIN")
    if override:
        return override
    for name in ("opencode-hop.exe", "opencode-hop"):
        local = HOME / "bin" / name
        if local.exists():
            return str(local)
    found = shutil.which("opencode-hop")
    return found or "opencode-hop"


HOP_EXE = find_hop_exe()


def run_hop(*args: str, timeout: int = 45) -> subprocess.CompletedProcess:
    url, password = service_info()
    env = dict(os.environ)
    if password:
        env["OPENCODE_PASSWORD"] = password
    # CREATE_NO_WINDOW (0x08000000) stops the console helper `opencode-hop.exe`
    # from flashing a window when this keeper runs with no console of its own.
    creationflags = 0x08000000 if os.name == "nt" else 0
    return subprocess.run(
        [HOP_EXE, "--server", url, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        creationflags=creationflags,
    )


def provider_key() -> str | None:
    try:
        proc = run_hop("api", "get", "/api/provider")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"provider query failed: {exc}")
        return None
    if proc.returncode != 0:
        # service may be mid-restart
        return None
    try:
        payload = json.loads(proc.stdout)
        for item in payload.get("data", []):
            if item.get("id") == "tokenharbor":
                key = (item.get("settings") or {}).get("apiKey")
                if key:
                    match = KEY_RE.search(key)
                    return match.group(0) if match else key
    except (ValueError, AttributeError):
        log("provider response was not JSON")
    return None


def harvested_keys() -> list[str]:
    seen: set[str] = set()
    keys: list[str] = []
    try:
        for line in HARVEST.read_text(encoding="utf-8", errors="replace").splitlines():
            match = KEY_RE.search(line)
            if match and match.group(0) not in seen:
                seen.add(match.group(0))
                keys.append(match.group(0))
    except OSError:
        pass
    return keys


def pick_candidate(current: str | None, cooldown: dict) -> str | None:
    now = int(time.time() * 1000)
    for key in reversed(harvested_keys()):  # newest harvest first
        if key == current:
            continue
        if cooldown.get(key, 0) > now:
            continue
        return key
    return None


def pool_first_thk() -> str | None:
    try:
        for line in POOL.read_text(encoding="utf-8", errors="replace").splitlines():
            match = KEY_RE.search(line)
            if match:
                return match.group(0)
    except OSError:
        pass
    return None


def write_pool_first(key: str) -> bool:
    try:
        lines = POOL.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    kept = []
    for line in lines:
        match = KEY_RE.search(line)
        if match and match.group(0) == key:
            continue
        kept.append(line)
    kept.insert(0, f"thk {key}")
    tmp = POOL.with_suffix(".tmp")
    tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
    for _ in range(5):
        try:
            os.replace(tmp, POOL)
            return True
        except OSError:
            time.sleep(0.5)
    log("could not replace pool file (busy)")
    return False


def reload_and_verify(key: str, attempts: int = 15, delay: float = 2.0) -> bool:
    """Reload hop, then wait for /api/provider to actually report the new key.

    The provider endpoint can briefly return nothing/old data while hop settles
    after a reload, so a short check would wrongly report a failed rotation.
    """
    try:
        run_hop("reload", timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"reload failed: {exc}")
        return False
    for _ in range(attempts):
        time.sleep(delay)
        if provider_key() == key:
            return True
    return False


def rotate(current: str | None, state: dict) -> str | None:
    candidate = pick_candidate(current, state.get("cooldown", {}))
    if not candidate:
        log("rotation skipped: no fresh harvested key available")
        return None
    if not write_pool_first(candidate):
        return None
    if reload_and_verify(candidate):
        now = int(time.time() * 1000)
        state["key"] = candidate
        state["rotatedAt"] = now
        state["usageAtRotation"] = 0
        # Do not let the picker bounce straight back to the key we just left.
        # max() keeps any longer rate-limit cooldown already recorded for it.
        if current:
            cooldown = state.setdefault("cooldown", {})
            cooldown[current] = max(cooldown.get(current, 0), now + ROTATE_AWAY_COOLDOWN_MS)
        log(f"rotated provider key -> {candidate[:20]}...")
        return candidate
    # Do NOT restore the (possibly rate-limited) key here. The new key is
    # already in the pool; leave it pending and verify on the next tick.
    state["pendingKey"] = candidate
    log(f"rotation to {candidate[:20]}... written to pool, verification pending")
    return None


def write_activity() -> None:
    """Publish the newest assistant-message time for the harvest supervisor.

    The supervisor stops all workers (and their Chrome trees) once this stamp is
    older than its idle window, so an unused TUI costs no background RAM.
    """
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "select max(time_created) from session_message where type='assistant'"
            ).fetchone()
            ts = int(row[0] or 0)
        finally:
            con.close()
    except sqlite3.Error:
        return
    if ts <= 0:
        return
    try:
        ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
        tmp = ACTIVITY.with_suffix(".tmp")
        tmp.write_text(str(ts), encoding="utf-8")
        os.replace(tmp, ACTIVITY)
    except OSError:
        pass


def usage_since(rotated_at: int) -> int:
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "select count(*) from session_message "
                "where type='assistant' and time_created > ? "
                "and data like '%\"providerID\":\"tokenharbor\"%'",
                (rotated_at,),
            ).fetchone()
            return int(row[0]) if row else 0
        finally:
            con.close()
    except sqlite3.Error:
        return 0


def pending_rate_limits(since_ms: int) -> list[tuple[str, str, int, int]]:
    """Return (session_id, message_id, retry_at, created_at) for new 429 retries."""
    now = int(time.time() * 1000)
    found: list[tuple[str, str, int, int]] = []
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute(
                "select id, session_id, data, time_created from session_message "
                "where type='assistant' and time_created > ? "
                "and data like '%provider.rate-limit%'",
                (since_ms,),
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return found
    for msg_id, session_id, data, created in rows:
        try:
            retry = (json.loads(data) or {}).get("retry") or {}
        except ValueError:
            continue
        if (retry.get("error") or {}).get("type") != "provider.rate-limit":
            continue
        at = int(retry.get("at") or 0)
        if at > now:
            found.append((session_id, msg_id, at, int(created or 0)))
    return found


def session_busy(session_id: str) -> bool:
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "select time_busy, time_idle from session_v2 where id=?",
                (session_id,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return False
    if not row:
        return False
    busy, idle = row
    return bool(busy) and (not idle or busy > idle)


def interrupt(session_id: str) -> None:
    try:
        proc = run_hop("api", "post", f"/api/session/{session_id}/interrupt", timeout=30)
        if proc.returncode == 0:
            log(f"interrupted stuck session {session_id}")
        else:
            log(f"interrupt failed for {session_id}: {proc.stderr.strip()[:120]}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"interrupt error: {exc}")


def main() -> int:
    force = "--force-rotate" in sys.argv
    write_activity()
    state = load_state()
    now = int(time.time() * 1000)
    since = int(state.get("lastCheck") or (now - RATE_WINDOW_MS))

    current = provider_key()
    if not current:
        log("provider key unavailable; service down?")
        return 0

    # A rotation may have landed in the pool but not yet shown up in the
    # provider endpoint. Finish that first, before considering another one.
    pending = state.get("pendingKey")
    if pending:
        if current == pending:
            del state["pendingKey"]
            state["key"] = pending
            state["rotatedAt"] = now
            state["usageAtRotation"] = 0
            log(f"pending rotation verified -> {pending[:20]}...")
        else:
            log(f"rechecking pending rotation -> {pending[:20]}...")
            if pool_first_thk() != pending:
                write_pool_first(pending)
            if reload_and_verify(pending):
                del state["pendingKey"]
                state["key"] = pending
                state["rotatedAt"] = now
                state["usageAtRotation"] = 0
                log(f"pending rotation now visible -> {pending[:20]}...")
                current = pending
            else:
                log("pending rotation not visible yet; retrying next tick")
                state["lastCheck"] = now
                save_state(state)
                return 0

    adopted = False
    if state.get("key") != current:
        state["key"] = current
        state["rotatedAt"] = now
        state["usageAtRotation"] = 0
        adopted = True
        log(f"adopted current provider key {current[:20]}...")

    cooldown = state.setdefault("cooldown", {})
    state["cooldown"] = {k: v for k, v in cooldown.items() if v > now}
    cooldown = state["cooldown"]

    limits = pending_rate_limits(since)
    # Retries older than a few minutes are leftovers from an already-rotated key;
    # clear them, but do not burn the current (healthy) key for them.
    fresh = [item for item in limits if now - item[3] <= STALE_RETRY_MS]
    stale = [item for item in limits if now - item[3] > STALE_RETRY_MS]
    for session_id, _msg_id, _retry_at, _created in stale:
        if session_busy(session_id):
            if INTERRUPT_ON_LIMIT:
                log(f"clearing stale stuck session {session_id}")
                interrupt(session_id)
            else:
                log(f"leaving stale retry session {session_id} to OpenCode (interrupt disabled)")
    if fresh:
        for _session_id, _msg_id, retry_at, _created in fresh:
            cooldown[current] = max(cooldown.get(current, 0), retry_at)
        log(f"rate limit detected on {current[:20]}... ({len(fresh)} fresh retry)")

    reason = ""
    if fresh:
        reason = "rate limit"
    elif force:
        reason = "forced"
    else:
        used = usage_since(int(state.get("rotatedAt") or now))
        state["usageAtRotation"] = used
        if used >= USAGE_LIMIT:
            reason = f"usage {used} >= {USAGE_LIMIT}"

    if reason:
        new_key = rotate(current, state)
        if new_key and INTERRUPT_ON_LIMIT:
            # clear pending retries now that a fresh key is live
            for session_id, _msg_id, _retry_at, _created in fresh:
                if session_busy(session_id):
                    interrupt(session_id)
    elif adopted:
        log(f"no rotation needed (usage {state.get('usageAtRotation', 0)})")

    state["lastCheck"] = now
    save_state(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
