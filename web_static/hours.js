/* Phase 5, part 5: play the unlock animation for study-hour achievements this browser has not seen yet. */
(function () {
  var box = document.querySelector('[data-hours]');
  if (!box) return;
  var key = 'wa.hours:' + box.getAttribute('data-hours'), count = +box.getAttribute('data-count'), last = null;
  function play(card) {
    card.classList.remove('unlocking');
    void card.offsetWidth; /* restart the animation */
    card.classList.add('unlocking');
    setTimeout(function () { card.classList.remove('unlocking'); }, 2200);
  }
  [].forEach.call(box.querySelectorAll('.hr-replay'), function (b) {
    b.addEventListener('click', function () { play(b.closest('.hr-card')); });
  });
  try { last = localStorage.getItem(key); localStorage.setItem(key, count); } catch (e) { return; }
  if (last === null || count <= +last) return; /* first visit: nothing is "new" */
  var fresh = [].slice.call(box.querySelectorAll('.hr-card.got'), +last);
  var top = fresh[fresh.length - 1];
  var toast = document.createElement('div'), text = document.createElement('div'), close = document.createElement('button');
  toast.className = 'hr-toast';
  toast.setAttribute('role', 'status');
  text.textContent = fresh.length > 1 ? fresh.length + ' study-hour achievements unlocked, up to ' + top.getAttribute('data-title')
    : 'Unlocked: ' + top.getAttribute('data-title');
  close.type = 'button';
  close.textContent = '×';
  close.setAttribute('aria-label', 'Dismiss');
  close.onclick = function () { toast.remove(); };
  toast.append(text, close);
  document.body.appendChild(toast);
  setTimeout(close.onclick, 9000);
  document.dispatchEvent(new CustomEvent('wa:celebrate', { detail: 'owl' }));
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
