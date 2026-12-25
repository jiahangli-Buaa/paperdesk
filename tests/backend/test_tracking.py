"""Revision tracking, write races and partial refreshes on a temporary database."""
from datetime import datetime
import unittest
from unittest.mock import patch

import test_records


def row(number, raw='Under Review', submitted='2026-01-15', **fields):
    return dict(number=number, raw_status=raw, submitted_at=submitted, title_en='Example Title', **fields)


class TrackingTest(unittest.TestCase):
    tearDown = test_records.RecordsTest.tearDown
    account = test_records.RecordsTest.account

    def setUp(self):
        test_records.RecordsTest.setUp(self)
        self.aid = self.account('example')
        self.server = self.app

    def add(self, number, title='Example Title', **fields):
        return self.server.manuscript_save(dict(account_id=self.aid, number=number, title_en=title,
                                                status='submitted', **fields))['id']

    def check(self, rows, **options):
        with patch.object(self.server.portal_sync, 'read_account', return_value=rows) as read:
            result = self.server.refresh(options)
        self.tracked = [p['id'] for p in read.call_args.args[2]] if read.called else []
        return result

    def current(self):
        return self.server.state()['manuscripts'][0]

    def test_revision_dates_and_old_decisions(self):
        self.add('MS-100')
        self.check([row('MS-100')])
        self.check([row('MS-100.R1', submitted='2026-03-15')])
        paper = self.current()
        self.assertEqual(paper['system_submitted_at'], '2026-01-15')
        self.assertEqual(paper['round_dates']['MS-100.R1']['submitted_at'], '2026-03-15')
        result = self.check([row('MS-100', 'Major Revision (10-Feb-2026)')])
        self.assertEqual(result['checked'], 0)
        self.assertEqual(self.current(), paper)
        self.assertEqual(self.check([row('MS-100.R1','Accept (10-Apr-2026)', '2026-03-15')])['checked'], 1)
        self.assertEqual(self.current()['round_dates']['MS-100.R1']['decision_date'], '2026-04-10')
        self.assertEqual(self.current()['status'], 'accepted')

    def test_revision_only_dates_do_not_invent_initial_date(self):
        self.add('MS-140.R2')
        self.check([row('MS-140.R2')])
        self.assertEqual(self.current()['system_submitted_at'], '')
        self.assertEqual(self.current()['round_dates']['MS-140.R2']['submitted_at'], '2026-01-15')

    def test_resubmission_rejects_repeated_decision_until_confirmed(self):
        pid = self.add('MS-150')
        rows = [row('MS-150','Major Revision (10-Feb-2026) · Due on: 10-Mar-2026')]
        self.check(rows)
        self.server.manuscript_save(dict(status='submitted',record_version=self.current()['record_version']),pid)
        self.server.initialize()
        self.assertEqual(self.check(rows)['checked'], 0)
        p = self.current()
        self.assertTrue(p['pending_revision'])
        self.assertEqual((p['status'],p['status_date'],p['due_date']), ('submitted','','2026-03-10'))
        self.assertFalse(p['deadline_alerts'])
        self.assertEqual(self.check(rows+[row('MS-150.R1','Revision Submitted (01-Mar-2026)','2026-03-01')])['checked'],1)
        self.assertFalse(self.current()['pending_revision'])
        self.assertEqual(self.current()['number'],'MS-150.R1')
        self.assertEqual(self.current()['system_submitted_at'],'2026-01-15')

    def test_corrects_website_decisions_and_preserves_manual_classifications(self):
        labels = {'Awaiting Reviewer Acceptance':'editor', 'Reviewer Declined':'editor',
                  'Reviewers Invited':'editor', 'Revision Being Processed':'editor',
                  'Revised Manuscript Submitted · 1 file':'submitted', 'Revision Submitted (07-May-2026)':'submitted',
                  'Reject and Resubmit':'revision','Awaiting AE Recommendation':'decision',
                  'Awaiting Reviewer Scores':'review', 'Accepted for Publication':'accepted',
                  'Completed - Reject':'rejected', 'Completed - Accept':'accepted',
                  'Formal Accept (31-Jul-2026)':'accepted', 'In review process':'review',
                  'In EIC office':'editor', 'Manuscript Received':'submitted',
                  'Reject (21-Nov-2026)':'rejected', 'Withdrawn':'withdrawn'}
        for text, expected in labels.items():
            with self.subTest(raw=text):
                self.assertEqual(self.server.portal_sync.normalize_status(text), expected)
        pid = self.add('MS-200',raw_status='Awaiting Reviewer Acceptance')
        with self.server.connect() as con:
            con.execute("UPDATE manuscripts SET source='website',status='accepted'")
            con.execute("UPDATE events SET source='website',new_status='accepted'")
        self.server.manuscript_save(dict(account_id=self.aid,number='MS-201',title_en='Manual',
                                         status='accepted',raw_status='Reviewer Declined'))
        old = self.current()['recorded_at']
        self.server.initialize()
        state = self.server.state()
        self.assertEqual(state['manuscripts'][0]['recorded_at'],old)
        self.assertEqual(state['manuscripts'][1]['status'],'accepted')
        self.assertEqual(state['events'][0]['new_status'],'editor')
        self.assertEqual(len(state['events']),2)
        self.assertEqual(self.check([row('MS-200')])['checked'],1)
        self.assertEqual(self.tracked,[pid])

    def test_number_collision_commits_only_successes_and_keeps_events_atomic(self):
        first = self.add('MS-100')
        conflict = self.add('MS-200')
        latest = self.add('MS-200.R1')
        result = self.check([row('MS-100'),row('MS-200.R1')])
        state = self.server.state()
        saved = [p['id'] for p in state['manuscripts'] if p['last_success']]
        self.assertEqual(saved,[first,latest])
        self.assertEqual((result['checked'],result['updated']),(2,2))
        self.assertEqual(len(state['notifications']),2)
        self.assertEqual(len(state['events']),5)
        self.assertIn('冲突',state['manuscript_sync'][conflict]['error'])
        self.assertIsNone(state['last_checked_at'])

    def test_partial_retry_keeps_other_errors_and_warnings_separate(self):
        first = self.add('MS-160')
        second = self.add('MS-170')
        result = self.check([row('MS-160',submitted='02/03/2026')])
        sync = self.server.state()['manuscript_sync']
        self.assertEqual((result['checked'],result['date_warnings']), (1,1))
        self.assertEqual(sync[first],dict(error='',date_warnings=1))
        self.assertTrue(sync[second]['error'])
        self.check([row('MS-160')],manuscript_id=first)
        self.assertTrue(self.server.state()['manuscript_sync'][second]['error'])
        self.assertEqual(self.check([row('MS-170')],failed_only=True)['checked'],1)
        self.assertEqual(self.tracked,[second])
        self.assertTrue(self.server.state()['last_checked_at'])
        self.assertEqual(self.check([],failed_only=True)['checked'],0)
        self.assertEqual(self.tracked,[])

    def test_old_form_cannot_overwrite_new_deadline(self):
        pid = self.add('MS-180')
        old = self.current()
        self.check([row('MS-180','Major Revision (20-Nov-2026) · Due on: 21-Dec-2026')])
        with self.assertRaisesRegex(ValueError,'已更新'):
            self.server.manuscript_save(dict(old,notes='Edited earlier'),pid)
        self.assertEqual(self.current()['due_date'],'2026-12-21')
        result = self.server.manuscript_save(dict(notes='Updated note'),pid)
        self.assertFalse(result['refresh_needed'])
        self.assertEqual(self.current()['source'],'website')

    def test_edit_during_refresh_is_preserved(self):
        pid = self.add('MS-190')
        def edit(*args):
            self.server.manuscript_save(dict(status='withdrawn',notes='local note'),pid)
            return [row('MS-190')]
        with patch.object(self.server.portal_sync,'read_account',side_effect=edit):
            result = self.server.refresh({})
        self.assertEqual(result['checked'],0)
        self.assertEqual(self.current()['status'],'withdrawn')
        self.assertEqual(self.current()['notes'],'local note')
        self.assertFalse(self.server.state()['notifications'])

    def test_manual_only_accounts_are_excluded(self):
        pid = self.add('MS-210')
        other = self.server.account_save(dict(username='offline',platform='其他',journal_name='Other',
                                              login_url='https://example.invalid/journal'))['id']
        self.server.manuscript_save(dict(account_id=other,title_en='Manually tracked',status='submitted'))
        result = self.check([row('MS-210')])
        self.assertEqual(self.tracked,[pid])
        self.assertEqual(result['issues'],[])
        self.assertTrue(self.server.state()['last_checked_at'])

    def test_status_days_follow_user_timezone(self):
        self.server.PROFILE.save(dict(name='Author',timezone='America/New_York',aliases=[]))
        self.server.ATTENTION.clock=lambda:datetime(2026,12,21,8,30,tzinfo=self.server.PROFILE.zone())
        with patch.object(self.server,'now',return_value='2026-12-20T20:30:00-05:00'):
            self.add('MS-300')
        self.assertEqual(self.current()['status_days'],1)

    def test_background_reminders_independent_of_dashboard(self):
        self.server.ATTENTION.clock=lambda:datetime.fromisoformat('2026-09-20T20:30:00+08:00')
        self.add('MS-101')
        self.check([row('MS-101','Major Revision (14-Sep-2026) · Due on: 21-Sep-2026')])
        self.assertFalse(self.server.ATTENTION.desktop_pending()['notifications'])
        self.server.ATTENTION.save(dict(status_desktop=True,deadline_desktop=True,deadline_reminders=True))
        messages=self.server.ATTENTION.desktop_pending()['notifications']
        self.assertCountEqual([m['kind'] for m in messages],['status','deadline'])
        self.assertTrue(all(m['title_en']=='Example Title' for m in messages))
        self.server.ATTENTION.claim_desktop({'ids':[m['id'] for m in messages]})
        self.assertFalse(self.server.ATTENTION.desktop_pending()['notifications'])
        self.assertEqual(len(self.server.state()['notifications']),2)

    def test_same_number_resubmission_keeps_initial_date_and_ignores_repeat(self):
        pid=self.add('MS-921')
        original=row('MS-921','Major Revision (10-Feb-2026)')
        self.check([original])
        self.server.manuscript_save(dict(status='submitted'),pid)
        self.check([row('MS-921','Revision Submitted','2026-03-01')])
        self.assertEqual(self.current()['system_submitted_at'],'2026-01-15')
        self.assertEqual(self.current()['round_dates']['MS-921']['resubmitted_at'],'2026-03-01')
        self.assertEqual(self.check([original])['checked'],0)
        self.assertEqual(self.current()['status'],'submitted')
