import logging

from api import ApiLatencyTracker


def test_should_track_only_target_get_requests():
    tracker = ApiLatencyTracker({"/api/settings", "/api/status", "/api/updates"})

    assert tracker.should_track("GET", "/api/settings") is True
    assert tracker.should_track("get", "/api/status") is True
    assert tracker.should_track("POST", "/api/settings") is False
    assert tracker.should_track("GET", "/api/webhook/token") is False


def test_latency_summary_logs_percentiles(caplog):
    tracker = ApiLatencyTracker({"/api/settings"}, window_size=3, log_every=3)

    with caplog.at_level(logging.INFO, logger="api"):
        tracker.record("/api/settings", 200, 10.0)
        tracker.record("/api/settings", 200, 20.0)
        tracker.record("/api/settings", 200, 30.0)

    summaries = [r.getMessage() for r in caplog.records if "api_latency_summary" in r.getMessage()]
    assert len(summaries) == 1

    summary = summaries[0]
    assert "endpoint=/api/settings" in summary
    assert "samples=3" in summary
    assert "p50_ms=20.00" in summary
    assert "p95_ms=29.00" in summary
    assert "errors=0" in summary


def test_latency_summary_tracks_5xx_error_rate(caplog):
    tracker = ApiLatencyTracker({"/api/updates"}, window_size=5, log_every=2)

    with caplog.at_level(logging.INFO, logger="api"):
        tracker.record("/api/updates", 500, 45.0)
        tracker.record("/api/updates", 200, 15.0)

    summaries = [r.getMessage() for r in caplog.records if "api_latency_summary" in r.getMessage()]
    assert len(summaries) == 1

    summary = summaries[0]
    assert "endpoint=/api/updates" in summary
    assert "total=2" in summary
    assert "errors=1" in summary
    assert "error_rate=50.00%" in summary
