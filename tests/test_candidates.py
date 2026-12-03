"""Contract tests use fake inference engines; no model download or GPU required."""
import math
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from server.candidates import WhisperCandidates, align_proposals, _read_clip
from server.model import UserError


def write_wav(path, duration=10, silent=False):
    samples = np.zeros(int(duration * 16000), dtype="<i2") if silent else (
        np.sin(np.arange(int(duration * 16000)) * .17) * 9000).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(samples.tobytes())
    return samples


class AcousticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wav = Path(self.temp.name) / "voice.wav"
        self.samples = write_wav(self.wav)
        self.result = types.SimpleNamespace(
            sequences_ids=[[1], [2], [1], [3]], scores=[-.1, -.2, -.3, -.4], no_speech_prob=.01)
        self.backend = types.SimpleNamespace(
            generate=Mock(return_value=[self.result]), is_multilingual=True, unload_model=Mock())
        self.model = types.SimpleNamespace(
            model=self.backend, hf_tokenizer=object(), max_length=448,
            feature_extractor=Mock(return_value=np.zeros((80, 200), dtype=np.float32)),
            encode=Mock(return_value="ENCODED"), get_prompt=Mock(return_value=[11, 12, 13, 14]))
        self.constructor = Mock(return_value=self.model)
        self.tokenizer = types.SimpleNamespace(decode=Mock(side_effect=lambda ids: {
            1: "这个问题不可判定。", 2: "这个问题不可判断。", 3: "这个问题可判定。"}[ids[0]]))
        self.pad = Mock(side_effect=lambda features: np.pad(features, ((0, 0), (0, 3000 - features.shape[1]))))
        self.suppressed = Mock(return_value=[98, 99])
        self.modules = {
            "faster_whisper": types.SimpleNamespace(WhisperModel=self.constructor),
            "faster_whisper.tokenizer": types.SimpleNamespace(Tokenizer=Mock(return_value=self.tokenizer)),
            "faster_whisper.audio": types.SimpleNamespace(pad_or_trim=self.pad),
            "faster_whisper.transcribe": types.SimpleNamespace(get_suppressed_tokens=self.suppressed),
        }
        self.patch = patch.dict(sys.modules, self.modules)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_true_n_best_and_scores_not_single_transcription(self):
        with WhisperCandidates("small", 4) as decoder:
            got = decoder.decode(self.wav, 1.25, 2.5, context="术语不应进入声音解码")
        self.assertEqual(len(got), 3)
        self.assertEqual([x["score"] for x in got], [-.1, -.2, -.4])
        self.assertTrue(all(x["source"] == "whisper:small" for x in got))
        args, kwargs = self.backend.generate.call_args
        self.assertEqual(args, ("ENCODED", [[11, 12, 13, 14]]))
        self.assertEqual(kwargs["num_hypotheses"], 4)
        self.assertGreaterEqual(kwargs["beam_size"], 4)
        self.assertTrue(kwargs["return_scores"])
        self.assertTrue(kwargs["return_no_speech_prob"])
        self.assertEqual(kwargs["suppress_tokens"], [98, 99])
        self.model.get_prompt.assert_called_once_with(self.tokenizer, previous_tokens=[], without_timestamps=True)
        self.assertEqual(self.model.encode.call_args.args[0].shape, (80, 3000))
        np.testing.assert_allclose(self.model.feature_extractor.call_args.args[0],
                                   self.samples[20000:40000].astype(np.float32) / 32768)
        self.backend.unload_model.assert_called_once()
        self.assertIsNone(decoder._model)

    def test_exact_silence_and_pre_cancel_do_not_load_models(self):
        silent = Path(self.temp.name) / "silence.wav"
        write_wav(silent, silent=True)
        with WhisperCandidates("small") as decoder:
            self.assertEqual(decoder.decode(silent, 0, 1), [])
            self.assertEqual(decoder.decode(self.wav, 0, 1, cancelled=lambda: True), [])
        self.constructor.assert_not_called()

    def test_no_speech_abstains_and_cancellation_after_inference_discards_results(self):
        self.result.no_speech_prob = .9
        with WhisperCandidates("small") as decoder:
            self.assertEqual(decoder.decode(self.wav, 0, 1), [])
        self.result.no_speech_prob = .01
        stopped = False
        def generate(*args, **kw):
            nonlocal stopped
            stopped = True
            return [self.result]
        self.backend.generate.side_effect = generate
        with WhisperCandidates("small") as decoder:
            self.assertEqual(decoder.decode(self.wav, 0, 1, cancelled=lambda: stopped), [])

    def test_cache_and_runtime_settings_are_reused(self):
        with patch.dict(os.environ, {"ASR_DEVICE": "cuda", "ASR_COMPUTE_TYPE": "float16", "HF_HUB_CACHE": "cached-models"}):
            with WhisperCandidates("medium") as decoder:
                decoder.decode(self.wav, 0, 1)
        self.constructor.assert_called_once_with("medium", device="cuda", compute_type="float16", download_root="cached-models")

    def test_rejects_invalid_ranges_and_never_silently_truncates_a_course(self):
        with WhisperCandidates("small") as decoder:
            for start, end in [(0, 29), (0, 11), (float("nan"), 1), (True, 2), (1, 1), (-1, 1)]:
                with self.assertRaises(UserError):
                    decoder.decode(self.wav, start, end)
        self.constructor.assert_not_called()

    def test_nan_score_becomes_null_and_token_ceiling_candidate_is_rejected(self):
        self.result.sequences_ids = [[1] * 443, [2]]
        self.result.scores = [-.1, float("nan")]
        with WhisperCandidates("small") as decoder:
            got = decoder.decode(self.wav, 0, 1)
        self.assertEqual(got, [{"text": "这个问题不可判断。", "score": None, "source": "whisper:small"}])

    def test_dependency_errors_are_redacted_and_context_exit_unloads(self):
        self.backend.generate.side_effect = RuntimeError("https://private.test/?secret=DO_NOT_EXPOSE")
        with self.assertRaises(UserError) as error:
            with WhisperCandidates("small") as decoder:
                decoder.decode(self.wav, 0, 1)
        self.assertNotIn("DO_NOT_EXPOSE", str(error.exception))
        self.backend.unload_model.assert_called_once()

    def test_pcm_reader_preserves_sample_offset(self):
        clip, offset = _read_clip(self.wav, 1.00001, 1.1)
        self.assertEqual(offset, 1.0)
        np.testing.assert_allclose(clip, self.samples[16000:17600].astype(np.float32) / 32768)


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wav = Path(self.temp.name) / "voice.wav"
        write_wav(self.wav)
        self.row = {"id": "s1", "start": 4.0, "end": 6.0, "text": "可判定。", "speaker": "SPEAKER_03",
                    "words": [{"word": "旧", "start": 0, "end": 1}]}
        self.aligned = {"segments": [{"text": "可判定。", "start": .2, "end": 1.3,
            "chars": [{"char": c, "start": .2 + i * .3, "end": .5 + i * .3} for i, c in enumerate("可判定")],
            "words": [{"word": c, "start": .2 + i * .3, "end": .5 + i * .3} for i, c in enumerate("可判定")]}]}
        self.wx = types.SimpleNamespace(
            load_align_model=Mock(return_value=(object(), {"dictionary": {c: i for i, c in enumerate("可判定")}})),
            alignment=types.SimpleNamespace(nltk_load=Mock(), align=Mock(side_effect=lambda *a, **k: self.aligned)))
        self.patcher = patch.dict(sys.modules, {"whisperx": self.wx})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_realigns_new_text_and_restores_original_timeline_offset(self):
        out = align_proposals(self.wav, [self.row])["s1"]
        args, kw = self.wx.alignment.align.call_args
        self.assertEqual(args[0], [{"start": 0.0, "end": 2.0, "text": "可判定。"}])
        self.assertEqual(len(args[3]), 32000)
        self.assertTrue(kw["return_char_alignments"])
        self.assertEqual(kw["interpolate_method"], "ignore")
        self.assertEqual(out["speaker"], "SPEAKER_03")
        self.assertEqual(out["text"], "可判定。")
        self.assertEqual(out["start"], 4.2)
        self.assertEqual(out["words"][0]["start"], 4.2)
        self.assertEqual(out["end"], 5.1)
        self.assertEqual(out["timing_quality"], "forced_alignment")

    def assert_fallback(self):
        out = align_proposals(self.wav, [self.row])["s1"]
        self.assertEqual(out["text"], self.row["text"])
        self.assertEqual((out["start"], out["end"]), (4.0, 6.0))
        self.assertEqual(out["timing_quality"], "segment_needs_review")
        self.assertNotIn("words", out)

    def test_partial_character_coverage_does_not_claim_full_alignment(self):
        self.aligned["segments"][0]["chars"].pop()
        self.assert_fallback()

    def test_untimed_character_or_word_does_not_claim_full_alignment(self):
        del self.aligned["segments"][0]["chars"][1]["start"]
        self.assert_fallback()

    def test_out_of_bounds_or_nan_word_times_are_rejected(self):
        for value in (float("nan"), 999):
            self.aligned["segments"][0]["words"][-1]["end"] = value
            self.assert_fallback()

    def test_out_of_bounds_character_time_is_rejected_even_if_words_look_valid(self):
        self.aligned["segments"][0]["chars"][1]["end"] = 999
        self.assert_fallback()

    def test_wildcard_digit_timestamp_is_not_claimed_as_acoustic_alignment(self):
        self.row["text"] = "3"
        self.aligned["segments"] = [{"chars": [{"char": "3", "start": .1, "end": .2}],
                                      "words": [{"word": "3", "start": .1, "end": .2}]}]
        self.assert_fallback()

    def test_alignment_exception_preserves_text_without_old_word_times(self):
        load_tokenizer = self.wx.alignment.nltk_load
        spans = []

        def fail_after_loading_tokenizer(*args, **kwargs):
            splitter = self.wx.alignment.nltk_load('tokenizers/punkt_tab/english.pickle')
            spans.extend(splitter.span_tokenize('能否？可。'))
            raise RuntimeError("must not leak any private third-party error")

        self.wx.alignment.align.side_effect = fail_after_loading_tokenizer
        self.assert_fallback()
        self.assertEqual(spans, [(0, 5)])
        self.assertIs(self.wx.alignment.nltk_load, load_tokenizer)
        load_tokenizer.assert_not_called()

    def test_cancel_is_not_swallowed_by_alignment_fallback(self):
        with self.assertRaisesRegex(UserError, "取消"):
            align_proposals(self.wav, [self.row], cancelled=lambda: True)
        self.wx.load_align_model.assert_not_called()

    def test_aligner_load_failure_falls_back_and_releases_memory(self):
        self.wx.load_align_model.side_effect = RuntimeError("private failure detail")
        with patch("server.candidates._release_memory") as release:
            self.assert_fallback()
        release.assert_called_once()


if __name__ == "__main__":
    unittest.main()
