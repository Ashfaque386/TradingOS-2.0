import logging

import structlog

from src.observability.log_redaction import (
    install_uvicorn_log_redaction,
    quiet_http_client_request_log,
)
from src.observability.log_throttle import install_scheduler_log_throttle

# One list for the life of the process. A logger keeps the list it was first used with, so with a
# new one each time a second `configure_logging` (some tests call it) left the loggers already in
# use on the old list, where `structlog.testing.capture_logs` could not see what they wrote.
PROCESSORS: list[structlog.types.Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.processors.add_log_level,
    structlog.processors.TimeStamper(fmt="iso"),
    structlog.processors.StackInfoRenderer(),
    structlog.processors.format_exc_info,
    structlog.processors.JSONRenderer(),
]


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(format="%(message)s", level=level)
    install_scheduler_log_throttle()
    install_uvicorn_log_redaction()
    quiet_http_client_request_log()
    structlog.configure(
        processors=PROCESSORS,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
