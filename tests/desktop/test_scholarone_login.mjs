import assert from 'node:assert/strict';
import {mkdtemp,rm} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {openReaderContext,closeReaderContext} from '../../src/readers/reader_context.mjs';
import {ensureScholarOneLogin} from '../../src/readers/scholarone_login.mjs';

const runtime=process.env.PAPERDESK_TEST_RUNTIME || path.resolve('build/runtime',process.platform==='darwin'?'macos-arm64':'windows-x64');
process.env.PLAYWRIGHT_BROWSERS_PATH=path.join(runtime,'browsers');
const profile=await mkdtemp(path.join(os.tmpdir(),'paperdesk-s1-login-'));
const input={profile_dir:profile,browser_module:path.join(runtime,'browser-module/playwright-core/index.mjs'),username:'fixture',password:'fixture-secret'};
const base='https://mc04.manuscriptcentral.com/fixture/';
let context,submissions=0,validCredentials=true;
const form=delay=>`<input id="USERID"><input id="PASSWORD" type="password"><input name="PAGE_LOADED_FLAG" value="Y"><a id="logInButton">Log In</a>
<script>setTimeout(()=>{
 window.login=()=>{};window.jQuery={_data:()=>({click:[{selector:'#logInButton'}]})};
 document.addEventListener('click',e=>{if(e.target.id!=='logInButton')return;
 fetch('${base}submit',{method:'POST',body:JSON.stringify({username:document.querySelector('#USERID').value,password:document.querySelector('#PASSWORD').value})})
 .then(r=>r.text()).then(next=>location.href=next);});
},${delay})</script>`;
try {
  context=await openReaderContext(input,{headless:true});
  await context.route(base+'**',async route=>{
    const pathname=new URL(route.request().url()).pathname;
    if(pathname.endsWith('/checking')||pathname.endsWith('/stuck-check')) {
      const redirect=pathname.endsWith('/checking')?`<script>setTimeout(()=>location.href='${base}login',300)</script>`:'';
      await route.fulfill({contentType:'text/html',body:'<title>Just a moment...</title>Checking your browser'+redirect});return;
    }
    if(pathname.endsWith('/submit')) {
      submissions++;
      const body=JSON.parse(route.request().postData());
      validCredentials&&=body.username==='fixture'&&body.password==='fixture-secret';
      await route.fulfill({body:base+(submissions===1?'redirected-login':'author')});return;
    }
    const body=pathname.endsWith('/author')?'<a style="display:none">Author</a><a href="#">Author</a>':
      pathname.endsWith('/rejected')?'<div id="loginError">Incorrect User ID or Password</div>'+form(0):form(250);
    await route.fulfill({contentType:'text/html',body});
  });
  const page=await context.newPage();
  await page.goto(base+'login');
  await ensureScholarOneLogin(page,input);
  assert.equal(submissions,2,'Login document redirects can be completed without a browser restart');
  assert.ok(validCredentials,'The credential remains available until login completes');
  assert.equal(input.password,'');
  await ensureScholarOneLogin(page,{...input,password:'fixture-secret'});
  assert.equal(submissions,2,'A visible author link reuses the authenticated session');
  await page.goto(base+'rejected');
  await assert.rejects(ensureScholarOneLogin(page,{...input,password:'fixture-secret'}),/credentials_rejected/);
  assert.equal(submissions,2,'Rejected credentials are not submitted again');
  for(const interactive of [false,true]) {
    const before=submissions,stages=[];
    await page.goto(base+'checking');
    await ensureScholarOneLogin(page,{...input,password:'fixture-secret',interactive},
      {timeoutMs:3000,verificationWaitMs:2000,onStage:stage=>stages.push(stage)});
    assert.equal(submissions,before+1,'Automatic verification finishes before normal login');
    assert.ok(stages.includes('verification'));
  }
  const before=submissions;
  await page.goto(base+'stuck-check');
  await assert.rejects(ensureScholarOneLogin(page,{...input,password:'fixture-secret'},
    {timeoutMs:500,verificationWaitMs:200}),/verification_pending/);
  assert.equal(submissions,before,'A pending website check is not treated as a credential failure');
  console.log('PASS: login readiness, redirect recovery, automatic verification wait and bounded pending verification');
} finally {
  if(context)await closeReaderContext(context);
  await rm(profile,{recursive:true,force:true});
}
