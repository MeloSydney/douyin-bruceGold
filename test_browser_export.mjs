import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

const source = await readFile(new URL('./browser_export.js', import.meta.url), 'utf8');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const exportGrid = new AsyncFunction('tab', 'page', 'setTimeout', source);
const uid = 'MS4wLjABAAAAHwe0CgM38CCjWMNxHSvkydtX5zlrG38YoPTtrvkX7bRzlN2xJje0cqecaY-1jSay';

async function capture({ terminal = true, count = 1, duplicate = false, foreign = false } = {}) {
  let listener;
  let removed = 0;
  const cards = [{ index: 0, id: '123', href: '/video/123', title: 'visible cover', cover: 'https://cover' }];
  if (duplicate) cards.push({ ...cards[0], index: 1 });
  const page = {
    on(event, callback) { assert.equal(event, 'response'); listener = callback; },
    off(event, callback) { assert.equal(event, 'response'); assert.equal(callback, listener); removed++; },
    viewport() { return { width: 1280, height: 800 }; },
    mouse: {
      async move() {},
      async wheel() {
        if (!terminal) return;
        await listener({
          status: () => 200,
          request: () => ({ method: () => 'GET' }),
          url: () => `https://www.douyin.com/aweme/v1/web/aweme/post/?sec_user_id=${foreign ? 'other' : uid}`,
          json: async () => ({ status_code: 0, has_more: 0, max_cursor: 123, aweme_list: [] }),
        });
      },
    },
  };
  const tab = {
    url: async () => `https://www.douyin.com/user/${uid}`,
    evaluate: async () => ({ count, cards }),
  };
  try {
    return await exportGrid(tab, page, callback => callback());
  } finally {
    assert.equal(removed, 1, 'response listener must be removed');
  }
}

test('exports only after matching signed terminal response and exact card count', async () => {
  const result = await capture();
  assert.equal(result.displayed_total, 1);
  assert.equal(result.items.length, 1);
  assert.equal(result.terminal.has_more, false);
});

test('missing or foreign terminal response cannot establish completeness', async () => {
  await assert.rejects(capture({ terminal: false }), /terminal post page incomplete/);
  await assert.rejects(capture({ foreign: true }), /terminal post page incomplete/);
});

test('card count mismatch and duplicate IDs fail closed despite terminal response', async () => {
  await assert.rejects(capture({ count: 2 }), /terminal post page incomplete/);
  await assert.rejects(capture({ count: 2, duplicate: true }), /Incomplete or duplicate creator cards/);
});
