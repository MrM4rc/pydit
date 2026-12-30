from pydit.exceptions.custom import CustomException


class ScopeClosedException(CustomException):
    """Raised when attempting to use a scope after it has been closed."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or "Cannot use a scope after it has been closed.")
