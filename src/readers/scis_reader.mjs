import {matchesSeries, coversCurrentRound, parts} from './revision_matching.mjs';
// Application connector: only reads the signed-in author's manuscript tables.
// Login credentials arrive on stdin and are never written to logs or files.
import {mkdir, chmod, writeFile} from 'node:fs/promises';
import {openReaderContext,closeReaderContext} from './reader_context.mjs';
import {isScholarOneUrl} from './portal_urls.mjs';
import {ensureScholarOneLogin,scholarOneAuthorLink} from './scholarone_login.mjs';

import {runReader} from './reader_worker.mjs';
let context, page, cookieHandlersReady=false;
async function read(input) {
const wanted = row => input.tracked.some(paper => matchesSeries(paper, row));
let stage = 'browser';
let loginMessage = '';
const started = Date.now(), timings = [];
const setStage = value => { stage = value; timings.push({stage, ms: Date.now() - started}); };
const saveTiming = async code => writeFile(input.profile_dir + '/last-read-timing.json',JSON.stringify({code,elapsed_ms:Date.now()-started,timings}),{mode:0o600}).catch(()=>{});

try {
  if (!isScholarOneUrl(input.login_url)) {
    throw new Error('unsupported_journal');
  }
  const useFirefox = input.browser_engine === 'firefox';
  await mkdir(input.profile_dir, {recursive: true, mode: 0o700});
  if(process.platform!=='win32') await chmod(input.profile_dir, 0o700);
  if(!context) {
    context=await openReaderContext(input, {
    ...(useFirefox ? {} : {chromiumSandbox:true}),
    headless: input.interactive !== true,
    viewport: {width: 1280, height: 900},
    timeout: 30000
  });
    context.on('close',()=>{context=undefined;page=undefined;cookieHandlersReady=false;});

  }
  page = context.pages()[0] || await context.newPage();
  page.removeAllListeners('dialog');
  page.on('dialog',async dialog=>{
    loginMessage=dialog.message();
    await dialog.dismiss();
  });
  page.setDefaultTimeout(20000);
  page.setDefaultNavigationTimeout(40000);
  setStage('login');
  // Wait only for the entry response. The login helper waits for the actual
  // form and handlers, while a stalled connection can retry promptly.
  if (!await scholarOneAuthorLink(page).isVisible())
    await page.goto(input.login_url, {waitUntil:'commit',timeout:15000});
  const rejectCookies = page.locator('#onetrust-reject-all-handler');
  if(!cookieHandlersReady) {await page.addLocatorHandler(rejectCookies,async()=>{await rejectCookies.click();});cookieHandlersReady=true;}
  if (await rejectCookies.isVisible()) await rejectCookies.click();
  await ensureScholarOneLogin(page,input,{onStage:setStage,loginMessage:()=>loginMessage});
  if (await rejectCookies.isVisible()) await rejectCookies.click();
  setStage('author');
  // Author requests a fresh dashboard through the site's own navigation. Browser
  // reload would repeat the previous POST and trigger a resubmission dialog.
  await scholarOneAuthorLink(page).click();
  await page.locator('#authorDashboardQueue').waitFor({state: 'visible'});
  setStage('author-ready');
  const collected = new Map();
  const complete = () => input.tracked.every(paper => {
    const series = [...collected.values()].filter(row => matchesSeries(paper,row));
    return series.some(row => coversCurrentRound(paper,row)) &&
      (!paper.need_initial || series.some(row => parts(row.number)[1] === 0));
  });
  const queues = ['Submitted Manuscripts', 'Manuscripts with Decisions', 'Manuscripts I Have Co-Authored'];
  for (const queue of queues) {
    // The site can remember a different queue from the previous session.
    const link = page.getByRole('link', {name: queue, exact: false});
    if (!await link.count()) continue;
    // Author already fetched a fresh dashboard. Do not request its selected queue again.
    if (!await page.getByRole('heading', {name: queue, exact: true}).isVisible()) await link.first().click();
    await page.getByRole('heading', {name: queue, exact: true}).waitFor({state: 'visible'});
    await page.locator('#authorDashboardQueue').waitFor({state: 'visible'});
    setStage('read');
    await page.locator('#authorDashboardQueue_wrapper').waitFor({state:'visible'});
    await page.locator('#authorDashboardQueue_processing').waitFor({state:'hidden'});
    while (true) {
    const rows = await page.locator('#authorDashboardQueue').evaluate(table =>
      [...table.querySelectorAll(':scope > tbody > tr[id^="queue_"]')].map(row => {
        const cell = name => [...row.children].find(td => td.getAttribute('data-label')?.toLowerCase() === name);
        const titleParts = [];
        for (const node of cell('title')?.childNodes || []) {
          if (node.nodeName === 'BR' || node.nodeName === 'A' || node.nodeName === 'BUTTON') break;
          titleParts.push(node.textContent);
        }
        return {
          number: (cell('id')?.textContent || '').replace(/\s*\(REX-[^)]*\)/g, '').trim(),
          title_en: titleParts.join('').trim().replace(/\s+/g, ' '),
          raw_status: [...(cell('status')?.querySelectorAll('.pagecontents') || [])].map(e => e.textContent.trim()).filter(Boolean).join(' · '),
          submitted_at: cell('submitted')?.textContent.trim() || ''
        };
      })
    );
    for (const row of rows.filter(wanted)) {
      if (!row.number || !row.title_en || !row.raw_status) throw new Error('unrecognized_table');
      if (!collected.has(row.number)) collected.set(row.number, row);
    }
    // Older and newer decisions can occupy different pages in the same queue.
    if (queue !== 'Manuscripts with Decisions' && complete()) break;
    const next = page.locator('#authorDashboardQueue_next');
    if (!await next.isVisible() || /disabled/.test(await next.getAttribute('class') || '')) break;
    const previousPage = await page.locator('#authorDashboardQueue tbody').textContent();
    await next.click();
    await page.waitForFunction(previous => {
      const body = document.querySelector('#authorDashboardQueue tbody');
      return body?.querySelector('tr[id^="queue_"]') && body.textContent !== previous;
    }, previousPage);
    await page.locator('#authorDashboardQueue_processing').waitFor({state:'hidden'});
    }
    if (complete()) break;
  }
  await saveTiming('ok');
  process.stdout.write(JSON.stringify({ok: true, rows: [...collected.values()]})+'\n');
} catch (error) {
  let code = ['login','credentials','signed-in'].includes(stage) ? 'login_incomplete' : stage === 'browser' ? 'browser_unavailable' : 'read_incomplete';
  if (error.name === 'TimeoutError' && /^page\.goto:/.test(error.message)) code = 'site_unavailable';
  if (['unsupported_journal', 'unrecognized_table', 'verification_required', 'verification_pending', 'credentials_rejected', 'account_unavailable', 'login_incomplete'].includes(error.message)) code = error.message;
  if (page) {
    if (await page.getByText(/Incorrect User ID or Password/i).first().isVisible().catch(() => false)) {
      loginMessage = 'Incorrect User ID or Password';
    }
    const diagnostic = {stage, error: error.name, message:error.message.split('\n')[0], title: await page.title().catch(() => ''),login_message:loginMessage,timings};
    if(/password|user.?id|username/i.test(loginMessage) && /incorrect|invalid|not match/i.test(loginMessage)) code='credentials_rejected';
    if(/locked|disabled|suspend/i.test(loginMessage)) code='account_unavailable';
    if (code !== 'site_unavailable' && /请稍候|Just a moment/i.test(diagnostic.title)) code = 'verification_pending';
    await writeFile(input.profile_dir + '/last-read-error.json', JSON.stringify(diagnostic), {mode:0o600});
    // Hide any credentials before keeping a local failure preview for troubleshooting.
    if (await page.locator('#PASSWORD').isVisible()) await page.locator('#PASSWORD').fill('',{timeout:1000}).catch(() => {});
    await page.screenshot({path: input.profile_dir + '/last-read-error.png',timeout:3000}).catch(() => {});
  }
  await saveTiming(code);
  process.stdout.write(JSON.stringify({ok: false, code})+'\n');
  if(!input.keep_browser) process.exitCode = 1;
} finally {
  input.password = '';
  if(context && !input.keep_browser) {await closeReaderContext(context).catch(()=>{});context=undefined;}
}

}
await runReader(read,async()=>{if(context)await closeReaderContext(context);context=undefined;});
