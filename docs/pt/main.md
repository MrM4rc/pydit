# PyDIT — Python Dependency Injection with Typing

[![PyPI version](https://img.shields.io/pypi/v/python-pydit)](https://pypi.org/project/python-pydit/)
[![Python versions](https://img.shields.io/pypi/pyversions/python-pydit)](https://pypi.org/project/python-pydit/)
[![CI](https://github.com/MrM4rc/pydit/actions/workflows/.github-ci.yml/badge.svg)](https://github.com/MrM4rc/pydit/actions/workflows/.github-ci.yml)
[![Typing: Typed](https://img.shields.io/badge/typing-typed%20(PEP%20561)-blue)](https://peps.python.org/pep-0561/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-brightgreen)](https://github.com/MrM4rc/pydit/blob/main/pyproject.toml)
[![License: BSD-3-Clause](https://img.shields.io/github/license/MrM4rc/pydit)](https://github.com/MrM4rc/pydit/blob/main/LICENSE.txt)

## Idiomas

[English](../../README.md)

## Por que PyDIT?

**Container de Injeção de Dependências orientado a `typing.Protocol` e zero dependências para Python 3.10+.**

O PyDIT permite que sua lógica de negócio dependa apenas de abstrações (`typing.Protocol` ou `abc.ABC`) em vez de implementações concretas — aplicando o **Princípio da Inversão de Dependências (DIP)** com tipagem limpa e mínimo *boilerplate*:

- **Zero dependências externas**: Apenas biblioteca padrão do Python.
- **Compatibilidade estrutural em runtime com `Protocol`**: Dependa de interfaces `typing.Protocol` sem obrigar herança explícita nas implementações — além de herança `abc.ABC` e tokens explícitos.
- **Múltiplos estilos de injeção**: Construtor (`__init__`), propriedades preguiçosas (`@pydit.inject()`) e funções `sync`/`async` (com `kwargs`, parâmetros *keyword-only* `*` e sobrescrita em tempo de chamada).
- **Factories, singletons e ciclos**: Funções *factory* com construção em runtime, cache de singleton *thread-safe*, containers `PyDit()` isolados e resolução preguiçosa de ciclos via `DependencyProxy`.
- **Escopos e encerramento de recursos**: Lifetimes explícitos (`transient`, `scoped`, `singleton`), blocos `container.scope(overrides=...)` isolados por `ContextVar`, escopos aninhados e teardown síncrono via `yield` em ordem LIFO estrita.
- **Resolução assíncrona, factories async e `async_scope`**: Suporte nativo a `await container.aget_value(...)`, factories `async def` e `AsyncIterator[T]`, blocos `container.async_scope(overrides=...)` e teardown unificado sync/async em ordem LIFO via `async with container:` / `await container.aclose()`.
- **Escaneamento explícito de pacotes**: Descubra alvos `@injectable` e `@injectable_factory` na inicialização via `container.scan(...)` com filtros `exclude` e perfis aditivos de `tags`.

## Instalação

```bash
pip install python-pydit
```

Ou com Poetry:

```bash
poetry add python-pydit
```

> O nome do pacote no PyPI é `python-pydit`; no Python, importe como `pydit`.

## Quickstart

Dependa de um `Protocol` sem herança e deixe o `PyDit` conectar automaticamente a implementação compatível:

```python
from typing import Protocol
from pydit import FunctionInject, PyDit


class IUserRepository(Protocol):
    def create(self, name: str) -> str: ...


class InMemoryUserRepository:  # Não exige herança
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

## Uso

### Configuração do Container

Crie a instância do `PyDit`:

> `app/configs/di.py`

```python
from pydit import PyDit

pydit = PyDit()
```

Em seguida, importe a instância do `PyDit` e registre as dependências:

> `app/configs/dependencies.py`

```python
from typing import Any
from app.configs.di import pydit
from app.adapters.repositories.sqlalchemy.user_repository import SqlalchemyUserRepository
from app.configs.database import get_db_config


def setup_dependencies() -> None:
    """Isto é apenas uma sugestão; configure como preferir."""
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

Chame `setup_dependencies()` no arquivo principal da aplicação:

> `app/main.py`

```python
from app.configs.dependencies import setup_dependencies

setup_dependencies()
```

## Injetando Dependências

### Injetando usando `@pydit.inject()` (estilo `@property`)

O PyDIT suporta injeção de dependência preguiçosa via descritor similar ao `@property` do Python:

> `app/domain/user/services/create.py`

```python
from typing import Any, cast
from app.configs.di import pydit
# Esta classe pode ser um Protocol ou uma classe que herda de ABC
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

        # Imprime HELLO WORLD
        print(self.other_property)
```

Como podemos ver no exemplo, a classe `CreateUserService` desconhece a existência da classe `SqlalchemyUserRepository`, dependendo somente da interface `IUserRepository`.

### Injetando dependências por construtor

O PyDIT exige que cada parâmetro do construtor de uma classe tenha um valor padrão (ou `FunctionInject()`) para ser resolvido:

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

        # Imprime HELLO WORLD
        print(self.other_property)
```

### Injetando dependências em funções

O PyDIT consegue resolver dependências de funções síncronas e `async def` definidas pelo usuário:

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

Funções injetadas também suportam argumentos nomeados (`kwargs`), parâmetros `FunctionInject()` *keyword-only* (`*`), parâmetros opcionais comuns e sobrescrita em tempo de chamada:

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

### Lifetimes e Escopos

O PyDIT suporta três lifetimes explícitos via `Lifetime` (ou strings literais `"transient"`, `"scoped"`, `"singleton"`):

- **`Lifetime.TRANSIENT`** *(padrão)*: Cria uma nova instância a cada resolução.
- **`Lifetime.SCOPED`**: Compartilha uma única instância dentro de um bloco `with container.scope():`, com isolamento entre threads, tarefas `asyncio` e instâncias distintas de `PyDit` usando um `ContextVar` por container.
- **`Lifetime.SINGLETON`**: Mantém uma única instância em cache por container.

Os parâmetros `singleton=True` / `singleton=False` permanecem 100% retrocompatíveis (`singleton=True` equivale a `Lifetime.SINGLETON`). Combinações incompatíveis (como `singleton=True` junto com `lifetime="scoped"`, sobrescrever uma dependência registrada como `"scoped"`/`"singleton"` com outro lifetime ou registrar uma instância não-chamável como `"scoped"`) lançam `LifetimeConflictException`.

```python
from pydit import FunctionInject, Lifetime, PyDit

container = PyDit()
container.add_dependency(UnitOfWork, lifetime=Lifetime.SCOPED)
container.add_dependency(UserRepo)  # transient; depende de UnitOfWork
container.add_dependency(OrderRepo)  # transient; depende de UnitOfWork

with container.scope(overrides={"tenant_id": "acme"}) as scope:
    users = container.get_value(UserRepo)
    orders = container.get_value(OrderRepo)
    assert users.uow is orders.uow
    assert scope.get_value(token="tenant_id") == "acme"
```

- **Escopos aninhados**: Cada `with container.scope():` aninhado mantém seu próprio cache `"scoped"` e sua própria pilha de teardown, herdando apenas os `overrides` não sobrescritos do escopo pai. Chamar `outer.get_value(...)` resolve explicitamente contra `outer` mesmo dentro de um escopo filho. Usar um escopo já fechado lança `ScopeClosedException`.
- **Contrato de `overrides`**: Os valores em `overrides` são sempre tratados como constantes prontas (mesmo se forem chamáveis), não precisam estar registrados globalmente e têm precedência sobre o registro por token, tipo exato, MRO ou compatibilidade estrutural de `Protocol`. Durante a construção de um `"singleton"`, `overrides` globais são ignorados; depender de algo `"scoped"` ou exclusivo de `overrides` (direta ou transitivamente) lança `CaptiveDependencyException`.
- **Compatibilidade com `@container.inject()`**: `DependencyProperty` verifica `overrides` do escopo ativo antes de consultar `instance.__dict__` e não grava em cache quando a resolução depende de escopo (direta ou transitivamente).
- **Teardown síncrono com `yield`**: Factories geradoras anotadas com `Iterator[T]` ou `Generator[T, ...]` executam a inicialização até o `yield`, propagam exceções via `gen.throw(...)` (permitindo `commit`/`rollback`/`close`) e exigem exatamente um `yield`:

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
# Os teardowns rodam em ordem LIFO estrita ao sair do escopo.
```

- **Propriedade do teardown**: Factories `yield` com lifetime efetivo `"singleton"` (e factories `yield` `"transient"` construídas durante a inicialização de um singleton) são associadas à pilha do container e encerradas em ordem LIFO via `with container:` ou `container.close()` (preservando os registros). Factories `yield` `"scoped"` e `"transient"` fora de singletons pertencem ao escopo ativo (lançando `NoActiveScopeException` fora de um escopo). `container.clear()` executa os teardowns pendentes antes de limpar os registros e o cache de singletons.
- **Novas exceções** (todas herdando de `CustomException` e exportadas em `pydit`): `NoActiveScopeException`, `ScopeClosedException`, `CaptiveDependencyException` e `LifetimeConflictException`.

### Resolução Assíncrona, Factories Async e `async_scope`

O PyDIT suporta nativamente grafos de dependência assíncronos (factories `async def`, factories de recurso `AsyncIterator[T]` / `AsyncGenerator[T, ...]`, `await container.aget_value(...)`, `async with container.async_scope(...)` e teardown unificado em ordem LIFO com `await container.aclose()`).

> Os exemplos abaixo usam `FastAPI` e `httpx` apenas como exemplos do lado da aplicação — o PyDIT em si mantém zero dependências em tempo de execução.

#### Lifespan da aplicação (`async with container:` / `await container.aclose()`)

Registre um recurso singleton assíncrono (como `httpx.AsyncClient` ou um pool de banco) com `lifetime="singleton"`, resolva-o na inicialização e deixe `async with container:` (ou uma chamada explícita a `await container.aclose()`) executar os teardowns síncronos e assíncronos em ordem LIFO estrita no encerramento:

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
    # Chama `await container.aclose()` ao sair, encerrando teardowns sync e async em ordem LIFO.


app = FastAPI(lifespan=lifespan)
```

#### `async_scope` por requisição (FastAPI)

Use uma dataclass congelada (como `TenantId`) como chave fortemente tipada para `overrides` por requisição, registre uma factory geradora assíncrona `"scoped"` para sua `AsyncSession` / `UnitOfWork` e abra um `async_scope` por requisição HTTP:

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
    # Funciona da mesma forma para AsyncSession ou qualquer unidade de trabalho assíncrona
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
        # Dentro do async_scope ativo, `await container.aget_value(OrderService)` também resolve contra ele.
        await service.place_order()
        return {"status": "ok"}
```

#### Exemplo com escopo de job em background

O mesmo padrão de override com a dataclass `TenantId` funciona em handlers assíncronos de workers fora de requisições HTTP:

```python
async def process_job(tenant_id: str, job_id: str) -> None:
    async with container.async_scope(
        overrides={TenantId: TenantId(value=tenant_id)}
    ) as scope:
        handler = await scope.aget_value(JobHandler)
        await handler.handle(job_id)
```

- **Proteção síncrona e teardown atômico**: `AsyncDependencyInSyncContextException` é lançada quando `get_value()` síncrono ou `@container.inject()` encontra uma factory async (ou um grafo construído de forma assíncrona), quando um `container.scope()` síncrono tenta resolver uma factory `async yield` `"scoped"` ou `"transient"`, ou na verificação prévia atômica em `container.close()` / `container.clear()` síncronos quando há teardowns assíncronos pendentes — chame `await container.aclose()` antes de `container.clear()`.
- **Uso misto sync/async e retrocompatibilidade**: Chamar `container.get_value(async_fn)` continua funcionando para funções `async def` cujas dependências injetadas são síncronas. Use `await container.aget_value(async_fn)` quando o grafo de dependências incluir factories assíncronas para que sejam resolvidas antecipadamente antes do retorno do wrapper.
- **Exports**: `AsyncScope` e `AsyncDependencyInSyncContextException` são exportados diretamente de `pydit`.

### Singleton

Para reutilizar uma única instância por container, passe `singleton=True` em `@pydit.inject(...)` ou `FunctionInject(...)`:

```python
from typing import Any, cast
from app.configs.di import pydit
# Esta classe pode ser um Protocol ou uma classe que herda de ABC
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

        # Imprime HELLO WORLD
        print(self.other_property)
```

### Factories

Registre funções *factory* quando dependências precisarem de construção em tempo de execução (ex.: leitura de variáveis de ambiente, construtores alternativos como `Client.from_url(...)` ou escolha dinâmica de implementação):

```python
from pydit import FunctionInject, PyDit, injectable_factory

pydit = PyDit()


def make_db_client(
    settings: AppSettings = FunctionInject(),
    logger: LoggerProtocol = FunctionInject(singleton=True),
) -> DatabaseClient:
    return DatabaseClient.from_url(settings.db_url, logger=logger)


pydit.add_factory(make_db_client)
# Ou como decorator:
# @pydit.factory
# @pydit.factory(token="db_client")
# Ou usando o container padrão:
# injectable_factory(make_db_client)
# @injectable_factory
# @injectable_factory(token="db_client")
```

- **Resolução por tipo de retorno e `Protocol`**: O PyDIT indexa a anotação de retorno da factory (`-> DatabaseClient` ou `-> SomeProtocol`) para resolução por herança ou compatibilidade de `Protocol`. Caso não haja anotação de classe/`Protocol`, informe um `token` explícito.
- **DI dentro de factories**: Parâmetros da factory aceitam `FunctionInject(...)` (incluindo factories aninhadas e `singleton=True`). Parâmetros sem anotação de DI e sem valor padrão lançam `MissingDefaultValueException`.
- **Cache de singleton**: Ao resolver uma factory com `singleton=True`, ela é executada uma única vez e a instância retornada fica em cache (invalidado ao re-registrar ou chamar `clear()`).
- **Dependências circulares**: Ciclos envolvendo factories (ex.: `Factory -> Class -> Factory`) são suportados via placeholders `DependencyProxy`. Acessar atributos/métodos de um proxy circular ainda não resolvido *durante a execução da factory* lança `CircularFactoryDependencyException` — armazene a dependência injetada e acesse-a após a construção concluir.

### Escaneamento de Pacotes e Auto-Descoberta

Marque classes e factories com `@injectable` / `@injectable_factory` e escaneie pacotes explicitamente na inicialização da aplicação:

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

- **Descoberta explícita (opt-in)**: Nada é escaneado implicitamente durante imports; chame `container.scan(*packages, exclude=..., tags=...)` passando nomes de pacotes/módulos ou objetos de módulo já importados. O método retorna `list[IDependency]` com as dependências registradas na execução.
- **Perfis aditivos via `tags`**: Quando `tags` é informado, dependências sem tags (como `UserService`) e dependências com ao menos uma tag correspondente são registradas. Com `tags=None`, todos os alvos descobertos são registrados.
- **Filtros seguros e deduplicação**: Padrões de exclusão (`exclude=["*.tests*"]`) são pulados antes do `import`. Símbolos re-exportados em `__init__.py` ou importados de outros pacotes são deduplicados automaticamente.
- **Containers isolados e erros claros**: Cada instância `PyDit()` mantém seus próprios registros independentes, e falhas de importação lançam `ScanImportException` (`from pydit.exceptions.scan_error import ScanImportException`) com o módulo exato e a exceção original encadeada.

## Features

- [x] Injetar valores baseado na assinatura de tipos
- [x] Injetar valores baseado na herança de classes
- [x] Injetar valores via tokens
- [x] Resolve dependências do tipo função, chamando a dependência e injetando seu resultado
- [x] Funções factory para construção de dependências em tempo de execução
- [x] Escaneamento explícito de pacotes e auto-descoberta
- [x] Suporte ao singleton
- [x] Lifetimes explícitos (`transient`, `scoped`, `singleton`), escopos isolados por `ContextVar`, `overrides` e teardown síncrono via `yield`
- [x] Resolução assíncrona (`aget_value`), factories async / `AsyncIterator[T]`, `async_scope` e `aclose()` unificado em ordem LIFO
- [x] Injetar valores em funções ou construtores de classe `__init__` baseado na assinatura de argumentos
- [x] Adicionar suporte à kwargs quando injetando valores em funções

## Versionamento e Fluxo de Release

O PyDIT segue o padrão de versionamento `x.y.z`:

- **`x` (Major):** Grandes releases contendo *breaking changes*.
- **`y` (Minor):** Novas funcionalidades (*features*) e mudanças grandes retrocompatíveis.
- **`z` (Patch):** Correções de bugs e pequenos ajustes.

### Branches de Release

1. Verifique a versão atual no `pyproject.toml` e defina a próxima versão alvo (`x.y.z`) conforme o escopo das alterações.
2. Crie uma branch levando exatamente o nome da versão alvo (ex.: `1.0.3`).
3. Concentre os commits referentes àquele ciclo de entrega nessa branch.
4. Ao finalizar todas as entregas previstas para a versão, atualize o campo `version` no `pyproject.toml` e abra o Pull Request para a `main`.
