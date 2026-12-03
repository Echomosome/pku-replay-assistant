import gc
import inspect
import os
from .alignment import align_transcript
from .model import UserError, cues_from_whisper


def transcribe(wav, progress, cancelled=lambda: False, *, course_id=None):
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "0")
    try:
        import whisperx
        import torch
    except ImportError:
        raise UserError("尚未安装 WhisperX；先运行环境诊断，再安装 ASR 依赖。") from None
    device = os.getenv("ASR_DEVICE", "cpu")
    compute = os.getenv("ASR_COMPUTE_TYPE", "int8" if device == "cpu" else "float16")
    batch = int(os.getenv("ASR_BATCH_SIZE", "4"))
    model_name = os.getenv("ASR_MODEL", "small")
    hotwords = ""
    if course_id is not None:
        model_name = os.getenv(f"ASR_MODEL_COURSE_{course_id}") or model_name
        hotwords = os.getenv(f"ASR_HOTWORDS_COURSE_{course_id}", "").strip()
    warnings = []

    def check():
        if cancelled():
            raise UserError("任务已取消。")

    def release():
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    check()
    audio = whisperx.load_audio(str(wav))
    status = f"中文 ASR（{model_name}）"
    if hotwords:
        status += " · 使用课程词表"
    progress(status, 40)
    # Silero VAD avoids requiring a gated pyannote model for ASR alone.
    model = whisperx.load_model(model_name, device, compute_type=compute, language="zh",
                               vad_method="silero", asr_options={"hotwords": hotwords} if hotwords else None)
    try:
        raw = model.transcribe(audio, batch_size=batch, language="zh")
    finally:
        del model
        release()
    check()
    progress("中文强制对齐", 65)
    try:
        aligner, metadata = whisperx.load_align_model(language_code="zh", device=device)
        try:
            aligned = align_transcript(raw["segments"], aligner, metadata, audio, device,
                                       return_char_alignments=False)
        finally:
            del aligner
            release()
    except Exception:
        aligned = raw
        warnings.append("中文强制对齐失败；已保留句段时间，不表示字词级精度。")
    check()
    token = os.getenv("HF_TOKEN", "")
    if token:
        progress("说话人分离（全课音频保持同一组说话人编号）", 80)
        try:
            from whisperx.diarize import DiarizationPipeline
            params = inspect.signature(DiarizationPipeline).parameters
            kw = {"device": device}
            kw["token" if "token" in params else "use_auth_token"] = token
            diarizer = DiarizationPipeline(**kw)
            try:
                turns = diarizer(audio)
                aligned = whisperx.assign_word_speakers(turns, aligned)
            finally:
                del diarizer
                release()
        except Exception:
            warnings.append("说话人分离失败；已保留字幕，标签为未知。请核对 HF_TOKEN、模型协议与环境。")
    else:
        warnings.append("未配置 HF_TOKEN；未运行自动说话人分离，可手动给字幕分配说话人。")
    check()
    cues = cues_from_whisper(aligned)
    if not cues:
        raise UserError("未识别到有效人声；未覆盖已有字幕。")
    return cues, warnings
