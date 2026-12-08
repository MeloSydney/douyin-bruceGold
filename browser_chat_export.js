// Run only inside tab.run({tab,page,browser}) after borrowing the already-open group chat tab.
// No navigation, writes, or requests occur until the caller has adopted the matching tab.
const GROUP = '布鲁斯知识分享月群u';
const SENDER = '布鲁斯的金融宝藏';
const url = await tab.url();
const title = await tab.title();
const preflight = await tab.evaluate(() => ({
  groupVisible: document.body.innerText.includes('布鲁斯知识分享月群u'),
  list: !!document.querySelector('.messageMessageListlist'),
}));
if (url !== 'https://www.douyin.com/chat?isPopup=1' || title !== GROUP || !preflight.groupVisible || !preflight.list)
  throw Error('Open the authenticated target group chat tab before capture; no export attempted');

const nowParts = new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
const nowDate = `${nowParts.find(x=>x.type==='year').value}-${nowParts.find(x=>x.type==='month').value}-${nowParts.find(x=>x.type==='day').value}`;
const anchor = new Date(`${nowDate}T12:00:00+08:00`);
const days = [2,1,0].map(offset => new Date(anchor.getTime()-offset*86400000).toISOString().slice(0,10));
const yesterday = days[1], today = days[2];
const weekdays = ['周日','周一','周二','周三','周四','周五','周六'];
function parseDay(label) {
  if (!label) return null;
  if (/今天/.test(label)) return today;
  if (/昨天/.test(label)) return yesterday;
  if (/前天/.test(label)) return days[0];
  const full = label.match(/(?:(\d{4})[年/.-])?(\d{1,2})[月/.-](\d{1,2})日?/);
  if (full) {
    const year = full[1] ? Number(full[1]) : Number(today.slice(0,4));
    const candidate = `${year}-${full[2].padStart(2,'0')}-${full[3].padStart(2,'0')}`;
    // An undated Dec/Jan boundary belongs to the preceding year.
    if (!full[1] && candidate > today) return `${year-1}-${full[2].padStart(2,'0')}-${full[3].padStart(2,'0')}`;
    return candidate;
  }
  const weekday = weekdays.findIndex(day => label.includes(day) || label.includes(day.replace('周','星期')));
  if (weekday !== -1) {
    const current = anchor.getUTCDay();
    let distance = (current-weekday+7)%7;
    if (distance === 0 && !label.includes('今天')) distance = 7;
    return new Date(anchor.getTime()-distance*86400000).toISOString().slice(0,10);
  }
  return null;
}
// A previous export may have left the virtual list near the old boundary.
// Rewind before taking any snapshot; flex-column-reverse uses zero for newest.
const newest = await tab.evaluate(() => {
  const list = document.querySelector('.messageMessageListlist');
  if (!list) throw Error('Chat history list disappeared');
  list.scrollTop = 0;
  return {top:list.scrollTop};
});
if (Math.abs(newest.top) > 1) throw Error('Cannot reach newest chat history position');
await new Promise(resolve => setTimeout(resolve, 350));

