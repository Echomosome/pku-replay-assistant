"""Bounded N-best acoustic decoding and proposal-only forced alignment.

The CTranslate2 scores are length-normalized decoder scores, not calibrated
probabilities.  Context is deliberately *not* injected into acoustic decoding:
the separate text judge receives course context without turning it into audio
evidence.  No model is imported or downloaded until a non-silent clip is decoded.
"""
import gc
import math
import os
import re
import sys
import wave
import zlib

from .alignment import align_transcript
from .model import UserError


SAMPLE_RATE = 16000
MAX_CLIP_SECONDS = 28.0
SUPPORTED_MODELS = ("small", "medium", "large-v3", "large-v3-turbo")


def _finite(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _release_memory():
    gc.collect()
    # Do not import torch merely to run a CPU-only candidate decoder.
    torch = sys.modules.get("torch")
    if torch is not None:
        try:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


def _read_clip(wav, start, end):
    """Seek directly to a bounded mono PCM clip; return samples and real offset."""
    if not all(_finite(t) for t in (start, end)) or not 0 <= start < end:
        raise UserError("语音候选的时间区间不正确。")
    if end - start > MAX_CLIP_SECONDS + 1e-6:
        raise UserError("单条候选识别最多处理 28 秒，请先拆分较长字幕。")
    try:
        import numpy as np
        with wave.open(str(wav), "rb") as audio:
            if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth(), audio.getcomptype()) != (16000, 1, 2, "NONE"):
                raise UserError("候选识别需要本机保存的 16 kHz 单声道 PCM WAV。")
            first = round(start * SAMPLE_RATE)
            last = round(end * SAMPLE_RATE)
            # A user-edited timestamp beyond the cached audio is not silently clamped.
            if first >= audio.getnframes() or last > audio.getnframes() + 1 or last <= first:
                raise UserError("字幕时间超出本机音频范围，请先核对时间。")
            last = min(last, audio.getnframes())
            audio.setpos(first)
            raw = audio.readframes(last - first)
        if len(raw) != (last - first) * 2:
            raise UserError("本机音频读取不完整，请重新获取音频。")
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0, first / SAMPLE_RATE
    except UserError:
        raise
    except Exception:
        raise UserError("无法读取本机音频，请检查 WAV 文件及 ASR 依赖。") from None


class WhisperCandidates:
    """One lazily loaded Whisper instance, explicitly unloaded on context exit."""

    def __init__(self, model_name, n_best=4):
        if model_name not in SUPPORTED_MODELS:
            raise UserError("不支持的候选识别模型。")
        if isinstance(n_best, bool) or not isinstance(n_best, int) or not 1 <= n_best <= 5:
            raise UserError("候选数量必须在 1 到 5 之间。")
        self.model_name = model_name
        self.n_best = n_best
        self._model = None
        self._tokenizer = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def close(self):
        model = self._model
        self._model = None
        self._tokenizer = None
        if model is not None:
            try:
                model.model.unload_model()
            except Exception:
                pass
            del model
        _release_memory()

    def _load(self):
        if self._model is not None:
            return
        try:
            from faster_whisper import WhisperModel
            from faster_whisper.tokenizer import Tokenizer
            device = os.getenv("ASR_DEVICE", "cpu")
            compute = os.getenv("ASR_COMPUTE_TYPE", "int8" if device == "cpu" else "float16")
            kw = {"device": device, "compute_type": compute}
            if os.getenv("HF_HUB_CACHE"):
                kw["download_root"] = os.environ["HF_HUB_CACHE"]
            self._model = WhisperModel(self.model_name, **kw)
            self._tokenizer = Tokenizer(self._model.hf_tokenizer,
                                        self._model.model.is_multilingual,
                                        task="transcribe", language="zh")
        except Exception:
            self.close()
            raise UserError("候选识别模型加载失败，请检查模型下载、CUDA 和剩余显存。") from None

    def decode(self, wav, start, end, context="", cancelled=lambda: False):
        """Return distinct actual beam hypotheses; cancellation/silence returns [].

        ``context`` is accepted for adapter compatibility, but never used as a
        decoder prompt.  Candidate text is evidence; course context is not.
        """
        if cancelled():
            return []
        audio, _ = _read_clip(wav, start, end)
        if len(audio) < 800 or not audio.any():
            return []
        self._load()
        if cancelled():
            return []
        try:
            from faster_whisper.audio import pad_or_trim
            from faster_whisper.transcribe import get_suppressed_tokens
            model, tokenizer = self._model, self._tokenizer
            # The released 1.2.1 encoder expects 3000 Mel frames, including for a
            # short clip. Padding is performed on features, not by truncating audio.
            features = pad_or_trim(model.feature_extractor(audio))
            encoded = model.encode(features)
            prompt = model.get_prompt(tokenizer, previous_tokens=[], without_timestamps=True)
            max_length = model.max_length
            result = model.model.generate(
                encoded, [prompt], beam_size=max(5, self.n_best),
                num_hypotheses=self.n_best, return_scores=True,
                return_no_speech_prob=True, length_penalty=1.0,
                max_length=max_length, suppress_blank=True,
                suppress_tokens=get_suppressed_tokens(tokenizer, [-1]),
                sampling_topk=1, sampling_temperature=1.0,
            )[0]
            if cancelled():
                return []
            # Conservatively abstain on likely non-speech. This can miss weak
            # distant speech; it does not license fabricated replacements.
            no_speech = float(result.no_speech_prob)
            if not math.isfinite(no_speech) or no_speech >= 0.6:
                return []
            candidates, seen = [], set()
            for i, ids in enumerate(result.sequences_ids):
                # CTranslate2 may omit the EOS token from sequences_ids. Reject
                # outputs at the length ceiling instead of requiring an EOS ID.
                if len(ids) >= max_length - len(prompt) - 1:
                    continue
                text = tokenizer.decode(ids).strip()
                identity = re.sub(r"\s+", " ", text)
                if not text or len(text) > 1000 or not any(c.isalnum() for c in text) or identity in seen:
                    continue
                raw = text.encode("utf-8")
                if len(raw) / len(zlib.compress(raw)) > 2.4:
                    continue
                score = float(result.scores[i]) if i < len(result.scores) else None
                if score is not None and not math.isfinite(score):
                    score = None
                candidates.append({"text": text, "score": score, "source": "whisper:" + self.model_name})
                seen.add(identity)
                if len(candidates) >= self.n_best:
                    break
            return candidates
        except UserError:
            raise
        except Exception:
            raise UserError("多候选语音解码失败；请检查 faster-whisper/CTranslate2 版本和显存。") from None


