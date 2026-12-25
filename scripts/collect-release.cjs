const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const version = require('../package.json').version.replace(/\.0$/, '');
const target = 'macos-arm64';
const file = 'Paperdesk-' + version + '-Mac.dmg';
const source = path.join(root, 'build/work', target, file);
const release = path.join(root, 'release');

if (!fs.existsSync(source)) throw new Error('Missing Mac installer: ' + file);
fs.mkdirSync(path.join(release, target), {recursive: true});
fs.copyFileSync(source, path.join(release, target, file));
const artifacts = [{target, variant: 'offline', file: target + '/' + file, bytes: fs.statSync(source).size}];
fs.writeFileSync(path.join(release, 'release-manifest.json'), JSON.stringify({version, channel: 'stable', artifacts}, null, 2));
console.log(JSON.stringify(artifacts, null, 2));