const seen = new Map();
let olderBoundary = false;
let previousLast = null;
let stalled = 0;
for (let round = 0; round < 250 && !olderBoundary; round++) {
  const snapshot = await tab.evaluate(() => {
    const list = document.querySelector('.messageMessageListlist');
    if (!list) throw Error('Chat history list disappeared');
    const rows = [...list.querySelectorAll('[data-message-server-id]')].map(row => ({
      id: row.getAttribute('data-message-server-id'),
      sender: row.querySelector('.MessageBoxMessageTitleavatarName')?.textContent?.trim() || null,
      groupedWithPrevious: !!row.querySelector('.messageMessageBoxhideAvatar'),
      system: row.classList.contains('messageMessageBoxisFullRowCenterMessage') || !!row.querySelector('.MessageBoxRecalledrecallLayout'),
      timeLabel: row.querySelector('.MessageBoxTimetimeLayout')?.textContent?.trim() || '',
      text: row.querySelector('[data-e2e="msg-item-content"]')?.innerText || '',
      images: [...row.querySelectorAll('[data-e2e="msg-item-content"] .MessageItemImageImageBox img')].map(img => img.currentSrc || img.src),
      video: !!row.querySelector('[data-e2e="msg-item-content"] video, [data-e2e="msg-item-content"] [class*="Video"]'),
    }));
    const scroller = list;
    return {rows, top:scroller.scrollTop,height:scroller.clientHeight,total:scroller.scrollHeight};
  });
  if (round === 0 && Math.abs(snapshot.top) > 1) throw Error('Newest history shifted before capture');
  if (!snapshot.rows.length) throw Error('No message IDs in opened group history');
  if (previousLast && !snapshot.rows.some(row => row.id === previousLast))
    throw Error('Virtualized history skipped rows; incomplete boundary');
  if (previousLast && snapshot.rows.some((row, index) =>
      !seen.has(row.id) && index <= snapshot.rows.findIndex(candidate => candidate.id === previousLast)))
    throw Error('Virtualized history reordered rows; adjacency cannot be proven');
  for (const row of snapshot.rows) {
    if (!row.id) throw Error('Message without server ID');
    if (seen.has(row.id)) {
      const prior = seen.get(row.id);
      if (prior.sender !== row.sender || prior.timeLabel !== row.timeLabel || prior.groupedWithPrevious !== row.groupedWithPrevious || prior.system !== row.system)
        throw Error('Message changed during capture');
      continue;
    }
    seen.set(row.id, row);
    const explicitDay = parseDay(row.timeLabel);
    if (explicitDay && explicitDay < days[0]) olderBoundary = true;
    if (explicitDay && explicitDay > today) throw Error(`Future message date: ${explicitDay}`);
  }
  previousLast = snapshot.rows.at(-1).id;
  if (olderBoundary) break;
  const moved = await tab.evaluate(() => {
    const list = document.querySelector('.messageMessageListlist');
    const before = list.scrollTop;
    list.scrollTop = before - Math.max(180, Math.floor(list.clientHeight * 0.65));
    return {before, after:list.scrollTop};
  });
  if (moved.after === moved.before && ++stalled > 8) throw Error('History ended before an older-day boundary was observed');
  if (moved.after !== moved.before) stalled = 0;
  await new Promise(resolve => setTimeout(resolve, 350));
}
if (!olderBoundary) throw Error('Could not prove the three-day history boundary');
// Date headings label the newest row of a day: propagate from newer to older.
const dated = new Map();
let day = today;
for (const row of seen.values()) {
  const explicitDay = parseDay(row.timeLabel);
  if (explicitDay) day = explicitDay;
  dated.set(row.id, day);
}
// Hidden-avatar rows inherit both sender and day from their older explicit
// header, even when a newer date heading precedes the group in DOM order.
const resolved = [];
let sender = null;
let senderDay = null;
for (const row of [...seen.values()].reverse()) {
  if (row.system) {
    sender = null;
    senderDay = null;
    continue;
  }
  if (row.sender) {
    sender = row.sender;
    senderDay = dated.get(row.id);
  } else if (row.groupedWithPrevious) {
    if (!sender || !senderDay) {
      if (!days.includes(dated.get(row.id))) continue;
      throw Error(`Missing older explicit sender for message ${row.id}`);
    }
    const explicitDay = parseDay(row.timeLabel);
    if (explicitDay && explicitDay !== senderDay)
      throw Error(`Grouped message date conflicts with older header: ${row.id}`);
  } else if (days.includes(dated.get(row.id))) {
    throw Error(`Missing explicit sender for message ${row.id}`);
  } else {
    sender = null;
    senderDay = null;
    continue;
  }
  const resolvedDay = row.groupedWithPrevious && !row.sender ? senderDay : dated.get(row.id);
  if (days.includes(resolvedDay))
    resolved.push({...row, resolvedSender:sender, day:resolvedDay});
}
// Compute links before owner/video filtering: a skipped row must break adjacency.
const ordered = [...seen.values()];
const resolvedById = new Map(resolved.map(row => [row.id, row]));
const groupedWithOlder = new Set();
for (let i = 0; i + 1 < ordered.length; i++) {
  const newer = ordered[i], older = ordered[i + 1];
  const a = resolvedById.get(newer.id), b = resolvedById.get(older.id);
  if (newer.groupedWithPrevious && !newer.sender && a && b && !a.video && !b.video
      && a.day === b.day && a.resolvedSender === SENDER && b.resolvedSender === SENDER
      && (older.sender === SENDER || (older.groupedWithPrevious && !older.sender)))
    groupedWithOlder.add(newer.id);
}
const collected = resolved.filter(row => days.includes(row.day) && row.resolvedSender === SENDER && !row.video);
const messages = [];
for (const row of collected) {
  const images = [];
  for (const src of row.images) {
    if (!src) throw Error(`Image source missing in ${row.id}`);
    const captured = await page.evaluate(async source => {
      const response = await fetch(source, {credentials:'include'});
      if (!response.ok) throw Error(`Authenticated image fetch failed: ${response.status}`);
      const blob = await response.blob();
      if (!blob.type.startsWith('image/')) throw Error('Non-image response for message image');
      const bytes = new Uint8Array(await blob.arrayBuffer());
      let binary = '';
      for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i,i+0x8000));
      return {mime:blob.type,base64:btoa(binary)};
    }, src);
    images.push(captured);
  }
  messages.push({id:row.id, sender:SENDER, day:row.day, time_label:row.timeLabel,
    grouped_with_older:groupedWithOlder.has(row.id),
    order:messages.length, text:row.text, images});
}
return {group:GROUP, sender:SENDER, days, complete:true, boundary:'observed older calendar day',
  captured_at:new Date().toISOString(), page_title:title, messages};
