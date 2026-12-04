# opencode-hop helpers

Small utilities that run alongside [opencode-hop](https://github.com/Rizqy666/opencode-hop):

| Folder | What it does |
| --- | --- |
| `farm/` | Parallel TokenHarbor signup supervisor. Runs N workers, each bound to its own WARP HTTP proxy, kills any worker that hits the mailbox rate limit, and rotates the proxy instead of waiting. It pauses every worker while the TUI has been quiet for `HOP_IDLE_MS`, so an unused session burns no Chrome RAM. |
| `hop-keykeeper/` | Keeps the hop chat provider on a fresh TokenHarbor key: rotates before the free-tier quota runs out, and on a `provider.rate-limit` retry it swaps the key instead of letting the TUI wait ~1 hour. Its companion `import_keys.py` loads harvested keys as OpenCode **credentials**, so the bundled `opencode-multi-account` plugin can rotate them in-process with no server reload. |

Nothing here stores API keys, proxy credentials, or the hop service password. Everything is read from files the hop/farm already writes, or from env vars.

## Requirements

- Windows (the supervisor uses `taskkill`, PowerShell launchers assume Windows)
- Node.js 22+ (needs `--use-env-proxy`)
- Python 3.10+
- A working `opencode-hop` install, `wireproxy` configs, and per-proxy `.conf` files

## farm

Copies of `supervisor.mjs`, `mail_route.cjs`, `start.ps1`, `stop.ps1`.

```
farm> .\start.ps1     # idempotent: exits if a supervisor is already running
farm> .\stop.ps1      # kills the supervisor tree only, never the service-managed worker
```

`supervisor.mjs` env vars (all optional):

| Var | Default | Meaning |
| --- | --- | --- |
| `HOP_PAR_DIR` | `~/.config/opencode/tjk-hop-harvest-par` | working dir: logs, per-slot `TH_HOME` |
| `HOP_SHARE_DIR` | `~/.local/share/opencode/tjk-hop-warp-par` | dir holding `proxy-<port>.conf` |
| `HOP_OUT` | `~/.config/opencode/tjk-hop-harvest` | where harvested keys are written (`OUT`) |
| `HOP_WORKER_SCRIPT` | `~/.opencode-registrar/run_headless.js` | canonical signup worker |
| `HOP_WIREPROXY` | `~/.opencode-registrar/wireproxy.exe` | wireproxy binary |
| `HOP_MAIL_HOOK` | `./mail_route.cjs` | preload hook path |
| `HOP_PORTS` | `52001-52019` | proxy ports, ranges and comma lists allowed |
| `HOP_SLOTS` | `3` | parallel workers |
| `HOP_IDLE_MS` | `600000` | stop workers while the TUI has been quiet this long; the keeper writes the heartbeat to `activity.ts` in `HOP_PAR_DIR` |
| `HOP_WORKER_ARGS` | `--provider tokenharbor --bulk 991 --now` | worker CLI args |
| `HOP_LIMIT_COOLDOWN_MS` | `240000` | cool a port this long after a mailbox 429 |
| `TH_MAIL_RES_PROXY` | *(empty)* | optional residential proxy used only for mailbox creation |

`mail_route.cjs` is a Node preload hook: with `NODE_OPTIONS="--use-env-proxy --require mail_route.cjs"` it intercepts **only** the voltmail mailbox-create request and sends it through `TH_MAIL_RES_PROXY`. Every other fetch keeps using the env proxy, so residential quota is not burned on verification polling.

## hop-keykeeper

```
python hop_keykeeper.py                # normal tick, safe to run every minute
python hop_keykeeper.py --force-rotate # rotate now
```

Manual, instant rotation (no waiting for the scheduler):

```
python rotate_now.py      # or just double-click rotate_now.cmd on Windows
```

It rewrites the pool with the newest harvested key, reloads hop, waits for the
provider to report the new key, and prints the active key.

**Prefer the credential path.** `import_keys.py` registers every harvested key
that is not yet a saved OpenCode credential for the provider. The bundled
`opencode-multi-account` plugin then switches the active credential on a 429
(~1s retry, **no `reload`**), so the chat is never cancelled by a hop restart.

```
python import_keys.py            # add newly harvested keys as credentials
                                 # env: HOP_IMPORT_MAX (default 400),
                                 #      HOP_IMPORT_ACTIVATE=1 to switch now
```

Windows hidden launchers (no console flash) for Task Scheduler:
`run_hidden.vbs` (keeper tick) and `import_hidden.vbs` (importer) run their
Python script under `pythonw.exe` via `wscript.exe`.

Task Scheduler example:

```
schtasks /create /tn "opencode-hop-keykeeper" ^
  /tr "\"C:\Path\To\python.exe\" \"C:\Path\To\hop_keykeeper.py\"" ^
  /sc minute /mo 1 /f
```

What a tick does:

1. reads the provider key from `GET /api/provider` (service URL/password from `service-hop.json`),
2. adopts the key into `hop_keykeeper_state.json` on first run,
3. looks for **fresh** `provider.rate-limit` retries in the hop DB:
   - fresh → cooldown that key, rotate to the newest harvested key, interrupt stuck sessions,
   - stale (>10 min) → only interrupt the stuck session, do not burn the healthy key,
4. otherwise rotates proactively after `HOP_USAGE_LIMIT` assistant messages on the current key.

Env vars:

| Var | Default |
| --- | --- |
| `OPENCODE_HOP_BIN` | `~/bin/opencode-hop.exe`, else `opencode-hop` on `PATH` |
| `OPENCODE_HOP_CONFIG` | `~/.config/opencode` |
| `OPENCODE_SHARE_DIR` | `~/.local/share/opencode` |
| `OPENCODE_STATE_DIR` | `~/.local/state/opencode` |
| `HOP_POOL_FILE` | `<config>/tjk-hop-pool.txt` |
| `HOP_HARVEST_KEYS` | `<config>/tjk-hop-harvest/API-Keys-TokenHarbor.txt` |
| `HOP_DB` | `<share>/opencode-hop.db` |
| `HOP_USAGE_LIMIT` | `3` |
| `HOP_ACTIVITY_FILE` | `<config>/tjk-hop-harvest-par/activity.ts` |
| `HOP_ROTATE_AWAY_COOLDOWN_MS` | `600000` |
| `HOP_KEEPER_INTERRUPT` | `1` (set `0` to never interrupt a stuck session) |
| `HOP_KEEPER_STATE` / `HOP_KEEPER_LOG` | next to the script |

## How rotation works

- The hop service reads the provider key from the **first** `thk` line of the pool file.
- A limited key goes into a cooldown map until its `retryAfter` time, so it is never picked again while limited.
- The next key is the **newest** harvested key (bottom of the harvest file), not the next line of the pool.
- After rewriting the pool, the keeper calls `opencode-hop reload` and waits up to ~30 s for `/api/provider` to report the new key. Hop can briefly return no/old provider data while settling, so a short check would falsely report failure.
- If verification is still pending, the new key is left in the pool and marked `pendingKey`; the next tick rechecks it instead of reverting to a possibly rate-limited key.
- If no fresh key exists yet, it does nothing and waits for the farm to produce more.

## Notes

- The keeper only reads the hop DB (`mode=ro`) and only writes the pool file, its own state, and the log.
- Interrupting a session stops the pending retry; the conversation is kept.
- Don't commit `hop_keykeeper_state.json`, logs, or harvest key files (see `.gitignore`).
