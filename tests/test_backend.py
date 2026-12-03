import copy
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

from server.model import UserError, Conflict, validate_document, source_hash, cues_from_whisper, file_key
from server.store import Store
from server.media import MediaClient, media_url, parse_playlist, decrypt_segment, acquire, extract_audio
from server.notes import chunks, generate, validate_notes
from server.app import Companion, Handler


def document():
    return {'course_id':'12345','sub_id':'67890','title':'测试课次（非真实转写）',
            'segments':[{'id':'s000000','start':600.25,'end':604.5,'text':'测试知识点','speaker':'SPEAKER_00'}],
            'speakers':{'SPEAKER_00':'测试老师'}}


class ModelTests(unittest.TestCase):
    def test_validate_and_strip_secrets(self):
        d=document(); d.update(cookie='secret',url='signed-url',auth_data='secret')
        self.assertFalse({'cookie','url','auth_data'} & validate_document(d).keys())

    def test_bad_times(self):
        for bad in [float('nan'),float('inf'),-1,True]:
            d=document(); d['segments'][0]['start']=bad
            with self.assertRaises(UserError): validate_document(d)

    def test_duplicate_ids(self):
        d=document(); d['segments']*=2
        with self.assertRaises(UserError): validate_document(d)

    def test_speaker_boundaries(self):
        r={'segments':[{'start':0,'end':3,'text':'你好同学','words':[
            {'word':'你','start':0.,'end':.4,'speaker':'S0'},
            {'word':'好','start':.4,'end':.8,'speaker':'S0'},
            {'word':'同学','start':1.,'end':2.,'speaker':'S1'}]}]}
        cues=cues_from_whisper(r)
        self.assertEqual([x['speaker'] for x in cues],['S0','S1'])
        self.assertEqual([x['text'] for x in cues],['你好','同学'])
        self.assertEqual(cues[1]['start'],1.)

    def test_untimed_words_do_not_get_fake_precision(self):
        r={'segments':[{'start':5,'end':10,'text':'2026 年','words':[{'word':'2026'}]}]}
        s=cues_from_whisper(r)[0]
        self.assertEqual(s['text'],'2026 年'); self.assertEqual(s['start'],5)
        self.assertEqual(s['timing_quality'],'segment_needs_review')

    def test_aligned_characters_preserve_spacing_and_punctuation(self):
        text = '看 X-ray 3.14 和 don’t panic。再看 A/B。'
        words = [{'word': c, 'start': i / 10, 'end': (i + 1) / 10}
                 for i, c in enumerate(text) if not c.isspace()]
        cues = cues_from_whisper({'segments': [{'text': text, 'words': words}]})
        self.assertEqual([s['text'] for s in cues], ['看 X-ray 3.14 和 don’t panic。', '再看 A/B。'])
        self.assertTrue(all(s['timing_quality'] == 'forced_alignment' for s in cues))

    def test_length_limit_does_not_split_latin_word(self):
        text = '甲' * 59 + 'Maxwell乙'
        words = [{'word': c, 'start': i / 10, 'end': (i + 1) / 10} for i, c in enumerate(text)]
        cues = cues_from_whisper({'segments': [{'text': text, 'words': words}]})
        self.assertEqual([s['text'] for s in cues], ['甲' * 59 + 'Maxwell', '乙'])

    def test_length_limit_keeps_trailing_punctuation_with_text(self):
        text = '甲' * 60 + '。乙'
        words = [{'word': c, 'start': i / 10, 'end': (i + 1) / 10} for i, c in enumerate(text)]
        cues = cues_from_whisper({'segments': [{'text': text, 'words': words}]})
        self.assertEqual([s['text'] for s in cues], ['甲' * 60 + '。', '乙'])

    def test_incomplete_token_mapping_falls_back_to_full_text(self):
        segment = {'text': 'ABC', 'start': 1, 'end': 2,
                   'words': [{'word': 'A', 'start': 1.1, 'end': 1.2},
                             {'word': 'C', 'start': 1.3, 'end': 1.4}]}
        cue = cues_from_whisper({'segments': [segment]})[0]
        self.assertEqual((cue['text'], cue['start'], cue['end']), ('ABC', 1, 2))
        self.assertEqual(cue['timing_quality'], 'segment_needs_review')
        self.assertNotIn('words', cue)

    def test_revision_and_notes_invalidation(self):
        with tempfile.TemporaryDirectory() as p:
            s=Store(p); a=s.save(document(),0)
            with self.assertRaises(Conflict): s.save(a,0)
            h=source_hash(a)
            s.save_notes(a['lesson_key'],{'source_hash':h},h)
            a=s.read(a['lesson_key']); a['segments'][0]['text']='修改后'
            b=s.save(a,a['revision']); self.assertNotIn('notes',b)
            with self.assertRaises(Conflict): s.save_notes(a['lesson_key'],{},h)


