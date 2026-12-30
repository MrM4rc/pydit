from pydit.exceptions.custom import CustomException


class CaptiveDependencyException(CustomException):
    """Raised when a singleton depends on a scoped or override-only dependency."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "A singleton dependency cannot depend on a scoped or "
                "scope-override-only dependency."
            )
        )
