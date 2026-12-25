"""Read-only journal connectors used by the local dashboard."""
import json
import credential_store
from platform_runtime import node_path, browser_module, reader_path as runtime_reader_path, process_options
import re
from pathlib import Path
import shutil
import subprocess
from browser_runtime import read_with_browser, close_profile
from urllib.parse import urlsplit

class PortalError(Exception):
    pass


def is_scholarone(login_url):
    url = urlsplit(login_url)
    return (url.scheme == 'https' and not url.username and not url.password
            and bool(re.fullmatch(r'mc\d*\.manuscriptcentral\.com', url.netloc.casefold()))
            and bool(re.fullmatch(r'/[A-Za-z0-9][A-Za-z0-9_-]*/?', url.path)))


def is_editorial_manager(login_url):
    url = urlsplit(login_url)
    return (url.scheme == 'https' and not url.username and not url.password
            and url.netloc.casefold() == 'www.editorialmanager.com'
            and bool(re.fullmatch(r'/[A-Za-z0-9_-]+(?:/(?:default2?\.aspx|login\.asp))?/?', url.path, re.I)))


def is_papercept(login_url):
    url = urlsplit(login_url)
    return (url.scheme == 'https' and not url.username and not url.password
            and bool(re.fullmatch(r'[a-z0-9-]+\.(?:paperplaza\.net|papercept\.net)', url.netloc.casefold()))
            and bool(re.fullmatch(r'/journals/[A-Za-z0-9_-]+/scripts/login\.pl/?', url.path)))


def platform_name(login_url):
    for check, name in ((is_scholarone, 'ScholarOne'),
                        (is_editorial_manager, 'Editorial Manager'), (is_papercept, 'PaperCept')):
        if check(login_url):
            return name
    return ''


def is_ojs34(login_url):
    url = urlsplit(login_url)
    return (url.scheme == 'https' and bool(url.hostname) and not url.username and not url.password
            and bool(re.fullmatch(r'/index\.php/[A-Za-z0-9_-]+(?:/(?:login(?:/signIn)?|submissions))?/?', url.path)))


def supported(login_url, login_method='password', platform=''):
    if is_editorial_manager(login_url):
        return login_method in ('password', 'orcid', 'elsevier')
    if platform == 'Open Journal Systems 3.4':
        return login_method == 'password' and is_ojs34(login_url)
    return login_method == 'password' and (is_scholarone(login_url) or is_papercept(login_url))


