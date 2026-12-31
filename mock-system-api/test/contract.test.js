const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');

const root = path.join(__dirname, '..');
const dbSource = JSON.parse(fs.readFileSync(path.join(root, 'db.json'), 'utf8'));
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/;

let server;
let tmpDir;
let base;

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
    s.on('error', reject);
  });
}

async function waitReady(url, tries = 100) {
  for (let i = 0; i < tries; i++) {
    try {
      const r = await fetch(url);
      if (r.ok) return;
    } catch (_) {}
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error('json-server did not start');
}

before(async () => {
  // Copie temporaire : json-server peut réécrire son fichier de données.
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'mock-system-'));
  const dbCopy = path.join(tmpDir, 'db.json');
  fs.copyFileSync(path.join(root, 'db.json'), dbCopy);
  const port = await freePort();
  base = `http://127.0.0.1:${port}/api/v1`;
  const bin = path.join(root, 'node_modules', 'json-server', 'lib', 'cli', 'bin.js');
  server = spawn(
    process.execPath,
    [bin, dbCopy, '--host', '127.0.0.1', '--port', String(port), '--routes', path.join(root, 'routes.json')],
    { stdio: 'ignore' },
  );
  await waitReady(`${base}/complaints`);
});

after(() => {
  if (server) server.kill();
  if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
});

test('GET /complaints returns 200 and a non-empty array', async () => {
  const res = await fetch(`${base}/complaints`);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.ok(Array.isArray(body) && body.length > 0);
});

test('GET /complaints/:id returns the complaint, unknown id returns 404', async () => {
  const id = dbSource.complaints[0].id;
  const res = await fetch(`${base}/complaints/${id}`);
  assert.equal(res.status, 200);
  assert.equal((await res.json()).id, id);
  const missing = await fetch(`${base}/complaints/UNKNOWN-ID`);
  assert.equal(missing.status, 404);
});

test('the mock does not check the Authorization header (documented limitation)', async () => {
  const res = await fetch(`${base}/complaints`, { headers: { Authorization: 'Bearer wrong-key' } });
  assert.equal(res.status, 200);
});

test('every complaint has the fields required by ComplaintMappingService', () => {
  for (const c of dbSource.complaints) {
    const label = c.id;
    for (const f of ['id', 'reference', 'source_system', 'category']) {
      assert.equal(typeof c[f], 'string', `${label}: ${f}`);
      assert.ok(c[f].length > 0, `${label}: ${f} empty`);
    }
    assert.ok(Number.isInteger(c.declared_urgency), `${label}: declared_urgency`);
    for (const f of ['received_at', 'incident_date']) {
      assert.match(c[f], ISO, `${label}: ${f}`);
      assert.ok(!Number.isNaN(Date.parse(c[f])), `${label}: ${f} invalid`);
    }
    assert.equal(typeof c.complainant?.is_vulnerable, 'boolean', `${label}: is_vulnerable`);
    assert.equal(typeof c.facts?.title, 'string', `${label}: facts.title`);
    assert.equal(typeof c.facts?.description, 'string', `${label}: facts.description`);
  }
});

test('id and reference are unique', () => {
  const ids = dbSource.complaints.map((c) => c.id);
  const refs = dbSource.complaints.map((c) => c.reference);
  assert.equal(new Set(ids).size, ids.length);
  assert.equal(new Set(refs).size, refs.length);
});
