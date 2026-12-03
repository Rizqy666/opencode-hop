// mail_route.cjs - Node preload hook (NODE_OPTIONS=--require).
// Routes ONLY the voltmail mailbox-creation request through the residential
// proxy; everything else stays on the normal env proxy (WARP).
//
// Usage: NODE_OPTIONS="--use-env-proxy --require <this file>"
// Env:   TH_MAIL_RES_PROXY = http://user:pass@host:port  (optional)

const http = require('node:http');
const https = require('node:https');
const tls = require('node:tls');

const origFetch = globalThis.fetch.bind(globalThis);
const TRIGGER = process.env.TH_MAIL_TRIGGER || 'https://voltmail.my.id/api/generate';

let PROXY = null;
try {
  const raw = process.env.TH_MAIL_RES_PROXY || '';
  if (raw) {
    const u = new URL(raw);
    const auth = u.username
      ? 'Basic ' + Buffer.from(decodeURIComponent(u.username) + ':' + decodeURIComponent(u.password)).toString('base64')
      : null;
    PROXY = { host: u.hostname, port: Number(u.port || 80), auth };
  }
} catch {}

function connectTunnel(host, port, timeoutMs) {
  return new Promise((resolve, reject) => {
    const req = http.request({
      host: PROXY.host,
      port: PROXY.port,
      method: 'CONNECT',
      path: host + ':' + port,
      headers: PROXY.auth ? { 'proxy-authorization': PROXY.auth } : {},
      timeout: timeoutMs,
    });
    req.on('connect', (res, socket) => {
      if (res.statusCode !== 200) {
        try { socket.destroy(); } catch {}
        reject(new Error('residential proxy CONNECT ' + res.statusCode));
        return;
      }
      resolve(socket);
    });
    req.on('timeout', () => req.destroy(new Error('residential proxy CONNECT timeout')));
    req.on('error', reject);
    req.end();
  });
}

function readAll(stream) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    stream.on('data', (c) => chunks.push(c));
    stream.on('end', () => resolve(Buffer.concat(chunks)));
    stream.on('error', reject);
  });
}

async function residentialFetch(url, init) {
  const u = new URL(url);
  const raw = await connectTunnel(u.hostname, Number(u.port || 443), 15000);
  const tlsSock = tls.connect({ socket: raw, servername: u.hostname });
  await new Promise((resolve, reject) => {
    tlsSock.once('secureConnect', resolve);
    tlsSock.once('error', reject);
  });
  const body = init && init.body != null ? (typeof init.body === 'string' ? init.body : String(init.body)) : null;
  const headers = Object.assign({}, (init && init.headers) || {});
  if (body != null && headers['content-length'] == null && headers['Content-Length'] == null) {
    headers['content-length'] = Buffer.byteLength(body);
  }
  const res = await new Promise((resolve, reject) => {
    const agent = new https.Agent({ keepAlive: false });
    agent.createConnection = () => tlsSock;
    const req = https.request({
      host: u.hostname,
      port: Number(u.port || 443),
      path: u.pathname + u.search,
      method: (init && init.method) || 'GET',
      headers,
      agent,
      timeout: 30000,
    }, (r) => resolve(r));
    req.on('timeout', () => req.destroy(new Error('residential request timeout')));
    req.on('error', reject);
    if (body != null) req.write(body);
    req.end();
  });
  const buf = await readAll(res);
  return new Response(buf, { status: res.statusCode, headers: res.headers });
}

globalThis.fetch = async function (input, init) {
  const url = typeof input === 'string' ? input : (input && input.url) || String(input);
  if (PROXY && url === TRIGGER) {
    const maxAttempts = Math.max(1, Number(process.env.TH_MAIL_ATTEMPTS || 4));
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      try {
        const out = await residentialFetch(url, init);
        if (out.status !== 429 && out.status < 500) {
          console.log('[mail_route] mailbox create via residential proxy -> ' + out.status + ' (attempt ' + attempt + ')');
          return out;
        }
        let peek = '';
        try { peek = (await out.clone().text()).replace(/\s+/g, ' ').slice(0, 160); } catch {}
        console.log('[mail_route] residential attempt ' + attempt + ' -> ' + out.status + ' ct=' + (out.headers.get('content-type') || '-') + ' body=' + peek);
      } catch (e) {
        console.log('[mail_route] residential attempt ' + attempt + ' failed (' + (e && (e.code || e.message)) + ')');
      }
    }
    console.log('[mail_route] residential exhausted, falling back to env proxy');
    return origFetch(input, init);
  }
  return origFetch(input, init);
};
