"""Validated, reversible subtitle proposals. Alignment is not evidence of correctness."""
import copy
import math
import re
from .model import UserError, Conflict, clean_words

MAX_RUNS = 20
MAX_ITEMS = 120
STATES = {'pending', 'accepted', 'rejected', 'restored', 'unchanged', 'uncertain'}


def text(value, limit, label):
    if not isinstance(value, str) or len(value) > limit:
        raise UserError(f'{label}格式不正确或过长。')
    return value


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def snapshot(row):
    if not isinstance(row, dict):
        raise UserError('字幕修订快照必须是对象。')
    start, end = row.get('start'), row.get('end')
    if not finite(start) or not finite(end) or not 0 <= start < end <= 86400:
        raise UserError('字幕修订时间不合法。')
    result = {'start': start, 'end': end, 'text': text(row.get('text'), 12000, '字幕文本'),
              'speaker': text(row.get('speaker', 'UNKNOWN'), 100, '说话人编号'),
              'timing_quality': text(row.get('timing_quality', 'imported'), 40, '时间精度')}
    if 'words' in row:
        words = row['words']
        if not isinstance(words, list) or len(words) > 12000:
            raise UserError('修订字词时间格式不正确。')
        clean, previous = [], start
        for w in words:
            if not isinstance(w, dict):
                raise UserError('修订字词格式不正确。')
            a, b = w.get('start'), w.get('end')
            if not finite(a) or not finite(b) or not start <= a <= b <= end or a < previous:
                raise UserError('字词时间超出字幕范围或顺序错误。')
            clean.append({'word': text(w.get('word'), 200, '字词'), 'start': a, 'end': b})
            previous = a
        result['words'] = clean
    return result


def source_snapshot(row):
    """Read old subtitle documents without trusting invalid pre-v0.2 word times."""
    row = copy.deepcopy(row)
    if 'words' in row:
        words = clean_words(row['words'], row.get('start', 0), row.get('end', 0))
        if words is None:
            row.pop('words')
            row['timing_quality'] = 'segment_needs_review'
        else:
            row['words'] = words
    return snapshot(row)


def validate_refinements(value):
    if not isinstance(value, list) or len(value) > MAX_RUNS:
        raise UserError(f'校对历史格式错误；每份文档最多保留 {MAX_RUNS} 批，请先导出备份。')
    runs, run_ids = [], set()
    for run in value:
        if not isinstance(run, dict):
            raise UserError('校对记录必须是对象。')
        rid = run.get('id')
        if not isinstance(rid, str) or not re.fullmatch(r'[a-f0-9]{32}', rid) or rid in run_ids:
            raise UserError('校对批次 ID 不合法或重复。')
        run_ids.add(rid)
        start, end = run.get('start'), run.get('end')
        if not finite(start) or not finite(end) or not 0 <= start < end <= 86400:
            raise UserError('校对区间不合法。')
        clean = {'id': rid, 'created_at': text(run.get('created_at', ''), 40, '创建时间'),
                 'asr_model': text(run.get('asr_model', ''), 100, '识别模型'),
                 'model': text(run.get('model', ''), 100, '语言模型'),
                 'start': start, 'end': end, 'context': text(run.get('context', ''), 4000, '课程术语'),
                 'items': []}
        items = run.get('items')
        if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
            raise UserError('校对条目数量不正确。')
        cue_ids = set()
        for item in items:
            if not isinstance(item, dict):
                raise UserError('校对条目格式错误。')
            cid = item.get('cue_id')
            if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', cid) or cid in cue_ids:
                raise UserError('校对字幕 ID 不合法或重复。')
            cue_ids.add(cid)
            original = snapshot(item.get('original'))
            candidates = item.get('candidates')
            if not isinstance(candidates, list) or not 1 <= len(candidates) <= 6:
                raise UserError('识别候选数量不正确。')
            candidates_clean, candidate_ids = [], set()
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    raise UserError('识别候选格式错误。')
                ident = candidate.get('id')
                score = candidate.get('score')
                if not isinstance(ident, str) or not re.fullmatch(r'c[0-5]', ident) or ident in candidate_ids:
                    raise UserError('识别候选 ID 不正确。')
                if score is not None and not finite(score):
                    raise UserError('识别候选分数不是有限数。')
                candidate_ids.add(ident)
                candidates_clean.append({'id': ident, 'text': text(candidate.get('text'), 12000, '候选文本'),
                                         'score': score, 'source': text(candidate.get('source'), 100, '候选来源')})
            if candidates_clean[0]['id'] != 'c0' or candidates_clean[0]['text'] != original['text']:
                raise UserError('候选 c0 必须保留原文。')
            selected = item.get('selected_id')
            if selected is not None and (not isinstance(selected, str) or selected not in candidate_ids):
                raise UserError('校对引用了不存在的候选。')
            state = item.get('status')
            if not isinstance(state, str) or state not in STATES:
                raise UserError('校对状态不正确。')
            proposed = snapshot(item['proposed']) if item.get('proposed') is not None else None
            if proposed:
                candidate = next((x for x in candidates_clean if x['id'] == selected), None)
                if not candidate or proposed['text'] != candidate['text'] or proposed['speaker'] != original['speaker']:
                    raise UserError('修订必须来自现有候选，且不能改变说话人。')
                if not original['start'] <= proposed['start'] < proposed['end'] <= original['end']:
                    raise UserError('修订时间必须位于原字幕区间内。')
            if state in {'pending', 'accepted', 'rejected', 'restored'} and (not proposed or proposed['text'] == original['text']):
                raise UserError('修改状态必须对应一条实际文本修改。')
            if state in {'unchanged', 'uncertain'} and proposed:
                raise UserError('未修改的条目不应携带修订稿。')
            risks = item.get('risks', [])
            if not isinstance(risks, list) or len(risks) > 20:
                raise UserError('校对提示格式不正确。')
            clean['items'].append({'cue_id': cid, 'original': original, 'candidates': candidates_clean,
                'selected_id': selected, 'proposed': proposed, 'status': state,
                'reason': text(item.get('reason', ''), 1000, '校对理由'),
                'risks': [text(x, 300, '校对提示') for x in risks]})
        runs.append(clean)
    return runs


