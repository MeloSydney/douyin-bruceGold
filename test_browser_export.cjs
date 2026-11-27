const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

const source = readFileSync(require.resolve('./browser_export.js'), 'utf8');
const exportGrid = new AsyncFunction('tab', 'setTimeout', source);
const uid = 'MS4wLjABcreator';
const card = { id: '123', href: '/video/123', title: '标题', cover: 'https://example.test/cover', pinned: false };
const response = (id) => ({ id, method: 'GET', status: 200, url: `https://www.douyin.com/aweme/post/?sec_user_id=${uid}` });

function mockTab(states, pages) {
  let iteration = 0;
  const reads = [];
  const tab = {
    url: async () => `https://www.douyin.com/user/${uid}`,
    evaluate: async () => states[Math.min(iteration++, states.length - 1)],
    requests: async () => pages.filter(page => page.first <= iteration).map(page => response(page.id)),
    request: async id => {
      reads.push(id);
      return pages.find(page => page.id === id).payload(iteration);
    },
  };
  return { tab, reads, sleeps: (resolve) => resolve() };
}

const valid = { count: 1, cards: [card] };
const terminal = { body: JSON.stringify({ status_code: 0, has_more: 0, max_cursor: 42, aweme_list: [] }) };
const nonterminal = { body: JSON.stringify({ status_code: 0, has_more: 1, max_cursor: 41, aweme_list: [card] }) };

test('waits with a supported timer and scans each complete response only once', async () => {
  const { tab, reads, sleeps } = mockTab([null, null, valid], [
    { id: 'first', first: 1, payload: () => nonterminal },
    { id: 'last', first: 2, payload: () => terminal },
  ]);
  const result = await exportGrid(tab, sleeps);
  assert.equal(result.displayed_total, 1);
  assert.deepEqual(result.terminal, { has_more: false, cursor: '42', count: 0 });
  assert.deepEqual(reads, ['first', 'last']);
});

test('retries incomplete captured bodies before accepting terminal evidence', async () => {
  const { tab, reads, sleeps } = mockTab([null, valid], [
    { id: 'last', first: 1, payload: iteration => iteration === 1 ? { bodyTruncated: true, body: '{' } : terminal },
  ]);
  assert.equal((await exportGrid(tab, sleeps)).terminal.has_more, false);
  assert.deepEqual(reads, ['last', 'last']);
});

test('refuses complete-looking cards without a terminal post-list response', async () => {
  const { tab, reads, sleeps } = mockTab([valid], [
    { id: 'first', first: 1, payload: () => nonterminal },
  ]);
  await assert.rejects(exportGrid(tab, sleeps), /terminal post page incomplete/);
  assert.deepEqual(reads, ['first']);
});
