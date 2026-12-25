import assert from 'node:assert/strict';
import {mkdtemp,rm} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {openReaderContext,closeReaderContext} from '../../src/readers/reader_context.mjs';
import {readEditorialManagerQueues} from '../../src/readers/editorial_manager_queues.mjs';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const runtime=process.env.PAPERDESK_TEST_RUNTIME || path.join(root,'build/runtime',process.platform==='darwin'?'macos-arm64':'windows-x64');
process.env.PLAYWRIGHT_BROWSERS_PATH=path.join(runtime,'browsers');
const profile=await mkdtemp(path.join(os.tmpdir(),'paperdesk-em-queues-'));
const input={profile_dir:profile,browser_module:path.join(runtime,'browser-module/playwright-core/index.mjs'),
  tracked:[{number:'TEST-1'},{number:'TEST-2'}]};
const base='https://www.editorialmanager.com/fixture/';
let context,mode='frame',queueReads=0,homeReads=0;
const menu=`<h1 style="display:none">Author Main Menu</h1><h2>Author Main Menu</h2>
  <a href="${base}processing" target="_top">Submissions Being Processed</a>
  <a href="${base}revision" target="_top">Submissions Needing Revision</a>`;
const header=`<a id="MainMenu" href="${base}home">Main Menu</a>`;
try {
  context=await openReaderContext(input,{headless:true});
  await context.route(base+'**',async route=>{
    const endpoint=new URL(route.request().url()).pathname.split('/').at(-1);
    let body;
    if(endpoint==='home') {
      homeReads++;
      body=header+(mode==='frame'?`<iframe id="content" src="${base}menu"></iframe>`:
        mode==='restoring'?`<iframe id="content" src="${base}processing"></iframe>`:menu);
    }
    else if(endpoint==='menu')body=menu;
    else {
      if(mode==='restoring')await new Promise(resolve=>setTimeout(resolve,300));
      queueReads++;
      const revision=endpoint==='revision';
      if(mode==='rounds'){
        const number=revision?'EM-100R1':'EM-100';
        const status=revision?'Revised Manuscript Submitted':'Major Revision';
        return route.fulfill({contentType:'text/html',body:header+'<table id="datatable"><tr><th>Manuscript Number</th><th>Title</th><th>Current Status</th></tr><tr><td>'+number+'</td><td>Fixture</td><td>'+status+'</td></tr></table>'});
      }
      body=mode==='empty'&&!revision ? header+`<h1>Submissions Being Processed for Author</h1>
        You have no Submissions being processed. Please click the 'Author Main Menu' button to return to the Main Menu.` : header+`<h1>${revision?'Submissions Needing Revision':'Submissions Being Processed for Author'}</h1>
        <table id="datatable"><tr><th>Manuscript Number</th><th>Title</th><th>${revision?'Revision Due Date':'Current Status'}</th></tr>
        <tr><td>${revision?'TEST-2':'TEST-1'}</td><td>Fixture ${revision?'two':'one'}</td><td>${revision?'29-Nov-2026':'Under Review'}</td></tr></table>`;
    }
    await route.fulfill({contentType:'text/html',body});
  });
  const page=context.pages()[0]||await context.newPage();
  await page.goto(base+'home');
  let rows=await readEditorialManagerQueues(page,input);
  assert.equal(rows.length,2,'Frame-based author menu can navigate to a top-level queue');
  assert.equal(rows.find(r=>r.number==='TEST-2').due_date,'29-Nov-2026');
  mode='top';
  await page.goto(base+'home');
  rows=await readEditorialManagerQueues(page,input);
  assert.equal(rows.length,2,'Top-level author menus are supported as well');
  await page.goto(base+'processing');
  const reads=queueReads;
  rows=await readEditorialManagerQueues(page,{...input,tracked:[{number:'TEST-1'}]});
  assert.equal(rows[0].raw_status,'Under Review');
  assert.equal(queueReads,reads,'An already-open matching queue is read directly');
  await page.goto(base+'home');
  await readEditorialManagerQueues(page,{...input,connect_only:true});
  assert.equal(queueReads,reads,'Checking login does not open manuscript action pages');
  mode='restoring';
  await page.goto(base+'home',{waitUntil:'domcontentloaded'});
  const homes=homeReads;
  rows=await readEditorialManagerQueues(page,{...input,tracked:[{number:'TEST-1'}]});
  assert.equal(rows[0].number,'TEST-1');
  assert.equal(homeReads,homes,'The authenticated header waits for its restoring content frame without interrupting navigation');
  mode='empty';
  await page.goto(base+'processing');
  rows=await readEditorialManagerQueues(page,{...input,tracked:[{number:'TEST-2'}]});
  assert.equal(rows[0].number,'TEST-2','An empty restored queue returns to the menu and finds the revision');
  assert.equal(rows[0].due_date,'29-Nov-2026');
  await page.goto(base+'home');
  rows=await readEditorialManagerQueues(page,{...input,tracked:[{number:'TEST-2'}]});
  assert.equal(rows[0].number,'TEST-2','An empty queue opened from the menu does not stop the remaining queue search');
  await page.goto(base+'processing');
  const emptyReads=queueReads;
  assert.deepEqual(await readEditorialManagerQueues(page,{...input,connect_only:true}),[]);
  assert.equal(queueReads,emptyReads,'An empty authenticated queue also passes the login-only check');
  mode='rounds';
  await page.goto(base+'processing');
  rows=await readEditorialManagerQueues(page,{...input,tracked:[{number:'EM-100R1'}]});
  assert.equal(rows.at(-1).number,'EM-100R1');
  console.log('PASS: EM top/frame navigation, restored and empty queues, revision deadlines and login-only checks');
} finally {
  if(context)await closeReaderContext(context);
  await rm(profile,{recursive:true,force:true});
}
