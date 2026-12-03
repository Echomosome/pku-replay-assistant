"""Authenticated media acquisition; only the observed PKU resource host is allowed."""
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request, ProxyHandler
from urllib.error import HTTPError, URLError
from .model import UserError

MEDIA_HOST = "resourcese.pku.edu.cn"
MAX_BYTES = 8 * 1024**3


def media_url(url):
    try:
        p = urlsplit(url)
        ok = p.scheme == "https" and p.hostname == MEDIA_HOST and p.port in (None, 443)
        ok = ok and not p.username and not p.password and not p.fragment
    except (ValueError, TypeError):
        ok = False
    if not ok or any(c in url for c in '\r\n<>'):
        raise UserError("媒体地址必须是当前资料中的 HTTPS resourcese.pku.edu.cn 地址。")
    return url


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        media_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class MediaClient:
    def __init__(self, cookie="", cancelled=lambda: False):
        if len(cookie) > 20000 or '\r' in cookie or '\n' in cookie:
            raise UserError("媒体 Cookie 格式不正确。")
        self.cookie = cookie  # memory only; never serialized, logged or passed to ffmpeg
        self.cancelled = cancelled
        self.opener = build_opener(ProxyHandler({}), SafeRedirect())

    def check(self):
        if self.cancelled():
            raise UserError("任务已取消。")

    def get(self, url, target=None, limit=MAX_BYTES):
        media_url(url)
        if target:
            return self.download(url, target, limit)
        for attempt in range(3):
            self.check()
            try:
                req = Request(url, headers={"Cookie": self.cookie,
                    "Referer": "https://onlineroomse.pku.edu.cn/", "User-Agent": "PKU-Replay-Assistant/0.1"})
                with self.opener.open(req, timeout=40) as r:
                    media_url(r.url)
                    # Partial MP4 without an explicit Range is unsafe to treat as the full file.
                    if r.status == 206:
                        m = re.fullmatch(r"bytes 0-(\d+)/(\d+)", r.headers.get("Content-Range", ""))
                        if not m or int(m[1]) + 1 != int(m[2]):
                            raise UserError("服务器仅返回部分媒体；未把残缺文件送入识别。请刷新播放页后重试。")
                    size = 0
                    data = bytearray()
                    f = open(target, "wb") if target else None
                    try:
                        while True:
                            self.check()
                            chunk = r.read(256 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > limit:
                                raise UserError("媒体响应超过本机安全上限。")
                            if f:
                                f.write(chunk)
                            else:
                                data.extend(chunk)
                    finally:
                        if f:
                            f.close()
                    expected = r.headers.get("Content-Length")
                    if expected and size != int(expected):
                        raise URLError("incomplete response")
                    return bytes(data) if not target else size
            except HTTPError as e:
                if e.code in (401, 403):
                    raise UserError("媒体授权已失效；请在教学网重新打开该课次后重试。") from None
                if attempt == 2 or e.code not in (408, 429, 500, 502, 503, 504):
                    raise UserError(f"媒体请求失败（HTTP {e.code}）。") from None
            except (URLError, OSError):
                if attempt == 2:
                    raise UserError("媒体下载失败；请检查本机网络和教学网登录态。") from None
            time.sleep(.4 * (attempt + 1))

    def download(self, url, target, limit=MAX_BYTES):
        """Accept full responses and sequential HTTP 206 ranges; never join overlapping ranges."""
        media_url(url)
        for attempt in range(3):
            offset, total = 0, None
            try:
                with open(target, 'wb') as out:
                    for _ in range(20000):
                        self.check()
                        headers = {"Cookie": self.cookie, "Referer": "https://onlineroomse.pku.edu.cn/",
                                   "User-Agent": "PKU-Replay-Assistant/0.1", "Accept-Encoding": "identity"}
                        if offset:
                            headers['Range'] = f'bytes={offset}-'
                        with self.opener.open(Request(url, headers=headers), timeout=40) as r:
                            media_url(r.url)
                            expected = r.headers.get('Content-Length')
                            if r.status == 206:
                                m = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', r.headers.get('Content-Range', ''))
                                if not m or int(m[1]) != offset or not int(m[1]) <= int(m[2]) < int(m[3]):
                                    raise UserError('MP4 Range 返回范围不连续；未拼接残缺媒体。')
                                if total is not None and total != int(m[3]):
                                    raise UserError('下载期间媒体长度发生变化。')
                                total = int(m[3]); expected = int(m[2])-int(m[1])+1
                                if total > limit:
                                    raise UserError('MP4 媒体超过大小上限。')
                            elif r.status == 200 and offset == 0:
                                total = int(expected) if expected else None
                            else:
                                raise UserError('服务器未按请求返回 MP4 Range；请刷新登录态后重试。')
                            read = 0
                            while True:
                                self.check()
                                data = r.read(256*1024)
                                if not data:
                                    break
                                read += len(data)
                                if offset+read > limit:
                                    raise UserError('MP4 媒体超过大小上限。')
                                out.write(data)
                            if expected is not None and read != int(expected):
                                raise URLError('incomplete range')
                            if not read:
                                raise UserError('MP4 下载返回空内容。')
                            offset += read
                            if r.status == 200 or offset == total:
                                return offset
                    raise UserError('MP4 Range 分块过多。')
            except HTTPError as e:
                if e.code in (401, 403):
                    raise UserError('媒体授权已失效；请在教学网重新打开该课次后重试。') from None
                if attempt == 2 or e.code not in (408,429,500,502,503,504):
                    raise UserError(f'MP4 下载失败（HTTP {e.code}）。') from None
            except (URLError, OSError):
                if attempt == 2:
                    raise UserError('MP4 下载失败；请检查本机网络。') from None
            time.sleep(.4*(attempt+1))


def attrs(line):
    return {k: (v[1:-1] if v.startswith('"') else v)
            for k, v in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.split(':', 1)[1])}


