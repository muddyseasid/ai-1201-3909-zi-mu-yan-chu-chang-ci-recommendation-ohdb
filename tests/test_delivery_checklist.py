import json
import os
import subprocess
import sys
import threading
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from urllib.request import Request as Call, urlopen

from captionspot.model import Request
from captionspot.matinee_cutoff.service import available
from captionspot.matinee_cutoff.handover import HandoverPolicy, device_kinds
from captionspot.delivery_checklist.contracts import (
    RETAIN, WAIT, REMOVE,
    RETAIN_OLD_PERMIT_UNCHANGED, WAIT_REVIEW_RELEASE_CHANGED,
    WAIT_LIVE_HOLD, REMOVE_CANCELLED, REMOVE_HANDOVER_EXCEEDED,
    changed_release_fields, changed_other_fields,
)
from captionspot.delivery_checklist.service import build_checklist
from captionspot.http_api import Server
from tests.fixture import Base, DATA, QUERY, REGISTRY, DEGRADED


SRC = Path(__file__).resolve().parents[1] / 'src'


def dict_request(**overrides):
    payload = {'query': '故城信', 'actor': 'desk', 'at': 12000, 'limit': 4,
               'request_id': 'check-case'}
    payload.update(overrides)
    return payload


class TestRevisionImpact(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.view = self.desk.catalog.read()
        self.request = Request.parse(QUERY)

    def test_micro_change_only_touches_non_release_fields(self):
        approved = self.view.rows['first']
        micro = json.loads(json.dumps(approved, ensure_ascii=False))
        micro['revision'] = 2
        micro['attributes']['forecast'] = {'schema': 3, 'observed_at': 12300, 'available': 0.88}
        micro['attributes']['last_verified'] = {'observed_at': 11980, 'value': 0.47}
        self.assertEqual(changed_release_fields(micro, approved), [])
        other = changed_other_fields(micro, approved)
        self.assertIn('attributes.forecast', other)
        self.assertIn('attributes.last_verified', other)

    def test_release_condition_edits_are_detected(self):
        approved = self.view.rows['first']
        shortened = json.loads(json.dumps(approved, ensure_ascii=False))
        shortened['ends'] = 14000
        self.assertIn('ends', changed_release_fields(shortened, approved))

        restricted = json.loads(json.dumps(approved, ensure_ascii=False))
        restricted['roles'] = ['internal']
        self.assertIn('roles', changed_release_fields(restricted, approved))

        switched = json.loads(json.dumps(approved, ensure_ascii=False))
        switched['attributes']['clearance'] = 'release-staff'
        self.assertIn('attributes.clearance', changed_release_fields(switched, approved))

        windowed = json.loads(json.dumps(approved, ensure_ascii=False))
        windowed['attributes']['release_window'] = [11000, 13000]
        self.assertIn('attributes.release_window', changed_release_fields(windowed, approved))

    def test_late_micro_revision_keeps_old_permit_and_stays_deliverable(self):
        outcome = self.desk.catalog.promote(DEGRADED)
        self.assertEqual((outcome['epoch'], outcome['version']), (2, 2))
        checklist = self.desk.checklist(dict_request(at=12800, request_id='check-late'))
        by_key = {entry['key']: entry for entry in checklist['entries']}

        first = by_key['first']
        self.assertEqual(first['disposition'], RETAIN)
        self.assertEqual(first['label'], '保留')
        self.assertEqual(first['code'], RETAIN_OLD_PERMIT_UNCHANGED)
        self.assertEqual(first['via'], 'old_permit')
        self.assertTrue(first['admit'])
        self.assertEqual(first['changed_release_fields'], [])
        self.assertEqual(first['permit']['name'], 'release-main')
        self.assertEqual(first['permit']['pinned_revision'], 1)
        self.assertEqual(first['revision'], 2)
        self.assertIn('attributes.forecast', first['changed_other_fields'])
        self.assertTrue(first['basis_text'])

        cancelled = by_key['unrelated']
        self.assertEqual(cancelled['disposition'], REMOVE)
        self.assertEqual(cancelled['label'], '剔除')
        self.assertEqual(cancelled['code'], REMOVE_CANCELLED)
        self.assertTrue(cancelled['survives_rollback'])

        answer = self.desk.find(dict_request(at=12800, request_id='find-late'))
        keys = [item['key'] for item in answer['items']]
        self.assertIn('first', keys)
        first_item = next(item for item in answer['items'] if item['key'] == 'first')
        self.assertEqual(first_item['revision'], 2)
        self.assertTrue(any(e.get('type') == 'clearance_retain' for e in first_item['evidence']))
        self.assertEqual(answer['checklist']['summary']['retain'], 2)

    def test_release_condition_change_waits_for_rereview(self):
        first = json.loads(json.dumps(REGISTRY['records'][0], ensure_ascii=False))
        first['revision'] = 2
        first['ends'] = 14000
        self.desk.catalog.promote({'expected_epoch': 1, 'operator': 'evening-desk',
                                   'records': [first]})
        checklist = self.desk.checklist(dict_request(at=12000, request_id='wait-check'))
        first_entry = next(e for e in checklist['entries'] if e['key'] == 'first')
        self.assertEqual(first_entry['disposition'], WAIT)
        self.assertEqual(first_entry['label'], '等待')
        self.assertEqual(first_entry['code'], WAIT_REVIEW_RELEASE_CHANGED)
        self.assertIn('ends', first_entry['changed_release_fields'])
        self.assertNotIn('first', checklist['admitted_keys'])

        answer = self.desk.find(dict_request(at=12000, request_id='wait-find'))
        self.assertNotIn('first', [item['key'] for item in answer['items']])

    def test_hold_is_wait_disposition_with_handover_reason(self):
        self.desk.catalog.promote(DEGRADED)
        self.desk.catalog.hold({
            'expected_epoch': 2, 'key': 'backup', 'revision': 1,
            'blocked': True, 'reason': '等待交接确认'})
        checklist = self.desk.checklist(dict_request(at=12800, request_id='hold-check'))
        backup = next(e for e in checklist['entries'] if e['key'] == 'backup')
        self.assertEqual(backup['disposition'], WAIT)
        self.assertEqual(backup['code'], WAIT_LIVE_HOLD)
        self.assertIn('等待交接确认', backup['basis_text'])


class TestAccessHandover(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.view = self.desk.catalog.read()

    def test_device_kinds_and_policy_margins(self):
        explicit = Request.parse({'at': 1, 'devices': ['wheelchair', 'caption_receiver']})
        kinds = device_kinds(explicit)
        self.assertIn('wheelchair', kinds)
        self.assertIn('caption_receiver', kinds)
        facet = Request.parse({'at': 1, 'facets': {'caption_receiver': 'standard'}})
        self.assertEqual(device_kinds(facet), ('caption_receiver',))
        policy = HandoverPolicy.parse(REGISTRY['policy']['guard'])
        self.assertEqual(policy.margin_for(Request.parse({'at': 1, 'devices': ['wheelchair']})), 180)
        self.assertEqual(policy.margin_for(Request.parse({'at': 1})), 0)

    def test_handover_margin_inside_window_retains(self):
        request = Request.parse(dict_request(at=12800, request_id='hv-ok',
                                            facets={'caption_receiver': 'standard'}))
        checklist = build_checklist(self.view, request, lineage=self.desk.catalog.revision_row)
        first = next(e for e in checklist['entries'] if e['key'] == 'first')
        self.assertEqual(first['disposition'], RETAIN)
        self.assertEqual(first['cutoff']['handover_margin'], 300)
        self.assertTrue(first['cutoff']['deadline_ok'])

    def test_handover_margin_exceeded_rejects(self):
        over = dict_request(at=14350, request_id='hv-over',
                            facets={'caption_receiver': 'standard'})
        checklist = self.desk.checklist(over)
        first = next(e for e in checklist['entries'] if e['key'] == 'first')
        self.assertEqual(first['disposition'], REMOVE)
        self.assertEqual(first['code'], REMOVE_HANDOVER_EXCEEDED)
        self.assertFalse(first['cutoff']['deadline_ok'])
        self.assertEqual(first['cutoff']['remaining_seconds'], -10)

        request = Request.parse(over)
        allowed, filtered = available(self.view, request)
        self.assertNotIn('first', allowed)
        self.assertEqual(filtered['ACCESS_HANDOVER_EXCEEDED'], 1)

        answer = self.desk.find(over)
        self.assertNotIn('first', [item['key'] for item in answer['items']])


class TestRollbackCancellationLedger(Base):
    def test_cancelled_show_survives_rollback_and_restart(self):
        self.publish()
        self.desk.catalog.promote(DEGRADED)  # epoch 2 / version 2，unrelated 修订2停办
        restored = self.desk.catalog.restore(
            {'expected_epoch': 2, 'version': 1, 'operator': 'evening-desk'})
        self.assertEqual((restored['epoch'], restored['version']), (3, 1))

        view = self.desk.catalog.read()
        self.assertEqual(view.version, 1)
        self.assertNotIn('unrelated', view.rows)
        self.assertEqual(view.cancellations['unrelated']['revision'], 2)

        restarted = self.restart()
        reopened = restarted.catalog.read()
        self.assertNotIn('unrelated', reopened.rows)
        checklist = restarted.checklist(QUERY)
        cancelled = next(e for e in checklist['entries'] if e['key'] == 'unrelated')
        self.assertEqual(cancelled['code'], REMOVE_CANCELLED)
        self.assertTrue(cancelled['survives_rollback'])

        answer = restarted.find(QUERY)
        first = next(item for item in answer['items'] if item['key'] == 'first')
        self.assertEqual(first['revision'], 1)


class TestDemoReplay(Base):
    def test_degraded_demo_replays_retain_wait_remove_basis(self):
        env = os.environ.copy()
        env['PYTHONPATH'] = str(SRC) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        output = subprocess.check_output(
            [sys.executable, '-m', 'captionspot', 'demo', '--degraded'],
            text=True, env=env)
        replay = json.loads(output)
        self.assertEqual(replay['decision']['version'], 2)
        stages = replay['delivery_replay']['stages']
        self.assertEqual([stage['stage'] for stage in stages], [
            'late_revision_adjudication', 'handover_freeze',
            'access_handover_with_margin', 'access_handover_exceeded',
            'rollback_old_edition'])
        codes = {entry['code'] for stage in stages for entry in stage['entries']}
        for code in (RETAIN_OLD_PERMIT_UNCHANGED, WAIT_LIVE_HOLD,
                     REMOVE_CANCELLED, REMOVE_HANDOVER_EXCEEDED):
            self.assertIn(code, codes)
        labels = {entry['label'] for stage in stages for entry in stage['entries']}
        self.assertEqual(labels, {'保留', '等待', '剔除'})
        self.assertTrue(all(entry['basis_text'] for stage in stages for entry in stage['entries']))

        rollback_stage = stages[-1]
        self.assertEqual(rollback_stage['rollback']['version'], 1)
        self.assertIn('first', rollback_stage['items'])
        self.assertNotIn('unrelated', rollback_stage['items'])
        self.assertEqual(replay['checklist']['summary'], stages[0]['summary'])

        first = next(item for item in replay['decision']['items'] if item['key'] == 'first')
        self.assertEqual(first['revision'], 2)
        self.assertTrue(any(e.get('type') == 'clearance_retain' for e in first['evidence']))


class TestChecklistHttp(TestCase):
    def test_checklist_routes(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        with Server(('127.0.0.1', 0), Path(scratch.name)) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'

                def post(path, payload):
                    request = Call(base + path, data=json.dumps(payload).encode(),
                                   headers={'Content-Type': 'application/json'})
                    with urlopen(request, timeout=3) as response:
                        self.assertEqual(response.status, 200)
                        return json.load(response)

                post('/releases', REGISTRY)
                first = post('/checklist', QUERY)
                self.assertEqual(first['summary']['total'], 3)
                second = post('/delivery-checklist', QUERY)
                self.assertEqual(second['entries'], first['entries'])
            finally:
                server.shutdown()
                runner.join(timeout=3)


class TestAliasPackage(TestCase):
    def test_delivery_alias_reexports_same_builder(self):
        from captionspot.delivery import build_checklist as alias_init
        from captionspot.delivery.service import build_checklist as alias_service
        from captionspot.delivery_checklist.service import build_checklist as canonical
        self.assertIs(alias_init, canonical)
        self.assertIs(alias_service, canonical)
