from pydit import FunctionInject
from src.adapters.repositories.interfaces.user import UserRepository
from src.domain.user.services.create import CreateUserService
from src.domain.user.services.list import ListUsersService


def make_create_user_service(
    repository: UserRepository = FunctionInject(),
) -> CreateUserService:
    return CreateUserService(repository=repository)


def make_list_users_service() -> ListUsersService:
    return ListUsersService()
