"""Synthetic contracts, not claims about real ASR accuracy or API availability."""
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from server.model import UserError, Conflict, validate_document, source_hash, file_key
from server.store import Store
from server.refine import generate, select_rows, validate_decisions, call_deepseek
from server.review import apply_review, validate_refinements, risk_flags
from server.app import Companion


def document():
    return validate_document({'course_id': '1', 'sub_id': '2', 'title': '合成测试',
        'segments': [
            {'id': 's0', 'start': 2., 'end': 5., 'text': '这个问题不可判断', 'speaker': 'S0'},
            {'id': 's1', 'start': 5., 'end': 7., 'text': '下面看一个例子', 'speaker': 'S1'}],
        'speakers': {'S0': '不应发送的实名', 'S1': '另一个人'}, 'source': 'whisperx'})


OPTIONS = {'start': 0, 'end': 10, 'asr_model': 'small', 'context': '计算理论：可判定性'}


class FakeEngine:
    active = False
    def __init__(self, *args, **kw): pass
    def __enter__(self):
        FakeEngine.active = True
        return self
    def __exit__(self, *args): FakeEngine.active = False
    def decode(self, wav, start, end, **kw):
        return [{'text': '这个问题不可判定', 'score': -.2, 'source': 'whisper:small'}] if start == 2 else []


def fake_call(payload, key):
    if FakeEngine.active:
        raise AssertionError('Acoustic model should be released before API stage')
    return {'decisions': [{'cue_id': s['cue_id'], 'candidate_id': 'c1', 'reason': '术语与候选一致（合成测试）'}
                           for s in payload['cues']]}


def fake_align(wav, rows, **kw):
    if FakeEngine.active:
        raise AssertionError('Two GPU models resident')
    return {s['id']: {**s, 'start': s['start'] + .1, 'end': s['end'] - .1,
                      'timing_quality': 'forced_alignment'} for s in rows}


def make_run(doc=None, **overrides):
    kw = dict(engine_factory=FakeEngine, call=fake_call, aligner=fake_align)
    kw.update(overrides)
    return generate(doc or document(), 'synthetic.wav', OPTIONS, lambda *_: None, **kw)


