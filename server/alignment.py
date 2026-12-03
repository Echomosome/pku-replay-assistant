from threading import Lock


class _WholeSegment:
    def span_tokenize(self, text):
        return [(0, len(text))]


_alignment_lock = Lock()
_whole_segment = _WholeSegment()


def align_transcript(segments, model, metadata, audio, device, **options):
    """Run WhisperX alignment on complete ASR segments using local data only."""
    from whisperx import alignment

    # WhisperX 3.8.6 always loads Punkt, even for Chinese. We split captions
    # after alignment so the original text and character offsets stay intact.
    with _alignment_lock:
        load_tokenizer = alignment.nltk_load
        alignment.nltk_load = lambda _: _whole_segment
        try:
            return alignment.align(segments, model, metadata, audio, device, **options)
        finally:
            alignment.nltk_load = load_tokenizer