def parse_playlist(text, base):
    if not text.lstrip().startswith("#EXTM3U"):
        raise UserError("返回内容不是 HLS 清单，可能登录已失效。")
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if any(x.startswith(("#EXT-X-MAP", "#EXT-X-BYTERANGE", "#EXT-X-DISCONTINUITY")) for x in lines):
        raise UserError("此 HLS 使用 fMP4、字节范围或时间线断点，v0.1 暂停处理以避免字幕错位。")
    sequence, key, epoch, duration, segments, variants = 0, None, 0, None, [], []
    variant = None
    for x in lines:
        if x.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = int(x.split(':', 1)[1])
        elif x.startswith("#EXT-X-STREAM-INF:"):
            variant = attrs(x)
        elif x.startswith("#EXT-X-KEY:"):
            a = attrs(x)
            method = a.get("METHOD")
            if method == "NONE":
                key = None
            elif method == "AES-128" and a.get("KEYFORMAT", "identity") == "identity":
                if "URI" not in a:
                    raise UserError("AES-128 清单缺少密钥地址。")
                iv = a.get("IV")
                if iv and not re.fullmatch(r"0[xX][0-9a-fA-F]{1,32}", iv):
                    raise UserError("HLS IV 格式错误。")
                epoch += 1
                key = {"uri": media_url(urljoin(base, a["URI"])), "iv": iv, "epoch": epoch}
            else:
                raise UserError("仅支持已授权的普通 AES-128 HLS；此加密格式未实现。")
        elif x.startswith("#EXTINF:"):
            duration = float(x.split(':', 1)[1].split(',')[0])
        elif not x.startswith('#'):
            url = media_url(urljoin(base, x))
            if variant is not None:
                variants.append((int(variant.get("BANDWIDTH", 0)), url))
                variant = None
            else:
                if duration is None or not 0 < duration < 3600:
                    raise UserError("HLS 分段时长不正确。")
                segments.append({"url": url, "key": key, "sequence": sequence + len(segments), "duration": duration})
                duration = None
    if segments and "#EXT-X-ENDLIST" not in lines:
        raise UserError("当前是直播或未结束的 HLS，v0.1 仅处理完整课程回放。")
    if len(segments) > 20000:
        raise UserError("HLS 分段过多。")
    return segments, variants


def decrypt_segment(data, key, iv):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.padding import PKCS7
    if len(key) != 16 or len(iv) != 16 or not data or len(data) % 16:
        raise UserError("AES-128 密钥或分段长度不正确。")
    d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    raw = d.update(data) + d.finalize()
    try:
        p = PKCS7(128).unpadder()
        return p.update(raw) + p.finalize()
    except ValueError:
        raise UserError("HLS 解密校验失败，可能密钥已失效。") from None


def acquire(url, kind, client, folder, progress):
    media_url(url)
    path = Path(folder) / ("media.ts" if kind == "hls" else "media.mp4")
    if kind == "mp4":
        progress("下载 MP4（大课次可能数百 MB）", 2)
        client.get(url, path)
        return path
    for _ in range(4):
        segments, variants = parse_playlist(client.get(url, limit=4*1024**2).decode("utf-8-sig"), url)
        if segments:
            break
        if not variants:
            raise UserError("HLS 清单没有分段。")
        # Lower bandwidth reduces local transfer when the master has no separate audio rendition.
        url = min(variants)[1]
    else:
        raise UserError("HLS 嵌套层级过多。")
    keys, total = {}, 0
    with path.open('wb') as out:
        for i, seg in enumerate(segments):
            client.check()
            data = client.get(seg["url"], limit=256*1024**2)
            k = seg["key"]
            if k:
                if k["epoch"] not in keys:
                    keys[k["epoch"]] = client.get(k["uri"], limit=1024)
                iv = int(k["iv"], 16).to_bytes(16, 'big') if k["iv"] else seg["sequence"].to_bytes(16, 'big')
                data = decrypt_segment(data, keys[k["epoch"]], iv)
            total += len(data)
            if total > MAX_BYTES:
                raise UserError("媒体总量超过 8 GiB。")
            out.write(data)
            progress(f"下载 HLS 分段 {i+1}/{len(segments)}", 2 + int(30*(i+1)/len(segments)))
    keys.clear()
    return path


def extract_audio(media, wav, cancelled=lambda: False):
    # No network protocols, secrets, arbitrary executable paths or shell interpolation.
    cmd = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
           '-protocol_whitelist', 'file,pipe', '-i', str(media), '-map', '0:a:0',
           '-vn', '-af', 'aresample=async=1:first_pts=0',
           '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(wav)]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        raise UserError("未找到 ffmpeg；请先安装并加入 PATH。") from None
    while p.poll() is None:
        if cancelled():
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            raise UserError("任务已取消。")
        time.sleep(.2)
    if p.returncode:
        raise UserError("音轨提取失败；请检查是否存在音轨或媒体是否完整。")
