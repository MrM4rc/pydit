import io
import logging
import unittest
from pydit import LoggerInterface, PyDit
from pydit.utils.logging import (
    NoOpLogger,
    _ensure_null_handler,
    disable_all_loggers,
    get_logger,
)


class CustomLogger:
    def __init__(self) -> None:
        self.debug_messages: list[str] = []
        self.info_messages: list[str] = []
        self.warning_messages: list[str] = []
        self.error_messages: list[str] = []

    def debug(self, message: str) -> None:
        self.debug_messages.append(message)

    def info(self, message: str) -> None:
        self.info_messages.append(message)

    def warning(self, message: str) -> None:
        self.warning_messages.append(message)

    def error(self, message: str) -> None:
        self.error_messages.append(message)


class LoggingTest(unittest.TestCase):
    def setUp(self) -> None:
        self._previous_disabled: dict[str, bool] = {}
        root_logger = logging.getLogger("pydit")
        self._previous_disabled["pydit"] = root_logger.disabled
        for name, logger in list(logging.Logger.manager.loggerDict.items()):
            if isinstance(logger, logging.Logger) and name.startswith("pydit."):
                self._previous_disabled[name] = logger.disabled

    def tearDown(self) -> None:
        logging.getLogger("pydit").disabled = self._previous_disabled.get("pydit", False)
        for name, logger in list(logging.Logger.manager.loggerDict.items()):
            if isinstance(logger, logging.Logger) and name.startswith("pydit."):
                logger.disabled = self._previous_disabled.get(name, False)

    def test_get_logger_defaults_to_pydit_root_with_single_null_handler(self) -> None:
        _ensure_null_handler()
        _ensure_null_handler()
        root_logger = get_logger()
        null_handlers = [
            h for h in root_logger.handlers if isinstance(h, logging.NullHandler)
        ]

        self.assertEqual(root_logger.name, "pydit")
        self.assertEqual(len(null_handlers), 1)

        resolver_logger = get_logger("pydit.core.resolver")
        self.assertIsInstance(resolver_logger, logging.Logger)
        self.assertEqual(resolver_logger.name, "pydit.core.resolver")
        self.assertIs(resolver_logger.parent, root_logger)

    def test_disable_all_loggers_suppresses_only_pydit_hierarchy(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root_logger = logging.getLogger("pydit")
        other_logger = get_logger("external.unmanaged.logger")
        previous_level = root_logger.level
        previous_other_disabled = other_logger.disabled
        root_logger.setLevel(logging.DEBUG)
        root_logger.addHandler(handler)

        try:
            container = PyDit()

            class Service:
                pass

            container.add_dependency(Service)
            container.get_value(Service)
            self.assertIn("Resolved dependency", stream.getvalue())

            stream.truncate(0)
            stream.seek(0)

            disable_all_loggers()
            container.get_value(Service)
            self.assertEqual(stream.getvalue(), "")
            self.assertTrue(logging.getLogger("pydit").disabled)
            self.assertTrue(logging.getLogger("pydit.core.resolver").disabled)
            self.assertFalse(other_logger.disabled)
        finally:
            other_logger.disabled = previous_other_disabled
            root_logger.removeHandler(handler)
            root_logger.setLevel(previous_level)

    def test_get_logger_respects_already_disabled_root(self) -> None:
        disable_all_loggers()
        child = get_logger("pydit.new.child")
        self.assertTrue(child.disabled)

    def test_pydit_disable_logging_is_isolated_to_instance(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root_logger = logging.getLogger("pydit")
        previous_level = root_logger.level
        root_logger.setLevel(logging.DEBUG)
        root_logger.addHandler(handler)

        try:
            container_a = PyDit()
            container_b = PyDit()

            class Service:
                pass

            container_a.add_dependency(Service)
            container_b.add_dependency(Service)

            container_a.get_value(Service)
            self.assertIn("Resolved dependency", stream.getvalue())

            stream.truncate(0)
            stream.seek(0)

            container_a.disable_logging()
            container_a.get_value(Service)
            self.assertEqual(stream.getvalue(), "")

            container_b.get_value(Service)
            self.assertIn("Resolved dependency", stream.getvalue())
            self.assertFalse(root_logger.disabled)
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(previous_level)

    def test_pydit_accepts_custom_logger_and_disables_it(self) -> None:
        custom_logger: LoggerInterface = CustomLogger()
        container = PyDit(logger=custom_logger)

        class Service:
            pass

        container.add_dependency(Service)
        instance = container.get_value(Service)

        self.assertIsInstance(instance, Service)
        self.assertIsInstance(custom_logger, CustomLogger)
        assert isinstance(custom_logger, CustomLogger)
        self.assertGreater(len(custom_logger.debug_messages), 0)

        custom_logger.debug_messages.clear()
        container.disable_logging()
        container.get_value(Service)
        self.assertEqual(custom_logger.debug_messages, [])

    def test_pydit_accepts_stdlib_logger_and_preserves_external_logger_state(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        stdlib_logger = logging.getLogger("custom.test.logger")
        previous_level = stdlib_logger.level
        previous_disabled = stdlib_logger.disabled
        stdlib_logger.setLevel(logging.DEBUG)
        stdlib_logger.addHandler(handler)

        try:
            container = PyDit(logger=stdlib_logger)

            class Service:
                pass

            container.add_dependency(Service)
            instance = container.get_value(Service)

            self.assertIsInstance(instance, Service)
            self.assertIn("Resolved dependency", stream.getvalue())

            stream.truncate(0)
            stream.seek(0)

            container.disable_logging()
            container.get_value(Service)
            self.assertEqual(stream.getvalue(), "")
            self.assertFalse(stdlib_logger.disabled)
        finally:
            stdlib_logger.disabled = previous_disabled
            stdlib_logger.removeHandler(handler)
            stdlib_logger.setLevel(previous_level)

    def test_noop_logger_methods_accept_messages(self) -> None:
        logger: LoggerInterface = NoOpLogger()
        logger.debug("debug")
        logger.info("info")
        logger.warning("warning")
        logger.error("error")