class RefinementTests(unittest.TestCase):
    def test_candidate_selection_does_not_edit_source_and_preserves_unknown(self):
        doc = document(); before = copy.deepcopy(doc)
        run = make_run(doc)
        self.assertEqual(doc, before)
        self.assertEqual(run['items'][0]['status'], 'pending')
        self.assertEqual(run['items'][0]['proposed']['text'], '这个问题不可判定')
        self.assertEqual(run['items'][0]['proposed']['speaker'], 'S0')
        self.assertEqual(run['items'][0]['proposed']['start'], 2.1)
        self.assertEqual(run['items'][1]['status'], 'uncertain')
        self.assertEqual(run['items'][1]['candidates'][0]['score'], None)

    def test_outbound_fields_exclude_names_times_and_credentials(self):
        doc = document(); doc.update(cookie='secret-cookie', auth_data='secret-auth')
        seen = []
        def call(payload, key):
            seen.append(payload)
            return fake_call(payload, key)
        make_run(doc, call=call)
        outbound = json.dumps(seen, ensure_ascii=False)
        for secret in ('不应发送的实名', 'secret-cookie', 'secret-auth', 'speaker', 'start', 'end'):
            self.assertNotIn(secret, outbound)
        self.assertIn('计算理论', outbound)
        self.assertIn('下面看一个例子', outbound)

    def test_invalid_cross_cue_missing_duplicate_and_free_rewrite_rejected(self):
        batch = [{'cue_id': 's0', 'candidates': [{'id': 'c0'}, {'id': 'c1'}]}]
        decision = {'cue_id': 's0', 'candidate_id': 'c1', 'reason': 'test'}
        bad = [[], [decision, decision], [{**decision, 'cue_id': 's2'}],
               [{**decision, 'candidate_id': 'c9'}], [{**decision, 'text': '大模型编造'}],
               [{**decision, 'candidate_id': []}]]
        for rows in bad:
            with self.subTest(rows=rows), self.assertRaises(UserError):
                validate_decisions({'decisions': rows}, batch)

    def test_abstention_and_keep_original_are_distinct(self):
        for selected, expected in [(None, 'uncertain'), ('c0', 'unchanged')]:
            def call(payload, key):
                return {'decisions': [{'cue_id': 's0', 'candidate_id': selected, 'reason': '证据不足'}]}
            run = make_run(call=call)
            self.assertEqual(run['items'][0]['status'], expected)
            self.assertIsNone(run['items'][0]['proposed'])

    def test_model_scores_not_normalized_or_presented_as_probability(self):
        run = make_run()
        self.assertEqual(run['items'][0]['candidates'][1]['score'], -.2)
        self.assertNotIn('confidence', run['items'][0])

    def test_acoustic_support_for_original_is_not_lost(self):
        seen = []
        def decode(engine, wav, start, end, **kw):
            return [{'text': '这个问题不可判断', 'score': -.05}, {'text': '这个问题不可判定', 'score': -.8}] if start == 2 else []
        def call(payload, key):
            seen.append(payload)
            return fake_call(payload, key)
        with patch.object(FakeEngine, 'decode', decode):
            make_run(call=call)
        c0 = seen[0]['cues'][0]['candidates'][0]
        self.assertEqual(c0['score'], -.05)
        self.assertEqual(c0['source'], 'original+whisper:small')

    def test_legacy_invalid_word_times_downgrade_without_losing_text(self):
        doc = document()
        for words in ([{'word': '旧', 'start': True, 'end': 4}],
                      [{'word': '旧', 'start': 0, 'end': 7}],
                      [{'word': '旧', 'start': 4, 'end': 5}, {'word': '稿', 'start': 2, 'end': 3}]):
            doc['segments'][0]['words'] = words
            clean = validate_document(doc)
            self.assertNotIn('words', clean['segments'][0])
            run = make_run(doc)
            self.assertNotIn('words', run['items'][0]['original'])
            self.assertEqual(run['items'][0]['original']['timing_quality'], 'segment_needs_review')
            doc['refinements'] = [run]
            accepted = apply_review(doc, run['id'], 's0', 'accept')
            self.assertEqual(accepted['segments'][0]['text'], '这个问题不可判定')
            doc.pop('refinements')

    def test_alignment_failure_retains_segment_and_removes_old_words(self):
        doc = document()
        doc['segments'][0]['words'] = [{'word': '这个问题不可判断', 'start': 2., 'end': 5.}]
        run = make_run(doc, aligner=lambda *a, **k: {})
        proposal = run['items'][0]['proposed']
        self.assertNotIn('words', proposal)
        self.assertEqual((proposal['start'], proposal['end']), (2., 5.))
        self.assertEqual(proposal['timing_quality'], 'segment_needs_review')
        self.assertTrue(run['items'][0]['risks'])

    def test_aligner_cannot_invent_text_or_move_outside_crop(self):
        for overwrite in ({'text': 'invented'}, {'start': 0}, {'end': 9}, {'end': float('nan')}):
            def align(wav, rows, **kw):
                return {'s0': {**rows[0], 'timing_quality': 'forced_alignment', **overwrite}}
            run = make_run(aligner=align)
            self.assertEqual(run['items'][0]['proposed']['timing_quality'], 'segment_needs_review')

    def test_long_cue_no_decoding_or_api_for_that_cue(self):
        doc = document(); doc['segments'] = [{**doc['segments'][0], 'end': 40.}]
        with patch.object(FakeEngine, 'decode', side_effect=AssertionError('Must not crop long cues')):
            run = make_run(doc, call=lambda *a: self.fail('Must not call API'))
        self.assertEqual(run['items'][0]['status'], 'uncertain')
        self.assertIn('28', run['items'][0]['reason'])

    def test_cancel_after_api_releases_model_and_does_not_return_partial(self):
        cancelled = [False]
        def call(payload, key):
            result = fake_call(payload, key); cancelled[0] = True; return result
        with self.assertRaises(UserError):
            make_run(call=call, cancelled=lambda: cancelled[0])
        self.assertFalse(FakeEngine.active)

    def test_range_limits_and_pending_proposals(self):
        doc = document()
        self.assertEqual([s['id'] for s in select_rows(doc, {**OPTIONS, 'start': 4, 'end': 5})], ['s0'])
        for values in ({'start': True}, {'start': float('nan')}, {'end': 0}, {'asr_model': 'evil/path'}, {'context': 'a'*4001}):
            with self.assertRaises(UserError): select_rows(doc, {**OPTIONS, **values})
        doc['refinements'] = [make_run()]
        with self.assertRaises(UserError): select_rows(doc, OPTIONS)
        doc = document(); doc['segments'] = [{**doc['segments'][0], 'id': f's{i}'} for i in range(121)]
        with self.assertRaises(UserError): select_rows(doc, OPTIONS)

    def test_risk_flags_negation_numbers_symbols_and_large_changes(self):
        self.assertTrue(risk_flags('不可判定', '可判定'))
        self.assertTrue(risk_flags('x小于3', 'x小于5'))
        self.assertTrue(risk_flags('所有集合', '存在集合'))
        self.assertTrue(risk_flags('原始音频内容', '完全不同句子'))
        self.assertEqual(risk_flags('不可判断', '不可判定'), [])

    def test_schema_strips_unknown_secrets_and_rejects_forged_proposal(self):
        doc = document(); run = make_run(); run['cookie'] = 'secret'
        run['items'][0]['proposed']['auth_data'] = 'secret'
        doc['refinements'] = [run]
        clean = validate_document(doc)
        self.assertNotIn('secret', json.dumps(clean))
        run['items'][0]['proposed']['text'] = 'not a candidate'
        with self.assertRaises(UserError): validate_refinements([run])

    def test_repeated_and_altered_snapshot_rejected(self):
        run = make_run()
        with self.assertRaises(UserError): validate_refinements([run, run])
        run['items'][0]['original']['words'] = [{'word': 'x', 'start': 0, 'end': 1}]
        with self.assertRaises(UserError): validate_refinements([run])

    def test_http_client_no_retry_no_free_text_and_json_mode(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, limit):
                return json.dumps({'choices': [{'finish_reason': 'stop', 'message': {'content': '{"decisions":[]}'}}]}).encode()
        with patch('server.refine.urlopen', return_value=Response()) as fetch:
            self.assertEqual(call_deepseek({'cues': []}, 'fake-private-key'), {'decisions': []})
        sent = json.loads(fetch.call_args.args[0].data)
        self.assertEqual(sent['response_format']['type'], 'json_object')
        self.assertNotIn('fake-private-key', json.dumps(sent))
        with patch('server.refine.urlopen', side_effect=TimeoutError('sensitive URL')) as fetch:
            with self.assertRaises(UserError) as error: call_deepseek({'cues': []}, 'fake')
        self.assertNotIn('sensitive', str(error.exception))
        self.assertEqual(fetch.call_count, 1)


