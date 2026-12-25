#!/usr/bin/env python3
"""Prepare pinned, platform-native runtimes without using personal application data."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if sys.argv[1:] != ['macos-arm64']:
    raise SystemExit('Usage: python3 scripts/prepare_runtime.py macos-arm64')
TARGET = 'macos-arm64'
CACHE = Path.home() / 'Library/Caches/PaperdeskDesktopBuild/downloads'
CACHE.mkdir(parents=True, exist_ok=True)
DEST = ROOT / 'build/runtime' / TARGET
DEST.mkdir(parents=True, exist_ok=True)
PYTHON_VERSION = '3.13.16'
NODE_VERSION = '24.21.0'
PYTHON_MAC = 'https://github.com/astral-sh/python-build-standalone/releases/download/20261001/cpython-3.13.16%2B20261001-aarch64-apple-darwin-install_only_stripped.tar.gz'


def download(url, name):
    path = CACHE / name
    if not path.is_file():
        temporary = path.with_suffix(path.suffix + '.part')
        print('Downloading ' + name, flush=True)
        request = urllib.request.Request(url, headers={'User-Agent': 'Paperdesk-build/1.0'})
        with urllib.request.urlopen(request, timeout=120) as response, temporary.open('wb') as output:
            shutil.copyfileobj(response, output)
        temporary.replace(path)
    return path


def unpack_tar(archive, directory):
    with tarfile.open(archive) as bundle:
        bundle.extractall(directory)


if not (DEST / 'python/.ready').exists():
    unpack_tar(download(PYTHON_MAC, 'cpython-macos-arm64-3.13.16.tar.gz'), DEST)
    (DEST / 'python/.ready').write_text(PYTHON_VERSION)

if not (DEST / 'node/.ready').exists():
    name = f'node-v{NODE_VERSION}-darwin-arm64'
    archive = download(f'https://nodejs.org/dist/v{NODE_VERSION}/{name}.tar.gz', name + '.tar.gz')
    unpack_tar(archive, DEST)
    (DEST / name).rename(DEST / 'node')
    # Documentation and headers are not needed to execute the bundled readers.
    for entry in ('include', 'share', 'lib', 'node_modules'):
        if (DEST / 'node' / entry).is_dir():
            shutil.rmtree(DEST / 'node' / entry)
    for name in ('bin/npm', 'bin/npx', 'bin/corepack'):
        (DEST / 'node' / name).unlink(missing_ok=True)
    (DEST / 'node/.ready').write_text(NODE_VERSION)

module = ROOT / 'node_modules/playwright-core'
if not module.is_dir():
    raise SystemExit('Install project dependencies first.')
if (DEST / 'browser-module/playwright-core').exists():
    shutil.rmtree(DEST / 'browser-module/playwright-core')
shutil.copytree(module, DEST / 'browser-module/playwright-core')

metadata = json.load(urllib.request.urlopen('https://pypi.org/pypi/tzdata/2026.4/json'))
wheel = next(f for f in metadata['urls'] if f['filename'].endswith('.whl'))
with zipfile.ZipFile(download(wheel['url'], wheel['filename'])) as bundle:
    for member in bundle.infolist():
        if member.filename.startswith('tzdata/') or 'licenses/' in member.filename:
            bundle.extract(member, DEST)

subprocess.run(['/usr/bin/swiftc', '-O', '-target', 'arm64-apple-macos14.0',
                str(ROOT / 'build/config/keychain.swift'), '-o', str(DEST / 'keychain-helper')], check=True)

env = dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=str(DEST / 'browsers'),
           PLAYWRIGHT_HOST_PLATFORM_OVERRIDE='mac14-arm64')
subprocess.run([shutil.which('node'), str(module / 'cli.js'), 'install', 'chromium', 'firefox'], env=env, check=True)
(DEST / 'runtime-manifest.json').write_text(json.dumps({'target': TARGET, 'python': PYTHON_VERSION,
    'node': NODE_VERSION, 'playwright': json.loads((module / 'package.json').read_text())['version'],
    'tzdata': metadata['info']['version']}, indent=2))
print('Runtime ready: ' + TARGET, flush=True)
