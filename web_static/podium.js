/* Phase 5, part 3: play the podium entrance once per tab, and pause it while off-screen. */
(function () {
  var p = document.querySelector('[data-podium]');
  if (!p) return;
  try {
    if (sessionStorage.getItem('wa.podium')) p.classList.add('still');
    else sessionStorage.setItem('wa.podium', '1');
  } catch (e) {}
  if (window.IntersectionObserver) new IntersectionObserver(function (es) { p.classList.toggle('paused', !es[0].isIntersecting); }).observe(p);
})();