class ASRTests(unittest.TestCase):
    def test_course_settings_apply_only_to_matching_course(self):
        from server.asr import transcribe

        model = Mock()
        model.transcribe.return_value = {'segments': [{'text': '测试。', 'start': 0, 'end': 1}]}
        whisperx = Mock()
        whisperx.load_model.return_value = model
        whisperx.load_align_model.side_effect = RuntimeError
        torch = Mock()
        torch.cuda.is_available.return_value = False
        settings = {'ASR_MODEL': 'medium', 'ASR_MODEL_COURSE_123': 'large-v3-turbo',
                    'ASR_HOTWORDS_COURSE_123': '持久自由基效应，交叉偶联'}
        with patch.dict(os.environ, settings, clear=True), patch.dict(sys.modules, {'whisperx': whisperx, 'torch': torch}):
            transcribe('unused.wav', Mock(), course_id='123')
            transcribe('unused.wav', Mock(), course_id='124')

        special, normal = whisperx.load_model.call_args_list
        self.assertEqual(special.args[0], 'large-v3-turbo')
        self.assertEqual(special.kwargs['asr_options'], {'hotwords': '持久自由基效应，交叉偶联'})
        self.assertEqual(normal.args[0], 'medium')
        self.assertIsNone(normal.kwargs['asr_options'])


