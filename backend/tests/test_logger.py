import json
import logging
from datetime import datetime, timedelta

import pytest
import structlog

from app.core import logger as logging_config
from app.core.logger import configure_logging, get_logger


REQUEST_ID = "a8f2c901-7a42-4bc9-9f20-4f97234db61c"
SOURCE = "app.services.planning_service"


@pytest.fixture(autouse=True)
def isolate_logging(monkeypatch):
    namespace = logging.getLogger("waywise.structured")
    monkeypatch.setattr(namespace, "handlers", [])
    monkeypatch.setattr(namespace, "level", namespace.level)
    monkeypatch.setattr(namespace, "propagate", namespace.propagate)
    monkeypatch.setattr(logging_config, "LOG_FORMAT", "console")
    monkeypatch.setattr(logging_config, "LOG_LEVEL", "INFO")
    previous_config = structlog.get_config()
    was_configured = structlog.is_configured()
    yield
    if was_configured:
        structlog.configure(**previous_config)
    else:
        structlog.reset_defaults()


def test_console_formats_structured_event(capsys):
    configure_logging()
    get_logger(SOURCE).info(
        "planning_started",
        message="Planning request started",
        request_id=REQUEST_ID,
        candidates_total=3,
        duration_ms=12,
        stage="planning",
    )

    output = capsys.readouterr().out
    header, *body = output.splitlines()
    datetime.strptime(header.split()[0], "%H:%M:%S.%f")
    assert header.endswith(f" INFO [a8f2c901] {SOURCE}")
    assert body == [
        "Planning request started",
        "    event: planning_started",
        "    stage: planning",
        "    duration_ms: 12",
        "    candidates_total: 3",
    ]
    assert REQUEST_ID not in output
    assert "\033[" not in output


def test_console_colors_terminal_output(monkeypatch, capsys):
    monkeypatch.setattr(logging_config.sys.stdout, "isatty", lambda: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    configure_logging()

    get_logger(SOURCE).warning("upstream_degraded")

    assert "\033[33mWARNING\033[0m" in capsys.readouterr().out


def test_json_preserves_fields_and_types(monkeypatch, capsys):
    monkeypatch.setattr(logging_config, "LOG_FORMAT", "json")
    configure_logging()
    logger = get_logger(SOURCE)
    logger.info("planning_started", request_id=REQUEST_ID, candidates_total=3, partial=False)
    logger.warning("upstream_degraded")

    first, second = map(json.loads, capsys.readouterr().out.splitlines())
    timestamp = datetime.fromisoformat(first.pop("timestamp").replace("Z", "+00:00"))
    assert timestamp.utcoffset() == timedelta(0)
    assert first == {
        "level": "INFO",
        "source": SOURCE,
        "event": "planning_started",
        "request_id": REQUEST_ID,
        "candidates_total": 3,
        "partial": False,
    }
    assert first["partial"] is False
    assert second["level"] == "WARNING"


def test_logger_filters_debug_and_initializes_once(capsys):
    configure_logging()
    configure_logging()
    logger = get_logger(SOURCE)
    logger.debug("filtered_event")
    logger.warning("emitted_event")

    output = capsys.readouterr().out
    assert "filtered_event" not in output
    assert output.count("emitted_event") == 1


def test_log_level_can_enable_debug(monkeypatch, capsys):
    monkeypatch.setattr(logging_config, "LOG_LEVEL", "DEBUG")
    configure_logging()
    get_logger(SOURCE).debug("debug_event")
    assert "debug_event" in capsys.readouterr().out


@pytest.mark.parametrize("setting", ["LOG_LEVEL", "LOG_FORMAT"])
def test_invalid_logging_configuration(monkeypatch, setting):
    monkeypatch.setattr(logging_config, setting, "invalid")
    with pytest.raises(ValueError, match=setting):
        configure_logging()
