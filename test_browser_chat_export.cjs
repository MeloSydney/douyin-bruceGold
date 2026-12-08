const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {join} = require('node:path');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const source = fs.readFileSync(join(__dirname, 'browser_chat_export.js'), 'utf8');
const FixedDate = class extends Date { constructor(...args) { super(...(args.length ? args : ['2026-12-04T10:00:00+08:00'])); } };
const capture = new AsyncFunction('tab', 'page', 'browser', 'Date', source);

function row(id, sender, timeLabel, groupedWithPrevious, text) {
  return {id, sender, timeLabel, groupedWithPrevious, text, images: [], video: false};
}

test('six hidden-avatar rows inherit the older yesterday 17:42 header day', async () => {
  const rows = [
    row('7715020000000000000', '其他人', '今天 09:42', false, 'today'),
    ...['7715014069024130609', '7715013536938493498', '7715013097522005562',
      '7715012257294894649', '7715012215901177381', '7715011551594317348']
      .map(id => row(id, null, '', true, 'grouped')),
    row('7715010913644938809', '布鲁斯的金融宝藏', '昨天 17:42', false, 'yesterday-header'),
    row('7714900000000000000', '其他人', '周日 08:00', false, 'older-boundary'),
  ];
  const tab = {
    url: async () => 'https://www.douyin.com/chat?isPopup=1',
    title: async () => '布鲁斯知识分享月群u',
    evaluate: async fn => fn.toString().includes('groupVisible')
      ? {groupVisible:true,list:true} : {rows,top:0,height:900,total:900},
  };
  const result = await capture(tab, {evaluate:async () => {throw Error('No images expected');}}, {}, FixedDate);
  assert.deepEqual(result.messages.map(m => [m.id,m.day,m.sender]),
    rows.slice(1,8).reverse().map(m => [m.id,'2026-12-03','布鲁斯的金融宝藏']));
  assert.equal(result.messages[0].time_label, '昨天 17:42');
});

test('weekday boundaries partition three full days in newest-to-oldest order', async () => {
  const rows = [
    row('310','布鲁斯的金融宝藏','今天 09:42',false,'day 4'),
    row('309',null,'',true,'day 4 grouped'),
    row('308','布鲁斯的金融宝藏','昨天 17:42',false,'day 3'),
    row('307',null,'',true,'day 3 grouped'),
    row('306','布鲁斯的金融宝藏','周三 14:00',false,'day 2'),
    row('305',null,'',true,'day 2 grouped'),
    row('304','布鲁斯的金融宝藏','周二 10:00',false,'older boundary'),
  ];
  const tab = {url:async()=> 'https://www.douyin.com/chat?isPopup=1',title:async()=> '布鲁斯知识分享月群u',
    evaluate:async fn => fn.toString().includes('groupVisible') ? {groupVisible:true,list:true} : {rows,top:0,height:900,total:900}};
  const result = await capture(tab, {}, {}, FixedDate);
  assert.deepEqual(result.messages.map(m => [m.id,m.day]), [
    ['306','2026-12-02'],['307','2026-12-02'],
    ['308','2026-12-03'],['309','2026-12-03'],
    ['310','2026-12-04'],
  ]);
});

test('capture rewinds a previously scrolled virtual list before reading rows', async () => {
  let top = -1800;
  const rows = [row('3','布鲁斯的金融宝藏','今天 09:42',false,'newest'),
    row('2','布鲁斯的金融宝藏','昨天 17:42',false,'yesterday'),
    row('1','其他人','周日',false,'boundary')];
  const tab = {url:async()=> 'https://www.douyin.com/chat?isPopup=1',title:async()=> '布鲁斯知识分享月群u',
    evaluate:async fn => {
      const code = fn.toString();
      if (code.includes('groupVisible')) return {groupVisible:true,list:true};
      if (code.includes('list.scrollTop = 0')) {top = 0; return {top};}
      return {rows:top === 0 ? rows : [rows[2]],top,height:900,total:2700};
    }};
  const result = await capture(tab, {}, {}, FixedDate);
  assert.deepEqual(result.messages.map(m=>m.id), ['2','3']);
  assert.equal(top, 0);
});

test('centered recall row supplies date boundary but is not exported or attributed', async () => {
  const recall = {...row('201',null,'周二',false,'"布鲁斯的金融宝藏" 撤回了一条消息'),system:true};
  const rows = [row('203','布鲁斯的金融宝藏','昨天 17:42',false,'target'),recall,
    row('200',null,'',true,'out-of-window grouped without loaded header')];
  const tab = {url:async()=> 'https://www.douyin.com/chat?isPopup=1',title:async()=> '布鲁斯知识分享月群u',
    evaluate:async fn => fn.toString().includes('groupVisible') ? {groupVisible:true,list:true} : {rows,top:0,height:900,total:900}};
  const result = await capture(tab, {}, {}, FixedDate);
  assert.deepEqual(result.messages.map(m => [m.id,m.day]), [['203','2026-12-03']]);
});

test('system date boundary cannot attribute a newer hidden row to the older sender', async () => {
  const rows = [row('4',null,'',true,'orphan after recall'),
    {...row('3',null,'昨天',false,'recall'),system:true},
    row('2','布鲁斯的金融宝藏','昨天 17:42',false,'older owner'),
    row('1','其他人','周日',false,'older boundary')];
  const tab = {url:async()=> 'https://www.douyin.com/chat?isPopup=1',title:async()=> '布鲁斯知识分享月群u',
    evaluate:async fn => fn.toString().includes('groupVisible') ? {groupVisible:true,list:true} : {rows,top:0,height:900,total:900}};
  await assert.rejects(capture(tab, {}, {}, FixedDate), /Missing older explicit sender/);
});

test('conflicting explicit day on grouped row fails closed', async () => {
  const rows = [row('3',null,'今天 09:42',true,'conflicting day'),
    row('2','布鲁斯的金融宝藏','昨天 17:42',false,'older owner'),
    row('1','其他人','周日',false,'older boundary')];
  const tab = {url:async()=> 'https://www.douyin.com/chat?isPopup=1',title:async()=> '布鲁斯知识分享月群u',
    evaluate:async fn => fn.toString().includes('groupVisible') ? {groupVisible:true,list:true} : {rows,top:0,height:900,total:900}};
  await assert.rejects(capture(tab, {}, {}, FixedDate), /Grouped message date conflicts/);
});

test('grouped row with no older explicit sender fails closed', async () => {
  const rows = [row('2',null,'今天',true,'selected orphan'),
    {...row('1',null,'周日',false,'older boundary'),system:true}];
  const tab = {url:async()=> 'https://www.douyin.com/chat?isPopup=1',title:async()=> '布鲁斯知识分享月群u',
    evaluate:async fn => fn.toString().includes('groupVisible') ? {groupVisible:true,list:true} : {rows,top:0,height:900,total:900}};
  await assert.rejects(capture(tab, {}, {}, FixedDate), /Missing older explicit sender/);
});
