import {element, filters, link, links, matches, permalink, readJSON, row, unavailable} from './ui.js';

const feeds = {
  prs: {label: 'Pull requests', record: 'pr', query: 'prq', system: 'prSys'},
  issues: {label: 'Issues', record: 'issue', query: 'issq', system: 'issSys'},
  history: {label: 'Commits', record: 'commit', query: 'q'},
  perf: {label: 'Performance'},
};

async function records(act) {
  const doc = await readJSON(act + '.json');
  return (doc.commits || doc[act]).map(item => ({
    ...item, title: item.title || item.subject, id: String(item.number ?? item.sha),
    date: item.date || item.updatedAt.slice(0, 10),
    paths: item.files.map(f => f.path || f),
  }));
}

function activityRow(act, item) {
  const name = item.number ? '#' + item.number + ' ' + item.title : item.title;
  return row(name, {tab: 'activity', act, [feeds[act].record]: item.id},
    (item.draft ? 'Draft · ' : '') + item.date);
}

function activityDetail(view, data, act, item) {
  view.append(element('h1', item.title),
    element('p', [item.date, item.draft ? 'Draft' : item.kind, item.excerpt].filter(Boolean).join(' · ')));
  const related = data.systems.filter(s => item.systems.includes(s.prefix));
  view.append(element('h2', 'Related systems'), links('Systems',
    related.map(s => [s.system, {tab: 'parity', v: data.current, sys: s.prefix}])));
  view.append(element('h2', 'Files'), links('Files', item.paths.map(file => [file, {tab: 'code', file}])));
  const work = [
    ...(item.linkedIssues || []).map(issue => ['Issue #' + issue, {tab: 'activity', issue}]),
    ...(item.linkedPrs || []).map(({pr}) => ['Pull request #' + pr, {tab: 'activity', pr}]),
  ];
  if (work.length) view.append(element('h2', 'Linked work'), links('Linked work', work));
  view.append(permalink(feeds[act].record + ' ' + item.id));
}

async function performance(view) {
  const {metrics, points} = await readJSON('perf.json');
  view.append(element('h1', 'Performance'),
    element('p', 'Fictional measurements by commit. Use these to practise comparing revisions.'));
  for (const metric of metrics) {
    const section = element('section');
    section.append(element('h2', metric.label), element('p', metric.about));
    for (const point of points) {
      const value = point.values[metric.id];
      section.append(row(point.date + ' · ' + point.sha, {tab: 'activity', commit: point.sha},
        value == null ? 'No sample' : value + ' ' + metric.unit));
    }
    view.append(section);
  }
}

export async function activity(view, data, params) {
  const act = Object.keys(feeds).find(key => feeds[key].record && params.has(feeds[key].record))
    || params.get('act') || 'prs';
  if (!Object.hasOwn(feeds, act)) return unavailable(view);
  view.append(links('Activity', Object.entries(feeds).map(([key, feed]) =>
    [feed.label, {tab: 'activity', act: key}, act === key])));
  if (act === 'perf') return performance(view);

  const feed = feeds[act];
  const items = await records(act);
  if (params.has(feed.record)) {
    const item = items.find(i => i.id === params.get(feed.record));
    return item ? activityDetail(view, data, act, item) : unavailable(view);
  }
  const systems = Object.fromEntries(data.systems.map(s => [s.prefix, s.system]));
  const system = feed.system && params.get(feed.system);
  const fields = feed.system ? {[feed.system]: ['All systems', systems]} : {};
  view.append(element('h1', feed.label), filters(params, {tab: 'activity', act}, feed.query,
    'Find ' + feed.label.toLowerCase(), fields));
  const section = element('section');
  for (const item of items) {
    if (system && !item.systems.includes(system)) continue;
    if (matches(params.get(feed.query), item.id, item.title, item.excerpt, item.paths, item.systems)) {
      section.append(activityRow(act, item));
    }
  }
  view.append(section.childElementCount ? section : element('p', 'No activity matches these filters.'));
}

async function part(name) {
  if (!/^code-files-[a-f0-9]{16}\.json$/.test(name)) throw new Error('Unexpected part name');
  const response = await fetch(name, {redirect: 'error'});
  if (!response.ok) throw new Error('Missing index part');
  const bytes = await response.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const prefix = Array.from(hash.slice(0, 8), n => n.toString(16).padStart(2, '0')).join('');
  if (name !== 'code-files-' + prefix + '.json') throw new Error('Changed index part');
  return JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
}

let index;
async function codeFiles() {
  if (index) return index;
  const doc = await readJSON('code-index.json');
  const parts = Object.hasOwn(doc, 'fileParts') ? await Promise.all(doc.fileParts.map(part)) : [doc.files];
  const files = new Map();
  for (const chunk of parts) {
    for (const [path, info] of Object.entries(chunk)) {
      if (files.has(path)) throw new Error('Repeated file');
      files.set(path, info);
    }
  }
  if (!parts.length || files.size !== doc.summary.prodFiles) throw new Error('Incomplete code index');
  // Only retain a complete index. A failed load can be retried from either tab.
  index = files;
  return files;
}

function fileMatches(path, file, q) {
  return matches(q, path, file.project, file.methods.map(m => m.name), file.stats);
}

