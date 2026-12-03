import logging

from db import DbTimingTracker


def test_db_timing_summary_logs_percentiles(caplog):
    tracker = DbTimingTracker(window_size=3, log_every=3)

    with caplog.at_level(logging.INFO, logger="db"):
        tracker.record("get_all_assets", "read", True, 10.0)
        tracker.record("get_all_assets", "read", True, 20.0)
        tracker.record("get_all_assets", "read", True, 30.0)

    summaries = [r.getMessage() for r in caplog.records if "db_timing_summary" in r.getMessage()]
    assert len(summaries) == 1

    summary = summaries[0]
    assert "op=get_all_assets" in summary
    assert "kind=read" in summary
    assert "samples=3" in summary
    assert "p50_ms=20.00" in summary
    assert "p95_ms=29.00" in summary
    assert "errors=0" in summary


def test_db_timing_summary_tracks_error_rate(caplog):
    tracker = DbTimingTracker(window_size=5, log_every=2)

    with caplog.at_level(logging.INFO, logger="db"):
        tracker.record("store_updates_batch", "write", False, 50.0)
        tracker.record("store_updates_batch", "write", True, 25.0)

    summaries = [r.getMessage() for r in caplog.records if "db_timing_summary" in r.getMessage()]
    assert len(summaries) == 1

    summary = summaries[0]
    assert "op=store_updates_batch" in summary
    assert "kind=write" in summary
    assert "total=2" in summary
    assert "errors=1" in summary
    assert "error_rate=50.00%" in summary
