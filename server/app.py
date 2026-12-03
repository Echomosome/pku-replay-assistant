"""Run from project root: python -m server.app. Python 3.11/3.12 recommended."""
import argparse
import importlib.util
import json
import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
from .model import UserError, Conflict, lesson_key, file_key, source_hash
from .store import Store
from .media import MediaClient, acquire, extract_audio, media_url


def load_env(path):
    if not path.exists():
        return
    for line in path.read_text('utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key, value = key.strip(), value.strip()
        if re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key, value)


class Companion:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.root / 'lessons')
        (self.root / 'audio').mkdir(exist_ok=True)
        self.jobs, self.tickets = {}, {}
        self.lock = threading.RLock()
        self.q = queue.Queue(maxsize=8)
        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()

    def submit(self, body):
        kind = body.get('kind')
        if kind not in ('asr', 'notes', 'refine'):
            raise UserError('未知任务类型。')
        key = lesson_key(body.get('course_id', ''), body.get('sub_id', ''))
        doc = self.store.read(key)
        if kind == 'notes' and (not doc or not doc['segments']):
            raise UserError('请先生成或导入字幕。')
        if kind == 'notes' and not body.get('consent'):
            raise UserError('需要明确同意把字幕发送到 DeepSeek，并接受 API 费用。')
        if kind == 'notes' and not os.getenv('DEEPSEEK_API_KEY'):
            raise UserError('尚未在本机配置 DEEPSEEK_API_KEY。')
        if kind == 'refine':
            from .refine import select_rows
            if not doc or not doc['segments']:
                raise UserError('请先生成或导入字幕。')
            if body.get('consent') is not True:
                raise UserError('请明确同意把候选文字、邻近字幕和课程术语发送到 DeepSeek，并接受 API 费用。')
            if not os.getenv('DEEPSEEK_API_KEY'):
                raise UserError('尚未在本机配置 DEEPSEEK_API_KEY。')
            revision = body.get('revision')
            if isinstance(revision, bool) or not isinstance(revision, int) or revision != doc['revision']:
                raise Conflict('字幕已变化；请保存并重新载入后校对。')
            select_rows(doc, body)
            if not (self.root / 'audio' / (file_key(key) + '.wav')).is_file():
                raise UserError('本课尚无本机音频，请先生成字幕以缓存音频；仅导入 JSON 不能进行语音校对。')
            if importlib.util.find_spec('faster_whisper') is None or importlib.util.find_spec('whisperx') is None:
                raise UserError('尚未安装语音候选或对齐依赖，请检查现有 WhisperX 环境。')
        if kind == 'asr':
            media_url(body.get('url', ''))
            if body.get('media_type') not in ('mp4', 'hls'):
                raise UserError('请选择 MP4 或 HLS 媒体。')
            if not shutil.which('ffmpeg'):
                raise UserError('尚未安装 ffmpeg。')
            if importlib.util.find_spec('whisperx') is None:
                raise UserError('尚未安装 WhisperX。请先运行环境诊断。')
        with self.lock:
            if any(j['lesson_key'] == key and j['status'] in ('queued', 'running') for j in self.jobs.values()):
                raise Conflict('本课次已有任务在运行。')
            jid = secrets.token_hex(16)
            job = {'id': jid, 'kind': kind, 'lesson_key': key, 'status': 'queued',
                   'message': '等待本机工作队列', 'progress': 0, 'cancel': False}
            self.jobs[jid] = job
            # Private payload stays exclusively in queue/worker RAM, separate from observable job status.
            try:
                self.q.put_nowait((jid, dict(body), doc, doc['revision'] if doc else 0))
            except queue.Full:
                del self.jobs[jid]
                raise UserError('任务队列已满。') from None
            return dict(job)

    def update(self, jid, message, progress):
        with self.lock:
            self.jobs[jid].update(message=message, progress=progress)

    def commit_asr(self, doc, revision, wav, cancelled=lambda: False):
        """Commit a successful ASR result with its audio; rollback on save failure."""
        key = lesson_key(doc['course_id'], doc['sub_id'])
        destination = self.root / 'audio' / (file_key(key) + '.wav')
        nonce = secrets.token_hex(8)
        staged = destination.with_name(destination.stem + '.staged-' + nonce)
        previous = destination.with_name(destination.stem + '.previous-' + nonce)
        committed = False
        try:
            shutil.copyfile(wav, staged)
            with self.store.lock:
                if cancelled():
                    raise UserError('任务已取消；字幕与音频均未覆盖。')
                current = self.store.read(key)
                if (current['revision'] if current else 0) != revision:
                    raise Conflict('识别期间字幕已变化；识别结果与音频均未覆盖，请重新载入。')
                had_previous = destination.exists()
                if had_previous:
                    os.replace(destination, previous)
                try:
                    os.replace(staged, destination)
                    saved = self.store.save(doc, revision)
                    committed = True
                    return saved
                except Exception:
                    if had_previous:
                        os.replace(previous, destination)
                    else:
                        destination.unlink(missing_ok=True)
                    raise
        finally:
            for leftover in ([staged, previous] if committed else [staged]):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass  # A download may temporarily hold a previous WAV open on Windows.

    def worker(self):
        while True:
            jid, payload, doc, revision = self.q.get()
            client = None
            try:
                with self.lock:
                    job = self.jobs[jid]
                    job['status'] = 'running'
                stop = lambda: self.jobs[jid]['cancel']
                progress = lambda m, p: self.update(jid, m, p)
                if stop():
                    raise UserError('任务已取消。')
                if payload['kind'] == 'notes':
                    from .notes import generate
                    notes = generate(doc, progress, stop)
                    if stop():
                        raise UserError('任务已取消。')
                    self.store.save_notes(job['lesson_key'], notes, source_hash(doc))
                elif payload['kind'] == 'refine':
                    from .refine import generate
                    wav = self.root / 'audio' / (file_key(job['lesson_key']) + '.wav')
                    run = generate(doc, wav, payload, progress, stop)
                    if stop():
                        raise UserError('任务已取消；本批校对建议未保存。')
                    updated = dict(doc)
                    updated['refinements'] = [*doc.get('refinements', []), run]
                    self.store.save(updated, revision)
                else:
                    from .asr import transcribe
                    with tempfile.TemporaryDirectory(prefix='pku-replay-') as tmp:
                        client = MediaClient(payload.pop('cookie', ''), stop)
                        media = acquire(payload['url'], payload['media_type'], client, tmp, progress)
                        client.cookie = ''
                        progress('提取 16 kHz 单声道音频（保留静音与原始时间轴）', 35)
                        wav = Path(tmp) / 'audio.wav'
                        extract_audio(media, wav, stop)
                        if stop():
                            raise UserError('任务已取消。')
                        cues, warnings = transcribe(wav, progress, stop, course_id=payload['course_id'])
                        if stop():
                            raise UserError('任务已取消。')
                        speakers = {s['speaker']: s['speaker'] if s['speaker'] != 'UNKNOWN' else '未知说话人' for s in cues}
                        updated = {'course_id': payload['course_id'], 'sub_id': payload['sub_id'],
                                   'title': payload.get('title', ''), 'segments': cues, 'speakers': speakers,
                                   'source': 'whisperx', 'warnings': warnings}
                        self.commit_asr(updated, revision, wav, stop)
                with self.lock:
                    message = ('校对完成；建议已保存，请在“AI 校对”中回听并接受修改。原字幕尚未替换。'
                               if payload['kind'] == 'refine' else '完成；字幕与笔记已保存到本机')
                    job.update(status='done', progress=100, message=message)
            except UserError as e:
                with self.lock:
                    self.jobs[jid].update(status='cancelled' if self.jobs[jid]['cancel'] else 'error', message=str(e))
            except Exception:
                # Third-party exceptions can contain credentials or signed URLs; do not print them.
                with self.lock:
                    self.jobs[jid].update(status='error', message='本机处理失败；请运行诊断，核对模型、显存、网络和剩余磁盘。')
            finally:
                if client:
                    client.cookie = ''
                payload.clear()
                self.q.task_done()


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass  # Request URLs and headers may contain a short-lived audio ticket.

    def origin_allowed(self):
        origin = self.headers.get('Origin', '')
        return not origin or bool(re.fullmatch(r'chrome-extension://[a-p]{32}', origin))

    def guard(self, auth=True):
        if self.headers.get('Host') not in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'):
            raise PermissionError('拒绝非本机 Host。')
        if not self.origin_allowed():
            raise PermissionError('仅允许浏览器扩展或本机客户端。')
        token = self.headers.get('Authorization', '').removeprefix('Bearer ')
        if auth and not secrets.compare_digest(token, self.server.token):
            raise PermissionError('本机配对令牌不正确；请在扩展设置中重新配对。')

    def cors(self):
        origin = self.headers.get('Origin', '')
        if origin and self.origin_allowed():
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')
        self.send_header('Cache-Control', 'no-store')

    def reply(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.cors()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get('Content-Length', '0'))
        if not 0 < n <= 24 * 1024**2:
            raise UserError('请求体为空或超过 24 MiB。')
        data = json.loads(self.rfile.read(n))
        if not isinstance(data, dict):
            raise UserError('请求体必须为 JSON 对象。')
        return data

    def do_OPTIONS(self):
        try:
            self.guard(auth=False)
            self.send_response(204)
            self.cors()
            self.send_header('Access-Control-Allow-Headers', 'Authorization,Content-Type')
            self.send_header('Access-Control-Allow-Methods', 'GET,POST,PUT,OPTIONS')
            self.send_header('Access-Control-Allow-Private-Network', 'true')
            self.send_header('Content-Length', '0')
            self.end_headers()
        except PermissionError as e:
            self.reply({'error': str(e)}, 403)

    def dispatch(self):
        path = unquote(urlsplit(self.path).path)
        c = self.server.companion
        if path.startswith('/audio/') and self.command == 'GET':
            self.guard(auth=False)
            ticket = path.split('/')[-1]
            with c.lock:
                record = c.tickets.pop(ticket, None)
            if not record or record[1] < time.time():
                raise UserError('音频下载链接已失效，请重新导出。')
            p = c.root / 'audio' / (file_key(record[0]) + '.wav')
            self.send_response(200)
            self.cors()
            self.send_header('Content-Type', 'audio/wav')
            self.send_header('Content-Disposition', 'attachment; filename="pku-lesson.wav"')
            self.send_header('Content-Length', str(p.stat().st_size))
            self.end_headers()
            with p.open('rb') as f:
                shutil.copyfileobj(f, self.wfile)
            return
        self.guard()
        if path == '/health' and self.command == 'GET':
            self.reply({'ok': True, 'version': '0.2.0', 'refinement': True,
                        'asr_model': os.getenv('ASR_MODEL', 'small'), 'ffmpeg': bool(shutil.which('ffmpeg')),
                        'whisperx': importlib.util.find_spec('whisperx') is not None,
                        'diarization_configured': bool(os.getenv('HF_TOKEN')),
                        'deepseek_configured': bool(os.getenv('DEEPSEEK_API_KEY'))})
        elif path == '/v1/jobs' and self.command == 'POST':
            self.reply(c.submit(self.body()), 202)
        elif path == '/v1/jobs' and self.command == 'GET':
            with c.lock:
                self.reply({'jobs': list(c.jobs.values())})
        elif re.fullmatch('/v1/jobs/[a-f0-9]{32}', path):
            jid = path.split('/')[-1]
            with c.lock:
                job = c.jobs.get(jid)
                if not job:
                    self.reply({'error': '任务不存在；服务重启后需要重新提交。'}, 404)
                elif self.command == 'POST':
                    job['cancel'] = True
                    self.reply(dict(job))
                else:
                    self.reply(dict(job))
        elif re.fullmatch(r'/v1/lessons/\d{1,20}:\d{1,20}/archive-reviews', path) and self.command == 'POST':
            key = path.split('/')[-2]
            self.reply(c.store.archive_reviews(key, self.body().get('revision')))
        elif re.fullmatch(r'/v1/lessons/\d{1,20}:\d{1,20}/review', path) and self.command == 'POST':
            key = path.split('/')[-2]
            b = self.body()
            self.reply({'document': c.store.review(key, b.get('run_id'), b.get('cue_id'),
                                                  b.get('decision'), b.get('revision'))})
        elif re.fullmatch(r'/v1/lessons/\d{1,20}:\d{1,20}', path):
            key = path.split('/')[-1]
            if self.command == 'GET':
                self.reply({'document': c.store.read(key)})
            elif self.command == 'PUT':
                b = self.body()
                d = b['document']
                if lesson_key(d.get('course_id'), d.get('sub_id')) != key:
                    raise UserError('字幕文档与目标课次不一致。')
                self.reply({'document': c.store.save(d, b.get('revision', 0))})
            else:
                self.reply({'error': '不支持的方法。'}, 405)
        elif path == '/v1/audio-ticket' and self.command == 'POST':
            b = self.body()
            key = lesson_key(b.get('course_id'), b.get('sub_id'))
            p = c.root / 'audio' / (file_key(key) + '.wav')
            if not p.exists():
                raise UserError('尚无音频。请先运行音频转写任务。')
            ticket = secrets.token_urlsafe(24)
            with c.lock:
                c.tickets = {k: v for k, v in c.tickets.items() if v[1] > time.time()}
                c.tickets[ticket] = (key, time.time() + 60)
            self.reply({'path': '/audio/' + ticket})
        else:
            self.reply({'error': '接口不存在。'}, 404)

    def handle_request(self):
        try:
            self.dispatch()
        except PermissionError as e:
            self.reply({'error': str(e)}, 403)
        except Conflict as e:
            self.reply({'error': str(e)}, 409)
        except UserError as e:
            self.reply({'error': str(e)}, 400)
        except (ValueError, KeyError, TypeError, AttributeError):
            self.reply({'error': '请求格式不正确。'}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.reply({'error': '本机服务内部错误。'}, 500)

    do_GET = handle_request
    do_POST = handle_request
    do_PUT = handle_request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data', default=str(Path(__file__).resolve().parents[1] / 'data'))
    args = parser.parse_args()
    load_env(Path(__file__).resolve().parents[1] / '.env')
    root = Path(args.data)
    root.mkdir(parents=True, exist_ok=True)
    token_file = root / 'pairing-token.txt'
    if not token_file.exists():
        token_file.write_text(secrets.token_urlsafe(32), 'utf-8')
        try:
            token_file.chmod(0o600)
        except OSError:
            pass
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.token = token_file.read_text('utf-8').strip()
    server.companion = Companion(root)
    print(f'PKU Replay Assistant http://127.0.0.1:{args.port}', flush=True)
    print(f'本机配对令牌（仅填入你自己的扩展设置）：{server.token}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
