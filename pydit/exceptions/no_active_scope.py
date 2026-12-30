from pydit.exceptions.custom import CustomException


class NoActiveScopeException(CustomException):
    """Raised when resolving a scoped or scope-owned resource outside an active scope."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "Cannot resolve a scoped or scope-owned resource outside an active scope. "
                "Enter a scope with 'with container.scope():'."
            )
        )
