import {navigate, setupTheme} from './navigation.js';

const main = document.querySelector('main');
const areas = document.querySelector('#areas');
const statuses = {
  verified: ['Verified', 'A dated test confirmed the expected behaviour.'],
  done: ['Built', 'The code looks complete. No test has confirmed the result yet.'],
  partial: ['Partly built', 'Only part of the rule works.'],
  differs: ['Works differently', 'The behaviour differs from the rule.'],
  missing: ['Missing', 'The behaviour is still missing.'],
};

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function link(text, params) {
  const a = element('a', text);
  a.href = '#' + new URLSearchParams(params);
  return a;
}

function status(key) {
  return element('strong', statuses[key][0], 'status ' + key);
}

function guide() {
  main.append(document.querySelector('#reading-guide').content.cloneNode(true));
  for (const [key, [, description]] of Object.entries(statuses)) {
    const row = element('div', '', 'row');
    row.append(status(key), description);
    main.querySelector('#statuses').append(row);
  }
  main.append(link('Browse the example rules', {tab: 'parity'}));
}

function score(entries) {
  const checked = entries.filter(e => e.status === 'verified').length;
  const built = entries.filter(e => e.status === 'done').length + checked;
  return {total: entries.length, built, checked};
}

function overview(entries) {
  const {total, built, checked} = score(entries);
  const summary = element('div', '', 'summary');
  summary.append(element('strong', built + ' of ' + total), total === 1 ? 'rule built' : 'rules built',
    element('span', checked + ' verified by a test', 'checked'));
  const bar = element('div', '', 'bar');
  bar.setAttribute('aria-hidden', 'true');
  for (const key of Object.keys(statuses)) {
    for (const entry of entries) {
      if (entry.status === key) bar.append(element('span', '', key));
    }
  }
  main.append(summary, bar);
}

function list(data, systems, area, system) {
  main.append(element('h1', system?.system ?? area?.title ?? 'Parity in ' + data.majors[0].name),
    element('p', system?.summary ?? area?.scope ??
      'Explore how Archives tracks progress, rule by rule. This harbour and its test results are fictional.'));
  const entries = systems.flatMap(s => s.entries);
  if (!entries.length) {
    main.append(element('p', 'No example rules in this area yet.'));
    return;
  }
  overview(entries);
  for (const s of systems) {
    const section = element('section');
    const heading = element('h2');
    if (system) heading.textContent = 'Rules';
    else heading.append(link(s.system, {tab: 'parity', v: data.current, sys: s.prefix}));
    section.append(heading);
    for (const entry of s.entries) {
      const row = element('div', '', 'row');
      row.append(link(entry.rule, {v: data.current, rule: entry.id}), status(entry.status));
      section.append(row);
    }
    main.append(section);
  }
}

function record(data, area, system, entry) {
  const trail = element('nav', '', 'trail');
  trail.setAttribute('aria-label', 'Rule location');
  trail.append(link(area.title, {tab: 'parity', v: data.current, area: area.id}), ' / ',
    link(system.system, {tab: 'parity', v: data.current, sys: system.prefix}));
  const result = element('div', '', 'result');
  result.append(status(entry.status), element('p', statuses[entry.status][1]));
  main.append(trail, element('h1', entry.rule), result);
  if (entry.evidence) main.append(element('h2', 'Test evidence'), element('p', entry.evidence));
  main.append(element('h2', 'Example source'), element('p', entry.source, 'source'));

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
  footer.append(element('code', entry.id), copy, message);
  main.append(footer);
}

function render(data, params) {
  const tab = params.get('tab') ?? 'parity';
  const rule = params.get('rule');
  const system = data.systems.find(s => rule !== null
    ? s.entries.some(e => e.id === rule) : s.prefix === params.get('sys'));
  const areaId = system?.area ?? params.get('area');
  const area = data.areas.find(a => a.id === areaId);
  const systems = data.systems.filter(s => !area || s.area === area.id);
  for (const a of document.querySelectorAll('header nav a, #areas a')) {
    if ((a.id && a.id === tab) || (tab === 'parity' && a.dataset.area === (areaId ?? ''))) {
      a.setAttribute('aria-current', 'page');
    } else a.removeAttribute('aria-current');
  }
  if (tab === 'guide') return guide();
  if (tab !== 'parity' || (params.has('v') && params.get('v') !== data.current)
      || ((params.has('sys') || params.has('rule')) && !system) || (params.has('area') && !area)) {
    main.append(element('h1', 'Page unavailable'), element('p', 'This link is outside the example data.'),
      link('Browse all areas', {tab: 'parity'}));
  } else if (rule !== null) {
    record(data, area, system, system.entries.find(e => e.id === rule));
  } else {
    list(data, system ? [system] : systems, area, system);
  }
}

async function start() {
  setupTheme();
  main.append(element('p', 'Loading example rules…'));
  const response = await fetch('data.json');
  if (!response.ok) throw new Error('Example data unavailable');
  const data = await response.json();
  // This preview covers one current era of scored gameplay rules only.
  data.systems = data.systems.filter(s => !s.custom && s.area !== 'server').map(s => ({
    ...s, entries: s.entries.filter(e =>
      e._era === 'current' && !e.pointer && Object.hasOwn(statuses, e.status)),
  }));
  if (!data.majors.length || data.systems.some(s => !data.areas.some(a => a.id === s.area))) {
    throw new Error('Example data is incomplete');
  }
  areas.append(element('span', 'Game areas'));
  for (const {id, title} of [{id: '', title: 'All areas'}, ...data.areas]) {
    const rows = data.systems.filter(s => !id || s.area === id);
    const {built, total} = score(rows.flatMap(s => s.entries));
    const a = link(title, id ? {tab: 'parity', v: data.current, area: id} : {tab: 'parity'});
    a.dataset.area = id;
    a.append(element('small', built + ' of ' + total));
    areas.append(a);
  }
  areas.hidden = false;
  navigate(params => render(data, params));
}

start().catch(() => {
  main.replaceChildren(element('h1', 'Couldn’t load example data'),
    element('p', 'Check the example file, restart the preview and reload this page.'));
});