def read_account(account, journal, tracked, data_dir, interactive=False, connect_only=False):
    login_method = account.get('login_method', 'password')
    if not supported(journal['login_url'], login_method, journal.get('platform', '')):
        raise PortalError('这个期刊的自动读取尚未接入')
    orcid = login_method == 'orcid'
    elsevier = login_method == 'elsevier'
    sso = orcid or elsevier
    provider = 'Elsevier' if elsevier else 'ORCID'
    firefox_scholarone = is_scholarone(journal['login_url'])
    papercept = is_papercept(journal['login_url'])
    ojs = journal.get('platform') == 'Open Journal Systems 3.4'
    if not sso and not account['has_password']:
        raise PortalError('请先为此账号保存登录密码')
    node = node_path()
    module = browser_module()
    if not module.is_file():
        raise PortalError('期刊读取组件缺失，请重新安装 Paperdesk')
    password = ''
    if account['has_password']:
        try:
            password = credential_store.get(account['id'])
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            raise PortalError(str(exc)) from None
    profile_name = account['id']
    if sso:
        profile_name += '-' + login_method + '-firefox'
        if account.get('session_generation'):
            profile_name += '-' + account['session_generation']
    elif firefox_scholarone or papercept:
        profile_name += '-firefox'
    payload = {
        'login_url': journal['login_url'], 'username': account['username'],
        'password': password, 'tracked': [
            {'number':p['number'], 'title_en':p['title_en'],
             'resubmitted':bool(p.get('pending_revision')),
             'need_initial':not p.get('system_submitted_at') or p.get('round_dates') == '{}'} for p in tracked],
        'browser_module': str(module),
        'profile_dir': str(data_dir / 'browser-profiles' / profile_name),
        'interactive': interactive, 'connect_only': connect_only, 'login_method': login_method,
        'browser_engine': 'firefox' if firefox_scholarone or papercept or sso else 'chromium'
    }
    password = ''
    reader = ('ojs_reader.mjs' if ojs else 'papercept_reader.mjs' if papercept else 'elsevier_reader.mjs' if elsevier
              else 'cep_reader.mjs' if orcid else 'editorial_manager_reader.mjs'
              if is_editorial_manager(journal['login_url']) else 'scis_reader.mjs')
    reader_path = runtime_reader_path(reader)
    recoverable = {'login_incomplete', 'elsevier_login_incomplete', 'orcid_login_incomplete',
                   'read_incomplete', 'site_unavailable', 'verification_pending'}
    attempts = 1 if interactive else 2
    try:
        for attempt in range(attempts):
            try:
                if not interactive and not sso:
                    result = read_with_browser(node, reader_path, payload, 180)
                else:
                    close_profile(payload['profile_dir'])
                    result = subprocess.run([node, str(reader_path)], input=json.dumps(payload),
                        text=True, encoding='utf-8', capture_output=True,
                        timeout=360 if interactive else 180, **process_options())
                outcome = json.loads(result.stdout)
            except (RuntimeError, subprocess.TimeoutExpired, ValueError, TypeError) as exc:
                if attempt + 1 < attempts:
                    close_profile(payload['profile_dir'])
                    continue
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise PortalError('期刊网站响应超时，已自动重试；下次自动检查将继续') from None
                raise PortalError('浏览器读取未完成，已尝试重新启动；下次自动检查将继续') from None
            if outcome.get('ok') or outcome.get('code') not in recoverable or attempt + 1 == attempts:
                break
            # A new process reopens the same account profile and logs in with its
            # saved credential, just as opening verification used to do manually.
            close_profile(payload['profile_dir'])
    finally:
        payload['password'] = ''
        # A finished read must not leave its page/process behind for the next run.
        # The profile and system-protected credential remain available for login.
        close_profile(payload['profile_dir'])
    if not outcome.get('ok'):
        messages = {
            'verification_required':'网站要求人工验证，请点击“打开验证窗口”完成验证，现有记录已保留',
            'verification_pending':'网站验证暂未通过，已自动尝试恢复；后续刷新会继续重试，现有记录已保留',
            'login_incomplete':'期刊登录未完成，请核对账号密码，或点击“打开验证窗口”处理网站验证',
            'credentials_rejected':'期刊网站提示账号或密码不正确，请在账号管理中修改后重试',
            'account_unavailable':'期刊网站提示账号暂不可用，请打开投稿网站查看账号提示',
            'browser_unavailable':'未能启动投稿读取组件，请检查应用中的浏览器组件是否完整',
            'site_unavailable':'投稿网站暂时无法连接，请稍后重试；现有记录已保留',
            'papercept_action_required':'PaperCept 需要在网站中完成账号确认，请点击“打开验证窗口”处理',
            'sso_login_required':f'请先为这个 {provider} 账号保存密码，或点击“打开验证窗口”完成登录',
            'elsevier_login_incomplete':'Elsevier 登录未完成，请核对账号密码；如需验证码，可点击“打开验证窗口”',
            'elsevier_credentials_rejected':'Elsevier 提示账号或密码不正确，请在账号管理中修改后重试',
            'elsevier_action_required':'Elsevier 需要邮箱验证或确认期刊账号关联，请点击“打开验证窗口”处理',
            'elsevier_login_unavailable':'该投稿入口未提供 Elsevier 登录，请核对期刊入口与登录方式',
            'orcid_login_incomplete':'ORCID 登录未完成，请核对账号密码；如需人工验证，可点击“打开验证窗口”',
            'orcid_authorization_required':'ORCID 需要确认授权或完成账号关联，请点击“打开验证窗口”处理',
            'orcid_login_unavailable':'该投稿入口未提供 ORCID 登录，请核对期刊入口与登录方式',
            'read_incomplete':'期刊页面读取未完成，现有记录已保留',
            'unrecognized_table':'期刊稿件列表格式需要适配，现有记录已保留',
            'unsupported_journal':'这个期刊的自动读取尚未接入'
        }
        raise PortalError(messages.get(outcome.get('code'), '期刊页面读取未完成'))
    return outcome['rows']


def is_reject_resubmit(raw):
    value = ' '.join(raw.casefold().split())
    return value == '拒稿重投' or bool(re.search(
        r'\breject(?:ed)?\s*(?:and|&|/)\s*resubmit\b|'
        r'\breject(?:ed)?\s+with\s+(?:the\s+)?possibility\s+'
        r'(?:(?:for|of)\s+resubmission|to\s+resubmit)\b', value))


def is_revision_submitted(raw):
    value = ' '.join(raw.casefold().split())
    return bool(re.match(
        r'^(?:revised (?:manuscript|submission|paper)|revision|revisions)'
        r' (?:has been |have been |was )?(?:re)?submitted\b', value))


def editor_stage(raw):
    value = ' '.join(raw.casefold().split())
    if re.search(r'\b(?:reviewers?|referees?|invitations?)\b', value):
        for pattern, label in (
                (r'\b(?:declin|reject)\w*', '审稿邀请被拒'),
                (r'\bawaiting\b.*\baccept\w*', '等待接受审稿邀请'),
                (r'\baccepted\b', '审稿邀请已接受'),
                (r'\binvited\b', '已邀请审稿人'),
                (r'\b(?:accept|invit|select|assign)\w*', '审稿人遴选中')):
            if re.search(pattern, value):
                return label
    if re.search(r'\b(?:revisions?|revised (?:manuscript|paper)) (?:is |are )?(?:being processed|in process|processing|received)\b', value):
        return '修回稿处理中'
    return ''


