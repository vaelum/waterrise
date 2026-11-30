'use strict';
// The store on its own, against a stand-in service: a load that fails is tried
// again by itself, 2 s, then 4 s, … at most 30 s apart, until one works.

const test = require('node:test');
const assert = require('node:assert/strict');
require('./fake-vscode');
const { Store, RETRY_FIRST, RETRY_MOST } = require('../lib/store');

test('a failed load is tried again by itself, the pause doubling up to 30 s', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let fails = 6, calls = 0;
  const service = {
    health: async () => { calls++; if (fails-- > 0) throw new Error('down'); return { version: 'v', instance: 'i' }; },
    repos: async () => ({ repos: [{ slug: 'a' }] }),
  };
  const store = new Store(service);
  t.after(() => store.dispose());
  const settle = () => new Promise(r => setImmediate(r));
  await store.reload();
  assert.equal(store.up, false);
  const pauses = [];
  for (let wait = RETRY_FIRST; calls < 7; wait = Math.min(wait * 2, RETRY_MOST)) {
    pauses.push(wait);
    t.mock.timers.tick(wait - 1);
    await settle();
    const before = calls;
    t.mock.timers.tick(1);
    await settle(); await settle();
    assert.equal(calls, before + 1, `tried again after ${wait} ms, not before`);
  }
  assert.deepEqual(pauses, [2000, 4000, 8000, 16000, 30000, 30000]);
  assert.equal(store.up, true);
  assert.deepEqual(store.repos, [{ slug: 'a' }]);
  // Up again: the pause starts over, and nothing more is scheduled.
  assert.equal(store.retryTimer, null);
  assert.equal(store.retryPause, RETRY_FIRST);
});
