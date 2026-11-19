'use strict';

// Concurrent GoodGoodTools adapter. One browser context, one page per video.
// Input JSON on stdin; stdout is a JSON array of per-video outcomes. No email.
const fs = require('node:fs');
const { chromium } = require(process.env.GOODGOODTOOLS_PLAYWRIGHT_CORE || 'playwright-core');
const SITE = 'https://goodgoodtools.com/douyin-subtitle.html';
const request = JSON.parse(fs.readFileSync(0, 'utf8'));
const deadline = Date.now() + request.timeout * 1000;
const remaining = () => Math.max(1000, deadline - Date.now());
const videoId = url => (url.match(/(?:www\.)?douyin\.com\/video\/(\d{15,22})(?:[/?#]|$)/) || [])[1];

async function matchingItem(page, video_id) {
  const items = await page.locator('#queueList .queue-item').all();
  for (const item of items) {
    const taskURL = (await item.locator('.queue-meta').innerText()).split(' · ', 1)[0].trim();
    if (videoId(taskURL) === video_id) return { item, taskURL };
  }
  return null;
}

async function processVideo(context, video_id, submit) {
  const page = await context.newPage();
  try {
    await page.goto(SITE, { waitUntil: 'domcontentloaded', timeout: remaining() });
    await page.evaluate(() => refreshTasks());
    let match = await matchingItem(page, video_id);
    if (!match && !submit) return { video_id, status: 'pending', error: 'No matching video in queue' };
    if (!match) {
      await page.locator('#urls').fill(`https://www.douyin.com/video/${video_id}`);
      await page.locator('#email').fill('');
      await page.locator('#submit').click();
      await page.waitForFunction(() => !document.querySelector('#submit').disabled, { timeout: remaining() });
      if ((await page.locator('#progress').innerText()).includes('❌')) {
        return { video_id, status: 'error', error: 'GoodGoodTools rejected submission' };
      }
    }
    while (Date.now() < deadline) {
      await page.evaluate(() => refreshTasks());
      match = await matchingItem(page, video_id);
      if (match) {
        const { item, taskURL } = match;
        const state = await item.locator('.queue-state').getAttribute('class') || '';
        if (state.includes('status-failed')) return { video_id, status: 'error', error: 'GoodGoodTools task failed' };
        if (state.includes('status-done')) {
          const title = await item.locator('.queue-title').getAttribute('title') || '';
          const button = item.getByRole('button', { name: '查看结果 ↑' });
          const taskId = (await button.getAttribute('onclick') || '').match(/showResult\('([^']+)'\)/)?.[1];
          if (!taskId) return { video_id, status: 'error', error: 'GoodGoodTools result button changed' };
          const [response] = await Promise.all([
            page.waitForResponse(r => r.url().endsWith(`/api/result/${taskId}`), { timeout: remaining() }),
            button.click(),
          ]);
          if (!response.ok()) return { video_id, status: 'error', error: 'GoodGoodTools result fetch failed' };
          const result = await response.json();
          await page.waitForFunction(
            ({ id, subtitles }) => currentTaskId === id && document.querySelector('#sub').textContent === subtitles,
            { id: taskId, subtitles: (result.timed_subtitles || []).join('\n') },
            { timeout: remaining() },
          );
          return { video_id, status: 'ok', task_url: taskURL, title, raw: await page.locator('#raw').innerText(), subtitle: await page.locator('#sub').innerText() };
        }
      }
      await page.waitForTimeout(Math.min(1000, remaining()));
    }
    return { video_id, status: 'pending', error: 'Queue did not finish before timeout; task was not resubmitted' };
  } finally {
    await page.close();
  }
}

(async () => {
  const endpoint = process.env.GOODGOODTOOLS_CDP_URL;
  let browser;
  let context;
  if (endpoint) {
    browser = await chromium.connectOverCDP(endpoint);
    context = browser.contexts()[0];
    if (!context) throw Error('CDP browser has no default context');
  } else {
    const profile = process.env.GOODGOODTOOLS_PROFILE || `${process.env.HOME}/.cache/goodgoodtools-chrome`;
    context = await chromium.launchPersistentContext(profile, {
      headless: true,
      ...(process.env.GOODGOODTOOLS_CHROME_PATH ? { executablePath: process.env.GOODGOODTOOLS_CHROME_PATH } : {}),
    });
  }
  const single = Boolean(request.video_id);
  const videos = single ? [request.video_id] : request.videos;
  const outcomes = [];
  const limit = Math.max(1, Math.min(request.max_concurrency || 2, videos.length));
  let index = 0;
  const workers = Array.from({ length: limit }, async () => {
    while (index < videos.length) {
      const video_id = videos[index++];
      outcomes.push(await processVideo(context, video_id, request.submit));
    }
  });
  await Promise.all(workers);
  process.stdout.write(JSON.stringify(single ? outcomes[0] : outcomes));
  if (browser) await browser.close();
  else await context.close();
})().catch(error => { console.error(error.message); process.exitCode = 1; });
