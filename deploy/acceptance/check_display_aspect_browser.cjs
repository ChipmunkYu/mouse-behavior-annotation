// 本次隔离站浏览器验收；使用外部临时 Playwright，不增加产品依赖。
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE);
const [phase, accountPath, samplesPath, output] = process.argv.slice(2);
assert(['before', 'after'].includes(phase));
const account = JSON.parse(fs.readFileSync(accountPath, 'utf8'));
const samples = JSON.parse(fs.readFileSync(samplesPath, 'utf8'));
fs.mkdirSync(output, { recursive: true });
const frontend = 'http://127.0.0.1:15181';
const apiBase = 'http://127.0.0.1:18081/api';

(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    page.setDefaultTimeout(10000);
    page.setDefaultNavigationTimeout(15000);
    await page.addInitScript(() => {
      const draw = CanvasRenderingContext2D.prototype.strokeRect;
      const clear = CanvasRenderingContext2D.prototype.clearRect;
      const arc = CanvasRenderingContext2D.prototype.arc;
      window.__boxes = []; window.__points = [];
      CanvasRenderingContext2D.prototype.clearRect = function (...args) {
        if (this.canvas.classList.contains('detection-overlay')) { window.__boxes = []; window.__points = []; }
        return clear.apply(this, args);
      };
      CanvasRenderingContext2D.prototype.strokeRect = function (...args) {
        if (this.canvas.classList.contains('detection-overlay')) window.__boxes.push(args);
        return draw.apply(this, args);
      };
      CanvasRenderingContext2D.prototype.arc = function (...args) {
        if (this.canvas.classList.contains('detection-overlay')) window.__points.push(args);
        return arc.apply(this, args);
      };
    });
    await page.goto(frontend + '/login');
    await page.getByLabel('用户名', { exact: true }).fill(account.username);
    await page.getByLabel('密码', { exact: true }).fill(account.password);
    await page.getByRole('button', { name: '登录', exact: true }).click();
    await page.waitForURL('**/projects');
    const token = await page.evaluate(() => localStorage.getItem('mba_token'));
    const api = async (route) => {
      const response = await page.request.get(apiBase + route, { headers: { Authorization: 'Bearer ' + token } });
      assert(response.ok(), route + ': HTTP ' + response.status());
      return response.json();
    };
    const results = { phase, samples: [], viewport_checks: [] };
    for (const sample of samples) {
      const video = await api(`/projects/2/videos/${sample.video_id}`);
      assert.equal(video.filename, phase === 'before' ? 'clip.mp4' : `clip-${sample.batch_id}.mp4`);
      await page.goto(`${frontend}/projects/2/annotate/${sample.video_id}?t=0`);
      await page.waitForFunction(() => {
        const video = document.querySelector('.judgment-player video');
        return video && video.readyState >= 2 && video.currentSrc.startsWith('blob:');
      });
      const playback = await page.evaluate(async () => {
        const video = document.querySelector('.judgment-player video');
        await video.play();
        await new Promise(resolve => setTimeout(resolve, 70));
        video.pause();
        const advanced = video.currentTime > 0;
        await new Promise(resolve => { video.addEventListener('seeked', resolve, { once: true }); video.currentTime = 0; });
        return { advanced, width: video.videoWidth, height: video.videoHeight };
      });
      assert(playback.advanced, 'video did not play');
      const detections = await api(`/projects/2/videos/${sample.video_id}/detections?start_frame=0&end_frame=0`);
      const boxed = detections.detections.find(item => item.box_xyxy_px?.length === 4);
      assert(boxed, 'real sample omitted frame-0 boxes');
      await page.waitForFunction(() => window.__boxes.length > 0);
      results.samples.push({ video_id: sample.video_id, filename: video.filename, playback });
      if (phase === 'before' && sample.source_video_id === 695) {
        const withPoint = detections.detections.flatMap(item => item.keypoints || [])
          .find(point => (point.confidence ?? 1) >= .15 && Number.isFinite(point.x_px ?? point.x));
        if (withPoint) await page.getByRole('checkbox', { name: '关键点', exact: true }).check();
        for (const width of [1440, 800, 430, 280]) {
          await page.setViewportSize({ width, height: 1000 });
          await page.waitForTimeout(150);
          const geometry = await page.evaluate(({ box, point, sourceW, sourceH }) => {
            const video = document.querySelector('.judgment-player video');
            const canvas = document.querySelector('.detection-overlay');
            const vr = video.getBoundingClientRect(), cr = canvas.getBoundingClientRect();
            const ratio = Math.min(vr.width / video.videoWidth, vr.height / video.videoHeight);
            const sx = video.videoWidth * ratio / sourceW, sy = video.videoHeight * ratio / sourceH;
            const ox = vr.left - cr.left + (vr.width - video.videoWidth * ratio) / 2;
            const oy = vr.top - cr.top + (vr.height - video.videoHeight * ratio) / 2;
            const expected = [ox + box[0] * sx, oy + box[1] * sy, (box[2] - box[0]) * sx, (box[3] - box[1]) * sy];
            const boxError = Math.min(...window.__boxes.map(actual => Math.max(...actual.map((v, i) => Math.abs(v - expected[i])))));
            const pointError = point ? Math.min(...window.__points.map(actual => Math.hypot(
              actual[0] - ox - (point.x_px ?? point.x) * sx,
              actual[1] - oy - (point.y_px ?? point.y) * sy))) : null;
            return { viewport: innerWidth, object_fit: getComputedStyle(video).objectFit,
              box_error_px: boxError, keypoint_error_px: pointError };
          }, { box: boxed.box_xyxy_px, point: withPoint || null, sourceW: video.width, sourceH: video.height });
          assert(geometry.box_error_px < 1, 'box drift: ' + JSON.stringify(geometry));
          if (withPoint) assert(geometry.keypoint_error_px < 1, 'keypoint drift');
          results.viewport_checks.push(geometry);
        }
        await page.setViewportSize({ width: 1440, height: 1000 });
        await page.locator('#judgment-category-' + sample.video_id).selectOption({ label: '个体行为 / Static' });
        const click = await page.evaluate(({ box, sourceW, sourceH }) => {
          const vr = document.querySelector('.judgment-player video').getBoundingClientRect();
          const scale = Math.min(vr.width / sourceW, vr.height / sourceH);
          return { x: vr.left + (vr.width - sourceW * scale) / 2 + (box[0] + box[2]) / 2 * scale,
            y: vr.top + (vr.height - sourceH * scale) / 2 + (box[1] + box[3]) / 2 * scale };
        }, { box: boxed.box_xyxy_px, sourceW: video.width, sourceH: video.height });
        await page.mouse.click(click.x, click.y);
        const saved = page.waitForResponse(response => response.url().endsWith(`/videos/${sample.video_id}/judgment`) && response.request().method() === 'PUT');
        await page.getByRole('button', { name: '保存修改', exact: true }).click();
        const response = await saved;
        assert(response.ok(), 'judgment save failed');
        const judgment = await response.json();
        assert(judgment.selection.mouse_ids.includes(boxed.display_track_id), 'canvas click selected a different track');
        await page.reload();
        await page.waitForFunction(() => document.querySelector('video')?.readyState >= 2);
        const reopened = await api(`/projects/2/videos/${sample.video_id}/judgment`);
        assert.deepEqual(reopened.selection, judgment.selection);
        results.saved_selection = { video_id: sample.video_id, selection: judgment.selection, reopened: true };
      }
    }
    await page.goto(frontend + '/projects/2/videos');
    await page.getByRole('tab', { name: '全部', exact: true }).click();
    await page.getByText(phase === 'before' ? 'clip.mp4' : `clip-${samples[0].batch_id}.mp4`, { exact: true }).first().waitFor();
    await page.screenshot({ path: path.join(output, phase + '-list.png'), fullPage: true });
    fs.writeFileSync(path.join(output, phase + '-browser.json'), JSON.stringify(results, null, 2));
    console.log('BROWSER_' + phase.toUpperCase() + '_PASSED');
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message.replaceAll(account.password, '<redacted>')); process.exitCode = 1; });
