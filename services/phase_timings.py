"""Measure work inside assistant phases without timing delivery of stream events."""

from contextlib import contextmanager
from time import perf_counter


class PhaseTimings:
    def __init__(self):
        self._totals = {}

    @contextmanager
    def measure(self, phase):
        started = perf_counter()
        try:
            yield
        finally:
            if phase:
                self._add(phase, (perf_counter() - started) * 1000)

    def _add(self, phase, elapsed_ms):
        self._totals[phase] = self._totals.get(phase, 0) + elapsed_ms

    def add(self, phase, elapsed_ms):
        """Belirtilen faza doğrudan ölçülmüş milisaniye süresini ekler."""
        if phase and elapsed_ms is not None:
            self._add(phase, max(0.0, float(elapsed_ms)))

    def call(self, phase, function, *args, **kwargs):
        with self.measure(phase):
            return function(*args, **kwargs)

    def events(self, phase, iterable):
        iterator = iter(iterable)
        try:
            while True:
                try:
                    event = self.call(phase, next, iterator)
                except StopIteration:
                    return
                yield event
        finally:
            close = getattr(iterator, "close", None)
            if close is not None:
                close()

    def assign_model_turn(self, phase):
        if "model_turn" in self._totals:
            self._add(phase, self._totals.pop("model_turn"))

    def merge(self, totals):
        for phase, elapsed_ms in (totals or {}).items():
            self._add(phase, elapsed_ms)

    def snapshot(self, extra=None):
        totals = self._totals.copy()
        for phase, elapsed in (extra or {}).items():
            totals[phase] = totals.get(phase, 0) + elapsed
        return {phase: round(elapsed, 2) for phase, elapsed in totals.items() if phase != "model_turn"}
