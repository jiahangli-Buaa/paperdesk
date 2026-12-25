import {matchesSeries, coversCurrentRound} from './revision_matching.mjs';
import {readEditorialManagerTable,expandEditorialManagerPage} from './editorial_manager_rows.mjs';

const queues = ['Submissions Being Processed', 'Revisions Being Processed',
  'Submissions Needing Revision', 'Incomplete Revisions', 'Incomplete Submissions Being Revised',
  'Submissions with a Decision', 'Submissions with Production Completed'];
const navigating = error => /frame (?:was|has been) detached|execution context was destroyed|cannot find context with specified id/i.test(error.message);

async function visible(locator) {
  for (const candidate of await locator.all()) if (await candidate.isVisible()) return candidate;
}

async function emptyQueue(scope) {
  return Boolean(await visible(scope.getByText(/\bYou have no (?:submissions|revisions)\b/i)));
}

export async function editorialManagerScope(page, kind, timeout = 30000) {
  const deadline = Date.now() + timeout;
  do {
    try {
      for (const frame of page.frames()) {
        if (['table','queue','ready'].includes(kind) && await visible(frame.locator('#datatable'))) return frame;
        if (['queue','ready'].includes(kind) && await emptyQueue(frame)) return frame;
        if (['author','ready'].includes(kind) && (await visible(frame.getByRole('heading', {name: /^Author Main Menu$/i})) ||
            await visible(frame.getByRole('link', {name: /^(?:Submissions Being Processed|Submissions Needing Revision|Revisions Being Processed)$/i})))) return frame;
      }
    } catch (error) { if (!navigating(error)) throw error; }
    if (Date.now() >= deadline) break;
    await page.waitForTimeout(200);
  } while (!page.isClosed());
  if (timeout === 0) return null;
  throw new Error('read_incomplete');
}

export async function openEditorialManagerAuthorMenu(page) {
  for (const frame of page.frames()) {
    const menu = await visible(frame.locator('#MainMenu')) ||
      await visible(frame.getByRole('link', {name: /^Main Menu$/i}));
    if (menu) { await menu.click(); return editorialManagerScope(page, 'author'); }
  }
  return editorialManagerScope(page, 'author');
}

export async function readEditorialManagerQueues(page, input, {onStage = () => {}} = {}) {
  const collected = new Map();
  const complete = () => input.tracked.every(paper =>
    [...collected.values()].some(row => coversCurrentRound(paper,row)));
  const collect = async (scope, queue = '') => {
    onStage('read');
    if (await emptyQueue(scope)) return;
    await expandEditorialManagerPage(scope);
    // Some EM journals replace the content frame or navigate the top-level page.
    scope = await editorialManagerScope(page, 'table');
    for (const row of await readEditorialManagerTable(scope, queue)) {
      if (!input.tracked.some(paper => matchesSeries(paper, row))) continue;
      if (!row.title_en || !row.raw_status) throw new Error('unrecognized_table');
      // A restored decision page can still show the previous action for a
      // resubmission with an unchanged number. Prefer the active queue.
      const prior = collected.get(row.number);
      const active = ['Submissions Being Processed','Revisions Being Processed'].includes(queue);
      if (!prior || active) collected.set(row.number || row, row);
    }
  };
  // EM displays its authenticated header before the content frame finishes
  // restoring the author menu or queue. Let that navigation settle first.
  onStage('author');
  await editorialManagerScope(page,'ready');
  if (input.connect_only) return [];
  {
    const scope = await editorialManagerScope(page, 'queue', 0);
    if (scope) {
      try { await collect(scope); }
      catch (error) { if (error.message !== 'unrecognized_table') throw error; }
      if (complete()) return [...collected.values()];
    }
  }
  onStage('author');
  let menu = await editorialManagerScope(page, 'author', 0) || await openEditorialManagerAuthorMenu(page);
  if (input.connect_only) return [];
  const available = [];
  for (const name of queues) if (await visible(menu.getByRole('link', {name, exact:true}))) available.push(name);
  for (const name of available) {
    await menu.getByRole('link', {name, exact:true}).filter({visible:true}).first().click();
    await collect(await editorialManagerScope(page, 'queue'), name);
    if (complete()) break;
    onStage('author');
    menu = await openEditorialManagerAuthorMenu(page);
  }
  return [...collected.values()];
}
