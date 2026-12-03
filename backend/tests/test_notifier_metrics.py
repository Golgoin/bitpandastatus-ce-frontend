import logging

from notifier import NotifierMetrics


def test_notifier_metrics_summary_logs_rates(caplog):
    metrics = NotifierMetrics(interval_seconds=3600)

    metrics.record_processed()
    metrics.record_sent()
    metrics.record_processed()
    metrics.record_retry()

    metrics._window_started_monotonic -= 3600

    with caplog.at_level(logging.INFO, logger="notifier"):
        metrics.maybe_log()

    summaries = [r.getMessage() for r in caplog.records if "notifier_metrics" in r.getMessage()]
    assert len(summaries) == 1

    summary = summaries[0]
    assert "processed=2" in summary
    assert "sent=1" in summary
    assert "retried=1" in summary
    assert "failed=0" in summary
    assert "retry_rate=50.00%" in summary
    assert "failure_rate=0.00%" in summary


def test_notifier_metrics_max_attempts_counts_as_failure(caplog):
    metrics = NotifierMetrics(interval_seconds=3600)

    metrics.record_processed()
    metrics.record_max_attempts_reached()
    metrics._window_started_monotonic -= 3600

    with caplog.at_level(logging.INFO, logger="notifier"):
        metrics.maybe_log()

    summaries = [r.getMessage() for r in caplog.records if "notifier_metrics" in r.getMessage()]
    assert len(summaries) == 1

    summary = summaries[0]
    assert "failed=1" in summary
    assert "max_attempts_reached=1" in summary
    assert "failure_rate=100.00%" in summary
