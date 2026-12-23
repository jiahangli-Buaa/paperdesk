// Read the account's author queues. Never open submission-edit or correspondence actions.
import {mkdir, chmod, writeFile} from 'node:fs/promises';
import {openReaderContext,closeReaderContext} from './reader_context.mjs';
import {isEditorialManagerUrl} from './portal_urls.mjs';
import {readEditorialManagerQueues,editorialManagerScope,openEditorialManagerAuthorMenu} from './editorial_manager_queues.mjs';
import {ensureEditorialManagerLogin} from './editorial_manager_login.mjs';

import {runReader} from './reader_worker.mjs';
let context, page, cookieHandlersReady=false;
async function read(input) {
let stage = 'browser';

try {
  if (!isEditorialManagerUrl(input.login_url) || input.login_method !== 'password') throw new Error('unsupported_journal');
  await mkdir(input.profile_dir, {recursive: true, mode: 0o700});
  if(process.platform!=='win32') await chmod(input.profile_dir, 0o700);
  if(!context) {
    context=await openReaderContext(input, {
    
    headless: input.interactive !== true, chromiumSandbox: true, viewport: {width:1280, height:900}, timeout:30000
  });
    context.on('close',()=>{context=undefined;page=undefined;cookieHandlersReady=false;});
  }
  page = context.pages()[0] || await context.newPage();
  page.setDefaultTimeout(20000);
  page.setDefaultNavigationTimeout(40000);
  if(!cookieHandlersReady) {
    const cookieAccept = page.locator('#onetrust-accept-btn-handler');
    await page.addLocatorHandler(cookieAccept,async()=>{await cookieAccept.click();});
    const emCookieAccept = page.getByText(/^(?:Accept\s*Cookies|接受\s*Cookies)$/i).first();
    await page.addLocatorHandler(emCookieAccept,async()=>{await emCookieAccept.click();});
    cookieHandlersReady=true;
  }
  stage = 'login';
  const authenticated = await editorialManagerScope(page,'table',0) || await editorialManagerScope(page,'author',0);
  if (authenticated) await openEditorialManagerAuthorMenu(page);
  else await page.goto(input.login_url, {waitUntil:'domcontentloaded'});
  const dismissCookies = async () => {
    for (const frame of page.frames()) {
      const accept = frame.locator('#onetrust-accept-btn-handler');
      if (await accept.isVisible()) await accept.click();
      const nativeAccept = frame.getByText(/^(?:Accept\s*Cookies|接受\s*Cookies)$/i).first();
      if (await nativeAccept.isVisible()) await nativeAccept.click();
    }
  };
  await ensureEditorialManagerLogin(page, input, {dismissCookies, onStage: value => {stage = value;}});
  const rows = await readEditorialManagerQueues(page,input,{onStage:value=>{stage=value;}});
  process.stdout.write(JSON.stringify({ok:true,rows})+'\n');
} catch (error) {
  let code = stage === 'browser' ? 'browser_unavailable' : ['login','credentials','signed-in'].includes(stage) ? 'login_incomplete' : 'read_incomplete';
  if (['unsupported_journal','unrecognized_table'].includes(error.message)) code = error.message;
  if (page) {
    const diagnostic = {stage,error:error.name,message:error.message.split('\n')[0],title:await page.title().catch(()=> '')};
    if (/请稍候|Just a moment/i.test(diagnostic.title)) code = 'verification_required';
    await writeFile(input.profile_dir+'/last-read-error.json',JSON.stringify(diagnostic),{mode:0o600});
    for (const frame of page.frames()) {
      const password = frame.locator('input[type="password"]');
      if (await password.isVisible().catch(()=>false)) await password.fill('').catch(()=>{});
    }
    await page.screenshot({path:input.profile_dir+'/last-read-error.png',timeout:3000}).catch(()=>{});
  }
  process.stdout.write(JSON.stringify({ok:false,code})+'\n');
  if(!input.keep_browser) process.exitCode = 1;
} finally {
  input.password = '';
  if(context && !input.keep_browser) {await closeReaderContext(context).catch(()=>{});context=undefined;}
}

}
await runReader(read,async()=>{if(context)await closeReaderContext(context);context=undefined;});