class MediaTests(unittest.TestCase):
    def test_mp4_partial_ranges_are_joined_once(self):
        import io
        calls=[]
        class Response(io.BytesIO):
            status=206
            url='https://resourcese.pku.edu.cn/a.mp4'
            def __init__(self, data, start, end):
                super().__init__(data);self.headers={'Content-Range':f'bytes {start}-{end}/6','Content-Length':'3'}
        class Opener:
            def open(self,req,timeout):
                calls.append(req)
                return Response(b'abc',0,2) if len(calls)==1 else Response(b'def',3,5)
        client=MediaClient('synthetic_cookie=1');client.opener=Opener()
        with tempfile.TemporaryDirectory() as p:
            target=Path(p)/'a.mp4';self.assertEqual(client.get(Response.url,target),6)
            self.assertEqual(target.read_bytes(),b'abcdef')
        self.assertEqual(calls[1].get_header('Range'),'bytes=3-')

    def test_audio_delay_is_preserved(self):
        import subprocess, wave, array, shutil
        if not shutil.which('ffmpeg'): self.skipTest('ffmpeg unavailable')
        with tempfile.TemporaryDirectory() as p:
            p=Path(p); media=p/'delayed.mp4'; wav=p/'audio.wav'
            subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y',
                '-f','lavfi','-i','color=c=black:s=16x16:d=3:r=1',
                '-itsoffset','0.75','-f','lavfi','-i','sine=frequency=440:duration=2',
                '-c:v','mpeg4','-c:a','aac',str(media)],check=True)
            extract_audio(media,wav)
            with wave.open(str(wav)) as w:
                samples=array.array('h',w.readframes(w.getnframes()))
            # The delayed speech must not be shifted to video time zero.
            first=next(i for i,v in enumerate(samples) if abs(v)>100)/16000
            self.assertGreater(first,.65);self.assertLess(first,.85)

    def test_allowlist(self):
        for url in ['http://resourcese.pku.edu.cn/x','https://resourcese.pku.edu.cn.evil.test/x',
                    'https://127.0.0.1/x','file:///etc/passwd','https://a@resourcese.pku.edu.cn/x',
                    'https://resourcese.pku.edu.cn:444/x']:
            with self.assertRaises(UserError): media_url(url)

    def test_sequence_iv_key_rotation_and_none(self):
        s,_=parse_playlist('''#EXTM3U
#EXT-X-MEDIA-SEQUENCE:5
#EXT-X-KEY:METHOD=AES-128,URI="key?a=1,b=2"
#EXTINF:1,
a.ts
#EXT-X-KEY:METHOD=AES-128,URI="key2",IV=0x9
#EXTINF:1,
b.ts
#EXT-X-KEY:METHOD=NONE
#EXTINF:1,
c.ts
#EXT-X-ENDLIST''','https://resourcese.pku.edu.cn/v/playlist.m3u8')
        self.assertEqual([x['sequence'] for x in s],[5,6,7])
        self.assertEqual(s[0]['key']['uri'],'https://resourcese.pku.edu.cn/v/key?a=1,b=2')
        self.assertEqual(s[1]['key']['iv'],'0x9');self.assertIsNone(s[2]['key'])

    def test_reject_unsupported_and_live(self):
        for tag in ['#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"','#EXT-X-MAP:URI="init"', '#EXT-X-BYTERANGE:5', '#EXT-X-DISCONTINUITY']:
            with self.assertRaises(UserError): parse_playlist(f'#EXTM3U\n{tag}\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST','https://resourcese.pku.edu.cn/p.m3u8')
        with self.assertRaises(UserError): parse_playlist('#EXTM3U\n#EXTINF:1,\na.ts','https://resourcese.pku.edu.cn/p.m3u8')

    def test_aes_and_invalid_key(self):
        from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
        from cryptography.hazmat.primitives.padding import PKCS7
        key=bytes(range(16));iv=(5).to_bytes(16,'big');plain=b'course audio sample'*20
        p=PKCS7(128).padder();raw=p.update(plain)+p.finalize()
        e=Cipher(algorithms.AES(key),modes.CBC(iv)).encryptor();encrypted=e.update(raw)+e.finalize()
        self.assertEqual(decrypt_segment(encrypted,key,iv),plain)
        with self.assertRaises(UserError): decrypt_segment(encrypted,b'short',iv)
        with self.assertRaises(UserError): decrypt_segment(encrypted[:-1],key,iv)

    def test_real_mp4_and_aes_hls_to_wav(self):
        import subprocess,wave,shutil
        if not shutil.which('ffmpeg'): self.skipTest('ffmpeg unavailable')
        from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
        from cryptography.hazmat.primitives.padding import PKCS7
        with tempfile.TemporaryDirectory() as p:
            p=Path(p);mp4=p/'test.mp4';ts=p/'sample.ts'
            for dest,args in [(mp4,[]),(ts,['-f','mpegts'])]:
                subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y','-f','lavfi','-i',
                                'sine=frequency=440:duration=2','-c:a','aac',*args,str(dest)],check=True)
            key=b'0123456789abcdef';iv=(9).to_bytes(16,'big');pad=PKCS7(128).padder()
            raw=pad.update(ts.read_bytes())+pad.finalize();enc=Cipher(algorithms.AES(key),modes.CBC(iv)).encryptor()
            encrypted=enc.update(raw)+enc.finalize();base='https://resourcese.pku.edu.cn/v/'
            files={base+'p.m3u8':b'#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:9\n#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST',
                   base+'key':key,base+'a.ts':encrypted,base+'a.mp4':mp4.read_bytes()}
            class Client:
                def check(self):pass
                def get(self,url,target=None,limit=None):
                    data=files[url]
                    if target:Path(target).write_bytes(data);return len(data)
                    return data
            for kind,url in [('mp4',base+'a.mp4'),('hls',base+'p.m3u8')]:
                media=acquire(url,kind,Client(),p,lambda *_:None)
                wav=p/(kind+'.wav');extract_audio(media,wav)
                with wave.open(str(wav)) as w:
                    self.assertEqual(w.getframerate(),16000);self.assertEqual(w.getnchannels(),1)
                    self.assertAlmostEqual(w.getnframes()/16000,2,delta=.15)


