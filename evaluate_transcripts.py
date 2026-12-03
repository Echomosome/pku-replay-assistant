"""Offline, standard-library-only evaluation of exported subtitle JSON files.

No model, network call, audio upload, or third-party package is used. Only each
document's top-level ``segments`` are evaluated; pending AI proposals are ignored.
"""
import argparse
import json
import math
from pathlib import Path
import sys
import unicodedata


class EvaluationError(ValueError):
    """Invalid input or an evaluation that exceeds the bounded local workload."""


MATH_PUNCTUATION = frozenset("+-*/%=<>^_{}[]()|\\")
MAX_DP_CELLS = 25_000_000
POLICY = {
    "normalization": "Unicode NFKC; remove whitespace and Unicode punctuation, except mathematical punctuation and decimal/numeric separators between digits",
    "preserved": "case, Chinese characters (including negation), digits, Unicode symbols, +-*/%=<>^_{}[]()|\\, and .,: between adjacent digits",
    "cer": "Exact character Levenshtein distance / reference character count; may exceed 1. Empty-reference CER is null, with insertions still reported.",
    "edit_ties": "Among equally minimal paths: substitution, deletion, then insertion; equally minimal S/D/I decompositions can differ across tools.",
    "overall": "Concatenate ALL normalized cues in the supplied chronological order; missing and extra cue text is never filtered out. Cue boundaries do not contribute characters.",
    "cue_metrics": "Join exact cue IDs. Only meaningful when an ID still denotes the same utterance across files; these are not automatic cross-system alignments.",
    "speaker": "Explicit hypothesis-speaker to reference-speaker mapping required. Matched, annotated cue attribution error is NOT duration-weighted diarization error rate (DER).",
    "terms": "Non-overlapping occurrence counts, micro-aggregated using min(reference,hypothesis) per term; counts cannot establish correct context or location.",
    "scope": "Only top-level segments are scored. Pending refinements, candidates, notes, model confidence and word timestamps are ignored.",
}


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    result = []
    for i, char in enumerate(text):
        if char.isspace():
            continue
        numeric_separator = (char in ".,:" and i > 0 and i + 1 < len(text)
                             and text[i - 1].isdigit() and text[i + 1].isdigit())
        if (unicodedata.category(char).startswith("P")
                and char not in MATH_PUNCTUATION and not numeric_separator):
            continue
        result.append(char)
    return "".join(result)


def edit_counts(reference, hypothesis):
    """Exact distance and a deterministic optimal S/D/I decomposition, O(m) space.

    Trim equal ends before allocating the dynamic-programming rows. Reject a
    very large remaining matrix instead of silently switching to an approximate
    metric. Sampling a 10–15 minute classroom window is the intended workload.
    """
    ref_chars, hyp_chars = len(reference), len(hypothesis)
    prefix = 0
    while prefix < min(ref_chars, hyp_chars) and reference[prefix] == hypothesis[prefix]:
        prefix += 1
    reference, hypothesis = reference[prefix:], hypothesis[prefix:]
    suffix = 0
    while suffix < min(len(reference), len(hypothesis)) and reference[-suffix - 1] == hypothesis[-suffix - 1]:
        suffix += 1
    if suffix:
        reference, hypothesis = reference[:-suffix], hypothesis[:-suffix]
    if len(reference) * len(hypothesis) > MAX_DP_CELLS:
        raise EvaluationError("待比较文本过长；请把所有文件裁成同一段 10–15 分钟样本后评测。未输出近似 CER。")
    if not reference or not hypothesis:
        substitutions, deletions, insertions = 0, len(reference), len(hypothesis)
        errors = deletions + insertions
        return {"reference_characters": ref_chars, "hypothesis_characters": hyp_chars,
                "substitutions": substitutions, "deletions": deletions,
                "insertions": insertions, "errors": errors,
                "cer": errors / ref_chars if ref_chars else None}
    # Each cell is (cost, substitutions, deletions, insertions).
    previous = [(j, 0, 0, j) for j in range(len(hypothesis) + 1)]
    for i, ref in enumerate(reference, 1):
        current = [(i, 0, i, 0)]
        for j, hyp in enumerate(hypothesis, 1):
            if ref == hyp:
                current.append(previous[j - 1])
                continue
            diagonal, up, left = previous[j - 1], previous[j], current[-1]
            if diagonal[0] <= up[0] and diagonal[0] <= left[0]:
                current.append((diagonal[0] + 1, diagonal[1] + 1, diagonal[2], diagonal[3]))
            elif up[0] <= left[0]:
                current.append((up[0] + 1, up[1], up[2] + 1, up[3]))
            else:
                current.append((left[0] + 1, left[1], left[2], left[3] + 1))
        previous = current
    errors, substitutions, deletions, insertions = previous[-1]
    return {"reference_characters": ref_chars, "hypothesis_characters": hyp_chars,
            "substitutions": substitutions, "deletions": deletions,
            "insertions": insertions, "errors": errors,
            "cer": errors / ref_chars if ref_chars else None}


