from pydit.exceptions.custom import CustomException


class ScanImportException(CustomException):
    """Raised when importing a module fails during package scanning."""

    def __init__(self, module_name: str, original_error: Exception) -> None:
        self.module_name = module_name
        self.original_error = original_error
        super().__init__(
            f"Failed to import module '{module_name}' during scan: {original_error}"
        )
