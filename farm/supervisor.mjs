import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { spawn, execSync } from 'node:child_process';

const HOME = os.homedir();
const PAR = process.env.HOP_PAR_DIR || path.join(HOME, '.config', 'opencode', 'tjk-hop-harvest-par');
const SHARE = process.env.HOP_SHARE_DIR || path.join(HOME, '.local', 'share', 'opencode', 'tjk-hop-warp-par');
const OUT = process.env.HOP_OUT || path.join(HOME, '.config', 'opencode', 'tjk-hop-harvest');
const SCRIPT = process.env.HOP_WORKER_SCRIPT || path.join(HOME, '.opencode-registrar', 'run_headless.js');
const NODE = process.env.HOP_NODE || process.execPath;
const WIREPROXY = process.env.HOP_WIREPROXY || path.join(HOME, '.opencode-registrar', 'wireproxy.exe');
const MAIL_HOOK = process.env.HOP_MAIL_HOOK || path.join(PAR, 'mail_route.cjs');
const RES_PROXY = process.env.TH_MAIL_RES_PROXY || ''; // optional http://user:pass@host:port
const PORTS = parsePorts(process.env.HOP_PORTS || '52001-52019');
const SLOTS = Number(process.env.HOP_SLOTS || 3);
const WORKER_ARGS = (process.env.HOP_WORKER_ARGS || '--provider tokenharbor --bulk 991 --now')
  .split(/\s+/)
  .filter(Boolean);
const LIMIT_COOLDOWN_MS = Number(process.env.HOP_LIMIT_COOLDOWN_MS || 240000);
const DEAD_PROXY_COOLDOWN_MS = Number(process.env.HOP_DEAD_PROXY_COOLDOWN_MS || 60000);
const SUP_LOG = path.join(PAR, 'supervisor.log');

// Pause all harvesting (and its Chrome trees) while the TUI is quiet. The
// keykeeper writes ACTIVITY with the newest assistant-message time; a missing
// or unreadable file means "assume active", so a fresh install still harvests.
const ACTIVITY = path.join(PAR, 'activity.ts');
const IDLE_MS = Number(process.env.HOP_IDLE_MS || 10 * 60_000);
let idle = false;
function userActive() {
  try {
    const ts = Number(fs.readFileSync(ACTIVITY, 'utf8').trim());
    if (!ts) return true;
    return Date.now() - ts < IDLE_MS;
  } catch { return true; }
}

function parsePorts(spec) {
  const out = [];
  for (const part of spec.split(',')) {
    const m = part.trim().match(/^(\d+)\s*-\s*(\d+)$/);
    if (m) {
      for (let p = Number(m[1]); p <= Number(m[2]); p++) out.push(p);
    } else if (/^\d+$/.test(part.trim())) {
      out.push(Number(part.trim()));
    }
  }
  return out;
}

if (!PORTS.length) {
  console.error('HOP_PORTS produced no ports; aborting');
  process.exit(1);
}

fs.mkdirSync(PAR, { recursive: true });
const log = (...a) => {
  const line = `[${new Date().toISOString()}] ` + a.join(' ');
  try { fs.appendFileSync(SUP_LOG, line + '\n'); } catch {}
  console.log(line);
};

const cooldown = new Map(); // port -> timestamp
const slots = [];
for (let i = 0; i < SLOTS; i++) {
  slots.push({ i, proc: null, port: null, attempt: 0, offset: 0, out: null, err: null, busy: false, gotInbox: false });
}

function portAlive(port) {
  return new Promise((res) => {
    const s = net.connect(port, '127.0.0.1');
    let done = false;
    const fin = (v) => { if (done) return; done = true; try { s.destroy(); } catch {} res(v); };
    s.on('connect', () => fin(true));
    s.on('error', () => fin(false));
    s.setTimeout(1000, () => fin(false));
  });
}

async function ensureProxy(port) {
  if (await portAlive(port)) return true;
  const conf = path.join(SHARE, 'proxy-' + port + '.conf');
  if (!fs.existsSync(conf)) return false;
  try {
    const p = spawn(WIREPROXY, ['-c', conf, '-s'], { detached: true, stdio: 'ignore' });
    p.unref();
  } catch {}
  for (let k = 0; k < 8; k++) {
    await new Promise((r) => setTimeout(r, 800));
    if (await portAlive(port)) return true;
  }
  return false;
}

// Reserve-port-aware picker: uses slot.port immediately (slots reserve before await).
function pickPort() {
  const now = Date.now();
  const used = new Set(slots.filter((s) => s.port).map((s) => s.port));
  const free = PORTS.filter((p) => !used.has(p) && (cooldown.get(p) || 0) <= now);
  if (!free.length) return null;
  free.sort((a, b) => (cooldown.get(a) || 0) - (cooldown.get(b) || 0));
  return free[0];
}

function killTree(pid) {
  try { execSync(`taskkill /PID ${pid} /T /F`, { stdio: 'ignore' }); } catch {}
}

function closeFd(slot) {
  for (const k of ['out', 'err']) {
    if (slot[k]) { try { slot[k].close(); } catch {} slot[k] = null; }
  }
}

