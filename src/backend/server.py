#!/usr/bin/env python3
"""Local Paperdesk server. Runtime records are stored outside the project."""
import argparse
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import sqlite3
from database import connect as open_database
import subprocess
import sys
import threading
import manuscript_tracking as tracking
import portal_sync
import credential_store
from platform_runtime import user_data_dir, private_mode, ui_dir
from profile import Profile
import backup
from browser_runtime import close_browsers, close_profile
import journal_lookup
from refresh_schedule import RefreshSchedule
from attention import Attention
from appearance import Appearance
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import monotonic
from datetime import date, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, unquote
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
DATA = user_data_dir()
DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
private_mode(DATA, 0o700)
DB = DATA / 'paperdesk.sqlite3'
HELPER = credential_store.helper_path()
TOKEN = os.environ.get('PAPERDESK_SESSION_TOKEN') or secrets.token_urlsafe(32)
SYNC_LOCK = threading.Lock()
SYNC_PROGRESS_LOCK = threading.Lock()
SYNC_PROGRESS = None
METRICS_QUEUE_LOCK = threading.Lock()
METRICS_PENDING = set()
METRICS_ACTIVE = set()
METRICS_RUNNING = False
STATUSES = {'submitted': '已投稿', 'editor': '编辑处理中', 'review': '审稿中',
            'decision': '等待决定', 'revision': '待返修', 'accepted': '已录用',
            'rejected': '已拒稿', 'withdrawn': '已撤稿', 'unknown': '待确认'}
# A revision request pauses portal checks until the author marks it resubmitted.
REFRESH_STATUSES = frozenset(('submitted', 'editor', 'review', 'decision', 'unknown'))


def connect():
    con = open_database(DB)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    return con


PROFILE = Profile(connect)
SCHEDULE = RefreshSchedule(connect, lambda: refresh({}, lock_held=True), SYNC_LOCK, zone=PROFILE.zone)
ATTENTION = Attention(connect, clock=lambda: datetime.now(PROFILE.zone()))
APPEARANCE = Appearance(connect)


