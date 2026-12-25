const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const {componentsReady}=require('../src/desktop/browser-components.cjs');
const target='macos-arm64';
const resources=path.join(root,'build/work',target,'mac-arm64/Paperdesk.app/Contents/Resources');
function walk(dir){return fs.readdirSync(dir,{withFileTypes:true}).flatMap(entry=>{
 const file=path.join(dir,entry.name);return entry.isDirectory()?walk(file):[file];
});}
assert.ok(!process.argv[2] || process.argv[2]===target,'Only macos-arm64 is supported');
assert.ok(fs.existsSync(resources),'No packaged Mac application found');
const files=walk(resources),relative=files.map(file=>path.relative(resources,file));
const forbidden=relative.filter(file=>/(^|[/\\])(paperdesk\.sqlite3|browser-profiles|credentials|desktop-settings\.json|server\.log|\.links)([/\\]|$)/.test(file)||/session-state\.json$/.test(file));
assert.deepEqual(forbidden,[],'Application must not include private runtime data');
assert.ok(componentsReady(path.join(resources,'runtime/browser-module/playwright-core'),path.join(resources,'runtime/browsers'),'darwin'),'Offline package must contain every matched browser component');
assert.ok(fs.existsSync(path.join(resources,'src/desktop/install-components.cjs')),'Component installer required');
assert.ok(fs.existsSync(path.join(resources,'src/desktop/browser-components.cjs')),'Shared component manager required');
for(const file of ['src/backend/server.py','src/backend/backup.py','src/ui/app.js','src/ui/desktop.js','src/readers/scis_reader.mjs','src/readers/editorial_manager_reader.mjs','src/readers/papercept_reader.mjs','runtime/browser-module/playwright-core/index.mjs','runtime/runtime-manifest.json','app.asar'])assert.ok(fs.existsSync(path.join(resources,file)),file);
const manifest=JSON.parse(fs.readFileSync(path.join(resources,'runtime/runtime-manifest.json')));
assert.equal(manifest.target,target);
const asar=require('@electron/asar');
const contents=asar.listPackage(path.join(resources,'app.asar')).map(name=>name.replaceAll('\\','/'));
assert.ok(contents.includes('/src/desktop/main.cjs'));
assert.ok(!contents.some(name=>name.includes('tests/')||name.includes('browser-profiles')));
const reports=[{target,ok:true,resourceFiles:files.length,privateRuntimeDataIncluded:false,runtime:manifest}];
fs.mkdirSync(path.join(root,'build/test-results'),{recursive:true});
fs.writeFileSync(path.join(root,'build/test-results/package-audit.json'),JSON.stringify(reports,null,2));
console.log(JSON.stringify(reports,null,2));
