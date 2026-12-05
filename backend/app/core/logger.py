import logging
import os
import sys

import structlog

from app.config import LOG_FORMAT, LOG_LEVEL


_LOGGER_NAMESPACE = "waywise.structured"
_HANDLER_NAME = "waywise.structured.output"
_LEVEL_COLORS = {
    "DEBUG": "\033[36m",
    "INFO": "\033[32m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[1;31m",
}


def _console_renderer(colors: bool):
    def render(logger, method_name, event):
        timestamp = event.pop("timestamp")
        level = event.pop("level")
        source = event.pop("source", "")
        request_id = event.pop("request_id", None)
        event_name = event.pop("event")
        message = event.pop("message", None)

        if colors:
            level = f"{_LEVEL_COLORS.get(level, '')}{level}\033[0m"

        header = f"{timestamp[11:23]} {level}"
        if request_id is not None:
            header += f" [{str(request_id)[:8]}]"
        if source:
            header += f" {source}"

        lines = [header, str(message or event_name)]
        if message:
            lines.append(f"    event: {event_name}")
        for field in ("stage", "duration_ms"):
            if field in event:
                lines.append(f"    {field}: {event.pop(field)}")
        lines.extend(f"    {key}: {value}" for key, value in sorted(event.items()))
        return "\n".join(lines)

    return render


def _add_level(logger, method_name, event):
    event = structlog.stdlib.add_log_level(logger, method_name, event)
    event["level"] = event["level"].upper()
    return event


def configure_logging() -> None:
    """Initialize the handler for WayWise's structured events."""
    if LOG_LEVEL not in _LEVEL_COLORS:
        raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
    if LOG_FORMAT not in {"console", "json"}:
        raise ValueError("LOG_FORMAT must be console or json")

    logger = logging.getLogger(_LOGGER_NAMESPACE)
    if any(handler.name == _HANDLER_NAME for handler in logger.handlers):
        return

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            _add_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
    )

    stream = sys.stdout
    renderer = (
        structlog.processors.JSONRenderer()
        if LOG_FORMAT == "json"
        else _console_renderer(colors=stream.isatty() and "NO_COLOR" not in os.environ)
    )
    handler = logging.StreamHandler(stream)
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                renderer,
            ],
        )
    )
    logger.setLevel(LOG_LEVEL)
    logger.propagate = False
    logger.addHandler(handler)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structured logger with the calling module as its source."""
    return structlog.stdlib.get_logger(f"{_LOGGER_NAMESPACE}.{name}", source=name)
