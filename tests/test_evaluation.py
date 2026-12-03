import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import evaluate_transcripts as evaluation


def document(*texts):
    return {"segments": [{"id": f"s{i}", "text": text, "start": i * 5,
                          "end": i * 5 + 4, "speaker": "teacher"}
                         for i, text in enumerate(texts)]}


class EvaluationTests(unittest.TestCase):
    def test_substitution_deletion_insertion_and_cer_over_one(self):
        self.assertEqual(evaluation.edit_counts("甲乙丙", "甲丁丙")["substitutions"], 1)
        self.assertEqual(evaluation.edit_counts("甲乙丙", "甲丙")["deletions"], 1)
        self.assertEqual(evaluation.edit_counts("甲乙", "甲乙丙丁戊")["insertions"], 3)
        self.assertEqual(evaluation.edit_counts("甲乙", "甲乙丙丁戊")["cer"], 1.5)

    def test_empty_reference_keeps_insertion_count_and_undefined_cer(self):
        result = evaluation.compare(document(), document("凭空出现"))
        self.assertIsNone(result["overall"]["cer"])
        self.assertEqual(result["overall"]["insertions"], 4)
        self.assertEqual(result["cue_ids"]["extra"], ["s0"])

    def test_unequal_middle_lengths_after_common_ends(self):
        result = evaluation.edit_counts("前甲乙后", "前后")
        self.assertEqual(result["deletions"], 2)
        self.assertEqual(result["reference_characters"], 4)
        self.assertEqual(result["hypothesis_characters"], 2)

    def test_unicode_punctuation_but_math_and_negation_retained(self):
        self.assertEqual(evaluation.normalize(" Ａ，Ｂ！\n"), "AB")
        self.assertEqual(evaluation.normalize("ｘ＝－１．５，且 x / 2 ≤ 0。"), "x=-1.5且x/2≤0")
        self.assertGreater(evaluation.compare(document("不可判定"), document("可判定"))["overall"]["errors"], 0)
        self.assertGreater(evaluation.compare(document("1.5"), document("15"))["overall"]["errors"], 0)
        self.assertGreater(evaluation.compare(document("x-1"), document("x+1"))["overall"]["errors"], 0)

    def test_missing_and_extra_ids_not_filtered_out(self):
        ref = document("甲", "乙")
        hyp = document("甲", "丙丁")
        hyp["segments"][1]["id"] = "extra"
        result = evaluation.compare(ref, hyp)
        self.assertEqual(result["cue_ids"]["missing"], ["s1"])
        self.assertEqual(result["cue_ids"]["extra"], ["extra"])
        self.assertEqual(result["overall"]["errors"], 2)
        self.assertEqual(result["by_cue"]["errors"], 3)
        self.assertEqual(result["timing"]["matched_cues"], 1)
        self.assertEqual(result["cue_ids"]["reference_coverage"], .5)

    def test_resegmentation_has_zero_overall_cer_but_not_id_agreement(self):
        ref = document("甲乙", "丙丁")
        hyp = document("甲乙丙丁")
        hyp["segments"][0]["id"] = "new-id"
        result = evaluation.compare(ref, hyp)
        self.assertEqual(result["overall"]["cer"], 0)
        self.assertEqual(result["cue_ids"]["matched_count"], 0)
        self.assertIsNone(result["timing"]["start_mae_seconds"])

    def test_duplicate_missing_ids_and_invalid_timing_rejected(self):
        for change in (lambda s: s.update(id="s0"), lambda s: s.pop("id"),
                       lambda s: s.update(start=float("nan")), lambda s: s.update(start=True)):
            value = document("甲", "乙")
            change(value["segments"][1])
            with self.assertRaises(evaluation.EvaluationError):
                evaluation.compare(document("甲"), value)

    def test_correct_to_wrong_and_wrong_to_correct_include_deleted_cues(self):
        ref, base, hyp = document("不可判定", "规约", "结束"), document("不可判定", "归约", "结束"), document("可判定", "规约")
        metrics = evaluation.compare(ref, hyp, base)["baseline_comparison"]
        self.assertEqual(metrics["correct_to_incorrect_ids"], ["s0", "s2"])
        self.assertEqual(metrics["incorrect_to_correct_ids"], ["s1"])

    def test_only_current_segments_scored_never_pending_proposals(self):
        hyp = document("可判定")
        hyp["refinements"] = [{"items": [{"proposed": {"text": "不可判定"}}]}]
        hyp["notes"] = {"summary": "不可判定"}
        self.assertEqual(evaluation.compare(document("不可判定"), hyp)["overall"]["deletions"], 1)

    def test_speaker_mapping_is_explicit_and_coverage_reported(self):
        ref, hyp = document("甲", "乙"), document("甲")
        hyp["segments"][0]["speaker"] = "SPEAKER_42"
        self.assertFalse(evaluation.compare(ref, hyp)["speakers"]["evaluated"])
        scores = evaluation.compare(ref, hyp, speaker_map={"SPEAKER_42": "teacher"})["speakers"]
        self.assertEqual(scores["error_rate"], 0)
        self.assertEqual(scores["matched_coverage"], .5)
        scores = evaluation.compare(ref, hyp, speaker_map={})["speakers"]
        self.assertEqual(scores["error_rate"], 1)
        self.assertEqual(scores["unmapped_hypothesis_speaker_cues"], 1)

    def test_timing_mae_in_seconds_for_matched_ids(self):
        ref, hyp = document("甲", "乙"), document("甲", "乙")
        hyp["segments"][0].update(start=.5, end=4.5)
        hyp["segments"][1].update(start=6, end=10)
        timing = evaluation.compare(ref, hyp)["timing"]
        self.assertEqual(timing["start_mae_seconds"], .75)
        self.assertEqual(timing["end_mae_seconds"], .75)

    def test_term_count_metric_does_not_claim_context_correctness(self):
        result = evaluation.compare(document("规约规约停机"), document("规约停机停机"), terms=["规约", "停机"])["terms"]
        self.assertEqual(result["precision"], 2 / 3)
        self.assertEqual(result["recall"], 2 / 3)
        self.assertIn("not_contextual", result["method"])

    def test_cli_writes_valid_report_and_refuses_to_overwrite_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref, hyp, output = root / "reference.json", root / "hyp.json", root / "report.json"
            ref.write_text(json.dumps(document("甲")), "utf-8")
            hyp.write_text(json.dumps(document("乙")), "utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(evaluation.main(["--reference", str(ref), "--hyp", f"experiment={hyp}", "--output", str(output)]), 0)
            self.assertEqual(json.loads(stdout.getvalue()), json.loads(output.read_text("utf-8")))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(evaluation.main(["--reference", str(ref), "--hyp", f"experiment={hyp}", "--output", str(ref)]), 2)
            self.assertEqual(json.loads(ref.read_text("utf-8")), document("甲"))

    def test_path_with_equals_and_per_experiment_speaker_maps(self):
        self.assertEqual(str(evaluation.parse_hypotheses(["v1=a=b.json"])[0][1]), "a=b.json")
        self.assertEqual(evaluation.choose_mapping({"v1": {"S0": "teacher"}}, "v1"), {"S0": "teacher"})
        self.assertIsNone(evaluation.choose_mapping({"v1": {"S0": "teacher"}}, "v2"))


if __name__ == "__main__":
    unittest.main()
