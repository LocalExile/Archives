const back = document.querySelector('#back');
const main = document.querySelector('main');

export function navigate(render) {
  // A link opened in a fresh tab must have a safe way back to the index.
  if (!history.state) history.replaceState({internal: false}, '');
  history.scrollRestoration = 'manual';
  back.onclick = () => history.state.internal ? history.back() : location.replace('#tab=parity');
  document.querySelector('.skip').onclick = event => {
    event.preventDefault();
    main.focus();
  };
  document.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    // Firefox clears this page's state when a link to it is clicked, which breaks Back.
    if (link.href === location.href) return event.preventDefault();
    // A page has no state until it renders. A quick second click must leave it that way.
    if (!history.state) return;
    history.replaceState({...history.state, selected: main.contains(link) && link.hash, y: scrollY}, '');
  });

  function show() {
    const params = new URLSearchParams(location.hash.slice(1));
    const isHome = !['rule', 'area', 'sys', 'v'].some(key => params.has(key))
      && (!params.has('tab') || params.get('tab') === 'parity');
    back.hidden = isHome;
    main.replaceChildren();
    render(params);
    document.title = main.querySelector('h1').textContent + ' · LocalExile Archives';
  }

  window.addEventListener('hashchange', () => {
    if (!history.state) history.replaceState({internal: true}, '');
    show();
    const {selected, y} = history.state;
    const previous = [...main.querySelectorAll('a')].find(a => a.hash === selected);
    (previous ?? main).focus({preventScroll: true});
    window.scrollTo(0, y ?? 0);
  });
  show();
}

export function setupTheme() {
  const root = document.documentElement;
  const system = matchMedia('(prefers-color-scheme: dark)');
  const button = document.querySelector('#theme');
  let choice = new URLSearchParams(location.search).get('theme');
  if (choice !== 'light' && choice !== 'dark') {
    try { choice = localStorage.getItem('theme'); } catch { choice = null; }
  }

  function apply() {
    const dark = choice === 'dark' || (choice !== 'light' && system.matches);
    root.dataset.theme = dark ? 'dark' : 'light';
    button.textContent = dark ? 'Light theme' : 'Dark theme';
  }
  button.onclick = () => {
    choice = root.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('theme', choice); } catch {}
    apply();
  };
  system.addEventListener('change', apply);
  apply();
}
