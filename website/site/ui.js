import {go} from './navigation.js';

export function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function link(text, params) {
  const a = element('a', text);
  a.href = '#' + new URLSearchParams(params);
  return a;
}

export function row(title, params, detail) {
  const line = element('div', '', 'row');
  line.append(link(title, params), detail);
  return line;
}

export function links(label, choices) {
  const nav = element('nav', '', 'links');
  nav.setAttribute('aria-label', label);
  for (const [title, params, current] of choices) {
    const a = link(title, params);
    if (current) a.setAttribute('aria-current', 'page');
    nav.append(a);
  }
  return nav;
}

export function unavailable(view) {
  view.append(element('h1', 'Page unavailable'), element('p', 'This link is outside the example data.'),
    link('Browse all areas', {tab: 'parity'}));
}

export function permalink(id) {
  const copy = element('button', 'Copy link');
  const message = element('span');
  message.setAttribute('role', 'status');
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(location.href);
      message.textContent = 'Link copied';
    } catch {
      message.textContent = 'Copy the link from your address bar.';
    }
  };
  const footer = element('div', '', 'permalink');
  footer.append(element('code', id), copy, message);
  return footer;
}

export function matches(query, ...values) {
  const haystack = values.flat().join(' ').replaceAll('_', ' ').toLowerCase();
  return (query || '').toLowerCase().split(/[\s_]+/).every(word => haystack.includes(word));
}

export function filters(params, base, key, label, choices = {}) {
  const form = element('form', '', 'filters');
  form.setAttribute('role', 'search');
  form.setAttribute('aria-label', label);
  const input = element('input');
  input.type = 'search';
  input.name = key;
  input.placeholder = label;
  input.setAttribute('aria-label', label);
  input.value = params.get(key) || '';
  form.append(input);
  for (const [name, [title, options]] of Object.entries(choices)) {
    const select = element('select');
    select.name = name;
    select.setAttribute('aria-label', title);
    select.add(new Option(title, ''));
    for (const [value, text] of Object.entries(options)) select.add(new Option(text, value));
    select.value = params.get(name) || '';
    form.append(select);
  }
  form.append(element('button', 'Search'));
  if ([...form.elements].some(field => field.value)) form.append(link('Clear', base));
  form.onsubmit = event => {
    event.preventDefault();
    const next = new URLSearchParams(base);
    for (const [name, value] of new FormData(form)) {
      if (value.trim()) next.set(name, value.trim());
    }
    go(next);
  };
  return form;
}

export async function readJSON(name) {
  const response = await fetch(name, {redirect: 'error'});
  if (!response.ok) throw new Error('Example unavailable');
  return response.json();
}
