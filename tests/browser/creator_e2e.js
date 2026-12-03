// Real-browser checks for the Creator page opening (Phoenix) and its fail-safes. Uses made-up data only.
//   python tests/browser/serve_demo_phase2.py   (PORT=18091)      then      node creator_e2e.js
process.env.AWS_EXECUTION_ENV = 'AWS_Lambda_nodejs20.x';
const chromium = require('@sparticuz/chromium').default; const puppeteer = require('puppeteer-core');
const BASE = process.env.BASE || 'http://127.0.0.1:18091'; const sleep = ms => new Promise(r => setTimeout(r, ms));
let pass = 0, fail = 0; const ok = (name, cond, extra) => { cond ? pass++ : fail++; console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  -> ' + extra)); };
(async () => {
  const browser = await puppeteer.launch({ args: [...chromium.args.filter(a => a !== '--single-process' && a !== '--no-zygote'), '--no-sandbox', '--disable-dev-shm-usage'], executablePath: await chromium.executablePath(), headless: 'shell' });
  async function open(opts = {}) {
    const ctx = await browser.createBrowserContext(); const p = await ctx.newPage(); p.errs = [];
    p.on('pageerror', e => p.errs.push(e.message)); p.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) p.errs.push(m.text()); });
    if (opts.reduce) await p.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]);
    if (opts.pre) await p.evaluateOnNewDocument(opts.pre);
    if (opts.block) { await p.setRequestInterception(true); p.on('request', r => (r.url().includes(opts.block) ? r.abort() : r.continue())); }
    await p.setViewport(opts.vp || { width: 1280, height: 800 });
    await p.goto(BASE + '/about', { waitUntil: 'networkidle0' });
    return p;
  }
  const state = p => p.evaluate(() => {
    const d = document.documentElement, c = document.querySelector('.cr-content'), g = document.querySelector('[data-cr-gate]'), n = document.getElementById('creator-name');
    return { cls: d.className, content: getComputedStyle(c).visibility, contentOp: getComputedStyle(c).opacity, gate: getComputedStyle(g).display, flyOp: document.querySelector('[data-phx-fly]').style.opacity,
             active: document.activeElement && (document.activeElement.id || document.activeElement.className), seen: sessionStorage.getItem('wa.phoenix'), nameH: n.getBoundingClientRect().height, overflow: getComputedStyle(d).overflow };
  });

  // 1-2. first visit: the gate, then the whole film
  let p = await open(); await sleep(300); let s = await state(p);
  ok('first visit shows the gate and holds the content', s.cls.includes('cin-pending') && s.gate !== 'none' && s.content === 'hidden', JSON.stringify(s));
  ok('the entry button is focused and page scrolling is locked', /cr-enter/.test(s.active) && s.overflow === 'hidden', JSON.stringify(s));
  ok('content exists in the DOM while held (no layout surprises)', s.nameH > 20, s.nameH);
  await p.click('[data-cr-enter]');
  await sleep(600); s = await state(p);
  ok('the Phoenix is flying (visible) shortly after the click', parseFloat(s.flyOp) > 0.5 && s.cls.includes('cin-pending'), JSON.stringify(s));
  await p.waitForFunction(() => document.documentElement.classList.contains('cr-live'), { timeout: 15000 }).catch(() => {});
  await sleep(1500); s = await state(p);
  ok('after the landing the content is revealed and the gate is gone', s.cls.includes('cr-live') && !s.cls.includes('cin-pending') && s.content === 'visible' && s.gate === 'none', JSON.stringify(s));
  ok('the flying Phoenix is hidden and scrolling is restored', s.flyOp === '0' && !s.cls.includes('cr-lock') && s.overflow !== 'hidden', JSON.stringify(s));
  ok('keyboard focus moved to the creator name (screen readers announce it)', s.active === 'creator-name', s.active);
  ok('it is remembered for this tab', s.seen === '1', s.seen);
  const perch = await p.evaluate(() => { const a = document.querySelector('[data-cr-perch]').getBoundingClientRect(), h = document.getElementById('creator-name').getBoundingClientRect(); return a.bottom <= h.top + 30 && Math.abs((a.left + a.width / 2) - (h.left + h.width / 2)) < 60; });
  ok('the Phoenix perch sits directly above the creator name', perch === true, perch);
  ok('no JavaScript errors during the whole film', p.errs.length === 0, p.errs.join(' | '));
  // 3. second visit in the same tab: no film
  await p.goto(BASE + '/about', { waitUntil: 'networkidle0' }); await sleep(800); s = await state(p);
  ok('a second visit in the same tab skips the gate and shows the page at once', !s.cls.includes('cin-pending') && s.cls.includes('cr-live') && s.content === 'visible' && s.gate === 'none', JSON.stringify(s));
  // 4. replay
  await p.click('[data-cr-replay]'); await p.waitForFunction(() => document.documentElement.classList.contains('cin-pending'), { timeout: 8000 }).catch(() => {}); s = await state(p);
  ok('"Replay the Phoenix" brings the gate back', s.cls.includes('cin-pending') && s.gate !== 'none', JSON.stringify(s));
  await p.keyboard.press('Escape'); await sleep(800); s = await state(p);
  ok('Escape skips the film immediately', s.cls.includes('cr-live') && s.content === 'visible', JSON.stringify(s));
  await p.browserContext().close();

  // 5. Skip button
  p = await open(); await p.click('[data-cr-skip]'); await sleep(900); s = await state(p);
  ok('the Skip button reveals the page without the film', s.cls.includes('cr-live') && s.content === 'visible' && s.flyOp !== '1', JSON.stringify(s)); await p.browserContext().close();

  // 6. reduced motion: no gate, no film, everything visible
  p = await open({ reduce: true }); await sleep(600); s = await state(p);
  ok('reduced motion: no gate, no film, the page is simply there', !s.cls.includes('cin-pending') && s.content === 'visible' && s.gate === 'none', JSON.stringify(s));
  const still = await p.evaluate(() => [...document.querySelectorAll('.cr-float > div, .phx-wing, .cr-perch')].every(e => getComputedStyle(e).animationName === 'none' || getComputedStyle(e).animationDuration === '0s'));
  ok('reduced motion: floating characters and wings are still', still, still); await p.browserContext().close();

  // 7. the visitor chose "never" for the opening scene
  p = await open({ pre: () => { try { localStorage.setItem('wa.intro', 'never'); } catch (e) {} } }); await sleep(500); s = await state(p);
  ok('opening scene = never: no film', !s.cls.includes('cin-pending') && s.content === 'visible', JSON.stringify(s)); await p.browserContext().close();

  // 8. fail-safes
  const ctx = await browser.createBrowserContext(); p = await ctx.newPage(); await p.setJavaScriptEnabled(false); await p.setViewport({ width: 1280, height: 800 }); await p.goto(BASE + '/about', { waitUntil: 'networkidle0' });
  const noJs = await p.evaluate(() => { const c = document.querySelector('.cr-content'); return getComputedStyle(c).visibility === 'visible' && getComputedStyle(document.querySelector('[data-cr-gate]')).display === 'none' && c.innerText.includes('@TalkToArcane'); });
  ok('JavaScript disabled: the whole page is readable (nothing held back)', noJs === true, noJs); await ctx.close();
  p = await open({ block: 'creator.js' }); await sleep(5200); s = await state(p);
  ok('creator.js fails to load: CSS releases the content by itself after a few seconds', s.content === 'visible' && s.gate === 'none', JSON.stringify(s)); await p.browserContext().close();

  // 9. layout: nothing overlaps text, no sideways scrolling, on a desktop and a phone
  for (const [name, vp] of [['desktop', { width: 1280, height: 800 }], ['phone 360', { width: 360, height: 740, isMobile: true, hasTouch: true }]]) {
    p = await open({ vp, pre: () => { try { sessionStorage.setItem('wa.phoenix', '1'); } catch (e) {} } }); await sleep(1200);
    await p.evaluate(() => document.querySelectorAll('.reveal').forEach(e => e.classList.add('in'))); await sleep(900);
    const r = await p.evaluate(() => {
      const over = (a, b) => !(a.right <= b.left + 2 || a.left >= b.right - 2 || a.bottom <= b.top + 2 || a.top >= b.bottom - 2);
      const textRects = el => { const out = [], w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n; while ((n = w.nextNode())) { if (!n.textContent.trim()) continue; const r = document.createRange(); r.selectNodeContents(n); out.push(...r.getClientRects()); } return out; };
      const hits = []; document.querySelectorAll('.cr-float').forEach(f => { const fr = f.querySelector('svg').getBoundingClientRect();
        document.querySelectorAll('.cr-content p, .cr-content h1, .cr-content h2, .cr-content h3, .cr-links a, .stat, .handle').forEach(t => { if (textRects(t).some(tr => over(fr, tr))) hits.push(f.dataset.char + ' covers text of ' + (t.className || t.tagName)); });   /* the real glyph boxes, not the full-width block */
        document.querySelectorAll('.cr-card, .cr-pillar').forEach(t => { if (over(fr, t.getBoundingClientRect())) hits.push(f.dataset.char + ' over ' + t.className); }); });
      return { hits, sideways: document.documentElement.scrollWidth > window.innerWidth + 1 };
    });
    ok(`${name}: floating characters never cover text or cards`, r.hits.length === 0, r.hits.join(', '));
    ok(`${name}: no sideways scrolling`, !r.sideways, JSON.stringify(r)); await p.browserContext().close();
  }

  // 10. a character reacts when poked
  p = await open({ pre: () => { try { sessionStorage.setItem('wa.phoenix', '1'); } catch (e) {} } }); await sleep(1000);
  await p.evaluate(() => document.querySelector('.f-owl').scrollIntoView({ block: 'center' })); await sleep(600);
  await p.evaluate(() => document.querySelector('.f-owl').click()); await sleep(150);
  ok('poking a floating character plays its reaction', await p.evaluate(() => document.querySelector('.f-owl').classList.contains('poke')), 'no poke class'); await p.browserContext().close();

  await browser.close(); console.log(`\n${pass} passed, ${fail} failed`); process.exit(fail ? 1 : 0);
})().catch(e => { console.error('CRASH', e.message); process.exit(2); });
