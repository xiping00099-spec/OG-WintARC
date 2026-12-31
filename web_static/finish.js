/* Phase 5 part 7: photo fallback, offline notice, gallery filter. */
(function () {
  function fallback(img) {
    var s = document.createElement('span');
    s.className = img.className + ' avatar-initials';
    s.style.width = img.width + 'px'; s.style.height = img.height + 'px';
    s.textContent = (img.alt || '?').trim().charAt(0).toUpperCase() || '?';
    img.replaceWith(s);
  }
  document.querySelectorAll('img.avatar').forEach(function (i) {
    if (i.complete && !i.naturalWidth) fallback(i);
    else i.addEventListener('error', function () { fallback(i); }, { once: true });
  });

  var note;
  function net() {
    if (navigator.onLine) { if (note) note.remove(); note = null; return; }
    if (note) return;
    note = document.createElement('div');
    note.className = 'offline'; note.setAttribute('role', 'alert');
    note.textContent = 'You’re offline. Reconnect, then reload to see current data.';
    document.body.appendChild(note);
  }
  addEventListener('online', net); addEventListener('offline', net); net();

  var grids = document.querySelectorAll('[data-filterable]');
  if (!grids.length) return;
  var bar = document.createElement('div');
  bar.className = 'filters';
  [['All', ''], ['Unlocked', '.on'], ['Locked', '.locked']].forEach(function (f, n) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'btn ghost small'; b.textContent = f[0];
    b.setAttribute('aria-pressed', String(!n));
    b.onclick = function () {
      bar.querySelectorAll('button').forEach(function (x) { x.setAttribute('aria-pressed', String(x === b)); });
      grids.forEach(function (g) { g.querySelectorAll('.ms').forEach(function (m) { m.hidden = !!f[1] && !m.matches(f[1]); }); });
    };
    bar.appendChild(b);
  });
  grids[0].closest('section').querySelector('.head').after(bar);
})();
/* Phase 5 part 10: tables that scroll sideways must be reachable by keyboard. */
(function () {
  document.querySelectorAll('.scroll-x').forEach(function (box) {
    if (box.scrollWidth <= box.clientWidth) return;
    box.tabIndex = 0; box.setAttribute('role', 'region');
    var h = box.closest('section') && box.closest('section').querySelector('h2, h3');
    box.setAttribute('aria-label', (h ? h.textContent.trim() + ' table' : 'Table') + ', scrolls sideways');
  });
})();
