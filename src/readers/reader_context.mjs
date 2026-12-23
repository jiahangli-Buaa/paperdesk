// Each account retains its existing browser profile and its own authenticated context.
import {mkdir,chmod} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';
import {join} from 'node:path';
export async function readerLaunchOptions(input,options,platform=process.platform) {
  if(platform!=='darwin'||input.browser_engine!=='firefox') return options;
  // Gecko also reads an app-data root outside -profile. Keep that state in this
  // account's directory so macOS never needs access to the user's Firefox data.
  const browserHome=join(input.profile_dir,'firefox-home');
  await mkdir(browserHome,{recursive:true,mode:0o700});
  return {...options,env:{...process.env,...options.env,CFFIXED_USER_HOME:browserHome}};
}
export async function openReaderContext(input,options) {
  await mkdir(input.profile_dir,{recursive:true,mode:0o700});
  if(process.platform!=='win32') await chmod(input.profile_dir,0o700);
  const module=await import(pathToFileURL(input.browser_module).href);
  const type=module[input.browser_engine==='firefox'?'firefox':'chromium'];
  const context=await type.launchPersistentContext(input.profile_dir,await readerLaunchOptions(input,options));
  if(input.reset_session) {
    await context.clearCookies();
    await context.addInitScript(()=>{sessionStorage.clear();localStorage.clear();});
  }
  return context;
}
export async function closeReaderContext(context) {await context.close();}
