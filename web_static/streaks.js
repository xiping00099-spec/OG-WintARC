/* Phase 5, part 6: notify and celebrate streak achievements this browser has not seen yet. */
(function () {
  var box = document.querySelector('[data-streaks]');
  if (!box) return;
  var key = 'wa.streaks:' + box.getAttribute('data-streaks'), count = +box.getAttribute('data-count'), last = null;
  function play(card) {
    var badge = card.querySelector('.sa-badge'), n = card.getAttribute('data-fx') === 'ring' ? 3 : 12;
    [].forEach.call(badge.querySelectorAll('.sa-p'), function (p) { p.remove(); });
    card.classList.remove('sa-play');
    void card.offsetWidth; /* restart the animation */
    card.classList.add('sa-play');
    for (var i = 0; i < n; i++) {
      var p = document.createElement('span');
      p.className = 'sa-p';
      p.style.setProperty('--n', i);
      badge.appendChild(p);
    }
    clearTimeout(card.saTimer);
    card.saTimer = setTimeout(function () {
      card.classList.remove('sa-play');
      [].forEach.call(badge.querySelectorAll('.sa-p'), function (p) { p.remove(); });
    }, 2400);
  }
  [].forEach.call(box.querySelectorAll('.sa-replay'), function (b) {
    b.addEventListener('click', function () { play(b.closest('.sa-card')); });
  });
  try { last = localStorage.getItem(key); localStorage.setItem(key, count); } catch (e) { return; }
  if (last === null || count <= +last) return; /* first visit: nothing is "new" */
  var fresh = [].slice.call(box.querySelectorAll('.sa-card.got'), +last);
  var top = fresh[fresh.length - 1];
  var toast = document.createElement('div'), text = document.createElement('div'), close = document.createElement('button');
  toast.className = 'sa-toast';
  toast.setAttribute('role', 'status');
  toast.style.setProperty('--c', top.style.getPropertyValue('--c'));
  text.textContent = fresh.length > 1 ? fresh.length + ' streak achievements unlocked, up to ' + top.getAttribute('data-title')
    : 'Unlocked: ' + top.getAttribute('data-title');
  close.type = 'button';
  close.textContent = '×';
  close.setAttribute('aria-label', 'Dismiss');
  close.onclick = function () { toast.remove(); };
  toast.append(top.querySelector('.sa-badge').cloneNode(true), text, close);
  /* sit below a study-hour notice if both unlocked at once */
  var other = document.querySelector('.hr-toast');
  if (other) toast.style.top = (other.offsetTop + other.offsetHeight + 8) + 'px';
  document.body.appendChild(toast);
  setTimeout(close.onclick, 9000);
  document.dispatchEvent(new CustomEvent('wa:celebrate', { detail: 'fox' }));
  /* each new card animates when it scrolls into view */
  fresh.forEach(function (card, i) {
    if (!window.IntersectionObserver) return play(card);
    var seen = new IntersectionObserver(function (e) {
      if (!e[0].isIntersecting) return;
      seen.disconnect();
      setTimeout(function () { play(card); }, i * 250);
    }, { threshold: 0.6 });
    seen.observe(card);
  });
})();
