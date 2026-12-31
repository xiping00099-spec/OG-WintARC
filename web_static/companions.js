/* companions.js - places companions, pauses them off-screen, handles the on/off setting and celebrations. No animation loops. */
(function () {
  var KEY = 'wa.companions';
  function get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function set(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  var roost, watcher;
  function mount() {
    var t = document.getElementById('cmp-cast');
    if (!t || roost || get(KEY) === 'off') return;
    roost = document.createElement('div');
    roost.className = 'roost';
    roost.setAttribute('aria-hidden', 'true');
    roost.appendChild(t.content.cloneNode(true));
    if (matchMedia('(max-width:600px)').matches) while (roost.children.length > 1) roost.removeChild(roost.lastElementChild);
    var a = document.querySelector(t.getAttribute('data-anchor'));
    if (a) a.parentNode.insertBefore(roost, a); else document.getElementById('main').appendChild(roost);
    if (window.IntersectionObserver) {
      watcher = new IntersectionObserver(function (e) { e[0].target.classList.toggle('live', e[0].isIntersecting); });
      watcher.observe(roost);
    } else roost.classList.add('live');
  }
  function unmount() { if (!roost) return; if (watcher) watcher.disconnect(); roost.remove(); roost = null; }
  /* Other code can celebrate with: document.dispatchEvent(new CustomEvent('wa:celebrate', {detail: 'phoenix'})) */
  document.addEventListener('wa:celebrate', function (e) {
    if (!roost) return;
    var c = roost.querySelector('[data-cmp="' + e.detail + '"]') || roost.querySelector('.cmp');
    c.classList.add('cheer');
    setTimeout(function () { c.classList.remove('cheer'); }, 3400);
  });
  mount();
  /* Celebrate when a profile shows more earned badges than on this browser's last visit. */
  var n = document.querySelectorAll('main .bchip, main .bcard, main .ms.on').length;
  if (n) {
    var k = 'wa.badges:' + location.pathname + location.search, last = get(k);
    if (last !== null && n > +last) document.dispatchEvent(new CustomEvent('wa:celebrate', { detail: 'owl' }));
    set(k, n);
  }
  var buttons = document.querySelectorAll('[data-setting=companions] [data-value]');
  function sync() {
    var v = get(KEY) === 'off' ? 'off' : 'on';
    [].forEach.call(buttons, function (b) { b.setAttribute('aria-pressed', String(b.getAttribute('data-value') === v)); });
  }
  [].forEach.call(buttons, function (b) {
    b.addEventListener('click', function () { set(KEY, b.getAttribute('data-value')); if (get(KEY) === 'off') unmount(); else mount(); sync(); });
  });
  sync();
})();
