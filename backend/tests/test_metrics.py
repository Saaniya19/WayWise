from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core import metrics as metrics_module
from app.core.metrics import RequestMetrics


def test_measures_repeated_operations_even_when_one_fails(monkeypatch):
    readings = iter([0, 1_500_000, 2_000_000, 4_250_000])
    monkeypatch.setattr(metrics_module, "perf_counter_ns", lambda: next(readings))
    metrics = RequestMetrics()
    failure = ValueError("operation failed")

    with metrics.measure("composition"):
        pass
    with pytest.raises(ValueError) as raised:
        with metrics.measure("composition"):
            raise failure

    assert raised.value is failure
    assert metrics.snapshot()["stages"] == {
        "composition": {"count": 2, "duration_ms": 3.75}
    }


def test_snapshot_copies_measurements_and_omits_unrecorded_values():
    metrics = RequestMetrics()
    assert metrics.snapshot() == {"counters": {}, "rejections": {}, "stages": {}}
    metrics.increment("journeys_generated", 2)
    metrics.increment("journeys_generated")
    metrics.record_rejection("missed_connection")
    metrics.record_rejection("missed_connection")
    metrics.record_outcome("no_feasible_journeys")
    with metrics.measure("composition"):
        pass

    snapshot = metrics.snapshot()
    snapshot["counters"]["journeys_generated"] = 0
    snapshot["rejections"].clear()
    snapshot["stages"]["composition"]["count"] = 0
    snapshot["outcome"] = "success"

    fresh = metrics.snapshot()
    assert fresh["counters"] == {"journeys_generated": 3}
    assert fresh["rejections"] == {"missed_connection": 2}
    assert fresh["stages"]["composition"]["count"] == 1
    assert fresh["outcome"] == "no_feasible_journeys"


def test_threaded_updates_and_tracker_isolation():
    first, second = RequestMetrics(), RequestMetrics()
    trackers = [first, second] * 20

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda tracker: tracker.increment("attempts"), trackers))

    first.increment("first_only")
    assert first.snapshot()["counters"] == {"attempts": 20, "first_only": 1}
    assert second.snapshot()["counters"] == {"attempts": 20}
