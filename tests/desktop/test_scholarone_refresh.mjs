import assert from 'node:assert/strict';
import {mkdtemp,writeFile,readFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {once} from 'node:events';

const root=path.resolve('.');
const runtime=process.env.PAPERDESK_TEST_RUNTIME||path.join(root,'build/runtime',process.platform==='darwin'?'macos-arm64':'windows-x64');
const temporary=await mkdtemp(path.join(tmpdir(),'paperdesk-s1-refresh-'));
const profile=path.join(temporary,'profile'), modulePath=path.join(temporary,'browser.mjs'), statsPath=path.join(temporary,'stats.json');
const base='https://mc03.manuscriptcentral.com/fixture/';
const input={profile_dir:profile,browser_module:modulePath,browser_engine:'chromium',login_url:base,
  username:'fixture',password:'fixture-secret',tracked:[{number:'FIRST'}],keep_browser:true};
let child;
try {
  await writeFile(modulePath,String.raw`
import {chromium as browser} from ${JSON.stringify(pathToFileURL(path.join(runtime,'browser-module/playwright-core/index.mjs')).href)};
import {readFile,writeFile} from 'node:fs/promises';
const base=${JSON.stringify(base)},file=${JSON.stringify(statsPath)};
const stats=await readFile(file,'utf8').then(JSON.parse).catch(()=>({author:0,submitted:0,next:0,expanded:0}));
const save=()=>writeFile(file,JSON.stringify(stats));
const row=number=>'<tr id="queue_'+number+'"><td data-label="id">'+number+'</td><td data-label="title">Fixture '+number+'</td><td data-label="status"><span class="pagecontents">Under Review read '+stats.author+'</span></td><td data-label="submitted">01-Nov-2026</td></tr>';
export const chromium={async launchPersistentContext(profile,options){
 const context=await browser.launchPersistentContext(profile,options);
 await context.route('**/*',async route=>{
  if(!route.request().url().startsWith(base))return route.abort();
  const endpoint=new URL(route.request().url()).pathname.split('/').at(-1);
  if(endpoint==='decision-next'){stats.next++;await save();return route.fulfill({body:row('MS-001.R1')});}
  if(endpoint==='next'){stats.next++;await save();return route.fulfill({body:row('LAST')});}
  if(endpoint==='expanded'){stats.expanded++;await save();return route.fulfill({body:''});}
  if(endpoint==='submitted')stats.submitted++;
  if(endpoint==='author')stats.author++;
  await save();
  const dashboard=endpoint==='author'||endpoint==='submitted';
  const body='<a href="'+base+'author">Author</a>'+(dashboard?
   '<a href="'+base+'submitted">Submitted Manuscripts</a><h2>Submitted Manuscripts</h2>'+
   '<div id="authorDashboardQueue_wrapper"><select name="authorDashboardQueue_length" onchange="fetch(\''+base+'expanded\')"><option>10</option><option>50</option></select>'+
   '<table id="authorDashboardQueue"><tbody>'+row('FIRST')+'</tbody></table></div>'+
   '<button id="authorDashboardQueue_next" onclick="setTimeout(async()=>{document.querySelector(\'#authorDashboardQueue tbody\').innerHTML=await fetch(\''+base+'next\').then(r=>r.text());this.className=\'disabled\';},150)">Next</button>':'');
  const hasDecisions=dashboard&&stats.author>=4;
  const decisions=body.replaceAll('Submitted Manuscripts','Manuscripts with Decisions')
    .replaceAll('FIRST','MS-001').replace('Under Review read 4','Major Revision')
    .replace(base+'next',base+'decision-next');
  await route.fulfill({contentType:'text/html',headers:{'cache-control':'no-store','set-cookie':'fixture-auth=session; Path=/; Secure'},body:hasDecisions?decisions:body});
 });
 return context;
}};
`);
  await import(pathToFileURL(modulePath).href);
  function launch() {
    child=spawn(process.execPath,[path.join(root,'src/readers/scis_reader.mjs')],{
      env:{...process.env,PLAYWRIGHT_BROWSERS_PATH:path.join(runtime,'browsers')},stdio:['pipe','pipe','inherit']});
    const lines=createInterface({input:child.stdout});
    return async payload=>{
      const next=once(lines,'line');child.stdin.write(JSON.stringify(payload)+'\n');
      const result=JSON.parse((await next)[0]);assert.equal(result.ok,true,JSON.stringify(result));return result.rows;
    };
  }
  async function stop() {const ended=once(child,'exit');child.stdin.end();await ended;child=null;}
  let read=launch();
  assert.equal((await read(input))[0].raw_status,'Under Review read 1');
  assert.equal((await read(input))[0].raw_status,'Under Review read 2','Consecutive reads fetch fresh server data');
  let stats=JSON.parse(await readFile(statsPath,'utf8'));
  assert.equal(stats.submitted,0,'The freshly loaded selected queue is not opened again');
  assert.equal(stats.next,0,'A first-page match does not fetch other pages');
  assert.equal(stats.expanded,0,'The table is not expanded unnecessarily');
  assert.equal((await read({...input,tracked:[{number:'LAST'}]}))[0].number,'LAST','Delayed pagination waits for the new rows');
  const revisions=await read({...input,tracked:[{number:'MS-001.R1'}]});
  assert.equal(revisions.at(-1).number,'MS-001.R1','Older decision must not stop a revision search');
  assert.equal(revisions[0].number,'MS-001','Original submission stays available for its date');
  const resumed=await read({...input,tracked:[{number:'MS-001',resubmitted:true}]});
  assert.equal(resumed.at(-1).number,'MS-001.R1','Continue after the previous decision when resubmitted');
  await stop();
  console.log('PASS: fresh repeated reads, early match, delayed pagination and cross-page revision decisions');
} finally {
  if(child){child.kill();await once(child,'exit').catch(()=>{});}
  await rm(temporary,{recursive:true,force:true});
}