class NotesTests(unittest.TestCase):
    def test_invalid_citations_rejected(self):
        with self.assertRaises(UserError):validate_notes({'summary':'s','knowledge_points':[{'title':'t','body':'b','source_ids':['invented']}]},{'s0'})

    def test_chunk_coverage_and_text_only_payload(self):
        d=document();d['segments']=[{**d['segments'][0],'id':f's{i}','text':'x'*1000} for i in range(40)]
        batches=list(chunks(d['segments'],2500))
        self.assertEqual([s['id'] for b in batches for s in b],[s['id'] for s in d['segments']])
        self.assertNotIn('start',batches[0][0]);self.assertNotIn('title',batches[0][0])
        def fake(batch,key):return {'summary':'测试摘要','formulas':[{'title':'测试公式','body':'x','source_ids':[batch[0]['id']],'needs_review':False}]}
        notes=generate(d,lambda *_:None,call=fake)
        self.assertEqual(notes['source_hash'],source_hash(d))
        self.assertTrue(all(x['needs_review'] for x in notes['formulas']))
        self.assertNotIn('测试老师',json.dumps(batches,ensure_ascii=False))


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.server.token='test-pairing-token-0123456789'
        cls.server.companion=Companion(cls.temp.name)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.base=f'http://127.0.0.1:{cls.server.server_port}'
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.temp.cleanup()
    def request(self,path,method='GET',body=None,headers=None):
        h={'Authorization':'Bearer '+self.server.token,'Content-Type':'application/json'}
        h.update(headers or {})
        req=Request(self.base+path,method=method,data=json.dumps(body).encode() if body is not None else None,headers=h)
        try:
            with urlopen(req,timeout=5) as r:return r.status,json.loads(r.read())
        except HTTPError as e:return e.code,json.loads(e.read())
    def test_health_auth_origin_and_host(self):
        self.assertEqual(self.request('/health')[0],200)
        self.assertEqual(self.request('/health',headers={'Authorization':'bad'})[0],403)
        self.assertEqual(self.request('/health',headers={'Origin':'https://course.pku.edu.cn'})[0],403)
        self.assertEqual(self.request('/health',headers={'Host':'evil.example'})[0],403)
        self.assertEqual(self.request('/health',headers={'Origin':'chrome-extension://'+'a'*32})[0],200)
    def test_roundtrip_and_conflict(self):
        d=document();d['sub_id']='999'
        status,saved=self.request('/v1/lessons/12345:999','PUT',{'document':d,'revision':0})
        self.assertEqual(status,200);self.assertEqual(saved['document']['revision'],1)
        self.assertEqual(self.request('/v1/lessons/12345:999')[1]['document']['segments'][0]['start'],600.25)
        self.assertEqual(self.request('/v1/lessons/12345:999','PUT',{'document':d,'revision':0})[0],409)
    def test_notes_requires_consent_and_audio_ticket(self):
        d=document();d['sub_id']='888';self.server.companion.store.save(d,0)
        self.assertEqual(self.request('/v1/jobs','POST',{'kind':'notes','course_id':'12345','sub_id':'888'})[0],400)
        self.assertEqual(self.request('/v1/audio-ticket','POST',{'course_id':'12345','sub_id':'888'})[0],400)

    def test_notes_worker_persists_sources(self):
        d=document();d['sub_id']='777';c=self.server.companion;c.store.save(d,0)
        fake={'summary':'合成测试摘要','knowledge_points':[{'title':'测试','body':'不是课堂事实','source_ids':['s000000']}]}
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'fake-test-key'}), patch('server.notes.call_deepseek',return_value=fake):
            status,result=self.request('/v1/jobs','POST',{'kind':'notes','course_id':'12345','sub_id':'777','consent':True})
            self.assertEqual(status,202);c.q.join()
        job=self.request('/v1/jobs/'+result['id'])[1]
        self.assertEqual(job['status'],'done')
        saved=c.store.read('12345:777')
        self.assertEqual(saved['notes']['knowledge_points'][0]['source_ids'],['s000000'])
        self.assertNotIn('fake-test-key',json.dumps(saved))

    def test_audio_ticket_one_use_and_auth(self):
        from server.model import file_key
        key='12345:666';c=self.server.companion
        p=c.root/'audio'/(file_key(key)+'.wav');p.write_bytes(b'RIFFsynthetic-test')
        result=self.request('/v1/audio-ticket','POST',{'course_id':'12345','sub_id':'666'})
        self.assertEqual(result[0],200)
        with urlopen(self.base+result[1]['path'],timeout=5) as r:self.assertEqual(r.read(),b'RIFFsynthetic-test')
        self.assertEqual(self.request(result[1]['path'])[0],400)

    def test_refinement_http_review_restore_and_archive(self):
        from test_refine import make_run, document as refine_document, OPTIONS
        d = refine_document(); d['sub_id'] = '555'
        c = self.server.companion; saved = c.store.save(d, 0)
        (c.root / 'audio' / (file_key('1:555')+'.wav')).write_bytes(b'synthetic-wav')
        run = make_run(saved)
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY':'fake'}), \
             patch('server.app.importlib.util.find_spec', return_value=object()), \
             patch('server.refine.generate', return_value=run):
            status, job = self.request('/v1/jobs', 'POST', {'kind':'refine','course_id':'1','sub_id':'555',
                'revision':saved['revision'],'consent':True,**OPTIONS})
            self.assertEqual(status, 202); c.q.join()
        self.assertEqual(self.request('/v1/jobs/'+job['id'])[1]['status'], 'done')
        doc = self.request('/v1/lessons/1:555')[1]['document']
        payload = {'run_id':run['id'],'cue_id':'s0','decision':'accept','revision':doc['revision']}
        status, result = self.request('/v1/lessons/1:555/review', 'POST', payload)
        self.assertEqual(status, 200)
        self.assertEqual(result['document']['segments'][0]['text'], '这个问题不可判定')
        self.assertEqual(self.request('/v1/lessons/1:555/review', 'POST', payload)[0], 409)
        payload.update(decision='restore', revision=result['document']['revision'])
        status, result = self.request('/v1/lessons/1:555/review', 'POST', payload)
        self.assertEqual(status, 200)
        self.assertEqual(result['document']['segments'][0]['text'], '这个问题不可判断')
        status, archived = self.request('/v1/lessons/1:555/archive-reviews','POST',{'revision':result['document']['revision']})
        self.assertEqual(status, 200)
        self.assertEqual(archived['archived_runs'], 1)
        self.assertEqual(archived['document']['refinements'], [])
        self.assertTrue(Path(archived['archive_file']).exists())

    def test_refinement_http_auth_and_lesson_scope(self):
        payload = {'run_id':'a'*32,'cue_id':'s0','decision':'accept','revision':1}
        self.assertEqual(self.request('/v1/lessons/1:404/review','POST',payload,
                                     headers={'Authorization':'bad'})[0],403)
        self.assertEqual(self.request('/v1/lessons/1:404/review','POST',payload)[0],400)
        self.assertEqual(self.request('/v1/lessons/1:404/archive-reviews','POST',{'revision':1},
                                     headers={'Origin':'https://untrusted.test'})[0],403)


if __name__=='__main__':unittest.main()
