"""The two big speech models, the one that understands you (asr.py) and the one that reads out (tts.py), are loaded when they are first needed, not
when the window opens: together they take about 750 MB of memory, and who only types never needs them. warm() is told as soon as you begin to speak,
or an answer begins, so that it is mostly there by the time it is wanted."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

log = logging.getLogger(__name__)


class Model:
    def __init__(self, name: str, load: Callable[[], Any]):
        self.name = name
        self._load = load
        self._there: Any = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._there is not None

    def get(self) -> Any:
        """Who comes while it is being loaded waits for it. When that fails it raises, and the next one tries again."""
        if self._there is None:
            with self._lock:
                if self._there is None:
                    began = time.monotonic()
                    self._there = self._load()
                    log.info("%s loaded in %.1f s", self.name, time.monotonic() - began)
        return self._there

    def warm(self) -> None:
        """It will be wanted in a moment: loaded beside what is going on."""
        if self._there is None and not self._lock.locked():
            threading.Thread(target=self._warm, daemon=True, name=f"load-{self.name}").start()

    def _warm(self) -> None:
        try:
            self.get()
        except Exception:
            log.exception("%s could not be loaded", self.name)  # who needs it tries once more, and tells you
