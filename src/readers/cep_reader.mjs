// Editorial Manager author queues using the journal's ORCID login option.
import {chmod, readFile, writeFile} from 'node:fs/promises';
import {openReaderContext} from './reader_context.mjs';
import {submitOrcidCredentials} from './orcid_login.mjs';
import {isEditorialManagerUrl} from './portal_urls.mjs';
import {readEditorialManagerQueues} from './editorial_manager_queues.mjs';
import {ssoReaderErrorCode} from './sso_reader_errors.mjs';

let requestText = '';
for await (const chunk of process.stdin) requestText += chunk;
const input = JSON.parse(requestText);
requestText = '';
let context, page, stage = 'browser';

try {
  if (!isEditorialManagerUrl(input.login_url) ||
      input.login_method !== 'orcid') throw new Error('unsupported_journal');
  context = await openReaderContext({...input,browser_engine:'firefox'}, {
    headless:input.interactive !== true, viewport:{width:1280,height:900}, timeout:30000
  });
  // Preserve session cookies across browser restarts. Passwords remain in the keychain.
  const sessionFile = input.profile_dir + '/session-state.json';
  let savedSession = false;
  try {
    const state = JSON.parse(await readFile(sessionFile, 'utf8'));
    if (state.cookies?.length) { await context.addCookies(state.cookies); savedSession = true; }
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  page = context.pages()[0] || await context.newPage();
  page.setDefaultTimeout(20000);
  page.setDefaultNavigationTimeout(40000);
  stage = 'login';
  await page.goto(input.login_url, {waitUntil:'domcontentloaded'});
  const content = () => page.frameLocator('iframe#content');
  const logout = page.locator('#logoutLink');
  await Promise.race([
    logout.waitFor({state:'visible'}),
    page.getByRole('link', {name:'Login',exact:true}).waitFor({state:'visible'})
  ]);
  const accept = page.locator('#onetrust-accept-btn-handler');
  await page.addLocatorHandler(accept,async()=>{await accept.click();});
  if(await accept.isVisible()) { await accept.click(); await accept.waitFor({state:'hidden'}); }
  if(!await logout.isVisible()) {
    if(!input.interactive && !savedSession && !input.password) throw new Error('sso_login_required');
    const login = content().frameLocator('iframe[name="login"]');
    const orcidLink = login.getByRole('link', {name:'Login using ORCID',exact:true});
    await orcidLink.waitFor({state:'visible'});
    await orcidLink.click();
    stage = 'orcid';
    const deadline = Date.now() + (input.interactive ? 240000 : 60000);
    let submittedCredentials = false;
    while(Date.now() < deadline && !await logout.isVisible()) {
      const auth = context.pages().find(candidate=>!candidate.isClosed() && new URL(candidate.url()).origin==='https://orcid.org');
      if(auth && !submittedCredentials && await auth.locator('#username-input').isVisible()) {
        if(input.password) {
          await submitOrcidCredentials(auth,input.username,input.password);
          input.password = '';
          submittedCredentials = true;
        } else if(!input.interactive) throw new Error('sso_login_required');
      }
      await page.waitForTimeout(300);
    }
    // Verification codes and new OAuth grants are completed only in an explicitly opened window.
    if(!await logout.isVisible()) throw new Error(submittedCredentials ? 'orcid_login_incomplete' : 'orcid_authorization_required');
  }
  input.password = '';
  const rows = await readEditorialManagerQueues(page,input,{onStage:value=>{stage=value;}});
  await writeFile(sessionFile, JSON.stringify(await context.storageState()), {mode:0o600});
  if(process.platform!=='win32') await chmod(sessionFile, 0o600);
  process.stdout.write(JSON.stringify({ok:true,rows}));
} catch(error) {
  let code = ssoReaderErrorCode(error,stage);
  if(page) {
    const diagnostic = {stage,error:error.name,title:await page.title().catch(()=> '')};
    if(['author','read'].includes(stage)) {
      diagnostic.message=String(error.message).split('\n')[0];
      diagnostic.frames=[];
      for(const frame of page.frames()) {
        diagnostic.frames.push(await frame.evaluate(()=>({
          path:location.origin+location.pathname,
          frames:[...document.querySelectorAll('iframe')].map(e=>({id:e.id,name:e.name})),
          headings:[...document.querySelectorAll('h1,h2,h3')].map(e=>e.textContent.trim()),
          links:[...document.querySelectorAll('a')].filter(e=>e.getClientRects().length).map(e=>({id:e.id,text:e.textContent.trim()})),
          tables:[...document.querySelectorAll('table')].map(e=>({id:e.id,headings:[...e.rows[0]?.cells||[]].map(c=>c.textContent.trim())}))
        })).catch(()=>({detached:true})));
      }
      await page.screenshot({path:input.profile_dir+'/last-read-error.png',timeout:3000}).catch(()=>{});
    }
    if(/请稍候|Just a moment/i.test(diagnostic.title)) code = 'verification_required';
    await writeFile(input.profile_dir+'/last-read-error.json',JSON.stringify(diagnostic),{mode:0o600}).catch(()=>{});
  }
  process.stdout.write(JSON.stringify({ok:false,code}));
  process.exitCode = 1;
} finally {
  input.password = '';
  if(context) await context.close().catch(()=>{});
}
