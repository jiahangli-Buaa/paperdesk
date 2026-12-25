"""Match author submissions, preserve each round and reconcile older observations."""
import json
import re
import unicodedata

import portal_sync


def key(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').split()).casefold()


def parts(number):
    number = key(number)
    suffix = re.search(r'(?:\.r|(?<=\d)r)(\d+)$', number)
    return (number[:suffix.start()], int(suffix[1])) if suffix else (number, 0)


def match_paper(paper, rows):
    number = paper['number']
    base, current = parts(number)
    title = key(paper['title_en'])
    if number:
        candidates = [r for r in rows if parts(r.get('number'))[0] == base]
    else:
        candidates = [r for r in rows if title and key(r.get('title_en') or r.get('title')) == title]
    result = dict(manuscript_id=paper['id'], matched_by='number' if number else 'title', match=None)
    if not candidates:
        return dict(result, status='not_found')
    if len({parts(r.get('number'))[0] for r in candidates}) != 1:
        return dict(result, status='ambiguous')
    highest = max(parts(r.get('number'))[1] for r in candidates)
    if highest < current:
        return dict(result, status='older')
    latest = [r for r in candidates if parts(r.get('number'))[1] == highest]
    exact = [r for r in latest if number and key(r.get('number')) == key(number)]
    if len(exact or latest) != 1:
        return dict(result, status='ambiguous')
    return dict(result, status='matched', match=(exact or latest)[0], series=candidates)


def observation(paper, match, platform):
    """Separate first submission and revision dates. EM labels the original date explicitly."""
    row = match['match']
    raw = row['raw_status']
    status = portal_sync.normalize_status(raw, platform)
    warnings = 0

    def parse(value):
        nonlocal warnings
        try:
            return portal_sync.submission_date(value)
        except portal_sync.PortalError:
            warnings += 1
            return ''

    metadata = portal_sync.status_metadata(raw)
    status_date = parse(row.get('status_date') or metadata['status_date'])
    due = parse(row.get('due_date') or metadata['due_date'])
    number = row.get('number') or None
    dates = json.loads(paper['round_dates'])
    previous = json.loads(paper['pending_revision']) if paper['pending_revision'] else None
    same_round = previous and (parts(number) == parts(previous['number']) or
                               (not previous['number'] and not parts(number)[1]))
    if status in ('revision','rejected'):
        if same_round and (not status_date or status_date <= previous['decision_date']
                           or status_date < previous['submitted_on']):
            return None
        # Some portals reuse the number even after the revision has entered review.
        prior_decision = dates.get(number or '', {}).get('decision_date')
        if prior_decision and status_date and status_date <= prior_decision:
            return None
    initial = paper['system_submitted_at']
    if number and '' in dates:
        dates.setdefault(number, dates.pop(''))
    for item in match['series']:
        label = item.get('number') or ''
        revision = parts(label)[1]
        stamp = parse(item.get('submitted_at'))
        original = not revision or (platform == 'Editorial Manager' and item.get('submission_scope') != 'round')
        entry = dates.setdefault(label, {})
        reused = same_round or 'resubmitted_at' in entry or 'decision_date' in entry
        if stamp and original and (not initial or stamp < initial or (not revision and not reused)):
            initial = stamp
        if stamp and reused and not revision and initial and stamp > initial:
            entry['resubmitted_at'] = stamp
        elif stamp and (not revision or not original):
            entry['submitted_at'] = stamp
        if item is row:
            decision_date = status_date
            stage = status
        else:
            text = item.get('raw_status', '')
            stage = portal_sync.normalize_status(text, platform)
            decision_date = parse(item.get('status_date') or portal_sync.status_metadata(text)['status_date'])
        if stage in ('revision', 'accepted', 'rejected') and decision_date:
            entry['decision_date'] = decision_date
    changed = (portal_sync.status_identity(paper['status'], paper['raw_status']) !=
               portal_sync.status_identity(status, raw) or parts(number)[1] > parts(paper['number'])[1])
    status_date = status_date or ('' if changed else paper['status_date'])
    deadline = paper['due_date']
    if status == 'revision':
        deadline = due or ('' if changed else deadline)
    return dict(number=number, raw_status=raw, status=status, status_date=status_date,
                due_date=deadline, system_submitted_at=initial, date_warnings=warnings,
                round_dates=json.dumps(dates, ensure_ascii=False), changed=changed)


def recover_resubmissions(con):
    """In 1.2 the edit form kept the previous decision text when marked submitted."""
    papers = con.execute("""SELECT id,number,raw_status,status_date FROM manuscripts
        WHERE source='manual' AND status='submitted'""").fetchall()
    for paper in papers:
        if portal_sync.normalize_status(paper['raw_status']) != 'revision':
            continue
        last = con.execute("""SELECT * FROM events WHERE manuscript_id=?
            ORDER BY happened_at DESC,rowid DESC LIMIT 1""", (paper['id'],)).fetchone()
        if not last or last['old_status'] != 'revision' or last['new_status'] != 'submitted':
            continue
        pending = dict(number=paper['number'], decision_date=paper['status_date'],
                       submitted_on=last['happened_at'][:10])
        con.execute("""UPDATE manuscripts SET pending_revision=?,status_date='',raw_status='已提交修回稿'
            WHERE id=?""", (json.dumps(pending),paper['id']))


def repair_classifications(con, status_label):
    """Reclassify only affected website observations. Do not generate a new event."""
    journals = dict(con.execute('SELECT a.id,j.platform FROM accounts a JOIN journals j ON j.id=a.journal_id'))
    papers = con.execute('SELECT id,account_id,status,raw_status,source FROM manuscripts').fetchall()
    platforms = {p['id']: journals.get(p['account_id'], '') for p in papers}

    def corrected(status, raw, source, pid):
        if status == 'rejected' and portal_sync.is_reject_resubmit(raw):
            return 'revision'
        if source == 'website' and status in ('accepted','rejected','withdrawn','revision','unknown'):
            updated = portal_sync.normalize_status(raw, platforms[pid])
            if updated in ('review', 'editor', 'submitted', 'decision'):
                return updated
        return status

    for p in papers:
        status = corrected(p['status'], p['raw_status'], p['source'], p['id'])
        if status != p['status']:
            con.execute('UPDATE manuscripts SET status=? WHERE id=?', (status,p['id']))
    previous = {}
    has_notices = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notifications'").fetchone()
    for event in con.execute('SELECT * FROM events ORDER BY manuscript_id,happened_at,rowid').fetchall():
        pid = event['manuscript_id']
        new = corrected(event['new_status'], event['raw_status'], event['source'], pid)
        old, old_raw = previous.pop(pid, (event['old_status'], ''))
        if new != event['new_status']:
            previous[pid] = (new,event['raw_status'])
        if new != event['new_status'] or old != event['old_status']:
            con.execute('UPDATE events SET old_status=?,new_status=? WHERE id=?', (old,new,event['id']))
            if has_notices and old != event['old_status']:
                con.execute('UPDATE notifications SET old_label=? WHERE event_id=?',
                            (status_label(old,old_raw),event['id']))
