// 前端交错操作端到端回归测试（jsdom + 真实 Flask 服务）。
// 用法（先装 jsdom）：
//   npm install --no-save jsdom
//   bash tests/run_e2e_ui.sh          # 自动起服务、跑完自动停
const { JSDOM } = require('jsdom');
const API = process.env.JACQUARD_URL || 'http://127.0.0.1:8765';
const assert = (c, m) => { if (!c) throw new Error('ASSERT: ' + m); };
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function main() {
  const pageHtml = await (await fetch(API + '/')).text();
  const controls = { delays: [] };   // [{test: fn(url, method), ms}]
  const dom = new JSDOM(pageHtml, {
    url: API + '/', runScripts: 'dangerously', pretendToBeVisual: true,
    beforeParse(window) {
      window.__controls = controls;
      window.fetch = async (url, opts = {}) => {
        const u = String(url).startsWith('http') ? String(url) : API + String(url);
        const method = (opts.method || 'GET').toUpperCase();
        let extra = 0;
        for (const d of controls.delays) {
          if (d.test(u, method)) extra += d.ms;
        }
        if (extra) await sleep(extra);
        return fetch(u, opts);
      };
    },
  });
  const { window } = dom;
  const document = window.document;
  const $ = (id) => document.getElementById(id);
  const errors = [];
  window.addEventListener('error', e => errors.push('error: ' + e.message));
  const unhandled = [];
  window.addEventListener('unhandledrejection', e => unhandled.push('rejection: ' + (e.reason && e.reason.message)));
  await sleep(400);

  async function reqJson(path, opts) {
    const r = await fetch(API + path, opts);
    return { status: r.status, body: await r.json().catch(() => ({})) };
  }
  async function create(text, limit = 2) {
    const r = await reqJson('/api/patterns', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ grid_text: text, max_float: limit }) });
    return r.body.id;
  }
  const record = (pid, row, gaps) => fetch(`${API}/api/patterns/${pid}/rows/${row}/record`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ gaps }) });
  async function state(pid) { return (await reqJson(`/api/patterns/${pid}`)).body; }
  async function waitDone(jobId, timeout = 8000) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      const j = (await reqJson(`/api/jobs/${jobId}`)).body;
      if (j.status !== 'running') return j;
      await sleep(150);
    }
    throw new Error('job timeout');
  }
  async function click(el) { el.click(); await sleep(50); }
  function liFor(pid) {
    const lis = [...document.querySelectorAll('#patList li')];
    return lis.find(li => li.innerHTML.includes('#' + pid + '\u3000'));
  }

  const big = Array(24).fill("ABBAABBAABBAABBA").join("\n");
  const a = await create(big, 2);
  const b = await create("ABBA\nBBAA\nABBA", 2);
  await record(b, 0, [2]);
  await record(b, 1, [1]);
  console.log('A=' + a, 'B=' + b);

  // ---- initial list ----
  await sleep(400);
  await window.loadPatterns();
  await sleep(400);
  assert(liFor(a) && liFor(b), 'both patterns listed');

  // ---- Open A (2nd item, list DESC) ----
  await click(liFor(a));
  await sleep(600);
  assert($('metaLine').textContent.includes('#' + a), 'A loaded');
  assert(!$('solveBtn').disabled, 'A solve enabled before run');

  // ---- A solve starts; should be locked while A running ----
  await click($('solveBtn'));
  await sleep(300);
  assert($('solveBtn').disabled, 'A solve locked while running');
  assert($('solveStatus').textContent.includes('求解中'), 'A shows solving');

  // A still calculating: no solution yet
  const aStBefore = await state(a);
  assert(!aStBefore.solution, 'A still has no solution before finish');

  // ---- Switch to B while A still running: B solve enabled; B can run and show first ----
  await click(liFor(b));
  await sleep(600);
  assert($('metaLine').textContent.includes('#' + b), 'B loaded');
  assert(!$('solveBtn').disabled, 'B solve must be enabled while A solving');
  assert(!$('unravelBtn').disabled && !$('recordBtn').disabled, 'B record/unravel enabled');

  await click($('solveBtn'));
  await sleep(1600);
  const bannerB = $('mainBanner').textContent;
  console.log('B banner:', bannerB);
  assert(bannerB.includes('拆'), 'B plan displayed while A still calculating');
  const bSt = await state(b);
  assert(bSt.solution && bSt.solution.version === bSt.version, 'B solution saved and valid');

  // ---- A finishes late while viewing B: must not override B page ----
  // wait for A completion (SOLVE_DELAY 1s + ~0.6s)
  await sleep(2500);
  const bannerAfterA = $('mainBanner').textContent;
  console.log('B banner after A finished:', bannerAfterA);
  assert(bannerAfterA.includes('拆'), 'B plan remains; A late response did not replace it');
  assert($('metaLine').textContent.includes('#' + b), 'still on B');
  const aSt = await state(a);
  assert(aSt.solution && aSt.solution.version === aSt.version, 'A solution eventually saved independently');

  // ---- Return to A: solution shown directly, no recompute needed ----
  await click(liFor(a));
  await sleep(800);
  const bannerA = $('mainBanner').textContent;
  console.log('A banner on return:', bannerA);
  assert(bannerA.includes('拆'), 'A plan shown on return');
  assert(!$('solveBtn').disabled, 'A solve button not locked on return');
  assert($('solveStatus').textContent.trim() === '', 'A solveStatus cleared');

  // ---- Same-version patterns keep separate results ----
  const c = await create("ABBA\nBBAA", 2);
  const d = await create("ABBA\nBBAA", 2);
  await window.loadPatterns();
  await sleep(400);
  // click D (newest at index 0), solve, while C solved via API concurrently
  await click(liFor(d));
  await sleep(500);
  assert($('metaLine').textContent.includes('#' + d), 'D loaded (same grid as C)');
  // Start C solve through API too (synchronously), same solve time
  const cSolve = await reqJson(`/api/patterns/${c}/solve`, { method: 'POST' });
  await click($('solveBtn'));
  await sleep(1500);
  const cDone = await waitDone(cSolve.body.job_id);
  const cSt = await state(c);
  const dSt = await state(d);
  console.log('C solution version valid:', !!cSt.solution && cSt.solution.version === cSt.version);
  console.log('D solution version valid:', !!dSt.solution && dSt.solution.version === dSt.version);
  assert(cSt.solution && dSt.solution, 'both C and D have own solutions');
  assert(cSt.version === dSt.version, 'same version number');
  assert($('mainBanner').textContent.includes('拆'), 'D plan visible, not C response overriding');

  // ---- Rapid clicks: only last selection opens ----
  // E is brand new (not in client cache) -> its data cannot load instantly
  const e = await create("ABBA\nBBAA", 2);
  await window.loadPatterns();
  await sleep(400);
  assert(liFor(e), 'E listed');
  // Add fetch delay for solve-status so earlier selection response arrives late
  controls.delays.push({ test: (u, m) => m === 'GET' && u.includes('/solve-status'), ms: 1200 });
  await click(liFor(b));
  await sleep(20);
  await click(liFor(e));   // last click wins
  await sleep(100);
  // E not loaded yet: buttons must stay locked (cannot send to B)
  assert($('solveBtn').disabled, 'solve locked while new pattern E not loaded');
  assert($('recordBtn').disabled, 'record locked while new pattern E not loaded');
  assert($('unravelBtn').disabled, 'unravel locked while new pattern E not loaded');
  await sleep(1800);
  assert($('metaLine').textContent.includes('#' + e), 'only last clicked pattern E opens');
  // clear delays
  controls.delays.length = 0;

  // ---- Clicking record before a new (uncached) pattern loads must not hit previous ----
  const f = await create("ABBA\nBBAA", 2);
  await window.loadPatterns();
  await sleep(300);
  controls.delays.push({ test: (u, m) => m === 'GET' && u.includes('/solve-status'), ms: 1500 });
  const eBefore = (await state(e)).version;
  await click(liFor(f));   // uncached, delayed
  await sleep(100);
  await click($('recordBtn'));   // disabled; must be a no-op
  await sleep(300);
  const eAfter = (await state(e)).version;
  console.log('previous pattern E version before/after record click:', eBefore, eAfter);
  assert(eBefore === eAfter, 'record not sent to previous pattern E while F loading');
  await sleep(1800);
  assert($('metaLine').textContent.includes('#' + f), 'F loaded');
  controls.delays.length = 0;

  // ---- In-flight record issued against B, switch to D before response; late response must not alter D view ----
  await click(liFor(b));
  await sleep(600);
  assert($('metaLine').textContent.includes('#' + b), 'B loaded before in-flight record test');
  controls.delays.push({ test: (u, m) => u.includes('/rows/') && u.includes('/record') && m === 'POST', ms: 1500 });
  // record the next un-woven row on B
  const bWovenBefore = (await state(b)).woven_count;
  $('rowIdx').value = String(bWovenBefore);
  await click($('recordBtn'));
  await sleep(100);
  await click(liFor(d));
  await sleep(2000);
  assert($('metaLine').textContent.includes('#' + d), 'still viewing D after late record response');
  const dBannerLate = $('mainBanner').textContent;
  console.log('D banner after late B record:', dBannerLate);
  assert(dBannerLate.includes('拆'), 'D plan still shown; B late response did not replace it');
  assert(!$('recordMsg').textContent.includes('实录已保存'), 'B record success message not shown on D page');
  const bAfterRec = await state(b);
  console.log('B woven before/after:', bWovenBefore, bAfterRec.woven_count);
  assert(bAfterRec.woven_count === bWovenBefore + 1, 'in-flight record still processed for origin B');
  controls.delays.length = 0;

  // ---- Late stale warning for A must not override D while viewing D ----
  // Issue A solve, then unravel on A (invalidates), switch to D; warning must not show on D.
  await record(a, 0, []);   // 给 A 一条实录，之后才能报拆
  const aSt0 = await state(a);
  const aSolve = await reqJson(`/api/patterns/${a}/solve`, { method: 'POST' });
  const unr = await fetch(`${API}/api/patterns/${a}/unravel`, { method: 'POST' });
  const aDone = await waitDone(aSolve.body.job_id);
  console.log('A late job status:', aDone.status);
  await sleep(500);
  assert($('metaLine').textContent.includes('#' + d), 'still D');
  assert($('mainBanner').textContent.includes('拆'), 'D plan not covered by A stale warning');
  assert(!$('mainBanner').textContent.includes('过期'), 'no stale banner on D page');
  const aSt1 = await state(a);
  assert(aSt1.solution === null, 'A stale result not saved');

  // ---- Robustness: reopening A after stale shows warning for A itself ----
  await click(liFor(a));
  await sleep(700);
  console.log('A reopen banner:', $('mainBanner').textContent);
  assert($('mainBanner').textContent.includes('过期') || $('mainBanner').textContent.includes('变化'), 'A shows its own stale warning on return');

  console.log('page errors:', errors, 'unhandled:', unhandled);
  assert(errors.length === 0 && unhandled.length === 0, 'no JS errors');
  console.log('ALL JSDOM E2E CHECKS PASSED');
  dom.window.close();
}

main().catch(e => { console.error('FAILED:', e.message); process.exit(1); });
