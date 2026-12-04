import assert from 'node:assert/strict';
import { test } from 'node:test';

const feeds = {
  '/settings': [{ pid: 'fixture', name: 'Fixture Asset', symbol: 'FXT' }],
  '/updates': [{ id: 42, component_name: 'Trading', changed_at: '2026-01-01T00:00:00Z' }],
  '/new': { data: [{ pid: 'fixture' }] },
};

async function setup(t) {
  const urls = {
    STATUS_API_SETTINGS_URL: 'https://fixture.invalid/settings',
    STATUS_API_UPDATES_URL: 'https://fixture.invalid/updates',
    BITPANDA_NEW_ASSETS_URL: 'https://fixture.invalid/new',
  };
  for (const [key, value] of Object.entries(urls)) {
    const previous = process.env[key];
    process.env[key] = value;
    t.after(() => {
      if (previous === undefined) delete process.env[key];
      else process.env[key] = previous;
    });
  }

  // Each test starts with an empty module-level cache.
  const { getAssetData } = await import(`../lib/api.ts?test=${encodeURIComponent(t.name)}`);
  let now = 1_000_000;
  const failures = new Set();
  const calls = [];
  t.mock.method(Date, 'now', () => now);
  t.mock.method(console, 'warn', () => {});
  t.mock.method(console, 'error', () => {});
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.ok(options.signal instanceof AbortSignal);
    const { pathname } = new URL(url);
    calls.push(pathname);
    if (failures.has(pathname)) return new Response(null, { status: 503 });
    return Response.json(feeds[pathname]);
  });

  return { getAssetData, failures, calls, advance: (ms) => { now += ms; } };
}

test('new-assets failure does not hide assets or updates', async (t) => {
  const { getAssetData, failures } = await setup(t);
  failures.add('/new');

  const data = await getAssetData();
  assert.equal(data.isStale, false);
  assert.equal(data.settings[0].name, 'Fixture Asset');
  assert.equal(data.settings[0].isNew, false);
  assert.equal(data.updates[0].update_id, 42);
});

test('concurrent cold and expired reads each share one refresh', async (t) => {
  const { getAssetData, calls, advance } = await setup(t);
  const loadBurst = () => Promise.all(Array.from({ length: 4 }, () => getAssetData()));

  const cold = await loadBurst();
  assert.deepEqual(calls, ['/settings', '/updates', '/new']);
  assert.ok(cold.every(data => data.settings[0].isNew && !data.isStale));

  advance(59_999);
  assert.equal((await getAssetData()).isStale, false);
  assert.equal(calls.length, 3);

  advance(1);
  const refreshed = await loadBurst();
  assert.ok(refreshed.every(data => !data.isStale));
  assert.deepEqual(calls.slice(3), ['/settings', '/updates', '/new']);
});

test('core failure serves a stale snapshot and backs off before retrying', async (t) => {
  const { getAssetData, failures, calls, advance } = await setup(t);
  const initial = await getAssetData();
  failures.add('/updates');
  advance(60_000);

  const stale = await getAssetData();
  assert.deepEqual(stale, { ...initial, isStale: true });
  assert.equal(calls.length, 6);
  failures.clear();
  advance(9_999);
  assert.deepEqual(await getAssetData(), stale);
  assert.equal(calls.length, 6);
  advance(1);
  assert.deepEqual(await getAssetData(), initial);
  assert.equal(calls.length, 9);
});

test('core failure returns no data on a cold start or once the snapshot is too old', async (t) => {
  const { getAssetData, failures, calls, advance } = await setup(t);
  failures.add('/settings');
  assert.equal(await getAssetData(), null);
  assert.equal(await getAssetData(), null);
  assert.equal(calls.length, 3);

  advance(10_000);
  failures.clear();
  assert.equal((await getAssetData()).isStale, false);
  failures.add('/settings');
  advance(15 * 60_000 - 1);
  assert.equal((await getAssetData()).isStale, true);
  advance(1);
  assert.equal(await getAssetData(), null);
});
