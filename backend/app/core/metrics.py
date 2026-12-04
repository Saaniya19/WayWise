from collections import Counter
from contextlib import contextmanager
from threading import Lock
from time import perf_counter_ns


class RequestMetrics:
    """Collect measurements for one planning request or benchmark run."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counters: Counter[str] = Counter()
        self._rejections: Counter[str] = Counter()
        self._stage_counts: Counter[str] = Counter()
        self._stage_duration_ns: Counter[str] = Counter()
        self._outcome: str | None = None

    @contextmanager
    def measure(self, stage: str):
        """Record executions and elapsed time, including failed executions.

        Nested and concurrent durations can overlap. Measure end-to-end
        latency separately instead of summing stage durations.
        """
        started = perf_counter_ns()
        try:
            yield
        finally:
            elapsed = perf_counter_ns() - started
            with self._lock:
                self._stage_counts[stage] += 1
                self._stage_duration_ns[stage] += elapsed

    def increment(self, counter: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[counter] += amount

    def record_rejection(self, reason: str) -> None:
        with self._lock:
            self._rejections[reason] += 1

    def record_outcome(self, outcome: str) -> None:
        with self._lock:
            self._outcome = outcome

    def snapshot(self) -> dict:
        """Return independent copies of the measurements collected so far."""
        with self._lock:
            snapshot = {
                "counters": dict(self._counters),
                "rejections": dict(self._rejections),
                "stages": {
                    stage: {
                        "count": count,
                        "duration_ms": self._stage_duration_ns[stage] / 1_000_000,
                    }
                    for stage, count in self._stage_counts.items()
                },
            }
            if self._outcome is not None:
                snapshot["outcome"] = self._outcome
            return snapshot