class ReviewPersistenceTests(unittest.TestCase):
    def test_archive_durable_backup_pending_preserved_and_no_subtitle_changes(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root)/'lessons'); doc = document()
            completed = make_run(doc)
            completed['items'][0]['status'] = 'rejected'
            pending = make_run(doc)
            doc['refinements'] = [completed, pending]
            doc = store.save(doc, 0)
            result = store.archive_reviews(doc['lesson_key'], doc['revision'])
            self.assertEqual(result['archived_runs'], 1)
            self.assertEqual(result['document']['segments'], doc['segments'])
            self.assertEqual(result['document']['refinements'], [pending])
            backup = json.loads(Path(result['archive_file']).read_text('utf-8'))
            self.assertEqual(backup, doc)
            with self.assertRaises(UserError):
                store.archive_reviews(doc['lesson_key'], result['document']['revision'])

    def test_archive_backup_failure_preserves_entire_history(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root)/'lessons'); doc = document(); run = make_run()
            run['items'][0]['status'] = 'rejected'; doc['refinements'] = [run]
            doc = store.save(doc, 0)
            with patch('server.store.os.fsync', side_effect=OSError('disk failure')):
                with self.assertRaises(OSError): store.archive_reviews(doc['lesson_key'], doc['revision'])
            self.assertEqual(store.read(doc['lesson_key']), doc)

    def test_asr_audio_and_document_commit_rollback_conflict_and_cancellation(self):
        with tempfile.TemporaryDirectory() as root:
            c = Companion(root); doc = c.store.save(document(), 0)
            wav = Path(root)/'new.wav'; wav.write_bytes(b'new-audio')
            dest = Path(root)/'audio'/(file_key('1:2')+'.wav'); dest.write_bytes(b'old-audio')
            with patch.object(c.store, 'save', side_effect=OSError('disk full')):
                with self.assertRaises(OSError): c.commit_asr(doc, doc['revision'], wav)
            self.assertEqual(dest.read_bytes(), b'old-audio')
            with self.assertRaises(Conflict): c.commit_asr(doc, 0, wav)
            self.assertEqual(dest.read_bytes(), b'old-audio')
            with self.assertRaises(UserError): c.commit_asr(doc, doc['revision'], wav, lambda: True)
            self.assertEqual(dest.read_bytes(), b'old-audio')
            updated = copy.deepcopy(doc); updated['segments'][0]['text'] = '新识别'
            saved = c.commit_asr(updated, doc['revision'], wav)
            self.assertEqual(dest.read_bytes(), b'new-audio')
            self.assertEqual(saved['segments'][0]['text'], '新识别')
            self.assertEqual(len(list(dest.parent.iterdir())), 1)

    def test_accept_restore_history_roundtrip_and_notes_invalidation(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root); doc = store.save(document(), 0)
            h = source_hash(doc); store.save_notes(doc['lesson_key'], {'source_hash': h, 'parts': []}, h)
            doc = store.read(doc['lesson_key']); run = make_run(doc); doc['refinements'] = [run]
            doc = store.save(doc, doc['revision'])
            self.assertIn('notes', doc)  # proposals do not alter the subtitle source
            doc = store.review(doc['lesson_key'], run['id'], 's0', 'accept', doc['revision'])
            self.assertNotIn('notes', doc)
            self.assertEqual(doc['segments'][0]['text'], '这个问题不可判定')
            self.assertEqual(doc['segments'][0]['id'], 's0')
            self.assertEqual(doc['speakers']['S0'], '不应发送的实名')
            doc = store.review(doc['lesson_key'], run['id'], 's0', 'restore', doc['revision'])
            self.assertEqual(doc['segments'][0], document()['segments'][0])
            self.assertEqual(doc['refinements'][0]['items'][0]['status'], 'restored')
            self.assertEqual(store.read(doc['lesson_key']), doc)

    def test_manual_edit_prevents_stale_accept_or_restore(self):
        doc = document(); run = make_run(doc); doc['refinements'] = [run]
        edited = copy.deepcopy(doc); edited['segments'][0]['text'] = '人工纠正过'
        with self.assertRaises(Conflict): apply_review(edited, run['id'], 's0', 'accept')
        accepted = apply_review(doc, run['id'], 's0', 'accept')
        accepted['segments'][0]['speaker'] = 'MANUAL_1'
        with self.assertRaises(Conflict): apply_review(accepted, run['id'], 's0', 'restore')

    def test_reject_does_not_change_subtitle_and_cannot_accept_twice(self):
        doc = document(); run = make_run(doc); doc['refinements'] = [run]
        rejected = apply_review(doc, run['id'], 's0', 'reject')
        self.assertEqual(source_hash(doc), source_hash(rejected))
        with self.assertRaises(Conflict): apply_review(rejected, run['id'], 's0', 'accept')
        accepted = apply_review(doc, run['id'], 's0', 'accept')
        with self.assertRaises(Conflict): apply_review(accepted, run['id'], 's0', 'accept')

    def test_worker_and_review_preserve_queue_privacy(self):
        with tempfile.TemporaryDirectory() as root:
            c = Companion(root); doc = c.store.save(document(), 0)
            (Path(root)/'audio'/(file_key('1:2')+'.wav')).write_bytes(b'synthetic')
            body = {'kind': 'refine', 'course_id': '1', 'sub_id': '2', 'revision': doc['revision'],
                    'consent': True, **OPTIONS}
            with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'private-test-key'}), \
                 patch('server.app.importlib.util.find_spec', return_value=object()), \
                 patch('server.refine.generate', return_value=make_run(doc)):
                job = c.submit(body); c.q.join()
            self.assertEqual(c.jobs[job['id']]['status'], 'done')
            saved = c.store.read('1:2')
            self.assertEqual(saved['segments'], doc['segments'])
            self.assertEqual(saved['refinements'][0]['items'][0]['status'], 'pending')
            for name in ('private-test-key', '课程术语', '计算理论'):
                self.assertNotIn(name, json.dumps(c.jobs, ensure_ascii=False))
            with self.assertRaises(Conflict): c.store.review('1:2', saved['refinements'][0]['id'], 's0', 'accept', 0)

    def test_worker_concurrent_edit_never_overwrites_and_does_not_save_partial(self):
        with tempfile.TemporaryDirectory() as root:
            c = Companion(root); doc = c.store.save(document(), 0)
            (Path(root)/'audio'/(file_key('1:2')+'.wav')).write_bytes(b'synthetic')
            def generate_with_edit(*args):
                newer = copy.deepcopy(doc); newer['segments'][0]['text'] = '同时编辑'
                c.store.save(newer, doc['revision'])
                return make_run(doc)
            with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'test'}), \
                 patch('server.app.importlib.util.find_spec', return_value=object()), \
                 patch('server.refine.generate', side_effect=generate_with_edit):
                job = c.submit({'kind': 'refine', 'course_id': '1', 'sub_id': '2', 'revision': 1,
                                'consent': True, **OPTIONS}); c.q.join()
            self.assertEqual(c.jobs[job['id']]['status'], 'error')
            saved = c.store.read('1:2')
            self.assertEqual(saved['segments'][0]['text'], '同时编辑')
            self.assertNotIn('refinements', saved)

    def test_preflight_consent_cache_key_and_revision(self):
        with tempfile.TemporaryDirectory() as root:
            c = Companion(root); doc = c.store.save(document(), 0)
            body = {'kind': 'refine', 'course_id': '1', 'sub_id': '2', 'revision': doc['revision'], **OPTIONS}
            with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'test'}):
                for consent in (None, 'true', 1, False):
                    with self.assertRaises(UserError): c.submit({**body, 'consent': consent})
                with self.assertRaises(Conflict): c.submit({**body, 'consent': True, 'revision': 0})
                with self.assertRaises(UserError): c.submit({**body, 'consent': True})  # missing local WAV


if __name__ == '__main__':
    unittest.main()
