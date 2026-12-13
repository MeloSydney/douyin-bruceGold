// Run inside tab.run after adopting the authenticated creator 作品 tab; never navigate a borrowed tab.
// A fresh dedicated tab may be navigated inside the same tab.run before this script executes.
// Export only cards and terminal pagination evidence, never cookies or signed request URLs.
const expectedUid = new URL(await tab.url()).pathname.split('/user/')[1];
if (!/^MS4wLjAB[\w-]+$/.test(expectedUid)) throw Error('Borrowed tab is not a creator profile');
let terminal = null;
const onResponse = async response => {
  try {
    if (response.status() !== 200 || response.request().method() !== 'GET' ||
        !new URL(response.url()).pathname.includes('/aweme/v1/web/aweme/post/')) return;
    if (new URL(response.url()).searchParams.get('sec_user_id') !== expectedUid) return;
    const data = await response.json();
    if (data.status_code === 0 && data.has_more === 0 && Array.isArray(data.aweme_list))
      terminal = {has_more:false,cursor:String(data.max_cursor),count:data.aweme_list.length};
  } catch { /* Incomplete or inaccessible response: never claim terminal evidence. */ }
};
page.on('response', onResponse);
try {
let lastState = null;
for (let attempt = 0; attempt < 65; attempt++) {
  const state = await tab.evaluate(() => {
    const tabs = [...document.querySelectorAll('[role="tab"][aria-selected="true"]')];
    if (!tabs.length) return null;
    if (!tabs.some(t => t.textContent?.includes('作品')) || tabs.some(t => t.textContent?.includes('合集')))
      throw Error('Select the creator 作品 tab, not 合集');
    const count = Number(tabs.map(t => t.textContent).join(' ').match(/作品\s*(\d+)/)?.[1]);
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
    if (!document.querySelector('.route-scroll-container')) throw Error('Creator scroller missing');
    return {count, cards};
  });
  if (state) lastState = state;
  if (state?.count === 0) throw Error('Creator count is zero; do not export');
  if (terminal && state && state.cards.length === state.count) {
    if (state.cards.some(c => !c.id || !c.href || !c.title || !c.cover) ||
        new Set(state.cards.map(c => c.id)).size !== state.count) throw Error('Incomplete or duplicate creator cards');
    return {source:'signed Chrome profile grid + pinned Douyin detail API',
      sec_uid:expectedUid,displayed_total:state.count,terminal,items:state.cards};
  }
  if (state) {
    const viewport = page.viewport() || {width:1280,height:800};
    await page.mouse.move(Math.floor(viewport.width / 2), Math.floor(viewport.height * 0.6));
    await page.mouse.wheel({deltaY:2000});
  }
  await new Promise(resolve => setTimeout(resolve, 1100));
}
const uniqueIds = new Set(lastState?.cards.map(card => card.id).filter(Boolean)).size;
throw Error(`Creator grid incomplete; do not export (displayed_total=${lastState?.count ?? 'unknown'}, unique_ids=${uniqueIds}, terminal_observed=${terminal !== null})`);
} finally {
  page.off('response', onResponse);
}
