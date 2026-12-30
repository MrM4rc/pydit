from pydit.exceptions.custom import CustomException


class AsyncDependencyInSyncContextException(CustomException):
    """Raised when an async dependency or teardown resource is used in a sync context."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "Cannot resolve async dependency or close async teardown resource "
                "in a synchronous context."
            )
        )
