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

  localStorage.setItem('theme', 'unknown');
  window.matchMedia = () => ({matches: true, addEventListener() {}});
  setupTheme();
  check(document.documentElement.dataset.theme === 'dark', 'Unknown saved theme overrode the system');
}

run().then(() => document.body.dataset.test = 'passed')
  .catch(error => document.body.dataset.test = error.message);
