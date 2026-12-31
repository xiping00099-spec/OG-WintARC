/* Phase 5, part 4: announce a rank that is higher than the one this browser last saw on this profile. */
(function () {
  var card = document.querySelector('[data-rankup]');
  if (!card) return;
  var key = 'wa.rank:' + card.getAttribute('data-rankup'), tier = +card.getAttribute('data-tier'), last;
  try { last = localStorage.getItem(key); localStorage.setItem(key, tier); } catch (e) { return; }
  if (last === null || tier <= +last) return;
  card.classList.add('rank-up');
  var toast = document.createElement('div'), text = document.createElement('div'), close = document.createElement('button');
  toast.className = 'rank-toast';
  toast.setAttribute('role', 'status');
  toast.style.setProperty('--rk', card.style.getPropertyValue('--rk'));
  var emblem = card.querySelector('.emblem').cloneNode(true);
  emblem.style.setProperty('--es', '56px');
  text.textContent = 'Rank unlocked: ' + card.getAttribute('data-name');
  close.type = 'button';
  close.textContent = '×';
  close.setAttribute('aria-label', 'Dismiss');
  close.onclick = function () { toast.remove(); };
  toast.append(emblem, text, close);
  document.body.appendChild(toast);
  setTimeout(close.onclick, 9000);
  document.dispatchEvent(new CustomEvent('wa:celebrate', { detail: 'phoenix' }));
})();
