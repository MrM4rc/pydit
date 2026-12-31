from pydit.exceptions.custom import CustomException


class LifetimeConflictException(CustomException):
    """Raised when incompatible lifetimes are specified or registered."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
