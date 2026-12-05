import logging

import structlog

from src.observability.log_redaction import (
    install_uvicorn_log_redaction,
    quiet_http_client_request_log,
)
from src.observability.log_throttle import install_scheduler_log_throttle


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(format="%(message)s", level=level)
    install_scheduler_log_throttle()
    install_uvicorn_log_redaction()
    quiet_http_client_request_log()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
