import {element, filters, link, links, matches, permalink, readJSON, row, unavailable} from './ui.js';

const support = {
  verified: 'Verified', implemented: 'Implemented', partial: 'Partly built',
  references: 'Code references only', unknown: 'Unassessed',
};
const origins = {equipment: 'Item modifiers', craft: 'Crafts'};
const sample = '+4 to lantern range\n15% increased bell volume\n+2 ferry seats\n+6 to signal range\n+1 to lantern range and ferry seats\n8% faster rowing';

function title(doc, stat) {
  return doc.lines[stat.lines[0]]?.[0] ?? stat.key.replaceAll('_', ' ');
}

function statRow(doc, stat) {
  return row(title(doc, stat), {tab: 'stats', stat: stat.id}, support[stat.status]);
}

function search(doc, q) {
  const wording = normalize(q || '');
  return doc.rows.filter(stat => matches(q, stat.id, stat.key, stat.lines.map(i => doc.lines[i][0]),
    Object.values(stat.sources).flat(), stat.review?.summary)
    || stat.lines.some(i => pattern(doc.lines[i][0]).test(wording)));
}

export async function statResults(q) {
  const doc = await readJSON('stat-catalogue.json');
  const rows = search(doc, q).map(stat => statRow(doc, stat));
  return rows.length ? [element('h2', 'Stats'), ...rows] : [];
}

function detail(view, doc, stat) {
  if (!stat) return unavailable(view);
  const result = element('div', '', 'result');
  result.append(element('strong', support[stat.status]), element('p', stat.review?.summary ||
    'A reference alone cannot establish how this modifier behaves.'));
  if (stat.review) result.append(element('span', stat.review.evidence));
  view.append(element('h1', title(doc, stat)), element('code', stat.key + ' · ID ' + stat.id),
    result, element('h2', 'Sources'));
  for (const [source, names] of Object.entries(stat.sources)) {
    view.append(element('p', origins[source] + ' · ' + names.join(', ')));
  }
  if (stat.change) view.append(element('h2', 'Latest change'), element('p', stat.change));
  view.append(element('h2', 'Code references'));
  if (stat.refs) {
    view.append(link('View ' + stat.refs + (stat.refs === 1 ? ' indexed file' : ' indexed files'),
      {tab: 'code', dict: 'stats:' + stat.key}));
  } else view.append(element('p', 'No direct reference found. A shared handler may still apply.'));
  view.append(permalink('Stat ' + stat.id));
}

function normalize(line) {
  return line.toLowerCase().replace(/\((?:implicit|crafted|explicit)\)/g, '')
    .replace(/\s+/g, ' ').trim();
}

// Only the # placeholders are variable. Keep fixed numbers and signs in the wording.
function pattern(text) {
  const literal = normalize(text).replace(/[.*+?^\x24{}()|[\]\\]/g, '\\$&');
  return new RegExp('^' + literal.replaceAll('#', '\\d+(?:\\.\\d+)?') + '$');
}

// Keep the draft in memory across a visit to a stat. Never include it in a URL or storage.
let draft = '';
function inspect(view, doc) {
  const input = element('textarea');
  input.setAttribute('aria-label', 'Item modifiers');
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.maxLength = 12000;
  input.rows = 6;
  input.placeholder = '+4 to lantern range';
  input.value = draft;
  const controls = element('div', '', 'actions');
  const run = element('button', 'Inspect lines', 'primary');
  const load = element('button', 'Use example');
  const clear = element('button', 'Clear');
  controls.append(run, load, clear);
  const count = element('div', '', 'tally');
  count.setAttribute('role', 'status');
  const results = element('section');
  view.append(element('h1', 'Item Inspector'),
    element('p', 'Paste one modifier per line or try the example. Text stays in this tab until you clear it or reload.'),
    input, controls, count, results);

  const rows = new Map(doc.rows.map(stat => [stat.id, stat]));
  const patterns = doc.lines.map(([text, ids]) => [pattern(text), ids]);
  function show() {
    draft = input.value;
    results.replaceChildren();
    const lines = draft.split(/\r?\n/).map(s => s.trim()).filter(s => s && !/^-+$/.test(s));
    let matched = 0;
    let ambiguous = 0;
    for (const line of lines) {
      const wording = normalize(line);
      const hits = patterns.filter(([regex]) => regex.test(wording));
      const result = element('div', '', 'reading');
      result.append(element('h2', line));
      if (!hits.length) {
        result.append('No matching wording in this example catalogue.');
      } else {
        if (hits.length > 1) {
          ambiguous++;
          result.append('Multiple possible matches. The wording alone cannot identify the source.');
        } else {
          matched++;
          if (hits[0][1].length > 1) result.append('This modifier combines several stats.');
        }
        const ids = new Set(hits.flatMap(([, ids]) => ids));
        for (const id of ids) {
          const stat = rows.get(id);
          result.append(row(stat.key.replaceAll('_', ' '), {tab: 'stats', stat: id}, support[stat.status]));
        }
      }
      results.append(result);
    }
    count.textContent = lines.length ? matched + ' matched · ' + ambiguous + ' ambiguous · ' +
      (lines.length - matched - ambiguous) + ' unmatched' : 'Enter at least one modifier.';
  }
  input.oninput = () => {
    draft = input.value;
    count.textContent = '';
    results.replaceChildren();
  };
  run.onclick = show;
  load.onclick = () => { input.value = sample; show(); };
  clear.onclick = () => { input.value = ''; input.oninput(); input.focus(); };
  if (draft) show();
}

export async function stats(view, params) {
  const doc = await readJSON('stat-catalogue.json');
  const mode = ['item', 'stat', 'recent', 'work'].find(key => params.has(key)) || 'explore';
  const titles = {explore: 'Stat Explorer', item: 'Item Inspector', recent: 'Stat changes', work: 'Stat review tasks'};
  view.append(links('Stat tools', Object.entries(titles).map(([key, title]) =>
    [title, key === 'explore' ? {tab: 'stats'} : {tab: 'stats', [key]: ''}, mode === key])));
  if (mode === 'item') return inspect(view, doc);
  if (mode === 'stat') return detail(view, doc, doc.rows.find(stat => String(stat.id) === params.get('stat')));
  const base = {tab: 'stats'};
  if (mode !== 'explore') base[mode] = '';
  view.append(element('h1', titles[mode]), element('p', {
    explore: 'Look up modifier wording, a stat key, an ID or a source item. The # symbol stands for a number.',
    recent: 'Changes since the previous example snapshot. A new reference doesn’t prove that a stat works.',
    work: 'Find incomplete or unassessed modifiers that still need a check.',
  }[mode]), filters(params, base, 'q', 'Find stats or modifiers', {
    support: ['All findings', support], origin: ['All sources', origins],
    evidence: ['All evidence', {ref: 'Has references', no: 'No references', recent: 'Recently changed'}],
  }));
  const section = element('section');
  const evidence = params.get('evidence');
  for (const stat of search(doc, params.get('q'))) {
    if ((mode === 'recent' || evidence === 'recent') && !stat.change) continue;
    if (mode === 'work' && ['implemented', 'verified'].includes(stat.status)) continue;
    if (params.get('support') && params.get('support') !== stat.status) continue;
    if (params.get('origin') && !Object.hasOwn(stat.sources, params.get('origin'))) continue;
    if ((evidence === 'ref' && !stat.refs) || (evidence === 'no' && stat.refs)) continue;
    section.append(statRow(doc, stat));
    if (mode === 'recent') section.append(element('p', stat.change));
  }
  view.append(section.childElementCount ? section : element('p', 'No stats match these filters.'));
}