def validate_document(value, name="document"):
    if not isinstance(value, dict) or not isinstance(value.get("segments"), list):
        raise EvaluationError(f"{name}: 需要含 segments 数组的字幕 JSON。")
    if len(value["segments"]) > 100000:
        raise EvaluationError(f"{name}: 字幕条数过多。")
    rows, seen, last = [], set(), -1
    for row in value["segments"]:
        if not isinstance(row, dict):
            raise EvaluationError(f"{name}: 字幕条目必须为对象。")
        sid = row.get("id")
        if not isinstance(sid, str) or not sid or len(sid) > 100 or sid in seen:
            raise EvaluationError(f"{name}: 字幕 ID 缺失、重复或过长。")
        if not isinstance(row.get("text"), str) or len(row["text"]) > 12000:
            raise EvaluationError(f"{name}: 字幕文本缺失或过长。")
        start, end = row.get("start"), row.get("end")
        if any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in (start, end)):
            raise EvaluationError(f"{name}: 字幕时间必须为有限秒数。")
        if not 0 <= start < end <= 86400 or start < last:
            raise EvaluationError(f"{name}: 字幕时间无效或未按开始时间排序。")
        speaker = row.get("speaker", "UNKNOWN")
        if not isinstance(speaker, str):
            raise EvaluationError(f"{name}: 说话人 ID 必须为字符串。")
        rows.append({"id": sid, "text": row["text"], "normalized": normalize(row["text"]),
                     "start": start, "end": end, "speaker": speaker})
        seen.add(sid)
        last = start
    return rows


