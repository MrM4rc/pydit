from pydit.exceptions.custom import CustomException


class CircularFactoryDependencyException(CustomException):
    def __init__(self, dependency_name: str):
        self.dependency_name = dependency_name
        super().__init__(
            f"Cannot eagerly access circular dependency '{dependency_name}' while "
            "its factory is still executing. Store the injected dependency and "
            "access it after construction completes."
        )
