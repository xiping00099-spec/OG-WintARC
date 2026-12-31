/* creator.js - Creator page only. The Phoenix opening (emerge, cross the whole screen with a violet/gold particle trail, land above the
   profile), the content reveal, floating-character interactions. Respects reduced motion, pauses when the tab is hidden, and the page is
   complete without it: boot.js only holds the content back when this script is expected to run, and CSS releases it if it never does. */
(function () {
  'use strict';
  var root = document.querySelector('[data-cr]');
  if (!root) return;
  var d = document.documentElement;
  d.classList.add('cr-armed');

  var reduce = d.getAttribute('data-motion') === 'reduce' || (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  var small = Math.min(window.innerWidth, window.innerHeight) < 600 || (window.matchMedia && matchMedia('(pointer: coarse)').matches);
  var canvas = root.querySelector('.cr-fx'), ctx = canvas && canvas.getContext && canvas.getContext('2d');
  var fly = root.querySelector('[data-phx-fly]'), gate = root.querySelector('[data-cr-gate]'), perch = root.querySelector('[data-cr-perch]');
  var enter = root.querySelector('[data-cr-enter]'), skip = root.querySelector('[data-cr-skip]'), nameEl = document.getElementById('creator-name');
  var VIOLET = ['167,139,250', '139,92,246', '196,181,253', '109,63,224'], GOLD = ['217,180,90', '240,212,138', '255,240,184', '233,196,106'];
  var parts = [], raf = 0, last = 0, W = 0, H = 0, dpr = 1, running = false, flightDone = false;
  var MAX = small ? 100 : 190;

  /* ---------- canvas + particles ---------- */
  function size() {
    if (!canvas) return;
    dpr = Math.min(window.devicePixelRatio || 1, small ? 1.25 : 1.5);
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  function spawn(x, y, vx, vy, life, r, pal, wisp) {
    if (parts.length >= MAX) parts.shift();
    parts.push({ x: x, y: y, vx: vx, vy: vy, life: life, age: 0, r: r, w: !!wisp, c: pal[(Math.random() * pal.length) | 0] });
  }
  function burst(x, y, n, speed) {
    for (var i = 0; i < n; i++) {
      var a = Math.random() * 6.283, s = speed * (0.35 + Math.random() * 0.9);
      spawn(x, y, Math.cos(a) * s, Math.sin(a) * s - speed * 0.12, 0.7 + Math.random() * 0.7, 1.4 + Math.random() * 2.6, Math.random() < 0.55 ? GOLD : VIOLET);
    }
    kick();
  }
  function stepParts(dt) {
    for (var i = parts.length - 1; i >= 0; i--) {
      var p = parts[i]; p.age += dt;
      if (p.age >= p.life) { parts.splice(i, 1); continue; }
      p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= 0.985; p.vy = p.vy * 0.985 - 6 * dt;
    }
  }
  function draw() {
    ctx.clearRect(0, 0, W, H);
    ctx.globalCompositeOperation = 'lighter';
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i], k = 1 - p.age / p.life, a = k * k;
      if (p.w) {   /* wisp: one soft glow only: these form the continuous ribbon behind the Phoenix */
        ctx.fillStyle = 'rgba(' + p.c + ',' + (0.17 * a).toFixed(3) + ')';
        ctx.beginPath(); ctx.arc(p.x, p.y, p.r * (0.55 + k * 0.45), 0, 6.283); ctx.fill();
        continue;
      }
      if (!small || p.r > 2.4) {   /* the soft glow ring is the costly part: phones only draw it for the biggest sparks */
        ctx.fillStyle = 'rgba(' + p.c + ',' + (0.14 * a).toFixed(3) + ')';
        ctx.beginPath(); ctx.arc(p.x, p.y, p.r * 3.1 * (0.5 + k * 0.5), 0, 6.283); ctx.fill();
      }
      ctx.fillStyle = 'rgba(' + p.c + ',' + (0.9 * a).toFixed(3) + ')';
      ctx.beginPath(); ctx.arc(p.x, p.y, p.r * (0.45 + k * 0.55), 0, 6.283); ctx.fill();       /* core */
    }
    ctx.globalCompositeOperation = 'source-over';
  }
  function loop(t) {
    raf = 0;
    if (!ctx || document.hidden) { running = false; return; }
    var dt = Math.min(0.05, (t - (last || t)) / 1000); last = t;
    if (flight) flightStep(t);
    stepParts(dt); draw();
    if (flight || parts.length) raf = requestAnimationFrame(loop); else { running = false; ctx.clearRect(0, 0, W, H); last = 0; }
  }
  function kick() { if (ctx && !running && !reduce) { running = true; last = 0; raf = requestAnimationFrame(loop); } }

  /* ---------- the flight ---------- */
  var flight = null;
  function catmull(p, t) {   /* Catmull-Rom spline through points p[0..n], t in [0,1] */
    var n = p.length - 1, f = t * n, i = Math.min(n - 1, Math.floor(f)), u = f - i;
    var p0 = p[Math.max(0, i - 1)], p1 = p[i], p2 = p[i + 1], p3 = p[Math.min(n, i + 2)], u2 = u * u, u3 = u2 * u;
    function c(a, b, cc, e) { return 0.5 * ((2 * b) + (-a + cc) * u + (2 * a - 5 * b + 4 * cc - e) * u2 + (-a + 3 * b - 3 * cc + e) * u3); }
    return { x: c(p0.x, p1.x, p2.x, p3.x), y: c(p0.y, p1.y, p2.y, p3.y) };
  }
  function ease(t) { return 0.5 - 0.5 * Math.cos(Math.PI * t); }

  function startFlight() {
    if (flight) return;
    window.scrollTo(0, 0);
    if (canvas.width !== Math.round(window.innerWidth * dpr)) size();   /* already sized at the gate: re-allocating a canvas mid-animation causes a hitch */
    var pr = perch.getBoundingClientRect(), end = { x: pr.left + pr.width / 2, y: pr.top + pr.height / 2 };
    var fw = Math.round(Math.min(460, Math.max(240, W * (small ? 0.72 : 0.36)))), fh = fw * 970 / 948;
    fly.style.width = fw + 'px';
    var pts = [{ x: W * 0.5, y: H * 0.56 }, { x: W * 0.16, y: H * 0.7 }, { x: W * 0.22, y: H * 0.2 }, { x: W * 0.84, y: H * 0.26 },
               { x: W * 0.86, y: H * 0.74 }, { x: (W * 0.5 + end.x) / 2 + W * 0.1, y: (H * 0.5 + end.y) / 2 }, end];
    flight = { t0: 0, dur: small ? 3300 : 3900, emerge: 750, pts: pts, fw: fw, fh: fh, end: end, endScale: pr.width / fw, ang: 0, flip: 1, trail: 0, prev: pts[0] };
    gate.classList.add('leaving');
    fly.style.opacity = '1';
    burst(pts[0].x, pts[0].y, small ? 40 : 70, 150);
    kick();
  }
  function flightStep(t) {
    var f = flight;
    if (!f.t0) f.t0 = t;
    var el = t - f.t0, em = Math.min(1, el / f.emerge), u = Math.max(0, Math.min(1, (el - f.emerge * 0.55) / f.dur)), e = ease(u);
    var pos = catmull(f.pts, e), nxt = catmull(f.pts, Math.min(1, e + 0.01));
    var dx = nxt.x - pos.x, dy = nxt.y - pos.y;
    var flip = dx < -0.2 ? -1 : (dx > 0.2 ? 1 : f.flip);
    var target = Math.atan2(dy, Math.abs(dx) < 0.01 ? 0.01 : Math.abs(dx)) * (flip > 0 ? 1 : -1);
    target = Math.max(-0.7, Math.min(0.7, target));
    f.ang += (target - f.ang) * 0.12; f.flip = flip;
    var s = (0.6 + 0.4 * ease(em)) * (u > 0.86 ? 1 + (f.endScale - 1) * ease((u - 0.86) / 0.14) : 1);   /* never starts tiny: growing a raster layer 5x forces a re-render */
    fly.style.opacity = String(Math.min(1, em * 1.6));
    fly.style.transform = 'translate3d(' + (pos.x - f.fw / 2).toFixed(1) + 'px,' + (pos.y - f.fh / 2).toFixed(1) + 'px,0) rotate(' + (f.ang * 57.2958).toFixed(1) + 'deg) scale(' + (flip * s).toFixed(3) + ',' + s.toFixed(3) + ')';
    /* particle trail from the tail, denser when it moves fast */
    var sp = Math.hypot(pos.x - f.prev.x, pos.y - f.prev.y); f.prev = pos;
    f.trail += Math.min(small ? 1.6 : 3.2, 0.7 + sp * 0.07);
    spawn(pos.x - Math.cos(f.ang * flip) * f.fw * s * 0.3 * (flip > 0 ? 1 : -1), pos.y + f.fh * s * 0.12, -dx * 3, -dy * 3, 0.55 + Math.random() * 0.25, (small ? 7 : 10) + Math.random() * 6, Math.random() < 0.55 ? VIOLET : GOLD, true);
    while (f.trail >= 1) {
      f.trail -= 1;
      var back = f.fw * s * 0.36 * (flip > 0 ? -1 : 1), tx = pos.x + back * Math.cos(f.ang * flip) - (Math.random() - 0.5) * 8, ty = pos.y + back * Math.sin(f.ang * flip) + f.fh * s * 0.14 + (Math.random() - 0.5) * 10;
      spawn(tx, ty, -dx * 8 + (Math.random() - 0.5) * 34, -dy * 8 + (Math.random() - 0.5) * 34 - 8, 0.55 + Math.random() * 0.75, 1.1 + Math.random() * 2.6, Math.random() < 0.5 ? VIOLET : GOLD);
    }
    if (u >= 1 && el > f.emerge) finish(true);
  }

  /* ---------- finishing: land, then reveal ---------- */
  function finish(animated) {
    if (flightDone) return; flightDone = true;
    var f = flight; flight = null;
    var pr = perch.getBoundingClientRect();
    fly.style.opacity = '0';
    gate.classList.add('leaving');
    d.classList.remove('cin-pending', 'cr-lock');
    d.classList.add('cr-live');
    try { sessionStorage.setItem('wa.phoenix', '1'); sessionStorage.removeItem('wa.phoenixForce'); } catch (e) {}
    if (animated && !reduce) burst(pr.left + pr.width / 2, pr.top + pr.height / 2, small ? 50 : 90, 190);
    if (nameEl) { try { nameEl.focus({ preventScroll: true }); } catch (e) {} }
  }

  /* ---------- the gate ---------- */
  function setupGate() {
    window.scrollTo(0, 0);
    d.classList.add('cr-lock');
    size();
    if (enter) { enter.addEventListener('click', startFlight); try { enter.focus({ preventScroll: true }); } catch (e) {} }
    if (skip) skip.addEventListener('click', function () { finish(false); });
    gate.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { finish(false); return; }
      if (e.key === 'Tab' && enter && skip) {   /* keep focus inside the dialog */
        if (e.shiftKey && document.activeElement === enter) { e.preventDefault(); skip.focus(); }
        else if (!e.shiftKey && document.activeElement === skip) { e.preventDefault(); enter.focus(); }
      }
    });
  }

  /* ---------- floating characters: parallax + gentle interactions ---------- */
  function poke(el) {
    el.classList.remove('poke'); void el.offsetWidth; el.classList.add('poke');
    var r = el.getBoundingClientRect();
    if (!reduce) { size(); burst(r.left + r.width / 2, r.top + r.height / 2, small ? 14 : 26, 90); }
    setTimeout(function () { el.classList.remove('poke'); }, 1000);
  }
  function setupCharacters() {
    var chars = root.querySelectorAll('[data-char]');
    for (var i = 0; i < chars.length; i++) (function (el) {
      el.addEventListener('click', function () { poke(el); });
      if (!small) el.addEventListener('pointerenter', function () { if (!el.classList.contains('poke')) poke(el); });
    })(chars[i]);
    if (reduce || small) return;
    var ticking = false, mx = 0, my = 0;
    window.addEventListener('pointermove', function (e) {
      mx = (e.clientX / window.innerWidth - 0.5) * 2; my = (e.clientY / window.innerHeight - 0.5) * 2;
      if (!ticking) { ticking = true; requestAnimationFrame(function () { ticking = false; root.style.setProperty('--mx', mx.toFixed(3)); root.style.setProperty('--my', my.toFixed(3)); }); }
    }, { passive: true });
  }
  function setupReplay() {
    var b = root.querySelector('[data-cr-replay]');
    if (b) b.addEventListener('click', function () { try { sessionStorage.setItem('wa.phoenixForce', '1'); sessionStorage.removeItem('wa.phoenix'); } catch (e) {} location.reload(); });
  }

  /* ---------- go ---------- */
  document.addEventListener('visibilitychange', function () {
    if (document.hidden && flight) finish(false);          /* never leave a half-played scene behind a hidden tab */
    else if (!document.hidden && parts.length) kick();
  });
  window.addEventListener('resize', function () { if (!flight) size(); });
  setupCharacters(); setupReplay();
  if (d.classList.contains('cin-pending') && gate && fly && perch && ctx && !reduce) setupGate();
  else { d.classList.remove('cin-pending'); d.classList.add('cr-live'); }
})();
