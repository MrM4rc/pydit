from pydit.exceptions.custom import CustomException


class InvalidFactoryException(CustomException):
    def __init__(self, message: str):
        super().__init__(message)
