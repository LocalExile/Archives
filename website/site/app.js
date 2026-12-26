import {go, navigate, setupTheme} from './navigation.js';
import {element, link, links, matches, permalink, readJSON, row, unavailable, filters} from './ui.js';
import {activity, codeView, contributorResults} from './contributors.js';
import {stats, statResults} from './stats.js';

const areas = document.querySelector('#areas');
const search = document.querySelector('#find input');
const statuses = {
  verified: ['Verified', 'A dated test confirmed the expected behaviour.'],
  done: ['Built', 'The code looks complete. No test has confirmed the result yet.'],
  partial: ['Partly built', 'Only part of the rule works.'],
  differs: ['Works differently', 'The behaviour differs from the rule.'],
  missing: ['Missing', 'The behaviour is still missing.'],
};

function status(key) {
  return element('strong', statuses[key][0], 'status ' + key);
}

function guide(view) {
  view.append(document.querySelector('#reading-guide').content.cloneNode(true));
  for (const [key, [, description]] of Object.entries(statuses)) {
    const line = element('div', '', 'row');
    line.append(status(key), description);
    view.querySelector('#statuses').append(line);
  }
  view.append(link('Browse the example rules', {tab: 'parity'}));
}

// Compare patch numbers numerically. An era includes its last version, a removed rule does not.
function patch(version) {
  const [major, minor, revision = 0] = version.split('.').map(Number);
  return (major * 1000 + minor) * 1000 + revision;
}

function systemsAt(data, version) {
  const at = patch(version);
  return data.systems.flatMap(s => {
    if (s.custom || s.area === 'server') return [];
    const era = s.eras.find(e => (!e.start || patch(e.start) <= at) && (!e.end || at <= patch(e.end)));
    if (!era || era.kind !== 'core') return [];
    const entries = s.entries.filter(e => e._era === era.id && !e.pointer && Object.hasOwn(statuses, e.status)
      && (!e.added || patch(e.added) <= at) && (!e.removed || at < patch(e.removed)));
    return [{...s, era, entries}];
  });
}

function score(entries) {
  const checked = entries.filter(e => e.status === 'verified').length;
  const built = entries.filter(e => e.status === 'done').length + checked;
  return {total: entries.length, built, checked};
}

function overview(view, entries, base, selected) {
  const {total, built, checked} = score(entries);
  const summary = element('div', '', 'summary');
  summary.append(element('strong', built + ' of ' + total), total === 1 ? 'rule built' : 'rules built',
    element('span', checked + ' verified by a test', 'checked'));
  const bar = element('div', '', 'bar');
  bar.setAttribute('aria-hidden', 'true');
  const legend = element('nav', '', 'legend');
  legend.setAttribute('aria-label', 'Filter rules by status');
  for (const key of Object.keys(statuses)) {
    const count = entries.filter(e => e.status === key).length;
    if (!count) continue;
    for (let i = 0; i < count; i++) bar.append(element('span', '', key));
    const active = selected.includes(key);
    const next = active ? selected.filter(s => s !== key) : [...selected, key];
    const filter = link('', next.length ? {...base, st: next.join(',')} : base);
    if (active) filter.setAttribute('aria-current', 'true');
    filter.append(status(key), ' ' + count);
    legend.append(filter);
  }
  view.append(summary, bar, legend);
}

function latest(view, data) {
  const panel = element('aside', '', 'latest');
  panel.append(element('h2', 'Latest findings'));
  for (const finding of data.recentChanges.highlights) {
    const line = element('div');
    line.append(element('time', finding.date), link(finding.name, {v: data.current, rule: finding.id}),
      element('span', finding.summary));
    panel.append(line);
  }
  view.append(panel);
}

