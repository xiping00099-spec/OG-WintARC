/* boot.js - runs before first paint: motion preference, and whether the opening scene should show. */
(function () {
  var d = document.documentElement;
  function get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  d.classList.add('js');
  d.setAttribute('data-theme', 'dark');            /* dark is the only theme */
  var skin = get('wa.skin');
  if (['arcane', 'ivory', 'frost', 'emerald'].indexOf(skin) < 0) skin = 'arcane';
  d.setAttribute('data-skin', skin);
  var tc = document.querySelector('meta[name=theme-color]');
  if (tc) tc.content = { arcane: '#09060f', ivory: '#f7f3e9', frost: '#07101f', emerald: '#07130e' }[skin];
  if (matchMedia('(prefers-reduced-motion: reduce)').matches || get('wa.motion') === 'reduce') d.setAttribute('data-motion', 'reduce');
  var mode = get('wa.intro') || 'first';             /* first | always | never */
  if (location.pathname === '/' && mode !== 'never' && (mode === 'always' || get('wa.introSeen') !== '1')) d.classList.add('intro-pending');
  /* Creator page: the Phoenix opening plays once per browser tab (or when replayed); never with reduced motion or the opening scene set to 'never'. */
  function sget(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } }
  if (location.pathname === '/about' && d.getAttribute('data-motion') !== 'reduce' &&
      (sget('wa.phoenixForce') === '1' || (mode !== 'never' && sget('wa.phoenix') !== '1'))) d.classList.add('cin-pending');
})();