function stopSlot(slot, reason, coolMs) {
  if (slot.proc) {
    log(`slot${slot.i}: stop pid ${slot.proc.pid} (${reason})`);
    killTree(slot.proc.pid);
    slot.proc = null;
  }
  closeFd(slot);
  if (slot.port) {
    const cool = coolMs != null ? coolMs : slot.gotInbox ? LIMIT_COOLDOWN_MS : 15000;
    cooldown.set(slot.port, Date.now() + cool);
  }
  slot.port = null;
  slot.offset = 0;
  slot.busy = false;
  slot.gotInbox = false;
}

async function startSlot(slot) {
  if (slot.proc || slot.busy) return;
  const port = pickPort();
  if (!port) return;
  slot.busy = true;
  slot.port = port;            // reserve immediately so other slots don't grab it
  slot.gotInbox = false;
  const ok = await ensureProxy(port);
  if (!ok) {
    cooldown.set(port, Date.now() + DEAD_PROXY_COOLDOWN_MS);
    slot.port = null;
    slot.busy = false;
    return;
  }
  slot.attempt++;
  const outFile = path.join(PAR, `w${slot.i}-a${slot.attempt}.out.log`);
  const errFile = path.join(PAR, `w${slot.i}-a${slot.attempt}.err.log`);
  slot.out = fs.openSync(outFile, 'w');
  slot.err = fs.openSync(errFile, 'w');
  slot.offset = 0;
  const env = {
    ...process.env,
    NODE_OPTIONS: `--use-env-proxy --require ${MAIL_HOOK}`,
    HTTPS_PROXY: `http://127.0.0.1:${port}`,
    HTTP_PROXY: `http://127.0.0.1:${port}`,
    TH_MAIL_RES_PROXY: RES_PROXY,
    OUT,
    TH_HOME: path.join(PAR, 'thhome-' + slot.i),
    TH_WARP_PROXY: WIREPROXY,
  };
  delete env.TH_MAIL;
  delete env.TH_PROXIES;
  const p = spawn(NODE, [SCRIPT, ...WORKER_ARGS], {
    cwd: path.dirname(SCRIPT),
    env,
    stdio: ['ignore', slot.out, slot.err],
    windowsHide: true,
  });
  slot.proc = p;
  slot.busy = false;
  log(`slot${slot.i}: start pid ${p.pid} via proxy ${port}`);
  p.on('exit', (code) => {
    if (slot.proc === p) {
      log(`slot${slot.i}: pid ${p.pid} exited code ${code} (inbox=${slot.gotInbox})`);
      slot.proc = null;
      closeFd(slot);
      if (slot.port) {
        const cool = slot.gotInbox ? LIMIT_COOLDOWN_MS : 15000;
        cooldown.set(slot.port, Math.max(cooldown.get(slot.port) || 0, Date.now() + cool));
      }
      slot.port = null;
      slot.offset = 0;
      slot.gotInbox = false;
    }
  });
}

function readNew(slot) {
  if (!slot.proc) return '';
  const file = path.join(PAR, `w${slot.i}-a${slot.attempt}.out.log`);
  try {
    const st = fs.statSync(file);
    if (st.size <= slot.offset) return '';
    const fd = fs.openSync(file, 'r');
    const len = st.size - slot.offset;
    const buf = Buffer.alloc(len);
    fs.readSync(fd, buf, 0, len, slot.offset);
    fs.closeSync(fd);
    slot.offset = st.size;
    return buf.toString('utf8');
  } catch { return ''; }
}

function onLines(slot, text) {
  const lines = text.split(/\r?\n/).filter(Boolean);
  for (const line of lines) {
    if (/mailbox .* rate limited/i.test(line)) {
      log(`slot${slot.i}: mailbox rate limit on ${slot.port}, rotating`);
      stopSlot(slot, 'mailbox-rate-limit', LIMIT_COOLDOWN_MS);
      return;
    }
    if (/^\[[^\]]+\] INBOX \S+ via /.test(line)) {
      slot.gotInbox = true;
      log(`slot${slot.i}: inbox created (proxy ${slot.port})`);
    }
    if (/SAVED /i.test(line)) {
      log(`slot${slot.i}: KEY SAVED via ${slot.port}`);
    }
    if (/ERROR \d+ consecutive failures, stopping/i.test(line) || /Too many failures in a row/i.test(line)) {
      log(`slot${slot.i}: worker gave up, will restart`);
      stopSlot(slot, 'worker-stopped');
      return;
    }
  }
}

log(`supervisor started; ports=${PORTS.join(',')} slots=${SLOTS} idleMs=${IDLE_MS}`);

setInterval(() => {
  if (!userActive()) {
    if (!idle) {
      idle = true;
      log('idle: TUI quiet -> pausing harvest (workers + Chrome stopped)');
    }
    for (const slot of slots) stopSlot(slot, 'idle');
    return;
  }
  if (idle) {
    idle = false;
    log('active: TUI in use -> resuming harvest');
  }
  for (const slot of slots) {
    const text = readNew(slot);
    if (text) onLines(slot, text);
  }
  for (const slot of slots) {
    if (!slot.proc && !slot.busy && !slot.port) {
      const port = pickPort();
      if (port) startSlot(slot);
    }
  }
}, 2000);

const shutdown = () => {
  log('supervisor shutting down');
  for (const slot of slots) stopSlot(slot, 'shutdown');
  process.exit(0);
};
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
