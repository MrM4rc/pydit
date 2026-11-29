from logging import Logger, getLogger

from pydit.adapters.logging.interfaces.logger import LoggerInterface


class PythonLoggerAdapter(LoggerInterface):
    _logger: Logger
    _enabled: bool

    def __init__(self, name: str) -> None:
        self._logger = getLogger(name)
        self._enabled = True

    @staticmethod
    def get_instance(name: str) -> LoggerInterface:
        return PythonLoggerAdapter(name)

    def debug(self, message: str) -> None:
        if not self._enabled:
            return
        self._logger.debug(message)

    def info(self, message: str) -> None:
        if not self._enabled:
            return
        self._logger.info(message)

    def warning(self, message: str) -> None:
        if not self._enabled:
            return
        self._logger.warning(message)

    def error(self, message: str) -> None:
        if not self._enabled:
            return
        self._logger.error(message)

    def disable(self) -> None:
        """Disable logging for this adapter instance."""
        self._enabled = False