def normalize_status(raw, platform=''):
    value = ' '.join(raw.casefold().split())
    if platform == 'Open Journal Systems 3.4':
        if value in ('copyediting', 'production', 'published', 'scheduled'):
            return 'accepted'
        if 'must be resubmitted' in value or value == 'resubmit for review':
            return 'revision'
        if 'has been resubmitted' in value:
            return 'review'
        if 'revisions have been submitted' in value and 'decision' in value:
            return 'decision'
    if is_reject_resubmit(raw):
        return 'revision'
    if value in ('review','in review process') or re.search(r'\b(?:under (?:peer )?review|awaiting (?:reviewer scores|referee reports))\b', value):
        return 'review'
    if is_revision_submitted(raw):
        return 'submitted'
    if editor_stage(value):
        return 'editor'
    # Only affirmative decision phrases can stop tracking a manuscript.
    decision = re.sub(r'^(?:(?:(?:final |editorial )?decision|completed)\s*[:\-–—]\s*|'
                      r'(?:manuscript|paper|submission) (?:has been |is |was )?)', '', value)
    if re.match(r'^(?:reject(?:ed|ion)?|decline[ds]?|desk reject(?:ed)?)\b', decision):
        return 'rejected'
    if re.match(r'^(?:(?:formal )?accept(?:ed|ance)?|provisionally accepted)\b', decision):
        return 'accepted'
    if re.match(r'^(?:withdrawn|withdrawal (?:confirmed|completed))\b', decision):
        return 'withdrawn'
    if re.search(r'\b(?:(?:major|minor) revisions?|revise|revisions? (?:requested|required|needed|due)|'
                 r'(?:needing|needs|awaiting|incomplete) revisions?|being revised|request for revision)\b', value) or value in ('revision','revisions'):
        return 'revision'
    if 'decision' in value or 'recommendation' in value or 'required reviews completed' in value:
        return 'decision'
    if 'awaiting' in value or 'editor' in value or 'assigned' in value or value == 'in eic office':
        return 'editor'
    if 'submitted' in value or value in ('submission','manuscript received'):
        return 'submitted'
    return 'unknown'


def submission_date(value):
    from datetime import date
    import unicodedata
    if not value:
        return ''
    value = unicodedata.normalize('NFKC', value).strip()
    if value.casefold() in ('', '-', '--', 'n/a'):
        return ''
    # Portal dates may include a clock time, nonbreaking spaces or a month name.
    value = re.split(r'[T\s]+\d{1,2}:\d{2}', value, maxsplit=1)[0]
    value = re.sub(r'[年/月日.,\-]+', ' ', value).strip()
    parts = value.split()
    months = {}
    for index, name in enumerate(('january', 'february', 'march', 'april', 'may', 'june',
                                  'july', 'august', 'september', 'october', 'november', 'december'), 1):
        months[name] = months[name[:3]] = index
    months['sept'] = 9
    try:
        first, second, third = parts
        if len(first) == 4 and first.isdigit():
            year, month, day = int(first), int(second), int(third)
        elif second.casefold() in months:
            day, month, year = int(first), months[second.casefold()], int(third)
        elif first.casefold() in months:
            month, day, year = months[first.casefold()], int(second), int(third)
        else:
            first, second, year = int(first), int(second), int(third)
            # A numeric day/month order is usable only when it is unambiguous.
            if first > 12 or first == second:
                day, month = first, second
            elif second > 12:
                month, day = first, second
            else:
                raise ValueError('ambiguous date')
        if year < 1000:
            raise ValueError('year must have four digits')
        return date(year, month, day).isoformat()
    except (ValueError, KeyError):
        raise PortalError('网站日期格式暂未识别') from None


# Dates explicitly shown beside a decision or revision deadline in portal text.
_PORTAL_DATE = r'(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[- /][A-Za-z]{3,9}[- ,/]+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})'
_DEADLINE_LABEL = r'(?:revision\s+(?:due(?:\s+date)?|deadline)|due(?:\s+(?:on|by|date))?|deadline|return\s+by|返修截止(?:日期)?)'


def status_metadata(raw):
    value = ' '.join((raw or '').split())
    due = re.search(_DEADLINE_LABEL + r'\s*[:：]?\s*(' + _PORTAL_DATE + ')', value, re.I)
    decision = re.search(r'\((' + _PORTAL_DATE + r')\)', re.split(_DEADLINE_LABEL, value, maxsplit=1, flags=re.I)[0])
    if not decision:
        decision = re.search(r'(?:status date|decision date|date of decision)\s*[:：]\s*(' + _PORTAL_DATE + ')', value, re.I)
    result = {'status_date': '', 'due_date': ''}
    for key, match in (('status_date', decision), ('due_date', due)):
        if match:
            try:
                result[key] = submission_date(match.group(1))
            except PortalError:
                pass
    return result


def status_identity(status, raw):
    # Deadline extensions and revision-action hints do not start a new status.
    value = (raw or '').split('·', 1)[0]
    value = re.split(_DEADLINE_LABEL, value, maxsplit=1, flags=re.I)[0]
    value = re.sub(r'\(' + _PORTAL_DATE + r'\)', '', value)
    return status, ' '.join(value.casefold().split())
