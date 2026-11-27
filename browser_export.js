// Adopt a signed 作品 tab before loading its next page; run:
// const raw = await tab.run(await read('/Users/melo/src-skills/src-douyinSubtitles/douyin-bruceGold/browser_export.js'));
// await write('/tmp/bruce-cards.json', JSON.stringify(raw)); no cookies or request URLs are exported.
const expectedUid = new URL(await tab.url()).pathname.split('/user/')[1];
if (!/^MS4wLjAB[\w-]+$/.test(expectedUid)) throw Error('Borrowed tab is not a creator profile');
let terminal = null;
const processedResponses = new Set();
for (let attempt = 0; attempt < 30; attempt++) {
  const state = await tab.evaluate(() => {
    const tabs = [...document.querySelectorAll('[role="tab"][aria-selected="true"]')];
    if (!tabs.length) return null;
    if (!tabs.some(t => t.textContent?.includes('作品')) || tabs.some(t => t.textContent?.includes('合集')))
      throw Error('Select the creator 作品 tab, not 合集');
    const count = Number(tabs.map(t => t.textContent).join(' ').match(/\d+/)?.[0]);
    const grid = document.querySelector('a[href*="/video/"]')?.closest('ul');
    if (!grid || !Number.isInteger(count)) return null;
    const cards = [...grid.children].map((li, index) => {
      const a = li.querySelector('a[href*="/video/"],a[href*="/note/"]');
      const path = a?.getAttribute('href')?.match(/\/(video|note)\/(\d+)/);
      const cover = a?.querySelector('img')?.src;
      const title = li.innerText.split('\n').map(s => s.trim()).filter(Boolean).at(-1);
      return {index, id:path?.[2], kind:path?.[1], href:a?.getAttribute('href'),
        pinned:li.innerText.includes('置顶'), title, cover};
    });
    const scroller = document.querySelector('.route-scroll-container');
    if (!scroller) throw Error('Creator scroller missing');
    scroller.scrollTop = scroller.scrollHeight;
    return {count, cards, scrollTop:scroller.scrollTop, scrollHeight:scroller.scrollHeight};
  });
  const responses = (await tab.requests({filter:'aweme/post',limit:100})).filter(r => r.method === 'GET' && r.status === 200);
  for (const response of responses) {
    if (processedResponses.has(response.id)) continue;
    if (new URL(response.url).searchParams.get('sec_user_id') !== expectedUid) continue;
    const payload = await tab.request(response.id);
    if (!payload.body || payload.bodyTruncated) continue;
    try {
      const data = JSON.parse(payload.body);
      processedResponses.add(response.id);
      if (data.status_code === 0 && data.has_more === 0 && Array.isArray(data.aweme_list)) {
        terminal = {has_more:false,cursor:String(data.max_cursor),count:data.aweme_list.length};
      }
    } catch { /* incomplete earlier network capture: never treat as terminal */ }
  }
  if (terminal && state && state.cards.length === state.count) {
    if (state.cards.some(c => !c.id || !c.href || !c.title || !c.cover) ||
        new Set(state.cards.map(c => c.id)).size !== state.count) throw Error('Incomplete or duplicate creator cards');
    return {source:'signed Chrome profile grid + pinned Douyin detail API',
      sec_uid:expectedUid,displayed_total:state.count,terminal,items:state.cards};
  }
  await new Promise(resolve => setTimeout(resolve, 1200));
}
throw Error('Creator grid or terminal post page incomplete; do not export');
