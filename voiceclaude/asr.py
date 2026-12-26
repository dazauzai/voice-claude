"""Speech recognition with SenseVoice (sherpa-onnx, CPU, Mandarin + English in one sentence)."""
from __future__ import annotations

import logging
import os
import threading

import numpy as np
import sherpa_onnx

from . import lazy
from .audio import SAMPLE_RATE
from .config import ASR_DIR

log = logging.getLogger(__name__)


class Recognizer(lazy.Model):
    def __init__(self, num_threads: int = 0):
        """num_threads: 0 = as many as there are processors, up to 8. More than there are makes it six times slower: they wait for each other."""
        super().__init__("SenseVoice", self._sense_voice)
        self.num_threads = num_threads or min(8, os.cpu_count() or 4)
        self.lock = threading.Lock()  # one at a time, for the same reason

    def _sense_voice(self) -> sherpa_onnx.OfflineRecognizer:
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(ASR_DIR / "model.int8.onnx"), tokens=str(ASR_DIR / "tokens.txt"), num_threads=self.num_threads, use_itn=True, language="auto")

    def transcribe(self, samples: np.ndarray) -> str:
        """As it was heard: words.right puts the words right that it gets wrong again and again."""
        rec = self.get()
        stream = rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        with self.lock:
            rec.decode_stream(stream)
        return stream.result.text.strip()
