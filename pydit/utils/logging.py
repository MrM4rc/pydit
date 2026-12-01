import logging
from typing import Protocol


def _ensure_null_handler() -> None:
    root_logger = logging.getLogger("pydit")
    if not any(isinstance(handler, logging.NullHandler) for handler in root_logger.handlers):
        root_logger.addHandler(logging.NullHandler())


_ensure_null_handler()


class LoggerInterface(Protocol):
    def debug(self, message: str, /) -> None: ...

    def info(self, message: str, /) -> None: ...

    def warning(self, message: str, /) -> None: ...

    def error(self, message: str, /) -> None: ...


class NoOpLogger:
    """Logger implementation that discards all log messages."""

    def debug(self, message: str, /) -> None:
        pass

    def info(self, message: str, /) -> None:
        pass

    def warning(self, message: str, /) -> None:
        pass

    def error(self, message: str, /) -> None:
        pass


def _is_pydit_logger_name(name: str) -> bool:
    return name == "pydit" or name.startswith("pydit.")


def get_logger(name: str = "pydit") -> logging.Logger:
    """Return a standard library logger for the given name."""
    logger = logging.getLogger(name)
    if _is_pydit_logger_name(name) and logging.getLogger("pydit").disabled:
        logger.disabled = True
    return logger


def disable_all_loggers() -> None:
    """Disable the root pydit logger and all child loggers in its hierarchy."""
    logging.getLogger("pydit").disabled = True
    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(logger, logging.Logger) and _is_pydit_logger_name(name):
            logger.disabled = True
