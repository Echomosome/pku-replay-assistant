import hashlib
import math
import re


_WHITESPACE = re.compile(r"\s*")
_LATIN_OR_NUMBER = re.compile(r"[A-Za-z0-9]+(?:[.,_'’/+-][A-Za-z0-9]+)*")
_TRAILING_PUNCTUATION = "。！？!?.,，；;：:…、)]}）】”’」』"


class UserError(Exception):
    pass


class Conflict(UserError):
    pass


def lesson_key(course_id, sub_id):
    if not re.fullmatch(r"\d{1,20}", str(course_id)) or not re.fullmatch(r"\d{1,20}", str(sub_id)):
        raise UserError("课程与课次 ID 必须是数字。")
    return f"{course_id}:{sub_id}"


def file_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


def clean_words(words, start, end):
    """Invalid legacy/imported word timing never earns a precision claim."""
    if not isinstance(words, list) or not words or len(words) > 12000:
        return None
    result, previous = [], start
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get('word'), str) or len(word['word']) > 200:
            return None
        a, b = word.get('start'), word.get('end')
        if any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in (a, b)):
            return None
        if not start <= a <= b <= end or a < previous:
            return None
        result.append({'word': word['word'], 'start': a, 'end': b})
        previous = a
    return result


def validate_document(doc):
    if not isinstance(doc, dict):
        raise UserError("字幕文档必须是 JSON 对象。")
    key = lesson_key(doc.get("course_id", ""), doc.get("sub_id", ""))
    segs = doc.get("segments", [])
    if not isinstance(segs, list) or len(segs) > 100000:
        raise UserError("字幕条目过多或格式不正确。")
    ids = set()
    last = -1
    clean = []
    for s in segs:
        if not isinstance(s, dict):
            raise UserError("字幕条目必须是对象。")
        sid = str(s.get("id", ""))
        a, b = s.get("start"), s.get("end")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", sid) or sid in ids:
            raise UserError("字幕 ID 必须唯一，且只含字母、数字、下划线、短横线。")
        if any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in (a, b)):
            raise UserError("字幕时间必须是有限秒数。")
        if not 0 <= a < b <= 86400 or a < last:
            raise UserError("字幕需按开始时间排序，结束时间需大于开始时间且不超过 24 小时。")
        text = s.get("text", "")
        if not isinstance(text, str) or len(text) > 12000:
            raise UserError("单条字幕文本格式不正确或过长。")
        sp = str(s.get("speaker", "UNKNOWN"))[:100]
        row = {"id": sid, "start": a, "end": b, "text": text, "speaker": sp,
               "timing_quality": str(s.get("timing_quality", "imported"))[:40]}
        if "words" in s:
            words = clean_words(s['words'], a, b)
            if words is not None:
                row['words'] = words
            else:
                row['timing_quality'] = 'segment_needs_review'
        clean.append(row)
        ids.add(sid)
        last = a
    names = doc.get("speakers", {})
    if not isinstance(names, dict):
        raise UserError("说话人表必须是对象。")
    # Credentials, media URLs and page URLs are deliberately absent from this allowlist.
    result = {"schema_version": 2, "lesson_key": key, "course_id": str(doc["course_id"]),
            "sub_id": str(doc["sub_id"]), "title": str(doc.get("title", ""))[:500],
            "segments": clean, "speakers": {str(k)[:100]: str(v)[:100] for k, v in names.items()},
            "source": str(doc.get("source", "imported"))[:100],
            "warnings": [str(x)[:500] for x in doc.get("warnings", [])][:100]}
    if "refinements" in doc:
        from .review import validate_refinements
        result["refinements"] = validate_refinements(doc["refinements"])
    return result


def source_hash(doc):
    import json
    return hashlib.sha256(json.dumps([doc["segments"], doc["speakers"]],
                                    ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _word_spans(text, words):
    """Map alignment tokens back to their exact positions in the ASR text."""
    spans = []
    cursor = 0
    for word in words:
        fragment = word.get("word", "").strip()
        start = _WHITESPACE.match(text, cursor).end()
        if not fragment or not text.startswith(fragment, start):
            return None
        cursor = start + len(fragment)
        spans.append((start, cursor))
    return spans if not text[cursor:].strip() else None


def cues_from_whisper(result):
    """Split aligned words at speaker changes, sentence ends and readable lengths.

    Untimed text is kept as an entire source segment, never given invented word times.
    """
    cues = []
    for s in result.get("segments", []):
        text = s.get("text", "")
        words = s.get("words", [])
        timed = words and all(isinstance(w.get("start"), (int, float))
                              and isinstance(w.get("end"), (int, float)) for w in words)
        spans = _word_spans(text, words) if timed else None
        if not spans:
            if text.strip() and s.get("end", 0) > s.get("start", 0):
                cues.append({"start": float(s["start"]), "end": float(s["end"]),
                             "text": text.strip(), "speaker": s.get("speaker", "UNKNOWN"),
                             "timing_quality": "segment_needs_review"})
            continue

        inside_token = {position for match in _LATIN_OR_NUMBER.finditer(text)
                        for position in range(match.start() + 1, match.end())}
        speaker = s.get("speaker", "UNKNOWN")
        first = 0

        def flush(stop):
            group = words[first:stop]
            a = float(group[0]["start"])
            b = float(max(w["end"] for w in group))
            if b <= a:
                b = a + .01
            cues.append({"start": a, "end": b,
                         "text": text[spans[first][0]:spans[stop - 1][1]],
                         "speaker": group[0].get("speaker", speaker),
                         "timing_quality": "forced_alignment", "words": group})

        for i in range(1, len(words)):
            w = words[i]
            start, end = spans[i]
            speaker_changed = w.get("speaker", speaker) != words[first].get("speaker", speaker)
            sentence_ended = text[spans[i - 1][1] - 1] in "。！？!?"
            too_long = w["end"] - words[first]["start"] > 12 or end - spans[first][0] > 60
            can_split = start not in inside_token and text[start] not in _TRAILING_PUNCTUATION
            if speaker_changed or (can_split and (sentence_ended or too_long)):
                flush(i)
                first = i
        flush(len(words))
    cues.sort(key=lambda x: x["start"])
    return [{"id": f"s{i:06d}", **s} for i, s in enumerate(cues)]
