# Load dynamic modules

The conserver can run a link or tracer whose code lives outside the repo, as long as the module is already importable in the worker's environment. The conserver never installs packages at run time. This page shows how to put a module in place, how to configure it, and what happens when it is missing.

## Add a module to the configuration

Give a link or tracer the `module` to import.

```yaml
links:
  packaged_link:
    module: custom_link_package.main
    options:
      setting: value

tracers:
  packaged_tracer:
    module: custom_tracer
    options: {}
```

Use the `imports` section to load a module when each worker starts, rather than when a vCon first reaches it. A missing module then stops the worker at startup instead of failing vCons one at a time.

```yaml
imports:
  custom_utility:
    module: custom_utils
  legacy_module: some.legacy.module   # Older form: the module name alone
```

See [YAML configuration](../configuration/yaml-configuration.md#import-extra-modules) for the section itself. Storage adapters load the same way, by module name.

## Bake modules into an image

Install the package when you build the image. Every worker then has the same version, and a deployment needs no access to a package index at run time.

```dockerfile
FROM public.ecr.aws/r4g1k2s3/vcon-dev/vcon-server-conserver:<version>
RUN pip install custom-link-package==1.2.3
```

The published images keep `pip` in `/opt/venv` for this.

## Mount a module on the path

A package directory in a folder on the worker's `PYTHONPATH` imports by name, with no install. The images put `/app/` first on `PYTHONPATH`, and the Compose file mounts the repo at `/app`. A directory `my_link/` with an `__init__.py` at the repo root therefore loads as `module: my_link`.

Mounted code is not versioned with the image, so record which commit of it each deployment runs.

## Learn the loading rules

1. The conserver imports `module` the first time an entry needs it: at worker startup for `imports`, and when a vCon reaches it for a link or tracer.
2. It keeps the module for the life of the process. Each worker process does this for itself.
3. If the import fails, the worker logs one error line that names the module and the config entry, and installs nothing. When a module the entry's module imports is missing, the line names that one. For any other error raised while the module imports, such as a syntax error, it gives the error's own message.

```text
Module custom_link_package.main, named by links entry packaged_link, is not installed. The conserver does not install packages at run time: install it in the image or put it on the PYTHONPATH
Module custom_link_package.main, named by links entry packaged_link, cannot be imported: it needs requests, which is not installed
```

| Entry | Effect of a missing module |
|---|---|
| `imports` | The worker exits at startup. A single worker takes the conserver process with it. With `CONSERVER_WORKERS` above 1, the main process restarts the worker every 5 seconds, and it fails and logs the line again each time |
| Link | The vCon moves to the dead letter queue, as does every later vCon that reaches the link, until the module is installed |
| Tracer | The same as any tracer error. See [Handle a tracer failure](creating-tracers.md#handle-a-tracer-failure) |

A typo in `module`, or a private package left out of the image, therefore fails loudly. It cannot pull a package of the same name from a public index.

## Remove `pip_name` from older configurations

Earlier versions ran `pip install` for a missing module, using the entry's `pip_name` or the module name. That key is now ignored. A configuration that still has it loads, and each worker logs one warning per entry, the first time it uses the entry:

```text
links entry packaged_link sets pip_name custom-link-package==1.2.3, which is ignored: the conserver does not install packages at run time
```

Before you upgrade, check that every module the configuration names imports in the new image without a network install. Then install each package [in the image](#bake-modules-into-an-image) and delete the `pip_name` keys.

## Reach a private package

Give `pip` its credentials at build time, through its own channels, and keep them out of the image layers:

- For a private index, pass `PIP_INDEX_URL` to `pip` from a BuildKit secret mount.
- For a private Git repo, install `git+ssh://git@github.com/org/repo.git@v1.2.3` in a `RUN --mount=type=ssh` step.

## Package a module

```
my-vcon-link/
  pyproject.toml
  README.md
  my_link/
    __init__.py
```

```toml
[build-system]
requires = ["setuptools>=61.0"]
build-backend = "setuptools.build_meta"

[project]
name = "my-vcon-link"
version = "1.0.0"
description = "Custom vCon processing link"
requires-python = ">=3.12"
dependencies = [
    "requests>=2.31.0",
]
```

The module follows the [link contract](creating-links.md#follow-the-link-contract). It imports server code such as `lib.vcon_redis` from the running server, so do not list those as dependencies. Tests outside the repo need the server's `common/` on the path, or a stub.

```python
# my_link/__init__.py

from lib.logging_utils import init_logger
from lib.vcon_redis import VconRedis

logger = init_logger(__name__)

default_options = {
    "setting": "default",
}


def run(vcon_uuid, link_name, opts=default_options):
    options = {**default_options, **(opts or {})}

    vcon_redis = VconRedis()
    vcon = vcon_redis.get_vcon(vcon_uuid)
    if vcon is None:
        return None

    # Your processing logic

    vcon_redis.store_vcon(vcon)
    return vcon_uuid
```

Publish the package the way your project publishes everything else, ideally from CI on a tag push, and state which server image you tested against.

## Keep third-party code safe

Dynamic modules run with the same access as the conserver. That covers Redis, every vCon and all credentials in `config.yml`.

- Pin every package you install in the image to a version or tag.
- Read the code of a module before you add it, and scan its dependencies in your own CI.
- Install from sources you trust.
- Protect global API keys. `POST /config` rewrites the configuration, and a worker that rereads it can run any module the image holds.

## Handle a missing dependency

Import optional packages inside `run`, and raise a clear error so the vCon reaches the dead letter queue:

```python
def run(vcon_uuid, link_name, opts=default_options):
    try:
        import optional_dependency
    except ImportError as e:
        raise ImportError("Install optional-dependency to use this link") from e
```

## Troubleshoot a dynamic module

Run these in the conserver container.

| Check | Command |
|---|---|
| Is it installed | `pip list \| grep my-package` |
| Does it import | `python -c "import my_module; print(my_module)"` |
| Are there conflicts | `pip check` |

The conserver log names the module and the config entry that could not load it. Fix it in the image or on the path, then restart the conserver. Installing into a running container does not survive the next container start.
