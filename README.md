# PyDIT (Python Dependency Injection with Typing)

## Translations

[Português](./docs/pt/main.md)

## Description

With PyDit you can use ABC and Protocol to make interfaces and use the power of Dependency Inversion Principle.<br />

PyDit allow your code to depend only abstract things, not the real implementation.

## Install

**With poetry**

```zsh
poetry add python-pydit
```

**With pip**

```zsh
pip install python-pydit
```

## Usage

Create the PyDit instance:

> app/configs/di.py

```python
from pydit import PyDit

pydit = PyDit()
```

Import the pydit instance and register your project's dependencies:

> app/configs/dependencies.py

```python
from typing import Any
from app.configs.di import pydit
from app.adapters.repositories.sqlalchemy.user_repository import SqlalchemyUserRepository
from app.configs.database import get_db_config


def setup_dependencies():
  """
  This is only a suggestion, you're free to configure it like you want
  """

  dependencies: list[dict[str, Any]] = [
    {
      "dependency": SqlalchemyUserRepository,
      "token": "sqlalchemy_user_repository"
    },
    {
      "dependency": get_db_config,
      "token": "database_config",
    },
    {
      "dependency": "HELLO WORLD",
      "token": "test"
    }
  ]

  for dependency in dependencies:
    pydit.add_dependency(dependency["dependency"], dependency.get("token"))
```

**Call the setup_dependencies in the main file**

> app/main.py

```python
from app.config.di import setup_dependencies()

setup_dependencies()
```

### Injecting dependencies

#### Inject by property

Pydit supports python's @property decorator.

> app/domain/user/services/create.py

```python
from typing import cast, Any
from app.configs.di import pydit
# This class can be a Protocol or a clas that inherits from ABC
from app.adapters.repositories.interfaces.user_repositgory import IUserRepository

class CreateUserService:
  @pydit.inject()
  def user_repository(self) -> IUserRepository:
    return cast(IUserRepository, None)

  @pydit.inject(token="test")
  def other_property(self) -> str:
    return ""

  def execute(self, data: dict[str, Any]):
    self.user_repository.create(data)

    # Prints HELLO WORLD
    print(self.other_property)
```

How you can see, we're depending on the intarface `IUserRepository`, not the real `SqlalchemyUserRepository` implementation.

#### Inject dependencies by constuctor

PyDIT needs that each parameter of a class constructor have a default value (or `FunctionInject()`) to be resolved

> app/domain/user/services/create.py

```python
from pydit import FunctionInject
from app.adapters.repositories.interfaces.user_repositgory import IUserRepository

class CreateUserService:
  def __init__(
    self,
    user_repository: IUserRepository = FunctionInject(),
    other_property: str = FunctionInject(token="test")
  ):
    self.user_repository = user_repository

  def execute(self, data):
    self.user_repository.create(data)

    # Prints HELLO WORLD
    print(other_property)
```

#### Inject dependencies by function

PyDIT can handle user defined functions too.

> app/domain/user/services/create.py

```python
from typing import Any
from pydit import FunctionInject
from app.adapters.repositories.interfaces.user_repositgory import IUserRepository

def create_user(user_data: dict[str, Any], repository: IUserRepository = FunctionInject()):
  repository.create(user_data)
```

> app/config/dependencies.py

```python
from app.configs.di import pydit
from app.domain.user.services.create import create_user

def setup_dependencies():
  pydit.add_dependency(create_user, "create_user")
```

> app/routers/v1/user.py

```python
from fastapi import APIRouter
from app.configs.di import pydit
from app.domain.user.dto.create import CreateUserDTO


router = APIRouter(prefix="/users", tags=["Users"])

@router.post("")
def create(data: CreateUserDTO):
  create_service = pydit.get_value(token="create_user")
  create_service(data.dict())

  return "OK"
```

Injected functions also support keyword arguments, keyword-only (`*`) `FunctionInject()` parameters, regular optional parameters, and call-time overrides:

```python
def create_user(
  user_data: dict[str, Any],
  *,
  repository: IUserRepository = FunctionInject(),
):
  repository.create(user_data)

create_service = pydit.get_value(token="create_user")
create_service(user_data={"name": "Alice"})
create_service(user_data={"name": "Alice"}, repository=custom_repo)
```

### Singleton

To use singleton approach, pass true to `singleton` parameter in inject fn.

```python
from typing import cast, Any
from app.configs.di import pydit
# This class can be a Protocol or a clas that inherits from ABC
from app.adapters.repositories.interfaces.user_repositgory import IUserRepository

class CreateUserService:
  @pydit.inject(singleton=True)
  def user_repository(self) -> IUserRepository:
    return cast(IUserRepository, None)

  @pydit.inject(token="test")
  def other_property(self) -> str:
    return ""

  def execute(self, data: dict[str, Any]):
    self.user_repository.create(data)

    # Prints HELLO WORLD
    print(self.other_property)
```

