# PyDIT — Python Dependency Injection with Typing

[![PyPI version](https://img.shields.io/pypi/v/python-pydit)](https://pypi.org/project/python-pydit/)
[![Python versions](https://img.shields.io/pypi/pyversions/python-pydit)](https://pypi.org/project/python-pydit/)
[![CI](https://github.com/MrM4rc/pydit/actions/workflows/.github-ci.yml/badge.svg)](https://github.com/MrM4rc/pydit/actions/workflows/.github-ci.yml)
[![Typing: Typed](https://img.shields.io/badge/typing-typed%20(PEP%20561)-blue)](https://peps.python.org/pep-0561/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-brightgreen)](https://github.com/MrM4rc/pydit/blob/main/pyproject.toml)
[![License: BSD-3-Clause](https://img.shields.io/github/license/MrM4rc/pydit)](https://github.com/MrM4rc/pydit/blob/main/LICENSE.txt)

## Translations

[Português](./docs/pt/main.md)

## Why PyDIT?

**Zero-dependency, `typing.Protocol`-driven Dependency Injection container for Python 3.10+.**

PyDIT lets your business logic depend on abstractions (`typing.Protocol` or `abc.ABC`) instead of concrete implementations — implementing the **Dependency Inversion Principle (DIP)** with clean Python types and minimal boilerplate:

- **Zero runtime dependencies**: Pure Python standard library only.
- **Runtime structural `Protocol` matching**: Depend on `typing.Protocol` interfaces without forcing concrete classes to inherit from them — alongside `abc.ABC` inheritance and explicit tokens.
- **Flexible injection styles**: Constructor (`__init__`), lazy `@pydit.inject()` properties, and sync/async function injection (`kwargs`, keyword-only `*`, and call-time overrides).
- **Factories, singletons & circular graphs**: Runtime factory callables, thread-safe singleton caching, isolated `PyDit()` containers, and lazy `DependencyProxy` circular dependency resolution.
- **Scoped lifetimes & resource teardown**: Explicit `transient`, `scoped`, and `singleton` lifetimes, `ContextVar`-isolated `container.scope(overrides=...)` blocks, nested scopes, and sync `yield` generator teardown in strict LIFO order.
- **Async resolution, async factories & `async_scope`**: Native `await container.aget_value(...)`, `async def` and `AsyncIterator[T]` factories, `container.async_scope(overrides=...)` blocks, and unified sync/async LIFO teardown via `async with container:` / `await container.aclose()`.
- **Explicit opt-in package scanning**: Discover `@injectable` and `@injectable_factory` targets on startup with `container.scan(...)`, `exclude` glob filters, and additive `tags` profiles.

## Install

```bash
pip install python-pydit
```

Or with Poetry:

```bash
poetry add python-pydit
```

> Package distribution name is `python-pydit`; import it in Python as `pydit`.

## Quickstart

Depend on a `Protocol` without inheritance and let `PyDit` wire the matching implementation automatically:

```python
from typing import Protocol
from pydit import FunctionInject, PyDit


class IUserRepository(Protocol):
    def create(self, name: str) -> str: ...


class InMemoryUserRepository:  # No inheritance required
    def create(self, name: str) -> str:
        return f"created:{name}"


class UserService:
    def __init__(self, repo: IUserRepository = FunctionInject()) -> None:
        self.repo = repo

    def register(self, name: str) -> str:
        return self.repo.create(name)


container = PyDit()
container.add_dependency(InMemoryUserRepository)
container.add_dependency(UserService)

service = container.get_value(UserService)
print(service.register("Alice"))  # created:Alice
```

## Usage

### Container Setup

Create a `PyDit` instance:

> `app/configs/di.py`

```python
from pydit import PyDit

pydit = PyDit()
```

Import the `PyDit` instance and register your project's dependencies:

> `app/configs/dependencies.py`

```python
from typing import Any
from app.configs.di import pydit
from app.adapters.repositories.sqlalchemy.user_repository import SqlalchemyUserRepository
from app.configs.database import get_db_config


def setup_dependencies() -> None:
    """Register application dependencies (customize as needed)."""
    dependencies: list[dict[str, Any]] = [
        {
            "dependency": SqlalchemyUserRepository,
            "token": "sqlalchemy_user_repository",
        },
        {
            "dependency": get_db_config,
            "token": "database_config",
        },
        {
            "dependency": "HELLO WORLD",
            "token": "test",
        },
    ]

    for dependency in dependencies:
        pydit.add_dependency(dependency["dependency"], dependency.get("token"))
```

Call `setup_dependencies()` in your application entrypoint:

> `app/main.py`

```python
from app.configs.dependencies import setup_dependencies

setup_dependencies()
```

### Injecting Dependencies

#### Inject by property

PyDIT supports lazy descriptor-based property injection with `@pydit.inject()`:

> `app/domain/user/services/create.py`

```python
from typing import Any, cast
from app.configs.di import pydit
# This interface can be a Protocol or a class that inherits from ABC
from app.adapters.repositories.interfaces.user_repository import IUserRepository


class CreateUserService:
    @pydit.inject()
    def user_repository(self) -> IUserRepository:
        return cast(IUserRepository, None)

    @pydit.inject(token="test")
    def other_property(self) -> str:
        return ""

    def execute(self, data: dict[str, Any]) -> None:
        self.user_repository.create(data)

        # Prints HELLO WORLD
        print(self.other_property)
```

As shown above, `CreateUserService` depends only on the `IUserRepository` interface, not on the concrete `SqlalchemyUserRepository` implementation.

#### Inject dependencies by constructor

PyDIT needs each parameter of a class constructor to have a default value (or `FunctionInject()`) to be resolved:

> `app/domain/user/services/create.py`

```python
from typing import Any
from pydit import FunctionInject
from app.adapters.repositories.interfaces.user_repository import IUserRepository


class CreateUserService:
    def __init__(
        self,
        user_repository: IUserRepository = FunctionInject(),
        other_property: str = FunctionInject(token="test"),
    ) -> None:
        self.user_repository = user_repository
        self.other_property = other_property

    def execute(self, data: dict[str, Any]) -> None:
        self.user_repository.create(data)

        # Prints HELLO WORLD
        print(self.other_property)
```

#### Inject dependencies into functions

PyDIT can inject dependencies into synchronous and `async def` functions as well:

> `app/domain/user/services/create.py`

```python
from typing import Any
from pydit import FunctionInject
from app.adapters.repositories.interfaces.user_repository import IUserRepository


def create_user(
    user_data: dict[str, Any],
    repository: IUserRepository = FunctionInject(),
) -> None:
    repository.create(user_data)
```

> `app/configs/dependencies.py`

```python
from app.configs.di import pydit
from app.domain.user.services.create import create_user


def setup_dependencies() -> None:
    pydit.add_dependency(create_user, "create_user")
```

> `app/routers/v1/user.py`

```python
from fastapi import APIRouter
from app.configs.di import pydit
from app.domain.user.dto.create import CreateUserDTO

router = APIRouter(prefix="/users", tags=["Users"])


@router.post("")
def create(data: CreateUserDTO) -> str:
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
) -> None:
    repository.create(user_data)


create_service = pydit.get_value(token="create_user")
create_service(user_data={"name": "Alice"})
create_service(user_data={"name": "Alice"}, repository=custom_repo)
```

### Lifetimes & Scopes

PyDIT supports three explicit lifetimes via `Lifetime` (or string literals `"transient"`, `"scoped"`, `"singleton"`):

- **`Lifetime.TRANSIENT`** *(default)*: Creates a new instance on every resolution.
- **`Lifetime.SCOPED`**: Shares one instance per active `with container.scope():` block, isolated across threads, `asyncio` tasks, and separate `PyDit` instances via a per-container `ContextVar`.
- **`Lifetime.SINGLETON`**: Caches one instance per container.

Existing `singleton=True` / `singleton=False` call-site flags remain 100% backward-compatible (`singleton=True` maps to `Lifetime.SINGLETON`). Incompatible combinations (such as passing `singleton=True` with `lifetime="scoped"`, overriding a registered `"scoped"`/`"singleton"` dependency with a different lifetime, or registering a non-callable instance with `lifetime="scoped"`) raise `LifetimeConflictException`.

```python
from pydit import FunctionInject, Lifetime, PyDit

container = PyDit()
container.add_dependency(UnitOfWork, lifetime=Lifetime.SCOPED)
container.add_dependency(UserRepo)  # transient; depends on UnitOfWork
container.add_dependency(OrderRepo)  # transient; depends on UnitOfWork

with container.scope(overrides={"tenant_id": "acme"}) as scope:
    users = container.get_value(UserRepo)
    orders = container.get_value(OrderRepo)
    assert users.uow is orders.uow
    assert scope.get_value(token="tenant_id") == "acme"
```

- **Nested scopes**: Each nested `with container.scope():` owns its own isolated `"scoped"` instance cache and teardown stack while inheriting only non-overridden `overrides` from its parent scope. Calling `outer.get_value(...)` explicitly targets `outer` even while an inner scope is active. Using a closed scope raises `ScopeClosedException`.
- **Overrides contract**: `overrides` values are always treated as pre-built constants (even if callable), do not need to be globally registered, and are checked before the container registry by token, exact type, MRO, or `Protocol` compatibility. During `"singleton"` construction, global overrides are ignored; depending on a `"scoped"` dependency or an override-only key (directly or transitively) raises `CaptiveDependencyException`.
- **Property injection compatibility**: `@container.inject()` checks active scope overrides before `instance.__dict__` caching and skips instance caching whenever resolution touches a scope directly or transitively.
- **Sync `yield` resource teardown**: Generator factories annotated with `Iterator[T]` or `Generator[T, ...]` execute setup up to `yield`, propagate exceptions via `gen.throw(...)` (supporting `commit`/`rollback`/`close`), and enforce a single `yield`:

```python
from collections.abc import Iterator
from pydit import PyDit

container = PyDit()


@container.factory(lifetime="scoped")
def make_uow() -> Iterator[UnitOfWork]:
    uow = UnitOfWork()
    try:
        yield uow
        uow.commit()
    except Exception:
        uow.rollback()
        raise
    finally:
        uow.close()


with container.scope():
    uow = container.get_value(UnitOfWork)
# Teardowns run in strict LIFO order on scope exit.
```

- **Teardown ownership**: `"singleton"` `yield` factories (and `"transient"` `yield` factories constructed during singleton initialization) attach to the container's teardown stack and close in LIFO order via `with container:` or `container.close()` (keeping registrations intact). `"scoped"` and `"transient"` `yield` factories attach to the active scope (raising `NoActiveScopeException` outside a scope). `container.clear()` closes pending sync teardowns before clearing registrations and cached singletons.
- **New exceptions** (all inheriting from `CustomException` and exported from `pydit`): `NoActiveScopeException`, `ScopeClosedException`, `CaptiveDependencyException`, and `LifetimeConflictException`.

### Async Resolution, Async Factories & `async_scope`

PyDIT natively supports asynchronous dependency graphs (`async def` factories, `AsyncIterator[T]` / `AsyncGenerator[T, ...]` resource factories, `await container.aget_value(...)`, `async with container.async_scope(...)`, and unified LIFO `await container.aclose()`).

> Examples below use `FastAPI` and `httpx` purely as user-side application examples — PyDIT itself has zero runtime dependencies.

#### App lifespan (`async with container:` / `await container.aclose()`)

Register an async singleton resource (such as an `httpx.AsyncClient` or database pool) with `lifetime="singleton"`, resolve it on startup, and let `async with container:` (or an explicit `await container.aclose()`) run both sync and async singleton teardowns in strict LIFO order on shutdown:

```python
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from fastapi import FastAPI
import httpx
from pydit import PyDit

container = PyDit()


@container.factory(lifetime="singleton")
async def make_http_client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with container:
        await container.aget_value(httpx.AsyncClient)
        yield
    # Calls `await container.aclose()` on exit, closing sync and async teardowns in LIFO order.


app = FastAPI(lifespan=lifespan)
```

#### Request-scoped `async_scope` (FastAPI)

Use a frozen dataclass key (such as `TenantId`) for strongly-typed per-request overrides, register a `"scoped"` async generator factory for your `AsyncSession` / `UnitOfWork`, and open an `async_scope` per HTTP request:

```python
from collections.abc import AsyncIterator
from dataclasses import dataclass
from fastapi import Request
from pydit import FunctionInject


@dataclass(frozen=True)
class TenantId:
    value: str


@container.factory(lifetime="scoped")
async def make_uow(tenant: TenantId = FunctionInject()) -> AsyncIterator[UnitOfWork]:
    # Works the same way for AsyncSession or any async unit of work
    uow = UnitOfWork(tenant_id=tenant.value)
    try:
        yield uow
        await uow.commit()
    except BaseException:
        await uow.rollback()
        raise
    finally:
        await uow.close()


@app.post("/orders")
async def create_order(request: Request) -> dict[str, str]:
    tenant_id = TenantId(value=request.headers["x-tenant-id"])
    async with container.async_scope(overrides={TenantId: tenant_id}) as scope:
        service = await scope.aget_value(OrderService)
        # Inside the active async_scope, `await container.aget_value(OrderService)` also resolves against it.
        await service.place_order()
        return {"status": "ok"}
```

#### Background job-scoped example

The same `TenantId` dataclass override pattern applies to async worker handlers outside HTTP requests:

```python
async def process_job(tenant_id: str, job_id: str) -> None:
    async with container.async_scope(
        overrides={TenantId: TenantId(value=tenant_id)}
    ) as scope:
        handler = await scope.aget_value(JobHandler)
        await handler.handle(job_id)
```

- **Sync guard & atomic teardown**: `AsyncDependencyInSyncContextException` is raised when synchronous `get_value()` or `@container.inject()` encounters an async factory (or an async-constructed dependency graph), when a synchronous `container.scope()` tries to resolve a `"scoped"` or `"transient"` `async yield` factory, or during an atomic pre-check in sync `container.close()` / `container.clear()` when async teardowns are still pending — call `await container.aclose()` before `container.clear()`.
- **Mixed sync/async & backward compatibility**: Calling `container.get_value(async_fn)` continues to work for `async def` callables whose injected dependencies are synchronous. Use `await container.aget_value(async_fn)` when its dependency graph contains async factories so those dependencies are resolved eagerly before returning the wrapper.
- **Exports**: `AsyncScope` and `AsyncDependencyInSyncContextException` are exported directly from `pydit`.

### Singleton

To cache and reuse a single instance per container, pass `singleton=True` to `@pydit.inject(...)` or `FunctionInject(...)`:

```python
from typing import Any, cast
from app.configs.di import pydit
# This interface can be a Protocol or a class that inherits from ABC
from app.adapters.repositories.interfaces.user_repository import IUserRepository


class CreateUserService:
    @pydit.inject(singleton=True)
    def user_repository(self) -> IUserRepository:
        return cast(IUserRepository, None)

    @pydit.inject(token="test")
    def other_property(self) -> str:
        return ""

    def execute(self, data: dict[str, Any]) -> None:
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
    def __init__(self, repo: UserRepository = FunctionInject()) -> None:
        self.repo = repo


container = PyDit()
container.scan(
    "myapp.services",
    "myapp.repositories",
    exclude=["*.tests*"],
    tags=["prod"],
)
```

- **Explicit opt-in discovery**: Nothing is scanned implicitly on import; call `container.scan(*packages, exclude=..., tags=...)` with package/module names or imported module objects. It returns `list[IDependency]` with all dependencies registered during the scan.
- **Additive tag profiles**: When `tags` is provided, untagged dependencies (such as `UserService`) and dependencies matching at least one requested tag are registered. When `tags=None`, all discovered targets are registered.
- **Safe filtering & deduplication**: Excluded glob patterns (`exclude=["*.tests*"]`) are skipped before importing. Re-exported symbols across `__init__.py` or cross-package imports are deduplicated automatically.
- **Isolated containers & clear errors**: Each `PyDit()` container maintains its own independent registrations, and failed imports raise `ScanImportException` (`from pydit.exceptions.scan_error import ScanImportException`) with the failing module name and underlying cause.

## Features

- [x] Inject values based on type signature
- [x] Inject values based on inheritance
- [x] Inject values via token
- [x] Resolves function dependencies, calling and injecting the call result
- [x] Factory functions for runtime dependency construction
- [x] Explicit package scanning and auto-discovery
- [x] Singleton support
- [x] Explicit lifetimes (`transient`, `scoped`, `singleton`), `ContextVar`-isolated scopes, overrides, and sync `yield` resource teardown
- [x] Async dependency resolution (`aget_value`), async / `AsyncIterator[T]` factories, `async_scope`, and unified LIFO `aclose()`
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