def risk_flags(before, after):
    """Conservative flags, not a correctness classifier or calibrated confidence."""
    flags = []
    from difflib import SequenceMatcher
    sensitive = r'不|没|无|非|未|否|不能|并非|not|never|no|所有|任意|存在|唯一|至少|至多|仅|只有|如果|当且仅当'
    if re.findall(sensitive, before, flags=re.I) != re.findall(sensitive, after, flags=re.I):
        flags.append('否定词或条件发生变化，请回听核对')
    symbols = r'[0-9零〇一二两三四五六七八九十百千万亿点负正]|[=<>≤≥≠+−*/^√∑∫∞∀∃%]|[A-Za-z]'
    if re.findall(symbols, before) != re.findall(symbols, after):
        flags.append('数字、英文或公式符号发生变化，请回听核对')
    if SequenceMatcher(None, before, after, autojunk=False).ratio() < .65:
        flags.append('改动较大，可能涉及漏听、断句或重写')
    return flags


def apply_review(doc, run_id, cue_id, decision):
    if not isinstance(decision, str) or decision not in {'accept', 'reject', 'restore'}:
        raise UserError('未知校对操作。')
    updated = copy.deepcopy(doc)
    run = next((r for r in updated.get('refinements', []) if r['id'] == run_id), None)
    item = next((i for i in run['items'] if i['cue_id'] == cue_id), None) if run else None
    cue = next((s for s in updated['segments'] if s['id'] == cue_id), None)
    if not item or not cue:
        raise UserError('校对记录或对应字幕不存在。')
    required = 'accepted' if decision == 'restore' else 'pending'
    if item['status'] != required:
        raise Conflict('这条建议已处理或没有可用修订，请重新载入。')
    if decision == 'reject':
        item['status'] = 'rejected'
        return updated
    expected = item['proposed'] if decision == 'restore' else item['original']
    if source_snapshot(cue) != expected:
        raise Conflict('这条字幕已被修改；旧建议不能覆盖新内容，请重新校对。')
    replacement = item['original'] if decision == 'restore' else item['proposed']
    cue.clear()
    cue.update(id=cue_id, **copy.deepcopy(replacement))
    item['status'] = 'restored' if decision == 'restore' else 'accepted'
    updated['segments'].sort(key=lambda s: s['start'])
    return updated