def _fallback(row):
    # Never reuse word times from the old text for a new proposed text.
    return {"start": row["start"], "end": row["end"], "text": row["text"],
            "speaker": row.get("speaker", "UNKNOWN"), "timing_quality": "segment_needs_review"}


def _letters(text):
    return "".join(c for c in text if c.isalnum()).casefold()


def _complete_alignment(result, row, offset, duration, metadata):
    """Only claim word alignment when every spoken character is accounted for."""
    segments = result.get("segments", [])
    chars = [c for s in segments for c in s.get("chars", [])]
    relevant = [c for c in chars if _letters(c.get("char", ""))]
    target = _letters(row["text"])
    dictionary = metadata.get("dictionary", {})
    if not target or _letters("".join(c.get("char", "") for c in relevant)) != target:
        return None
    # Some aligners assign a wildcard to unsupported digits/foreign characters.
    # Such a timestamp is not word-specific acoustic evidence.
    if any(c.get("char", "").lower() not in dictionary for c in relevant):
        return None
    if any(not all(_finite(c.get(t)) for t in ("start", "end")) for c in relevant):
        return None
    if any(not 0 <= c["start"] <= c["end"] <= duration + 0.002 for c in relevant):
        return None
    words = [w for s in segments for w in s.get("words", [])]
    if _letters("".join(w.get("word", "") for w in words)) != target:
        return None
    clean, previous = [], -1.0
    for word in words:
        if not _letters(word.get("word", "")):
            continue
        a, b = word.get("start"), word.get("end")
        if not all(_finite(v) for v in (a, b)) or not 0 <= a < b <= duration + 0.002 or a < previous:
            return None
        previous = a
        clean.append({"word": word["word"], "start": round(max(row["start"], offset + a), 6),
                      "end": round(min(row["end"], offset + b), 6)})
    if not clean or any(w["end"] <= w["start"] for w in clean):
        return None
    return {"text": row["text"], "start": clean[0]["start"], "end": clean[-1]["end"],
            "speaker": row.get("speaker", "UNKNOWN"), "words": clean,
            "timing_quality": "forced_alignment"}


def align_proposals(wav, rows, cancelled=lambda: False):
    """Align proposed text on bounded clips, adding original timeline offsets.

    Caller must close the candidate decoder before calling this function. The
    aligner is released before returning. Alignment is timing, not a correctness
    score, and neither creates nor changes a speaker identity.
    """
    rows = list(rows)
    result = {row["id"]: _fallback(row) for row in rows}
    if cancelled():
        raise UserError("任务已取消。")
    if not rows:
        return result
    model = None
    try:
        try:
            import whisperx
            device = os.getenv("ASR_DEVICE", "cpu")
            model, metadata = whisperx.load_align_model(language_code="zh", device=device)
        except Exception:
            if cancelled():
                raise UserError("任务已取消。") from None
            return result
        for row in rows:
            if cancelled():
                raise UserError("任务已取消。")
            try:
                clip, offset = _read_clip(wav, row["start"], row["end"])
                duration = len(clip) / SAMPLE_RATE
                aligned = align_transcript(
                    [{"start": 0.0, "end": duration, "text": row["text"]}],
                    model, metadata, clip, device, interpolate_method="ignore",
                    return_char_alignments=True,
                )
                complete = _complete_alignment(aligned, row, offset, duration, metadata)
                if complete:
                    result[row["id"]] = complete
            except Exception:
                # Incomplete or failed alignment keeps the original interval,
                # removes stale word times and explicitly marks uncertainty.
                pass
            if cancelled():
                raise UserError("任务已取消。")
        return result
    finally:
        if model is not None:
            del model
        _release_memory()