def initialize():
    with connect() as con:
        con.execute('PRAGMA foreign_keys=OFF')
        con.executescript('''
        CREATE TABLE IF NOT EXISTS journals (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, abbreviation TEXT NOT NULL,
          platform TEXT NOT NULL, login_url TEXT UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS accounts (
          id TEXT PRIMARY KEY, journal_id TEXT NOT NULL REFERENCES journals(id),
          username TEXT NOT NULL, label TEXT NOT NULL, has_password INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL, UNIQUE(journal_id, username));
        CREATE TABLE IF NOT EXISTS manuscripts (
          id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
          title TEXT NOT NULL, number TEXT, status TEXT NOT NULL,
          raw_status TEXT NOT NULL, submitted_at TEXT NOT NULL, status_date TEXT NOT NULL,
          due_date TEXT NOT NULL, round TEXT NOT NULL, notes TEXT NOT NULL,
          recorded_at TEXT NOT NULL, last_success TEXT, source TEXT NOT NULL DEFAULT 'manual',
          UNIQUE(account_id, number));
        CREATE TABLE IF NOT EXISTS events (
          id TEXT PRIMARY KEY, manuscript_id TEXT NOT NULL REFERENCES manuscripts(id),
          happened_at TEXT NOT NULL, old_status TEXT, new_status TEXT NOT NULL,
          raw_status TEXT NOT NULL, source TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sync_state (
          id INTEGER PRIMARY KEY CHECK (id=1), last_checked_at TEXT);
        CREATE TABLE IF NOT EXISTS account_sync (
          account_id TEXT PRIMARY KEY REFERENCES accounts(id),
          last_attempt_at TEXT, last_success_at TEXT, error TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS journal_metric_sync (
          journal_id TEXT PRIMARY KEY REFERENCES journals(id), payload TEXT NOT NULL DEFAULT '{}',
          last_attempt_at TEXT, last_success_at TEXT, error TEXT NOT NULL DEFAULT '');
        INSERT OR IGNORE INTO sync_state (id,last_checked_at) VALUES (1,NULL);
        ''')
        account_columns = {row['name'] for row in con.execute('PRAGMA table_info(accounts)')}
        for column, definition in (('login_method', "TEXT NOT NULL DEFAULT 'password'"),
                                   ('last_authenticated_at', 'TEXT'),
                                   ('session_generation', "TEXT NOT NULL DEFAULT ''")):
            if column not in account_columns:
                con.execute(f'ALTER TABLE accounts ADD COLUMN {column} {definition}')
        columns = {row['name'] for row in con.execute('PRAGMA table_info(manuscripts)')}
        for column in ('title_en', 'title_zh', 'corresponding_author'):
            if column not in columns:
                con.execute(f"ALTER TABLE manuscripts ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        for row in con.execute("SELECT id,title FROM manuscripts WHERE title_en='' AND title_zh=''").fetchall():
            column = 'title_zh' if re.search(r'[\u3400-\u9fff]', row['title']) else 'title_en'
            con.execute(f'UPDATE manuscripts SET {column}=? WHERE id=?', (row['title'], row['id']))
        number_column = next(row for row in con.execute('PRAGMA table_info(manuscripts)') if row['name']=='number')
        if number_column['notnull']:
            con.execute('''CREATE TABLE manuscripts_updated (
                id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
                title TEXT NOT NULL, number TEXT, status TEXT NOT NULL,
                raw_status TEXT NOT NULL, submitted_at TEXT NOT NULL, status_date TEXT NOT NULL,
                due_date TEXT NOT NULL, round TEXT NOT NULL, notes TEXT NOT NULL,
                recorded_at TEXT NOT NULL, last_success TEXT, source TEXT NOT NULL DEFAULT 'manual',
                title_en TEXT NOT NULL DEFAULT '', title_zh TEXT NOT NULL DEFAULT '',
                corresponding_author TEXT NOT NULL DEFAULT '', UNIQUE(account_id,number))''')
            con.execute('''INSERT INTO manuscripts_updated SELECT id,account_id,title,NULLIF(number,''),
                status,raw_status,submitted_at,status_date,due_date,round,notes,recorded_at,
                last_success,source,title_en,title_zh,corresponding_author FROM manuscripts''')
            con.execute('DROP TABLE manuscripts')
            con.execute('ALTER TABLE manuscripts_updated RENAME TO manuscripts')
        columns = {row['name'] for row in con.execute('PRAGMA table_info(manuscripts)')}
        for column in ('system_submitted_at', 'first_author'):
            if column not in columns:
                con.execute(f"ALTER TABLE manuscripts ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        for column, definition in (
                ('record_version', 'INTEGER NOT NULL DEFAULT 0'),
                ('pending_revision', "TEXT NOT NULL DEFAULT ''"),
                ('round_dates', "TEXT NOT NULL DEFAULT '{}'"),
                ('read_error', "TEXT NOT NULL DEFAULT ''"),
                ('date_warnings', 'INTEGER NOT NULL DEFAULT 0')):
            if column not in columns:
                con.execute(f'ALTER TABLE manuscripts ADD COLUMN {column} {definition}')
        if 'pending_revision' not in columns:
            tracking.recover_resubmissions(con)
        tracking.repair_classifications(con, status_label)
        # Recover explicit dates already captured in website status text.
        for row in con.execute("SELECT id,status,raw_status,status_date,due_date FROM manuscripts WHERE source='website'").fetchall():
            metadata = portal_sync.status_metadata(row['raw_status'])
            status_date = row['status_date'] or metadata['status_date']
            due_date = metadata['due_date'] if row['status'] == 'revision' and metadata['due_date'] else row['due_date']
            if (status_date, due_date) != (row['status_date'], row['due_date']):
                con.execute('UPDATE manuscripts SET status_date=?,due_date=? WHERE id=?',
                            (status_date, due_date, row['id']))
        con.commit()
        con.execute('PRAGMA foreign_keys=ON')
    private_mode(DB, 0o600)
    PROFILE.initialize()
    SCHEDULE.initialize()
    ATTENTION.initialize()
    APPEARANCE.initialize()


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def text_field(body, key, required=False, limit=1000):
    value = body.get(key, '')
    if not isinstance(value, str):
        raise ValueError('填写内容格式有误')
    value = value.strip()
    if required and not value:
        raise ValueError('请填写所有必填项')
    if len(value) > limit:
        raise ValueError('填写内容过长')
    return value


def date_field(body, key):
    value = text_field(body, key, limit=10)
    if value:
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError('请填写有效日期')
    return value


def save_password(account_id, password, label):
    return credential_store.save(account_id, password, label)


def state():
    # Progress only announces records already committed by the reader. Capture it
    # before reading those records so the counter cannot get ahead of this snapshot.
    with SYNC_PROGRESS_LOCK:
        progress = SYNC_PROGRESS
    with connect() as con:
        result = {name: [dict(row) for row in con.execute('SELECT * FROM ' + name)]
                  for name in ('journals', 'accounts', 'manuscripts', 'events')}
        result['last_checked_at'] = con.execute('SELECT last_checked_at FROM sync_state WHERE id=1').fetchone()['last_checked_at']
        account_checks = {row['account_id']: dict(row) for row in con.execute('SELECT * FROM account_sync')}
        result['manuscript_sync'] = {}
        for paper in result['manuscripts']:
            result['manuscript_sync'][paper['id']] = {
                'error': paper.pop('read_error'), 'date_warnings': paper.pop('date_warnings')}
            paper['round_dates'] = json.loads(paper['round_dates'])
            paper['pending_revision'] = bool(paper['pending_revision'])
            paper['status_label'] = status_label(paper['status'], paper['raw_status'])
        for event in result['events']:
            event['new_status_label'] = status_label(event['new_status'], event['raw_status'])
        for account in result['accounts']:
            check = account_checks.get(account['id'], {})
            account.update(last_checked_at=check.get('last_success_at'), sync_error=check.get('error', ''))
            journal = next(j for j in result['journals'] if j['id'] == account['journal_id'])
            account['auto_read_supported'] = portal_sync.supported(journal['login_url'], account['login_method'], journal['platform'])
            account['login_error'] = account['sync_error']
            summaries = [result['manuscript_sync'][p['id']] for p in result['manuscripts']
                         if p['account_id'] == account['id'] and p['status'] in REFRESH_STATUSES]
            errors = list(dict.fromkeys(item['error'] for item in summaries if item['error']))
            warnings = sum(item['date_warnings'] for item in summaries)
            account['sync_error'] = account['login_error'] or '；'.join(errors) or (
                f'{warnings} 项网站日期暂未识别' if warnings else '')
        # Only supported, active papers contribute to the last complete check.
        supported_ids = {a['id'] for a in result['accounts'] if a['auto_read_supported']}
        papers = [p for p in result['manuscripts'] if p['status'] in REFRESH_STATUSES and p['account_id'] in supported_ids]
        if papers and all(p['last_success'] and not result['manuscript_sync'][p['id']]['error'] for p in papers):
            complete_through = min(p['last_success'] for p in papers)
            result['last_checked_at'] = max(result['last_checked_at'] or '', complete_through)
        metric_checks = {row['journal_id']:dict(row) for row in con.execute('SELECT * FROM journal_metric_sync')}
    seeds = json.loads((ROOT / 'journal_metrics.json').read_text(encoding='utf-8'))
    result['journal_metrics'] = []
    result['journal_metric_sync'] = {}
    with METRICS_QUEUE_LOCK:
        pending = METRICS_PENDING | METRICS_ACTIVE
    for journal in result['journals']:
        check = metric_checks.get(journal['id'], {})
        record = journal_lookup.merge_metrics(journal_lookup.seed_for(journal,seeds), json.loads(check.get('payload','{}')))
        if record:
            record['journal_id'] = journal['id']
            result['journal_metrics'].append(record)
        result['journal_metric_sync'][journal['id']] = {
            'pending':journal['id'] in pending, 'last_checked_at':check.get('last_success_at'),
            'error':check.get('error','')}
    result.update(token=TOKEN, keychain_ready=credential_store.ready(), version='1.3', profile=PROFILE.state(),
                  auto_refresh=SCHEDULE.state(), sync_in_progress=SYNC_LOCK.locked(),
                  appearance=APPEARANCE.state())
    result['sync_progress'] = progress
    ATTENTION.enrich(result)
    return result


def status_label(status, raw):
    if status == 'revision' and portal_sync.is_reject_resubmit(raw):
        return '拒稿重投'
    if status == 'submitted' and (portal_sync.is_revision_submitted(raw) or raw == '已提交修回稿'):
        return '已修回'
    if status == 'editor':
        return portal_sync.editor_stage(raw) or STATUSES[status]
    return STATUSES.get(status, status)


def queue_journal_metrics(journal_ids=None, force=False):
    global METRICS_RUNNING
    if os.environ.get('PAPERDESK_TEST_OFFLINE') == '1':
        return
    with connect() as con:
        journals = [dict(row) for row in con.execute('SELECT * FROM journals')
                    if journal_ids is None or row['id'] in journal_ids]
        checks = {row['journal_id']:dict(row) for row in con.execute('SELECT * FROM journal_metric_sync')}
    seeds = json.loads((ROOT / 'journal_metrics.json').read_text(encoding='utf-8'))
    due = []
    for journal in journals:
        check = checks.get(journal['id'], {})
        seed = journal_lookup.seed_for(journal,seeds) or {}
        checked = check.get('last_attempt_at') or seed.get('checked_at','')
        if force or not checked or checked[:10] != date.today().isoformat():
            due.append(journal['id'])
    with METRICS_QUEUE_LOCK:
        METRICS_PENDING.update(set(due)-METRICS_ACTIVE)
        if METRICS_PENDING and not METRICS_RUNNING:
            METRICS_RUNNING = True
            threading.Thread(target=journal_metrics_worker,daemon=True).start()


def journal_metrics_worker():
    global METRICS_RUNNING
    while True:
        with METRICS_QUEUE_LOCK:
            if not METRICS_PENDING:
                METRICS_RUNNING = False
                return
            selected = set(METRICS_PENDING)
            METRICS_PENDING.clear()
            METRICS_ACTIVE.update(selected)
        with connect() as con:
            journals = [dict(row) for row in con.execute('SELECT * FROM journals') if row['id'] in selected]
            checks = {row['journal_id']:dict(row) for row in con.execute('SELECT * FROM journal_metric_sync')}
        seeds = json.loads((ROOT / 'journal_metrics.json').read_text(encoding='utf-8'))
        for journal in journals:
            cached = json.loads(checks.get(journal['id'],{}).get('payload','{}'))
            seed = journal_lookup.seed_for(journal,seeds) or {}
            journal['lookup_url'] = cached.get('lookup_url') or seed.get('lookup_url')
        try:
            outcomes = journal_lookup.query(journals,DATA)
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            message = str(exc) if isinstance(exc, RuntimeError) else '期刊指标查询未完成，请稍后刷新'
            outcomes = {j['id']:{'ok':False,'error':message} for j in journals}
        for journal in journals:
            outcome = outcomes.get(journal['id'],{})
            record, error = journal_lookup.parse_result(journal,outcome)
            if outcome.get('error'): error = outcome['error']
            previous = json.loads(checks.get(journal['id'],{}).get('payload','{}'))
            record = journal_lookup.merge_metrics(previous,record)
            stamp = now()
            with METRICS_QUEUE_LOCK, connect() as con:
                current = con.execute('SELECT name FROM journals WHERE id=?', (journal['id'],)).fetchone()
                if not current or current['name'] != journal['name']:
                    continue
                con.execute('''INSERT INTO journal_metric_sync(journal_id,payload,last_attempt_at,last_success_at,error)
                    VALUES(?,?,?,?,?) ON CONFLICT(journal_id) DO UPDATE SET payload=excluded.payload,
                    last_attempt_at=excluded.last_attempt_at,last_success_at=COALESCE(excluded.last_success_at,journal_metric_sync.last_success_at),
                    error=excluded.error''',(journal['id'],json.dumps(record,ensure_ascii=False),stamp,stamp if not error else None,error))
        with METRICS_QUEUE_LOCK:
            METRICS_ACTIVE.difference_update(selected)


def account_save(body, account_id=None):
    username = text_field(body, 'username', True, 320)
    label = text_field(body, 'label', limit=80) or username
    password = body.get('password', '')
    with connect() as con:
        if account_id:
            old = con.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
            if not old:
                raise ValueError('找不到该账号')
            journal_id = old['journal_id']
            if 'label' not in body:
                label = old['label']
        else:
            journal_id = text_field(body, 'journal_id')
            if journal_id:
                if not con.execute('SELECT 1 FROM journals WHERE id=?', (journal_id,)).fetchone():
                    raise ValueError('请选择已有期刊')
            else:
                name = text_field(body, 'journal_name', True, 250)
                abbreviation = text_field(body, 'abbreviation', limit=20) or name[:12]
                platform = text_field(body, 'platform', True, 80)
                login_url = text_field(body, 'login_url', True, 2048).rstrip('/')
                parsed = urlsplit(login_url)
                if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError('请填写以 https:// 开头的期刊登录网址')
                platform = portal_sync.platform_name(login_url) or platform
                existing = con.execute('SELECT id FROM journals WHERE login_url=?', (login_url,)).fetchone()
                if existing:
                    journal_id = existing['id']
                else:
                    journal_id = str(uuid4())
                    con.execute('INSERT INTO journals VALUES (?,?,?,?,?)',
                                (journal_id, name, abbreviation, platform, login_url))
        login_method = text_field(body, 'login_method') or (old['login_method'] if account_id else 'password')
        if login_method not in ('password', 'orcid', 'elsevier'):
            raise ValueError('请选择有效登录方式')
        journal = con.execute('SELECT * FROM journals WHERE id=?', (journal_id,)).fetchone()
        if login_method == 'orcid' and not portal_sync.is_editorial_manager(journal['login_url']):
            raise ValueError('ORCID 登录需要填写提供该登录方式的 Editorial Manager 投稿入口')
        if login_method == 'elsevier' and not portal_sync.is_editorial_manager(journal['login_url']):
            raise ValueError('Elsevier 登录需要填写期刊的 Editorial Manager 投稿入口')
        duplicate = con.execute('SELECT id FROM accounts WHERE journal_id=? AND username=?',
                                (journal_id, username)).fetchone()
        if duplicate and duplicate['id'] != account_id:
            raise ValueError('这个期刊下已有相同账号，请直接编辑该账号')
        identifier = account_id or str(uuid4())
        journal_name = con.execute('SELECT name FROM journals WHERE id=?', (journal_id,)).fetchone()['name']
        stored = save_password(identifier, password, journal_name + ' · ' + label)
        if account_id:
            changed_identity = (username != old['username'] or login_method != old['login_method'])
            new_session = changed_identity and bool({'orcid','elsevier'} & {login_method,old['login_method']})
            con.execute('''UPDATE accounts SET username=?,label=?,has_password=?,login_method=?,
                           session_generation=?,last_authenticated_at=? WHERE id=?''',
                        (username, label, int(stored or (old['has_password'] and not new_session)), login_method,
                         str(uuid4()) if new_session else old['session_generation'],
                         None if new_session else old['last_authenticated_at'], identifier))
            if new_session:
                con.execute("UPDATE account_sync SET last_success_at=NULL,error='' WHERE account_id=?", (identifier,))
        else:
            con.execute('''INSERT INTO accounts(id,journal_id,username,label,has_password,created_at,login_method)
                           VALUES (?,?,?,?,?,?,?)''',
                        (identifier, journal_id, username, label, int(stored), now(), login_method))
    queue_journal_metrics([journal_id])
    return {'ok': True, 'id': identifier, 'message': '账号已保存' + ('，密码已由系统保护保存' if stored else '')}


def journal_save(body, journal_id):
    name = text_field(body, 'name', True, 250)
    abbreviation = text_field(body, 'abbreviation', limit=20) or name[:12]
    with METRICS_QUEUE_LOCK, connect() as con:
        old = con.execute('SELECT * FROM journals WHERE id=?', (journal_id,)).fetchone()
        if not old:
            raise ValueError('找不到该期刊')
        con.execute('UPDATE journals SET name=?,abbreviation=? WHERE id=?', (name, abbreviation, journal_id))
        if name != old['name']:
            con.execute('DELETE FROM journal_metric_sync WHERE journal_id=?', (journal_id,))
            if journal_id in METRICS_ACTIVE:
                METRICS_PENDING.add(journal_id)
    if name != old['name']:
        queue_journal_metrics([journal_id], force=True)
    return {'ok': True, 'id': journal_id, 'message': '期刊名称已保存'}


def delete_records(kind, identifier):
    if kind not in ('account', 'journal'):
        raise ValueError('请选择有效记录')
    if not SYNC_LOCK.acquire(blocking=False):
        raise ValueError('正在读取或登录，请完成后再删除')
    try:
        with METRICS_QUEUE_LOCK, connect() as con:
            con.execute('BEGIN IMMEDIATE')
            table = 'accounts' if kind == 'account' else 'journals'
            if not con.execute(f'SELECT 1 FROM {table} WHERE id=?', (identifier,)).fetchone():
                raise ValueError('找不到该账号' if kind == 'account' else '找不到该期刊')
            accounts = con.execute('SELECT * FROM accounts WHERE ' +
                                  ('id=?' if kind == 'account' else 'journal_id=?'), (identifier,)).fetchall()
            for account in accounts:
                account_id = account['id']
                profiles = DATA / 'browser-profiles'
                if profiles.is_dir():
                    pattern = re.compile(re.escape(account_id) + r'(?:-firefox|-(?:orcid|elsevier)-firefox(?:-[A-Za-z0-9-]+)?)?')
                    for profile in profiles.iterdir():
                        if pattern.fullmatch(profile.name):
                            close_profile(profile)
                            shutil.rmtree(profile)
                if account['has_password'] or credential_store.ready():
                    credential_store.delete(account_id)
                for related in ('notifications', 'events'):
                    con.execute(f'DELETE FROM {related} WHERE manuscript_id IN '
                                '(SELECT id FROM manuscripts WHERE account_id=?)', (account_id,))
                con.execute('DELETE FROM manuscripts WHERE account_id=?', (account_id,))
                con.execute('DELETE FROM account_sync WHERE account_id=?', (account_id,))
                con.execute('DELETE FROM accounts WHERE id=?', (account_id,))
            if kind == 'journal':
                con.execute('DELETE FROM journal_metric_sync WHERE journal_id=?', (identifier,))
                con.execute('DELETE FROM journals WHERE id=?', (identifier,))
                METRICS_PENDING.discard(identifier)
        return {'ok': True, 'message': '账号及关联记录已删除' if kind == 'account' else '期刊及关联记录已删除'}
    finally:
        SYNC_LOCK.release()


def connect_account(body):
    """Check the selected SSO login; a visible window is an explicit fallback."""
    identifier = text_field(body, 'account_id', True)
    interactive = body.get('interactive') is True
    if not SYNC_LOCK.acquire(blocking=False):
        raise ValueError('已有读取或登录正在进行，请稍候')
    try:
        with connect() as con:
            account = con.execute('SELECT * FROM accounts WHERE id=?', (identifier,)).fetchone()
            if not account or account['login_method'] not in ('orcid','elsevier'):
                raise ValueError('请选择通过 ORCID 或 Elsevier 登录的账号')
            journal = con.execute('SELECT * FROM journals WHERE id=?', (account['journal_id'],)).fetchone()
        try:
            portal_sync.read_account(dict(account), dict(journal), [], DATA,
                                     interactive=interactive, connect_only=True)
        except portal_sync.PortalError as exc:
            with connect() as con:
                con.execute('''INSERT INTO account_sync(account_id,last_attempt_at,error) VALUES(?,?,?)
                    ON CONFLICT(account_id) DO UPDATE SET last_attempt_at=excluded.last_attempt_at,error=excluded.error''',
                    (identifier,now(),str(exc)))
            raise ValueError(str(exc))
        with connect() as con:
            con.execute('UPDATE accounts SET last_authenticated_at=? WHERE id=?', (now(),identifier))
            con.execute("UPDATE account_sync SET error='' WHERE account_id=?", (identifier,))
        provider = 'Elsevier' if account['login_method']=='elsevier' else 'ORCID'
        return {'ok':True, 'message':provider+' 已连接，可以添加论文并后台读取状态'}
    finally:
        SYNC_LOCK.release()


def manuscript_save(body, manuscript_id=None):
    with connect() as con:
        con.execute('BEGIN IMMEDIATE')
        old = None
        if manuscript_id:
            old = con.execute('SELECT * FROM manuscripts WHERE id=?', (manuscript_id,)).fetchone()
            if not old:
                raise ValueError('找不到该稿件')
            if 'record_version' in body and int(body['record_version']) != old['record_version']:
                raise ValueError('稿件已更新，请重新打开详情核对最新状态后再保存')
            # A partial edit (including the resubmission action) uses the current row.
            if 'title' not in body:
                body = {**dict(old), **body}
                body['number'] = body.get('number') or ''
        return save_manuscript_fields(con, body, manuscript_id, old)


def save_manuscript_fields(con, body, manuscript_id, old):
    account_id = text_field(body, 'account_id', True)
    legacy_title = text_field(body, 'title', limit=1000)
    title_en = text_field(body, 'title_en', limit=1000)
    title_zh = text_field(body, 'title_zh', limit=1000)
    bilingual = 'title_en' in body or 'title_zh' in body
    if not bilingual and legacy_title:
        if re.search(r'[\u3400-\u9fff]', legacy_title):
            title_zh = legacy_title
        else:
            title_en = legacy_title
    if not title_en and not title_zh:
        raise ValueError('请至少填写英文题目或中文题目')
    corresponding_author = text_field(body, 'corresponding_author', limit=250)
    first_author = text_field(body, 'first_author', limit=250)
    number = text_field(body, 'number', limit=100) or None
    status = text_field(body, 'status', True)
    if status not in STATUSES:
        raise ValueError('请选择有效状态')
    raw_status = text_field(body, 'raw_status', limit=250) or STATUSES[status]
    submitted = date_field(body, 'submitted_at')
    status_date = date_field(body, 'status_date')
    due_date = date_field(body, 'due_date')
    revision = text_field(body, 'round', limit=60) or '初投'
    notes = text_field(body, 'notes', limit=5000)
    stamp = now()
    if not con.execute('SELECT 1 FROM accounts WHERE id=?', (account_id,)).fetchone():
        raise ValueError('请先添加一个期刊账号')
    duplicate = con.execute('SELECT id FROM manuscripts WHERE account_id=? AND number=?',
                            (account_id, number)).fetchone()
    if duplicate and duplicate['id'] != manuscript_id:
        raise ValueError('此账号下已记录该稿件编号，请编辑已有稿件')
    identifier = manuscript_id or str(uuid4())
    refresh_needed = not old
    if old:
        if not bilingual:
            title_en = title_en or old['title_en']
            title_zh = title_zh or old['title_zh']
        corresponding_author = corresponding_author if 'corresponding_author' in body else old['corresponding_author']
        first_author = first_author if 'first_author' in body else old['first_author']
        submitted = submitted if 'submitted_at' in body else old['submitted_at']
        different_account = account_id != old['account_id']
        identity_changed = different_account or number != old['number'] or title_en != old['title_en']
        status_changed = status != old['status']
        refresh_needed = identity_changed or status_changed
        pending = old['pending_revision']
        if status_changed:
            pending = ''
            if raw_status == old['raw_status']:
                raw_status = STATUSES[status]
            if status_date == old['status_date']:
                status_date = ''
            if old['status'] == 'revision' and status == 'submitted':
                pending = json.dumps(dict(number=old['number'], decision_date=old['status_date'],
                                          submitted_on=datetime.now(PROFILE.zone()).date().isoformat()))
                if raw_status == STATUSES[status]:
                    raw_status = '已提交修回稿'
        edited = identity_changed or status_changed or raw_status != old['raw_status'] or (
            status_date != old['status_date'] or due_date != old['due_date'])
        source = 'manual' if edited else old['source']
        if different_account or (number and old['number'] and tracking.parts(number)[0] != tracking.parts(old['number'])[0]):
            con.execute("UPDATE manuscripts SET system_submitted_at='',round_dates='{}' WHERE id=?", (identifier,))
        con.execute('''UPDATE manuscripts SET account_id=?,title=?,number=?,status=?,raw_status=?,
                    submitted_at=?,status_date=?,due_date=?,round=?,notes=?,recorded_at=?,source=?,
                    title_en=?,title_zh=?,corresponding_author=?,first_author=?,pending_revision=?,
                    record_version=record_version+1, last_success=CASE WHEN ? THEN NULL ELSE last_success END,
                    read_error=CASE WHEN ? THEN '' ELSE read_error END,
                    date_warnings=CASE WHEN ? THEN 0 ELSE date_warnings END WHERE id=?''',
                    (account_id,title_zh or title_en,number,status,raw_status,submitted,status_date,
                     due_date,revision,notes,stamp if edited else old['recorded_at'],source,title_en,title_zh,
                     corresponding_author,first_author,pending,refresh_needed,refresh_needed,edited,identifier))
    else:
        con.execute('''INSERT INTO manuscripts
                    (id,account_id,title,number,status,raw_status,submitted_at,status_date,due_date,
                     round,notes,recorded_at,last_success,source,title_en,title_zh,corresponding_author,first_author)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (identifier,account_id,title_zh or title_en,number,status,raw_status,submitted,status_date,
                     due_date,revision,notes,stamp,None,'manual',title_en,title_zh,corresponding_author,first_author))
    if not old or old['status'] != status or old['raw_status'] != raw_status:
        con.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?)',
                    (str(uuid4()),identifier,stamp,old['status'] if old else None,status,raw_status,'manual'))
    return {'ok': True, 'id': identifier, 'message': '稿件已保存', 'refresh_needed': refresh_needed}


def tracked_matches(account_id, portal_rows):
    with connect() as con:
        tracked = con.execute('SELECT * FROM manuscripts WHERE account_id=?', (account_id,)).fetchall()
    return [tracking.match_paper(paper, portal_rows) for paper in tracked]


def save_observation(con, paper, data, stamp):
    pid = paper['id']
    fields = ('number', 'status', 'raw_status', 'system_submitted_at', 'status_date', 'due_date')
    edited = any(paper[k] != data[k] for k in fields)
    con.execute("""UPDATE manuscripts SET number=?,status=?,raw_status=?,system_submitted_at=?,
        status_date=?,due_date=?,round_dates=?,date_warnings=?,read_error='',pending_revision='',
        last_success=?,source='website',recorded_at=?,record_version=record_version+? WHERE id=?""",
        (*(data[k] for k in fields),data['round_dates'],data['date_warnings'],stamp,stamp,int(edited),pid))
    if data['changed']:
        event_id = str(uuid4())
        con.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?)',
                    (event_id,pid,stamp,paper['status'],data['status'],data['raw_status'],'website'))
        ATTENTION.changed(con, event_id, pid, stamp, status_label(paper['status'],paper['raw_status']),
                          paper['raw_status'])


def refresh_account(account, journal, tracked, interactive=False):
    account_id = account['id']
    attempted = now()
    account_error = ''
    observations = {}
    errors = {}
    messages = {'ambiguous': '存在同名稿件，请补充稿件编号',
                'older': '网站仅显示更早轮次，已保留当前稿件并继续跟踪',
                'not_found': '未找到已添加的论文，请核对完整英文题目和投稿账号'}
    try:
        rows = portal_sync.read_account(account, journal, tracked, DATA,
            **({'interactive':True} if interactive else {}))
        for paper in tracked:
            pid = paper['id']
            match = tracking.match_paper(paper, rows)
            if match['status'] != 'matched':
                errors[pid] = messages[match['status']]
                continue
            data = tracking.observation(paper, match, journal['platform'])
            if data is None:
                errors[pid] = '网站仍显示上轮决定，已保留修回记录并继续跟踪'
            else:
                observations[pid] = data
    except (portal_sync.PortalError, OSError, RuntimeError) as exc:
        account_error = str(exc) if isinstance(exc, portal_sync.PortalError) else '读取组件暂时不可用，请重试'
        errors = {p['id']: account_error for p in tracked}

    checked_ids, updated, warnings = set(), 0, 0
    with connect() as con:
        con.execute('BEGIN IMMEDIATE')
        stamp = now()
        current = con.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not current or any(current[k] != account[k] for k in ('username','login_method','session_generation')):
            return dict(checked_ids=set(), updated=0, warnings=0, error='账号已修改，请重新刷新')
        for paper in tracked:
            pid = paper['id']
            old = con.execute('SELECT * FROM manuscripts WHERE id=? AND account_id=?', (pid, account_id)).fetchone()
            if not old or old['record_version'] != paper['record_version']:
                errors[pid] = '读取期间稿件已修改，已保留修改内容'
                continue
            if pid not in errors:
                data = observations[pid]
                con.execute('SAVEPOINT observation')
                try:
                    save_observation(con, old, data, stamp)
                except sqlite3.IntegrityError:
                    con.execute('ROLLBACK TO observation')
                    errors[pid] = '稿件编号冲突，请核对是否重复添加了同一篇论文'
                finally:
                    con.execute('RELEASE observation')
                if pid not in errors:
                    checked_ids.add(pid)
                    updated += int(data['changed'])
                    warnings += data['date_warnings']
            if pid in errors:
                con.execute('UPDATE manuscripts SET read_error=?,date_warnings=0 WHERE id=?', (errors[pid],pid))
        con.execute("""INSERT INTO account_sync(account_id,last_attempt_at,last_success_at,error)
            VALUES(?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET
            last_attempt_at=excluded.last_attempt_at,
            last_success_at=COALESCE(excluded.last_success_at,account_sync.last_success_at),error=excluded.error""",
            (account_id,attempted,stamp if not errors else None,account_error))
    # No progress is published until the entire write transaction has committed.
    return dict(checked_ids=checked_ids, updated=updated, warnings=warnings,
                error='；'.join(dict.fromkeys(errors.values())))


def refresh(body, lock_held=False):
    global SYNC_PROGRESS
    started = monotonic()
    if not lock_held and not SYNC_LOCK.acquire(blocking=False):
        raise ValueError('已有检查正在进行，请稍候')
    try:
        identifier = text_field(body, 'manuscript_id')
        account_identifier = text_field(body, 'account_id')
        interactive = body.get('interactive') is True
        if interactive and not account_identifier:
            raise ValueError('请选择需要验证的账号')
        with connect() as con:
            papers = [dict(row) for row in con.execute('SELECT * FROM manuscripts')]
            accounts = {row['id']: dict(row) for row in con.execute('SELECT * FROM accounts')}
            journals = {row['id']: dict(row) for row in con.execute('SELECT * FROM journals')}
        supported_ids = {aid for aid,account in accounts.items()
                         if portal_sync.supported(journals[account['journal_id']]['login_url'],
                                                  account['login_method'],journals[account['journal_id']]['platform'])}
        eligible = [p for p in papers if p['status'] in REFRESH_STATUSES and p['account_id'] in supported_ids]
        failed_only = body.get('failed_only') is True
        selected = [p for p in eligible if (not identifier or p['id'] == identifier)
                    and (not account_identifier or p['account_id'] == account_identifier)
                    and (not failed_only or p['read_error'])]
        if not selected:
            return {'ok': True, 'checked': 0, 'updated': 0, 'issues': [],
                    'message': '当前没有需要刷新的进行中稿件' if papers else '请先添加要跟踪的论文'}
        if not identifier and not account_identifier and not failed_only:
            queue_journal_metrics()
        checked_ids, issues, updated, warnings = set(), [], 0, 0
        account_ids = list(dict.fromkeys(p['account_id'] for p in selected))
        selected_ids = [p['id'] for p in selected]
        completed_accounts = []
        def publish_progress():
            global SYNC_PROGRESS
            with SYNC_PROGRESS_LOCK:
                SYNC_PROGRESS = {'total':len(selected), 'checked':len(checked_ids),
                    'selected_ids':selected_ids, 'checked_ids':sorted(checked_ids),
                    'completed_accounts':list(completed_accounts), 'issues':list(issues)}
        publish_progress()
        # Profiles and credentials belong to individual accounts, including accounts
        # at the same journal. Publish each result as soon as it has been saved.
        with ThreadPoolExecutor(max_workers=min(len(account_ids), 6)) as pool:
            futures = {pool.submit(refresh_account, accounts[account_id],
                journals[accounts[account_id]['journal_id']],
                [p for p in selected if p['account_id'] == account_id], interactive):account_id
                for account_id in account_ids}
            for future in as_completed(futures):
                account_id = futures[future]
                try:
                    outcome = future.result()
                except sqlite3.Error:
                    outcome = dict(checked_ids=set(), updated=0, warnings=0, error='本账号保存未完成，请重试')
                warnings += outcome['warnings']
                checked_ids.update(outcome['checked_ids'])
                updated += outcome['updated']
                completed_accounts.append(account_id)
                if outcome['error']:
                    issues.append({'account_id': account_id, 'message': outcome['error']})
                publish_progress()
        issues.sort(key=lambda issue:account_ids.index(issue['account_id']))
        with connect() as con:
            # A decision received in this run may move a paper out of the refresh group.
            eligible_ids = {p['id'] for p in eligible}
            if checked_ids and checked_ids == eligible_ids and not issues:
                con.execute('UPDATE sync_state SET last_checked_at=? WHERE id=1', (now(),))
        message = f'已从期刊系统读取 {len(checked_ids)} 篇稿件'
        if issues:
            message = f'本轮 {len(selected)} 篇：已读取 {len(checked_ids)} 篇，{len(selected)-len(checked_ids)} 篇未完成'
            failed_account = accounts[issues[0]['account_id']]
            journal_label = journals[failed_account['journal_id']]['abbreviation']
            message += '。' + journal_label + '：' + issues[0]['message']
        if warnings:
            message += f'。{warnings} 项网站日期暂未识别，其他信息已同步'
        seconds = round(monotonic() - started, 1)
        message += f' · 耗时 {seconds:g} 秒'
        return {'ok': True, 'checked': len(checked_ids), 'updated': updated, 'issues': issues,
                'message': message, 'duration_seconds': seconds, 'date_warnings':warnings}
    finally:
        with SYNC_PROGRESS_LOCK:
            SYNC_PROGRESS = None
        if not lock_held:
            SYNC_LOCK.release()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ui_dir()), **kwargs)

    def log_message(self, format, *args):
        pass  # Do not log form payloads, account names or passwords.

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'")
        super().end_headers()

    def valid_host(self):
        return self.headers.get('Host') in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}

    def respond(self, code, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.valid_host():
            return self.respond(403, {'error': '请从本地地址打开看板'})
        path = urlsplit(self.path).path
        if path.startswith('/api/') and self.headers.get('X-Paperdesk-Token') != TOKEN:
            return self.respond(403, {'error': '请从 Paperdesk 应用内访问'})
        if path == '/api/notifications/pending':
            return self.respond(200, ATTENTION.desktop_pending())
        if path == '/api/refresh/progress':
            with SYNC_PROGRESS_LOCK:
                progress = SYNC_PROGRESS
            return self.respond(200, {'sync_progress': progress})
        if path == '/api/state':
            return self.respond(200, state())
        if path == '/api/background/image':
            image = APPEARANCE.image()
            if not image:
                return self.respond(404, {'error': '尚未设置背景图片'})
            data, content_type = image
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith('/api/'):
            return self.respond(404, {'error': '找不到该功能'})
        if path not in ('/', '/index.html', '/app.js', '/desktop.js', '/style.css', '/desktop.css', '/favicon.svg'):
            return self.respond(404, {'error': '找不到该页面'})
        super().do_GET()

    def do_POST(self):
        if not self.valid_host():
            return self.respond(403, {'error': '请从本地地址打开看板'})
        origin = self.headers.get('Origin')
        if origin and origin not in {f'http://127.0.0.1:{self.server.server_port}', f'http://localhost:{self.server.server_port}'}:
            return self.respond(403, {'error': '请从本地看板操作'})
        if self.headers.get('X-Paperdesk-Token') != TOKEN:
            return self.respond(403, {'error': '页面连接已更新，请重新载入网页'})
        try:
            length = int(self.headers.get('Content-Length', 0))
            path = urlsplit(self.path).path
            if path == '/api/background/image':
                if length < 1:
                    raise ValueError('请选择一张图片')
                result = APPEARANCE.upload(self.rfile.read(length),
                    unquote(self.headers.get('X-Paperdesk-Filename', '背景图片')))
                return self.respond(200, result)
            if length < 2 or length > (180 * 1024 * 1024 if path == '/api/backup/restore' else 32768):
                raise ValueError('请求内容格式有误')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError('请求内容格式有误')
            if path == '/api/profile':
                result = PROFILE.save(body)
                SCHEDULE.recalculate()
            elif path == '/api/backup/export':
                result = backup.export_backup(connect)
            elif path in ('/api/backup/restore', '/api/backup/legacy'):
                if not SYNC_LOCK.acquire(blocking=False):
                    raise ValueError('正在刷新，请等待完成后恢复数据')
                try:
                    with METRICS_QUEUE_LOCK:
                        if METRICS_RUNNING:
                            raise ValueError('正在查询期刊指标，请稍后恢复数据')
                        result = backup.restore_backup(body, connect, DATA, legacy=path.endswith('/legacy'))
                        initialize()
                        SCHEDULE.recalculate()
                finally:
                    SYNC_LOCK.release()
            elif path == '/api/shutdown':
                result = {'ok': True}
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif path == '/api/accounts/connect':
                result = connect_account(body)
            elif path == '/api/accounts':
                result = account_save(body)
            elif re.fullmatch(r'/api/(accounts|journals)/[^/]+/delete', path):
                _, _, group, identifier, _ = path.split('/')
                result = delete_records('account' if group == 'accounts' else 'journal', identifier)
            elif path.startswith('/api/accounts/'):
                result = account_save(body, path.rsplit('/', 1)[1])
            elif re.fullmatch(r'/api/journals/[^/]+', path):
                result = journal_save(body, path.rsplit('/', 1)[1])
            elif path == '/api/manuscripts':
                result = manuscript_save(body)
            elif path.startswith('/api/manuscripts/'):
                result = manuscript_save(body, path.rsplit('/', 1)[1])
            elif path == '/api/refresh':
                result = refresh(body)
            elif path == '/api/schedule':
                result = SCHEDULE.save(body)
            elif path == '/api/settings':
                preferences = ATTENTION.validate(body.get('notifications'))
                SCHEDULE.save(body)
                ATTENTION.save(preferences)
                result = {'ok': True, 'message': '设置已保存'}
            elif path == '/api/background':
                result = APPEARANCE.save(body)
            elif path == '/api/notifications/read':
                result = ATTENTION.read(body)
            elif path == '/api/notifications/claim':
                result = ATTENTION.claim_desktop(body)
            elif path == '/api/journal-metrics/refresh':
                journal_id = text_field(body, 'journal_id')
                queue_journal_metrics([journal_id] if journal_id else None, force=True)
                result = {'ok':True,'message':'正在查询期刊分区和影响因子'}
            else:
                return self.respond(404, {'error': '找不到该功能'})
            self.respond(200, result)
        except (ValueError, json.JSONDecodeError) as exc:
            self.respond(400, {'error': str(exc)})
        except sqlite3.IntegrityError:
            self.respond(400, {'error': '该记录已存在，请编辑已有记录'})
        except Exception:
            self.respond(500, {'error': '保存未完成，请重试。原有记录已保留。'})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    initialize()
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError:
        print(f'端口 {args.port} 已在使用。请先打开 http://127.0.0.1:{args.port} 查看。', flush=True)
        sys.exit(1)
    queue_journal_metrics()
    SCHEDULE.start()
    print(json.dumps({'type': 'ready', 'port': server.server_port}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SCHEDULE.stop.set()
        close_browsers()
        server.server_close()


if __name__ == '__main__':
    main()