### Factories

Register factory callables when dependencies require runtime construction (e.g., reading environment variables, calling alternative constructors like `Client.from_url(...)`, or choosing an implementation dynamically):

```python
from pydit import FunctionInject, PyDit, injectable_factory

pydit = PyDit()

def make_db_client(
  settings: AppSettings = FunctionInject(),
  logger: LoggerProtocol = FunctionInject(singleton=True),
) -> DatabaseClient:
  return DatabaseClient.from_url(settings.db_url, logger=logger)

pydit.add_factory(make_db_client)
# Or as a decorator:
# @pydit.factory
# @pydit.factory(token="db_client")
# Or using the default container:
# injectable_factory(make_db_client)
# @injectable_factory
# @injectable_factory(token="db_client")
```

- **Return-type & Protocol resolution**: PyDIT indexes the factory's return type annotation (`-> DatabaseClient` or `-> SomeProtocol`) for subclass and `Protocol` matching. If no class or `Protocol` return annotation is declared, provide an explicit `token`.
- **DI inside factories**: Factory parameters support `FunctionInject(...)` (including nested factories and `singleton=True`). Unannotated parameters without default values raise `MissingDefaultValueException`.
- **Singleton caching**: Resolving a factory with `singleton=True` invokes it once and caches the produced instance (invalidated on re-registration or `clear()`).
- **Circular dependencies**: Cycles involving factories (e.g. `Factory -> Class -> Factory`) are supported through lazy `DependencyProxy` placeholders. Eagerly accessing attributes/methods of an unresolved circular proxy *while the factory is still executing* raises `CircularFactoryDependencyException` — store the injected dependency and access it after construction completes.

### Package Scanning & Auto-Discovery

Mark classes and factories with `@injectable` / `@injectable_factory` and explicitly scan target packages at application startup:

```python
from pydit import FunctionInject, PyDit, injectable, injectable_factory

@injectable(token="user_repo", tags=["prod"])
class PostgresUserRepository(UserRepository):
  ...

@injectable(token="user_repo", tags=["test"])
class InMemoryUserRepository(UserRepository):
  ...

@injectable_factory
def make_db_client() -> DatabaseClient:
  return DatabaseClient()

@injectable
class UserService:
  def __init__(self, repo: UserRepository = FunctionInject()):
    self.repo = repo

container = PyDit()
container.scan("myapp.services", "myapp.repositories", exclude=["*.tests*"], tags=["prod"])
```

- **Explicit opt-in discovery**: Nothing is scanned implicitly on import; call `container.scan(*packages, exclude=..., tags=...)` with package/module names or imported module objects. It returns `list[IDependency]` with all dependencies registered during the scan.
- **Additive tag profiles**: When `tags` is provided, untagged dependencies (such as `UserService`) and dependencies matching at least one requested tag are registered. When `tags=None`, all discovered targets are registered.
- **Safe filtering & deduplication**: Excluded glob patterns (`exclude=["*.tests*"]`) are skipped before importing. Re-exported symbols across `__init__.py` or cross-package imports are deduplicated automatically.
- **Isolated containers & clear errors**: Each `PyDit()` container maintains its own independent registrations, and failed imports raise `ScanImportException` (`from pydit.exceptions.scan_error import ScanImportException`) with the failing module name and underlying cause.

## Features:

- [x] Inject values based on type signature
- [x] Inject values based on inheritance
- [x] Inject values via token
- [x] Resolves function dependencies, calling and injecting the call result
- [x] Factory functions for runtime dependency construction
- [x] Explicit package scanning and auto-discovery
- [x] Singleton support
- [x] Inject values in function calls or class constructor `__init__` based on the arguments' signatures
- [x] Add support for kwargs when inject values in functions

## Versioning & Release Workflow

PyDIT follows the `x.y.z` versioning pattern:

- **`x` (Major):** Major releases introducing breaking changes.
- **`y` (Minor):** New features and substantial backward-compatible changes.
- **`z` (Patch):** Bug fixes and minor improvements.

### Release Branches

1. Check the current version in `pyproject.toml` and determine the next target version (`x.y.z`) based on the scope of changes.
2. Create a release branch named after the target version (e.g., `1.0.3`).
3. Accumulate all commits belonging to that release cycle into the version branch.
4. Once all planned changes are complete, update `version` in `pyproject.toml` to match the branch name and open a Pull Request to `main`.