function fileRow(path, file) {
  const count = (n, noun) => n + ' ' + noun + (n === 1 ? '' : 's');
  return row(path, {tab: 'code', file: path},
    count(file.methods.length, 'method') + ' · ' + count(file.tests.length, 'test'));
}

function fileDetail(view, data, files, path) {
  const file = files.get(path);
  if (!file) return unavailable(view);
  view.append(element('h1', path), element('p', file.project + ' · ' + file.lines + ' lines'),
    element('h2', 'Methods'));
  for (const method of file.methods) {
    const line = element('div', '', 'method');
    line.append(element('code', method.name), 'Line ' + method.line);
    view.append(line);
  }
  const callers = [...files].filter(([, info]) => info.callFiles.includes(path)).map(([name]) => name);
  for (const [label, paths] of [['Calls', file.callFiles], ['Called by', callers]]) {
    if (paths.length) view.append(element('h2', label), links(label, paths.map(file => [file, {tab: 'code', file}])));
  }
  view.append(element('h2', 'Tests'), element('p', file.tests.join(', ') || 'No tests indexed for this file.'));
  const rules = data.systems.flatMap(s => s.entries.filter(e => e.code?.includes(path)));
  if (rules.length) view.append(element('h2', 'Related rules'), links('Related rules',
    rules.map(e => [e.rule, {v: data.current, rule: e.id}])));
  if (file.stats.length) view.append(element('h2', 'Stat references'), links('Stat references',
    file.stats.map(key => [key, {tab: 'stats', q: key}])));
  view.append(permalink(path));
}

function architecture(view, files, params) {
  const mode = params.get('ov') || 'matrix';
  if (!['matrix', 'stats'].includes(mode)) return unavailable(view);
  view.append(element('h1', 'Architecture'), links('Architecture', [
    ['File dependencies', {tab: 'overlaps', ov: 'matrix'}, mode === 'matrix'],
    ['Shared stats', {tab: 'overlaps', ov: 'stats'}, mode === 'stats'],
  ]), element('p', mode === 'matrix' ? 'Follow a call from one file to the file it uses.' :
    'These stats occur in multiple files. Check both uses before changing a shared value.'),
  filters(params, {tab: 'overlaps', ov: mode}, 'oq', 'Find a file or stat'));
  const section = element('section');
  const q = params.get('oq');
  if (mode === 'matrix') {
    for (const [path, file] of files) {
      for (const target of file.callFiles) {
        if (!matches(q, path, target)) continue;
        const edge = element('div', '', 'edge');
        edge.append(link(path, {tab: 'code', file: path}), ' calls ', link(target, {tab: 'code', file: target}));
        section.append(edge);
      }
    }
  } else {
    const uses = new Map();
    for (const [path, file] of files) {
      for (const key of file.stats) {
        if (!uses.has(key)) uses.set(key, []);
        uses.get(key).push(path);
      }
    }
    for (const [key, paths] of uses) {
      if (paths.length > 1 && matches(q, key, paths)) {
        section.append(row(key, {tab: 'code', dict: 'stats:' + key}, paths.length + ' files'));
      }
    }
  }
  view.append(section.childElementCount ? section : element('p', 'No relationships match.'));
}

export async function codeView(view, data, params, tab) {
  const files = await codeFiles();
  if (tab === 'overlaps') return architecture(view, files, params);
  if (params.has('file')) return fileDetail(view, data, files, params.get('file'));
  const dict = params.get('dict');
  const section = element('section');
  if (dict) {
    const key = dict.slice('stats:'.length);
    if (!dict.startsWith('stats:') || !key) return unavailable(view);
    for (const [path, file] of files) {
      if (file.stats.includes(key)) section.append(fileRow(path, file));
    }
    if (!section.childElementCount) return unavailable(view);
    view.append(element('h1', key), link('Open in Stat Explorer', {tab: 'stats', q: key}),
      element('h2', 'Files referencing this stat'), section);
    return;
  }
  view.append(element('h1', 'Code'), element('p', 'Find a file, method or stat and follow its connections to the rules.'),
    filters(params, {tab: 'code'}, 'cq', 'Find a file, method or stat', {
      cfilter: ['All files', {tested: 'Referenced by tests', untested: 'No tests indexed'}],
    }));
  for (const [path, file] of files) {
    if (params.get('cfilter') === 'tested' && !file.tests.length) continue;
    if (params.get('cfilter') === 'untested' && file.tests.length) continue;
    if (fileMatches(path, file, params.get('cq'))) section.append(fileRow(path, file));
  }
  view.append(section.childElementCount ? section : element('p', 'No files match these filters.'));
}

export async function contributorResults(q) {
  const rows = [];
  const activityLists = await Promise.all(['prs', 'issues', 'history'].map(async act => [act, await records(act)]));
  for (const [act, items] of activityLists) {
    for (const item of items) {
      if (matches(q, item.title, item.excerpt, item.id, item.paths)) rows.push(activityRow(act, item));
    }
  }
  try {
    for (const [path, file] of await codeFiles()) {
      if (fileMatches(path, file, q)) rows.push(fileRow(path, file));
    }
  } catch {
    rows.push(element('p', 'Code results are unavailable. Open Code to try again.'));
  }
  return rows.length ? [element('h2', 'Contributor results'), ...rows] : [];
}