function list(view, data, params, systems, area, system, version) {
  const current = version === data.current;
  const query = params.get('q')?.trim();
  const selected = params.get('st')?.split(',').filter(key => Object.hasOwn(statuses, key)) || [];
  const base = {tab: 'parity', v: version};
  if (system) base.sys = system.prefix;
  else if (area) base.area = area.id;
  const release = data.majors.find(m => m.version === version);
  const title = system?.system ?? area?.title ?? 'Parity in ' + release.name;
  view.append(element('h1', query ? 'Search results for “' + query + '”' : title));
  if (!current) {
    view.append(element('p', 'Version ' + version + ' · Historical rules are outside the current score.'),
      link('Return to ' + data.current, {tab: 'parity'}));
  } else if (!query) {
    view.append(element('p', system?.summary ?? area?.scope ??
      'Compare the rules of a fictional harbour with what works in the current release, version ' + version + '.'));
  }
  const entries = systems.flatMap(s => s.entries);
  if (current && entries.length && !query) overview(view, entries, base, selected);
  if (current && !area && !query && !selected.length) latest(view, data);
  const applied = element('div', '', 'applied');
  if (query || selected.length) view.append(applied);

  let count = 0;
  for (const s of systems) {
    const found = s.entries.filter(e => (!selected.length || selected.includes(e.status))
      && matches(query, e.rule, e.id, e.note, e.source, e.evidence, e.code || [], s.system, s.summary));
    if (!found.length) continue;
    count += found.length;
    const section = element('section');
    const heading = element('h2');
    if (system) heading.textContent = 'Rules';
    else heading.append(link(s.system, {tab: 'parity', v: version, sys: s.prefix}));
    section.append(heading);
    for (const entry of found) {
      section.append(row(entry.rule, {v: version, rule: entry.id}, current ? status(entry.status) : 'Historical'));
    }
    view.append(section);
  }
  if (query || selected.length) {
    const labels = selected.map(key => statuses[key][0]);
    applied.append([count + ' of ' + entries.length + ' rules shown', area && title, ...labels]
      .filter(Boolean).join(' · '), link('Clear filters', base));
  }
  if (!count) view.append(element('p', query || selected.length ? 'No rules match these filters.' : 'No example rules in this area yet.'));
  if (query && !area && current && !selected.length) return searchMore(view, query);
}

async function searchMore(view, query) {
  const results = await Promise.allSettled([statResults(query), contributorResults(query)]);
  for (const result of results) {
    if (result.status === 'rejected') {
      view.append(element('p', 'Some search results are unavailable. Reload to try again.'));
    } else if (result.value.length) {
      const section = element('section');
      section.append(...result.value);
      view.append(section);
    }
  }
}

function record(view, data, area, system, entry, version) {
  const trail = links('Rule location', [
    [area.title, {tab: 'parity', v: version, area: area.id}],
    [system.system, {tab: 'parity', v: version, sys: system.prefix}],
    ['Version ' + version, {tab: 'timeline', tlopen: 'v:' + version}],
  ]);
  const result = element('div', '', 'result');
  if (version === data.current) {
    result.append(status(entry.status), element('p', entry.note || statuses[entry.status][1]));
  } else {
    result.append(element('strong', 'Historical rule'), element('p', 'This version does not count toward current parity.'));
  }
  view.append(trail, element('h1', entry.rule), result);
  if (entry.evidence) view.append(element('h2', 'Test evidence'), element('p', entry.evidence));
  view.append(element('h2', 'Example source'), element('p', entry.source, 'source'));
  if (entry.history) {
    view.append(element('h2', 'Rule history'));
    for (const h of entry.history) view.append(element('p', h.patch + ' · ' + h.change + ' (' + h.source + ')'));
  }
  if (entry.code?.length) {
    view.append(element('h2', 'Related work'), links('Related work', [
      ...entry.code.map(file => [file, {tab: 'code', file}]),
      ['Issues', {tab: 'activity', act: 'issues', issSys: system.prefix}],
      ['Pull requests', {tab: 'activity', act: 'prs', prSys: system.prefix}],
    ]));
  }
  view.append(permalink(entry.id));
}

function timeline(view, data, params) {
  const open = params.get('tlopen');
  const q = params.get('tq');
  const area = params.get('tarea');
  const base = {tab: 'timeline'};
  view.append(element('h1', 'Timeline'),
    element('p', 'Open a release to compare its rules with the previous version. Only ' + data.current + ' contributes to parity.'),
    filters(params, {...base}, 'tq', 'Find a system or release', {
      tarea: ['All areas', Object.fromEntries(data.areas.map(a => [a.id, a.title]))],
    }));
  if (q) base.tq = q;
  if (area) base.tarea = area;
  const releases = [...data.majors].sort((a, b) => patch(b.version) - patch(a.version));
  const ledger = element('section');
  for (const [i, {version, name, date}] of releases.entries()) {
    const systems = systemsAt(data, version).filter(s => (!area || area === s.area)
      && matches(q, version, name, s.system, s.era.title, s.entries.map(e => e.rule)));
    if (!systems.length) continue;
    const key = 'v:' + version;
    const expanded = open === key || systems.some(s => open === s.prefix + '@' + s.era.id);
    const toggle = row(version + ' · ' + name, expanded ? base : {...base, tlopen: key}, date);
    toggle.firstChild.setAttribute('aria-expanded', String(expanded));
    ledger.append(toggle);
    if (!expanded) continue;
    const previous = releases[i + 1];
    const earlier = previous ? systemsAt(data, previous.version) : [];
    const detail = element('div', '', 'release');
    for (const s of systems) {
      const before = earlier.find(prior => prior.prefix === s.prefix)?.entries || [];
      const line = element('div');
      const added = s.entries.filter(e => !before.some(old => old.id === e.id)).length;
      const removed = before.length + added - s.entries.length;
      line.append(link(s.system, {tab: 'parity', v: version, sys: s.prefix}),
        ' · ' + added + ' added, ' + removed + ' removed');
      detail.append(line);
    }
    detail.append(link('Browse version ' + version, {tab: 'parity', v: version}));
    ledger.append(detail);
  }
  view.append(ledger.childElementCount ? ledger : element('p', 'No releases match these filters.'));
}

