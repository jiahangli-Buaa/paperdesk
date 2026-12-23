import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import call, patch
import browser_runtime
import test_records
from refresh_schedule import BEIJING


class SyncRecoveryTests(unittest.TestCase):
    setUp = test_records.RecordsTest.setUp
    tearDown = test_records.RecordsTest.tearDown
    account = test_records.RecordsTest.account
    paper = test_records.RecordsTest.paper

    def test_login_failure_reopens_only_its_account_and_reuses_saved_credential(self):
        aid = self.account('recover-fixture')
        state = self.app.state()
        state['accounts'][0]['has_password'] = 1
        account, journal = state['accounts'][0], state['journals'][0]
        requests = []
        def read(node, reader, payload, timeout):
            requests.append(dict(payload))
            outcome = {'ok': False, 'code': 'login_incomplete'} if len(requests) == 1 else {'ok': True, 'rows': []}
            return SimpleNamespace(stdout=json.dumps(outcome))
        with patch.object(self.app.portal_sync.credential_store, 'get', return_value='fixture-secret'), \
                patch.object(self.app.portal_sync, 'read_with_browser', side_effect=read), \
                patch.object(self.app.portal_sync, 'close_profile') as close:
            self.assertEqual(self.app.portal_sync.read_account(account,journal,[],self.app.DATA), [])
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]['profile_dir'], requests[1]['profile_dir'])
        self.assertTrue(all(r['password'] == 'fixture-secret' and not r['interactive'] for r in requests))
        self.assertEqual(close.call_args_list,[call(requests[0]['profile_dir'])]*2)
        self.assertIn(aid, requests[0]['profile_dir'])

    def test_explicit_verification_and_rejected_credentials_do_not_retry(self):
        self.account('needs-user-fixture')
        state = self.app.state()
        state['accounts'][0]['has_password'] = 1
        for code in ('verification_required', 'credentials_rejected'):
            with self.subTest(code=code), \
                    patch.object(self.app.portal_sync.credential_store, 'get', return_value='fixture-secret'), \
                    patch.object(self.app.portal_sync, 'read_with_browser', return_value=SimpleNamespace(stdout=json.dumps({'ok':False,'code':code}))) as read, \
                    patch.object(self.app.portal_sync, 'close_profile') as close:
                with self.assertRaises(self.app.portal_sync.PortalError):
                    self.app.portal_sync.read_account(state['accounts'][0],state['journals'][0],[],self.app.DATA)
                read.assert_called_once()
                close.assert_called_once()

    def test_timeout_has_one_recovery_attempt_and_then_returns(self):
        self.account('timeout-fixture')
        state = self.app.state()
        state['accounts'][0]['has_password'] = 1
        with patch.object(self.app.portal_sync.credential_store, 'get', return_value='fixture-secret'), \
                patch.object(self.app.portal_sync, 'read_with_browser', side_effect=subprocess.TimeoutExpired('fixture',180)) as read, \
                patch.object(self.app.portal_sync, 'close_profile') as close:
            with self.assertRaisesRegex(self.app.portal_sync.PortalError, '已自动重试'):
                self.app.portal_sync.read_account(state['accounts'][0],state['journals'][0],[],self.app.DATA)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(close.call_count,2)

    def test_each_completed_read_exits_its_process_and_next_read_starts_fresh(self):
        self.account('fresh-process-fixture')
        state=self.app.state();account=state['accounts'][0];account['has_password']=1
        reader=self.app.DATA/'process_reader.py'
        reader.write_text('import json,os,sys\nfor line in sys.stdin:\n request=json.loads(line)\n print(json.dumps({"ok":True,"rows":[{"pid":os.getpid(),"authenticated":bool(request["password"])}]}),flush=True)\n')
        with patch.object(self.app.portal_sync.credential_store,'get',return_value='fixture-secret'), \
                patch.object(self.app.portal_sync,'node_path',return_value=sys.executable), \
                patch.object(self.app.portal_sync,'browser_module',return_value=reader), \
                patch.object(self.app.portal_sync,'runtime_reader_path',return_value=reader), \
                patch.object(self.app.portal_sync,'read_with_browser',side_effect=browser_runtime.read_with_browser):
            pids=[]
            for _ in range(2):
                row=self.app.portal_sync.read_account(account,state['journals'][0],[],self.app.DATA)[0]
                self.assertTrue(row['authenticated'])
                pids.append(row['pid'])
                with self.assertRaises(ProcessLookupError):os.kill(row['pid'],0)
            self.assertNotEqual(*pids)

    def test_automatic_verification_pending_reopens_then_completes(self):
        self.account('checking-fixture')
        state=self.app.state();state['accounts'][0]['has_password']=1
        outcomes=[{'ok':False,'code':'verification_pending'},{'ok':True,'rows':[]}]
        with patch.object(self.app.portal_sync.credential_store,'get',return_value='fixture-secret'), \
                patch.object(self.app.portal_sync,'read_with_browser',side_effect=[SimpleNamespace(stdout=json.dumps(x)) for x in outcomes]) as read, \
                patch.object(self.app.portal_sync,'close_profile') as close:
            self.assertEqual(self.app.portal_sync.read_account(state['accounts'][0],state['journals'][0],[],self.app.DATA),[])
        self.assertEqual(read.call_count,2)
        self.assertEqual(close.call_count,2)

    def test_later_refresh_retries_failed_verification_and_keeps_revision_paused(self):
        aid=self.account('retry-check-fixture')
        pid=self.app.manuscript_save(self.paper(aid,'CHECK-1',status='review'))['id']
        self.app.manuscript_save(self.paper(aid,'PAUSED-1',status='revision'))
        with patch.object(self.app.portal_sync,'read_account',side_effect=self.app.portal_sync.PortalError('网站验证暂未通过')) as read:
            result=self.app.refresh({})
            self.assertIn('本轮 1 篇：已读取 0 篇，1 篇未完成',result['message'])
            self.assertEqual([p['id'] for p in read.call_args.args[2]],[pid])
        row=dict(number='CHECK-1',title_en='Verification recovery',raw_status='Under Review',submitted_at='09-Sep-2026')
        with patch.object(self.app.portal_sync,'read_account',return_value=[row]) as read:
            self.assertEqual(self.app.refresh({})['checked'],1)
            self.assertEqual([p['id'] for p in read.call_args.args[2]],[pid])
        self.assertEqual(self.app.state()['accounts'][0]['sync_error'],'')

    def test_revision_dates_sync_and_deadline_extension_keeps_status_start(self):
        moment = datetime(2026,11,25,12,tzinfo=BEIJING)
        self.app.ATTENTION.clock = lambda: moment
        aid = self.account('deadline-fixture')
        pid = self.app.manuscript_save(self.paper(aid,'REV-1',status='review',due_date='2026-11-11'))['id']
        row = dict(number='REV-1',title_en='Revision fixture',submitted_at='14-Sep-2026',
                   raw_status='Minor Revision (24-Nov-2026) · Due on: 29-Nov-2026')
        with patch.object(self.app.portal_sync,'read_account',return_value=[row]), patch.object(self.app,'now',side_effect=lambda:moment.isoformat()):
            self.assertEqual(self.app.refresh({})['checked'], 1)
            paper = self.app.state()['manuscripts'][0]
            self.assertEqual((paper['status_date'],paper['due_date']),('2026-11-24','2026-11-29'))
            self.assertEqual((paper['status_days'],paper['due_days']),(1,4))
            events = len(self.app.state()['events'])
            moment += timedelta(days=1)
            self.assertEqual(self.app.refresh({})['checked'], 0)
            # While a revision is paused, extensions are recorded by editing the deadline.
            self.app.manuscript_save(dict(paper, due_date='2026-12-06'), pid)
            state = self.app.state(); paper = state['manuscripts'][0]
            self.assertEqual((paper['status_date'],paper['due_date']),('2026-11-24','2026-12-06'))
            self.assertEqual(paper['status_days'],2)
            self.assertEqual(len(state['events']),events)
            self.assertEqual(paper['deadline_alerts'],[])
            self.app.manuscript_save(dict(paper, status='submitted', raw_status='Submitted'), pid)
            row.update(raw_status='Revised Manuscript Submitted',status_date='27-Nov-2026')
            self.assertEqual(self.app.refresh({'manuscript_id':pid})['checked'],1)
            resumed = self.app.state()['manuscripts'][0]
            self.assertEqual((resumed['status'], resumed['status_date']), ('submitted', '2026-11-27'))

    def test_existing_website_text_repairs_dates_without_rewriting_history(self):
        aid = self.account('migration-fixture')
        pid = self.app.manuscript_save(self.paper(aid,'OLD-1',status='revision',
            raw_status='Minor Revision (24-Nov-2026) · Due on: 29-Nov-2026',due_date='2026-11-11'))['id']
        with self.app.connect() as con:
            con.execute("UPDATE manuscripts SET source='website' WHERE id=?",(pid,))
        before = self.app.state()
        self.app.initialize()
        after = self.app.state(); paper = after['manuscripts'][0]
        self.assertEqual((paper['status_date'],paper['due_date']),('2026-11-24','2026-11-29'))
        self.assertEqual(paper['recorded_at'],before['manuscripts'][0]['recorded_at'])
        self.assertEqual(paper['last_success'],before['manuscripts'][0]['last_success'])
        self.assertEqual(after['events'],before['events'])

    def test_metadata_distinguishes_decision_date_from_deadline(self):
        parse = self.app.portal_sync.status_metadata
        self.assertEqual(parse('Minor Revision (24-Nov-2026) · Due on: 29-Nov-2026'),
                         {'status_date':'2026-11-24','due_date':'2026-11-29'})
        self.assertEqual(parse('Revision Requested · Revision deadline: December 6, 2026'),
                         {'status_date':'','due_date':'2026-12-06'})
        self.assertEqual(parse('Under Review'),{'status_date':'','due_date':''})
        self.assertEqual(parse('Revision · Due on: 31-Nov-2026'),{'status_date':'','due_date':''})


if __name__ == '__main__':
    unittest.main()
