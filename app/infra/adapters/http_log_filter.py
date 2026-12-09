"""Suppress HTTPX transport details during credential-bearing adapter calls."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_PRIVATE_REQUEST = ContextVar("private_httpx_request", default=False)


class _TransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _PRIVATE_REQUEST.get()


def filter_transport_logs() -> None:
    for name in ("httpx", "httpcore.connection", "httpcore.http11"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, _TransportLogFilter) for item in logger.filters):
            logger.addFilter(_TransportLogFilter())


@contextmanager
def private_transport_logs() -> Iterator[None]:
    token = _PRIVATE_REQUEST.set(True)
    try:
        yield
    finally:
        _PRIVATE_REQUEST.reset(token)