def load_json(path):
    try:
        if Path(path).stat().st_size > 32 * 1024**2:
            raise EvaluationError("JSON 文件超过 32 MiB。")
        with Path(path).open(encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        if isinstance(exc, EvaluationError):
            raise
        raise EvaluationError(f"无法读取有效 JSON：{Path(path).name}") from None


def normalize_terms(values):
    if not isinstance(values, list) or len(values) > 1000:
        raise EvaluationError("术语表必须为不超过 1000 条的字符串数组。")
    terms = []
    for term in values:
        if not isinstance(term, str) or len(term) > 200:
            raise EvaluationError("每个术语必须为不超过 200 字符的字符串。")
        cleaned = normalize(term)
        if cleaned and cleaned not in terms:
            terms.append(cleaned)
    return terms


def load_terms(path):
    if not path:
        return []
    if Path(path).suffix.lower() == ".json":
        values = load_json(path)
        if isinstance(values, dict):
            values = values.get("terms")
    else:
        try:
            if Path(path).stat().st_size > 256 * 1024:
                raise EvaluationError("术语表过大。")
            values = Path(path).read_text("utf-8-sig").splitlines()
        except OSError:
            raise EvaluationError("无法读取术语表。") from None
    return normalize_terms(values)


def term_metrics(reference, hypothesis, terms):
    rows, true_positive, false_positive, false_negative = [], 0, 0, 0
    for term in terms:
        ref, hyp = reference.count(term), hypothesis.count(term)
        true_positive += min(ref, hyp)
        false_positive += max(0, hyp - ref)
        false_negative += max(0, ref - hyp)
        rows.append({"term": term, "reference_count": ref, "hypothesis_count": hyp})
    precision_denominator = true_positive + false_positive
    recall_denominator = true_positive + false_negative
    return {"method": "term_occurrence_counts_not_contextual_accuracy", "terms": rows,
            "matched_occurrences": true_positive, "extra_occurrences": false_positive,
            "missing_occurrences": false_negative,
            "precision": true_positive / precision_denominator if precision_denominator else None,
            "recall": true_positive / recall_denominator if recall_denominator else None}


def speaker_metrics(reference, hypothesis, mapping):
    annotated = {s["id"]: s for s in reference if s["speaker"] not in ("", "UNKNOWN")}
    if mapping is None:
        return {"evaluated": False, "reason": "No explicit speaker map; diarization IDs are not identities."}
    if not isinstance(mapping, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in mapping.items()):
        raise EvaluationError("说话人映射必须是 hypothesis ID → reference ID 的字符串对象。")
    hyp_index = {s["id"]: s for s in hypothesis}
    matched = sorted(set(annotated) & set(hyp_index))
    errors = sum(mapping.get(hyp_index[sid]["speaker"]) != annotated[sid]["speaker"] for sid in matched)
    unmapped = sum(hyp_index[sid]["speaker"] not in mapping for sid in matched)
    return {"evaluated": True, "metric": "matched_cue_speaker_attribution_error_not_DER",
            "reference_annotated_cues": len(annotated), "matched_annotated_cues": len(matched),
            "matched_coverage": len(matched) / len(annotated) if annotated else None,
            "missing_annotated_cues": sorted(set(annotated) - set(hyp_index)),
            "unmapped_hypothesis_speaker_cues": unmapped, "incorrect_cues": errors,
            "error_rate": errors / len(matched) if matched else None}


def compare(reference, hypothesis, baseline=None, terms=None, speaker_map=None):
    ref, hyp = validate_document(reference, "reference"), validate_document(hypothesis, "hypothesis")
    ref_index, hyp_index = {s["id"]: s for s in ref}, {s["id"]: s for s in hyp}
    ref_text, hyp_text = "".join(s["normalized"] for s in ref), "".join(s["normalized"] for s in hyp)
    shared = sorted(set(ref_index) & set(hyp_index))
    missing, extra = sorted(set(ref_index) - set(hyp_index)), sorted(set(hyp_index) - set(ref_index))
    missing_set, extra_set = set(missing), set(extra)
    cue_counts = []
    for sid in sorted(set(ref_index) | set(hyp_index)):
        counts = edit_counts(ref_index.get(sid, {}).get("normalized", ""), hyp_index.get(sid, {}).get("normalized", ""))
        cue_counts.append({"id": sid, "presence": "missing" if sid in missing_set else "extra" if sid in extra_set else "matched", **counts})
    starts = [abs(ref_index[sid]["start"] - hyp_index[sid]["start"]) for sid in shared]
    ends = [abs(ref_index[sid]["end"] - hyp_index[sid]["end"]) for sid in shared]
    cue_errors = sum(s["errors"] for s in cue_counts)
    result = {"overall": edit_counts(ref_text, hyp_text),
              "cue_ids": {"reference_count": len(ref), "hypothesis_count": len(hyp), "matched_count": len(shared),
                          "reference_coverage": len(shared) / len(ref) if ref else None,
                          "missing": missing, "extra": extra},
              "by_cue": {"errors": cue_errors, "cer": cue_errors / len(ref_text) if ref_text else None,
                         "cues": cue_counts},
              "timing": {"method": "exact_cue_id_boundaries", "matched_cues": len(shared),
                         "start_mae_seconds": sum(starts) / len(starts) if starts else None,
                         "end_mae_seconds": sum(ends) / len(ends) if ends else None},
              "speakers": speaker_metrics(ref, hyp, speaker_map)}
    if terms:
        result["terms"] = term_metrics(ref_text, hyp_text, normalize_terms(terms))
    if baseline is not None:
        base = validate_document(baseline, "baseline")
        base_index = {s["id"]: s for s in base}
        correct_before, correct_after = set(), set()
        for sid, row in ref_index.items():
            if sid in base_index and base_index[sid]["normalized"] == row["normalized"]:
                correct_before.add(sid)
            if sid in hyp_index and hyp_index[sid]["normalized"] == row["normalized"]:
                correct_after.add(sid)
        damaged, repaired = sorted(correct_before - correct_after), sorted(correct_after - correct_before)
        result["baseline_comparison"] = {
            "method": "exact_cue_id_normalized_text; missing reference cues count as incorrect",
            "reference_cues": len(ref), "baseline_correct_cues": len(correct_before),
            "hypothesis_correct_cues": len(correct_after),
            "correct_to_incorrect_count": len(damaged), "correct_to_incorrect_ids": damaged,
            "incorrect_to_correct_count": len(repaired), "incorrect_to_correct_ids": repaired,
            "baseline_missing_ids": sorted(set(ref_index) - set(base_index)),
            "baseline_extra_ids": sorted(set(base_index) - set(ref_index)),
        }
    return result


def parse_hypotheses(values):
    result = []
    seen = set()
    for value in values:
        label, separator, path = value.partition("=")
        if not separator or not label.strip() or not path or label in seen:
            raise EvaluationError("每个 --hyp 使用唯一标签=文件路径，例如 --hyp small=small.json。")
        seen.add(label)
        result.append((label, Path(path)))
    return result


def choose_mapping(value, label):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise EvaluationError("说话人映射 JSON 必须为对象。")
    if all(isinstance(v, str) for v in value.values()):
        return value
    if all(isinstance(v, dict) for v in value.values()):
        return value.get(label)
    raise EvaluationError("说话人映射应为统一映射，或以 --hyp 标签为键的多个映射，不能混用。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path, help="人工核对参考字幕 JSON")
    parser.add_argument("--hyp", required=True, action="append", metavar="LABEL=PATH", help="重复传入各实验组")
    parser.add_argument("--baseline", type=Path, help="纠错前字幕，用于统计改错/修好 cue 数")
    parser.add_argument("--terms", type=Path, help="术语 JSON 数组、{terms: [...]} 或每行一个术语的 TXT")
    parser.add_argument("--speaker-map", type=Path, help="显式说话人 ID 映射 JSON；不提供则不评分")
    parser.add_argument("--output", type=Path, help="同时保存 JSON 报告到此文件")
    args = parser.parse_args(argv)
    try:
        hypotheses = parse_hypotheses(args.hyp)
        if args.output:
            inputs = [args.reference, args.baseline, args.terms, args.speaker_map] + [p for _, p in hypotheses]
            if any(p is not None and p.resolve() == args.output.resolve() for p in inputs):
                raise EvaluationError("输出路径不能覆盖参考稿、实验稿或其他输入文件。")
        reference = load_json(args.reference)
        baseline = load_json(args.baseline) if args.baseline else None
        terms = load_terms(args.terms)
        mapping = load_json(args.speaker_map) if args.speaker_map else None
        report = {"evaluation_version": 1, "policy": POLICY, "results": {}}
        for label, path in hypotheses:
            report["results"][label] = compare(reference, load_json(path), baseline, terms, choose_mapping(mapping, label))
        rendered = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n", encoding="utf-8")
        print(rendered)
        return 0
    except (EvaluationError, OSError) as exc:
        print(f"评测失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
