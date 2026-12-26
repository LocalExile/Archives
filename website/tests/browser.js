// Loaded only in the test server's temporary copy of the site.
import {setupTheme} from './navigation.js';

const find = selector => document.querySelector(selector);
function check(value, message) {
  if (!value) throw new Error(message);
}

async function visit(selector, clicks = 1) {
  const changed = new Promise(resolve => window.addEventListener('hashchange', resolve, {once: true}));
  while (clicks--) find(selector).click();
  await changed;
  if (find('main[aria-busy]')) await new Promise(resolve => {
    const observer = new MutationObserver(() => {
      if (!find('main[aria-busy]')) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(find('main'), {attributes: true});
  });
  check(document.documentElement.scrollWidth <= innerWidth, 'Horizontal overflow at ' + location.hash);
}

async function run() {
  if (!find('h1')) await new Promise(resolve => {
    const observer = new MutationObserver(() => {
      if (find('h1')) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(find('main'), {childList: true});
  });

  check(find('.example').textContent === 'Example data', 'Missing example label');
  check(find('.summary strong').textContent === '3 of 6', 'Built total');
  check(find('.checked').textContent.startsWith('1 verified'), 'Verified total');
  const original = document.documentElement.dataset.theme;
  find('#theme').click();
  check(document.documentElement.dataset.theme !== original, 'Theme switch');
  await visit('[data-area="harbour"]');
  check(find('.summary strong').textContent === '2 of 4', 'Area total');
  await visit('h2 a');
  check(find('h1').textContent === 'Gate lanterns', 'System link');
  const rule = 'a[href="#v=3.29&rule=example.lantern.light"]';
  await visit(rule);
  check(find('.result .done') && !find('.result .verified'), 'Untested rule shown as verified');
  check(document.activeElement === find('main'), 'Missing page focus');
  await visit('#back');
  check(document.activeElement === find(rule), 'Back did not restore the rule link');
  // Leave through the header from a new position. Back must forget the earlier rule.
  find('main').style.minHeight = '200vh';
  scrollTo(0, 100);
  const position = scrollY;
  await visit('#guide');
  check(position > 0 && scrollY === 0, 'Guide did not open at the top');
  await visit('#back');
  check(scrollY === position, 'Back did not restore the reading position');
  check(document.activeElement === find('main'), 'Back restored an earlier rule link');
  await visit('a[href$="lantern.close"]');
  check(find('.result .verified') && find('main').textContent.includes('2025-02-14'), 'Test evidence');
  await visit('#guide', 2);
  check(find('#statuses') && find('#guide[aria-current]'), 'Reading guide');
  await visit('#back');
  check(find('code').textContent === 'example.lantern.close', 'Return from guide');

  await visit('#parity');
  await visit('section a[href$="lantern.close"]');
  await visit('#back');
  check(document.activeElement === find('section a[href$="lantern.close"]'),
    'Back moved from the rule list to a duplicate link in latest findings');
  await visit('.legend a[href$="st=partial"]');
  check(document.querySelectorAll('section .row').length === 1 && find('section .partial'), 'Status filter');
  await visit('.row a');
  check(find('.result').textContent.includes('never repeats'), 'Missing detail');
  await visit('#timeline');
  find('[name=tq]').value = 'bell';
  find('[name=tarea]').value = 'harbour';
  await visit('.filters button');
  find('[name=tq]').value = '';
  find('[name=tarea]').value = 'waterways';
  await visit('.filters button');
  check(!find('[name=tq]').value && find('.row'), 'Timeline kept a cleared search');
  await visit('.filters a');
  await visit('a[href$="v%3A3.28"]');
  await visit('.release a[href$="sys=example.lantern"]');
  check(find('section').textContent.includes('crank') && !find('section').textContent.includes('wick'),
    'Wrong era or removal boundary');
  check(!find('.summary'), 'Historical rules contributed to current score');
  await visit('section .row a');
  check(find('.result').textContent.includes('Historical'), 'Historical record');

  find('#find input').value = 'bell';
  await visit('#find button');
  check(find('section a[href$="example.bell.high"]') && find('section a[href$="stat=102"]'),
    'Missing search results');
  await visit('section a[href$="issue=17"]');
  await visit('main a[href$="pr=32"]');
  check(find('h1').textContent.includes('second bell'), 'Related pull request');
  await visit('main a[href$="file=Harbour%2FBell.cs"]');
  check(find('main').textContent.includes('RingAtHighTide'), 'File methods');
  await visit('#overlaps');
  check(find('.edge').textContent.includes('calls'), 'File dependencies');
  await visit('main a[href$="ov=stats"]');
  await visit('section .row a');
  check(document.querySelectorAll('section .row').length === 2, 'Shared stat references');
  await visit('#activity');
  await visit('main a[href$="act=perf"]');
  await visit('section .row a');
  check(find('main').textContent.includes('commit aaaaaaa'), 'Performance sample link');

  await visit('#stats');
  find('select[name=support]').value = 'verified';
  await visit('.filters button');
  check(document.querySelectorAll('section .row').length === 1, 'Stat support filter');
  await visit('main a[href$="item="]');
  find('.actions button:nth-child(2)').click();
  check(find('.tally').textContent === '4 matched · 1 ambiguous · 1 unmatched', 'Item interpretation');
  check(find('.reading:nth-child(5)').textContent.includes('combines'), 'Combined modifier');
  const input = find('textarea');
  input.value = '+2 ferry seats (crafted)\n<em>private-draft</em>';
  input.dispatchEvent(new Event('input'));
  find('.actions button').click();
  check(!find('.reading em') && find('.reading').textContent.includes('Verified'), 'Unsafe item rendering');
  await visit('.reading a');
  check(find('h1').textContent.includes('ferry seats'), 'Modifier detail');
  await visit('#back');
  check(find('textarea').value.includes('private-draft') &&
    ![location.href, JSON.stringify(history.state), JSON.stringify(localStorage), JSON.stringify(sessionStorage)]
      .some(value => value.includes('private-draft')), 'Draft should live in memory only');
  find('.actions button:last-child').click();
  check(!find('textarea').value && !find('.reading'), 'Clear draft');

  localStorage.setItem('theme', 'unknown');
  window.matchMedia = () => ({matches: true, addEventListener() {}});
  setupTheme();
  check(document.documentElement.dataset.theme === 'dark', 'Unknown saved theme overrode the system');
}

run().then(() => document.body.dataset.test = 'passed')
  .catch(error => document.body.dataset.test = error.message);
