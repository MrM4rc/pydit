# PyDIT (Python Dependency Injection with Typing)

## Descrição

Usando PyDit você poderá fazer uso do princípio da inversão de dependências, usando classes abstratas ou protocolos para criar interfaces.

PyDit permite que seu código dependa somente de coisas abstratas, sem conhecer a implementação real.

## Instalação

**Usando poetry**

```zsh
poetry add python-pydit
```

**Usando pip**

```zsh
pip install python-pydit
```

## Uso

Primeiro, vamos criar a instância do PyDit:

> app/configs/di.py

```python
from pydit import PyDit

pydit = PyDit()
```

Em seguida vamos importar a instância do PyDit e registrar as dependências:

> app/configs/dependencies.py

```python
from typing import Any
from app.configs.di import pydit
from app.adapters.repositories.sqlalchemy.user_repository import SqlalchemyUserRepository
from app.configs.database import get_db_config

def setup_dependencies():
  """
  Isso é apenas uma sugestão, você pode configura-las da maneira que preferir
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

**Chame a função para configurar as dependências no seu arquivo principal:**

> app/main.py

```python
from app.config.di import setup_dependencies()

setup_dependencies()
```

## Injectando Dependências

### Injetando usando python e seu @property decorator

PyDIT suporta injeção de dependência similar ao funcionamento do @property do python.

> app/domain/user/services/create.py

```python
from typing import cast, Any
from app.configs.di import pydit
# Esta classse pode ser um protocol ou uma class que herda de ABC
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

Como podemos ver no exemplo, a classe CreateUserService desconhece a existência da classe `SqlalchemyUserRepository`,<br />
dependendo somente da intarface `IUserRepository`

### Injetando dependências por construtor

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

PyDIT consegue resolver dependências de funções definidas pelo usuário.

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

Funções injetadas também suportam argumentos nomeados (`kwargs`), parâmetros `FunctionInject()` *keyword-only* (`*`), parâmetros opcionais comuns e sobrescrita em tempo de chamada:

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

Para utilizar o princípio singleton, basta passar o parâmetro singleton como true na função inject

```python
from typing import cast, Any
from app.configs.di import pydit
# Esta classse pode ser um protocol ou uma class que herda de ABC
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
  def __init__(self, repo: UserRepository = FunctionInject()):
    self.repo = repo

container = PyDit()
container.scan("myapp.services", "myapp.repositories", exclude=["*.tests*"], tags=["prod"])
```

- **Descoberta explícita (opt-in)**: Nada é escaneado implicitamente durante imports; chame `container.scan(*packages, exclude=..., tags=...)` passando nomes de pacotes/módulos ou objetos de módulo já importados. O método retorna `list[IDependency]` com as dependências registradas na execução.
- **Perfis aditivos via `tags`**: Quando `tags` é informado, dependências sem tags (como `UserService`) e dependências com ao menos uma tag correspondente são registradas. Com `tags=None`, todos os alvos descobertos são registrados.
- **Filtros seguros e deduplicação**: Padrões de exclusão (`exclude=["*.tests*"]`) são pulados antes do `import`. Símbolos re-exportados em `__init__.py` ou importados de outros pacotes são deduplicados automaticamente.
- **Containers isolados e erros claros**: Cada instância `PyDit()` mantém seus próprios registros independentes, e falhas de importação lançam `ScanImportException` (`from pydit.exceptions.scan_error import ScanImportException`) com o módulo exato e a exceção original encadeada.

## Features:

- [x] Injetar valores baseado na assinatura de tipos
- [x] Injetar valores baseado na herança de classes
- [x] Injetar valores via tokens
- [x] Resolve dependencias do tipo função, chamando a dependência e injetando seu resultado
- [x] Funções factory para construção de dependências em tempo de execução
- [x] Escaneamento explícito de pacotes e auto-descoberta
- [x] Suporte ao singleton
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

