const back = document.querySelector('#back');
const main = document.querySelector('main');

export function go(params) {
  const hash = '#' + new URLSearchParams(params);
  if (hash === location.hash) return;
  history.replaceState({...history.state, selected: false, y: scrollY}, '');
  location.hash = hash;
}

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
    // A finding and the rule list can link to the same record.
    const selected = main.contains(link) && link.hash;
    const occurrence = selected && [...main.querySelectorAll('a')].filter(a => a.hash === selected).indexOf(link);
    history.replaceState({...history.state, selected, occurrence, y: scrollY}, '');
  });

  async function show(restore = false) {
    const params = new URLSearchParams(location.hash.slice(1));
    back.hidden = !params.size || (params.size === 1 && params.get('tab') === 'parity');
    // A slow index request must never replace a newer page or steal its focus.
    const view = document.createElement('div');
    main.replaceChildren(view);
    main.setAttribute('aria-busy', 'true');
    try {
      await render(params, view);
    } catch {
      const title = document.createElement('h1');
      title.textContent = 'Couldn’t load example data';
      const retry = document.createElement('button');
      retry.textContent = 'Try again';
      retry.onclick = () => show(true);
      const help = document.createElement('p');
      help.textContent = 'The files for this page are missing or incomplete. Other views may still work.';
      view.replaceChildren(title, help, retry);
    }
    if (!view.isConnected) return;
    main.removeAttribute('aria-busy');
    document.title = view.querySelector('h1').textContent + ' · LocalExile Archives';
    if (!restore) return;
    const {selected, occurrence = 0, y} = history.state ?? {};
    const previous = [...view.querySelectorAll('a')].filter(a => a.hash === selected)[occurrence];
    (previous ?? main).focus({preventScroll: true});
    window.scrollTo(0, y ?? 0);
  }

  window.addEventListener('hashchange', () => {
    if (!history.state) history.replaceState({internal: true}, '');
    show(true);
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
