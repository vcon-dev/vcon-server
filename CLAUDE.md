# vCon Server

Open source pipeline for vCon conversation records: a FastAPI service, a worker that runs chains of links, and plain Redis between them. Human docs start at `docs/index.md`. Developer setup is in `docs/contributing.md`.

## Layout

- `api/api.py`: the REST API
- `conserver/main.py`: the worker. `conserver/links/` holds links, `conserver/tracers/` holds tracers
- `common/`: shared code. `vcon.py`, `lib/`, `storage/`, `settings.py`, `config.py`
- `tests/`, `common/tests/`, `conserver/tests/`, and tests inside each link folder
- `docker/`: `Dockerfile` for dev and CI, `Dockerfile.api` and `Dockerfile.conserver` for production
- `scripts/docs/`: doc generators and `check.sh`

## Commands

The toolchain is uv with `uv.lock`, never Poetry.

```bash
uv sync --group conserver --group api --group storage-milvus   # plain uv sync cannot import the services
uv lock                                                        # after a dependency change
uv run pytest conserver/links/tag                              # host, tests that mock Redis
docker compose run --rm conserver pytest                       # everything, as CI does
uv run black path/to/changed_file.py                           # line length 120, changed files only
```

Many tests need Redis, and `-m "not integration"` does not exclude them. `docker compose` needs `.env`, `config.yml` and the `conserver` network: see `docs/getting-started/quick-start.md`.

## Docs check

```bash
bash scripts/docs/check.sh
```

It runs the generators, renders the diagrams and runs `mkdocs build --strict`. Never hand edit `docs/reference/environment.md`, `ports.md`, `api-routes.md` or `metrics.md`.

## Import paths

The path holds the repo root, `common`, `conserver` and `api` (`pytest.ini`, `docker/Dockerfile`). So:

- `import vcon` is vcon-lib, the `vcon` package in `pyproject.toml`. Server code builds vCons with `Vcon` from `lib.server_vcon`, a subclass that runs vcon-lib's code on 0.5.0 vCons only. A vCon older than 0.5.0 (0.4.0, 0.0.1, no `vcon`) is loaded, edited and read exactly as the server's own class did before vcon-lib; `common/tests/test_legacy_vcons_unchanged.py` checks that byte for byte against `common/tests/fixtures/legacy_vcons_golden.json`. Do not regenerate that file to make a test pass. `build_new` makes a vCon in that older shape too, so new vCons do not turn 0.5.0 ahead of a customer's migration. The subclass also keeps the server's call shapes (`add_analysis(extra=...)`, `add_attachment(type=...)`, dict `add_party`/`add_dialog`). Read that module for what differs from vcon-lib.
- Import shared code as `lib.*`: `from lib.vcon_redis import VconRedis`. Use `lib.queue.VconQueue` for queue work.
- Links live in `conserver/links`, not `server/links`, and load as `links.<name>`.
- Vendor transcribe modules are deprecated. Use `links.transcribe`.
- Redis is plain Redis. RedisJSON and Redis Stack appear only in the migration path.
- Importing `lib.server_vcon` points `vcon.Vcon` at the server's class, as `common/vcon.py` did by shadowing vcon-lib, so add-on links and a downstream image's links that write `from vcon import Vcon` keep working. `conserver/main.py` imports it before anything else. vcon-lib's own class is `vcon.vcon.Vcon`: never build that on stored data, since it migrates 0.4.0 on load, and `VconRedis.store_vcon` refuses to write a vCon migrated that way. `lib.server_vcon` also exposes `migrate_0_4_0_to_0_5_0`, `MigrationError`, `extensions_in_use` and `validate`.

## Consent boundary

Active consent management is outside this repo. The server carries and preserves `lawful_basis` attachments. It never creates, validates, enforces or manages consent, and it does not make a deployment compliant. A missing consent feature here is by design and not a bug. Do not add one, and do not document one. See `docs/concepts/lawful-basis.md`.

## Rules

- Example vCons use `"vcon": "0.4.0"`, unless the example is about core-05 (`"0.5.0"`, Sessions and Events).
- The server reads and writes both `0.4.0` and `0.5.0`. Use `lib.server_vcon.is_core_05()` to branch, and never stamp a `0.5.0` vCon back to `0.4.0`.
- Keep personal and company names out of issues, commits and pull requests.
- There is no product version. `pyproject.toml` holds a placeholder.