function render(data, params, view) {
  const tab = params.get('tab') || (params.has('dict') || params.has('file') ? 'code'
    : ['issue', 'pr', 'commit'].some(key => params.has(key)) ? 'activity' : 'parity');
  search.value = tab === 'parity' ? params.get('q') || '' : '';
  areas.classList.toggle('secondary', tab !== 'parity');
  for (const a of document.querySelectorAll('header nav a')) {
    if (a.id === tab) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  for (const a of areas.querySelectorAll('a')) a.removeAttribute('aria-current');
  if (tab === 'guide') return guide(view);
  if (tab === 'timeline') return timeline(view, data, params);
  if (tab === 'activity') return activity(view, data, params);
  if (tab === 'stats') return stats(view, params);
  if (tab === 'code' || tab === 'overlaps') return codeView(view, data, params, tab);

  const rule = params.get('rule');
  const version = params.get('v') ?? data.current;
  if (tab !== 'parity' || !data.majors.some(m => m.version === version)) return unavailable(view);
  const systems = systemsAt(data, version);
  const system = systems.find(s => rule !== null
    ? s.entries.some(e => e.id === rule) : s.prefix === params.get('sys'));
  const areaId = system?.area ?? params.get('area');
  const area = data.areas.find(a => a.id === areaId);
  if (((params.has('sys') || params.has('rule')) && !system) || (params.has('area') && !area)) {
    return unavailable(view);
  }
  if (version === data.current) {
    for (const a of areas.querySelectorAll('[data-area]')) {
      if (a.dataset.area === (areaId ?? '')) a.setAttribute('aria-current', 'page');
    }
  }
  if (rule !== null) return record(view, data, area, system, system.entries.find(e => e.id === rule), version);
  const scoped = system ? [system] : systems.filter(s => !area || s.area === area.id);
  return list(view, data, params, scoped, area, system, version);
}

async function start() {
  setupTheme();
  const main = document.querySelector('main');
  main.append(element('p', 'Loading example rules…'));
  const data = await readJSON('data.json');
  if (!data.majors.some(m => m.version === data.current) ||
      data.systems.some(s => !data.areas.some(a => a.id === s.area))) {
    throw new Error('Example data is incomplete');
  }
  const current = systemsAt(data, data.current);
  areas.append(element('span', 'Game areas'));
  for (const {id, title} of [{id: '', title: 'All areas'}, ...data.areas]) {
    const rows = current.filter(s => !id || s.area === id);
    const {built, total} = score(rows.flatMap(s => s.entries));
    const a = link(title, id ? {tab: 'parity', v: data.current, area: id} : {tab: 'parity'});
    a.dataset.area = id;
    a.append(element('small', built + ' of ' + total));
    areas.append(a);
  }
  areas.append(element('span', 'Tools'), link('Stat Explorer', {tab: 'stats'}),
    link('Item Inspector', {tab: 'stats', item: ''}), link('Stat review tasks', {tab: 'stats', work: ''}));
  areas.hidden = false;
  document.querySelector('#find').onsubmit = event => {
    event.preventDefault();
    const q = search.value.trim();
    go(q ? {tab: 'parity', q} : {tab: 'parity'});
  };
  navigate((params, view) => render(data, params, view));
}

start().catch(() => {
  document.querySelector('main').replaceChildren(element('h1', 'Couldn’t load example data'),
    element('p', 'Check the example file, restart the preview and reload this page.'));
});
