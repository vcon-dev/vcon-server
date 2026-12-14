# migrate_core_05

Migrates a vCon from syntax `0.4.0` (draft-ietf-vcon-vcon-core-04) to `0.5.0` (draft-ietf-vcon-vcon-core-05), which adds Sessions and Events.

Module: `links.migrate_core_05`

The migration is `migrate_0_4_0_to_0_5_0` from vcon-lib (`vcon` on PyPI, 1.0.6 or later), which implements Appendix A.1 of core-05. The link prepares the stored vCon for it, finishes the attachment the server owns, and stores the result.

## Set the options

| Option | Type | Default | Description |
|---|---|---|---|
| `strict` | bool | `false` | Raise when a field the draft requires has no source in the `0.4.0` vCon, in place of the documented fallback. The error then follows `on_error` |
| `on_error` | string | `continue` | What happens when the migration raises. `continue` passes the vCon on unchanged, still `0.4.0`. `halt` stops the chain. `raise` sends the vCon to the ingress [dead letter queue](../../operations/dead-letter-queue.md) |

The link merges `default_options`, so `options: {}` runs with the defaults. Any other `on_error` value raises `ValueError`.

## Follow the processing steps

1. Load the vCon. A missing vCon halts the chain.
2. A vCon that is already `0.5.0` is not migrated again. It is stored, which brings its `extensions` up to date, and the chain goes on.
3. Bring anything else to canonical `0.4.0` the way every write does: legacy field names renamed, `vcon` set to `0.4.0`. Drop the null fields the API model adds, such as `subject`, `appended` and dialog `alg`, since no vCon parameter takes null.
4. Run the migration. It adds Sessions, turns `party_history` and transfer Dialogs into Events, moves `originator` to the Session, replaces each removed Dialog with an empty placeholder `{}` at the same index, renames `redacted` and `amended` to `redacted_from` and `amended_from`, and fills `extensions`.
5. Complete the `tags` attachment the server writes: its body becomes the JSON list itself, and it gets `start`, `party` 0, `mediatype` and, when the migration could not choose a scope, every Session. This is how vcon-lib's `add_tag` writes it.
6. Store the vCon and validate it against core-05.

No other attachment changes. A `lawful_basis` attachment keeps the scope its producer gave it, usually `dialog`. core-05 scopes a lawful basis to Sessions, and choosing that scope for the producer would be inventing it, so the link leaves it and the validation log says what is missing.

## Read the return value

Returns the uuid, or `None` when the vCon is missing or when the migration raised and `on_error` is `halt`.

## Read the log

The link logs one INFO line per vCon with the migration report summary and the number of validation errors left. Each fallback, each unresolved report entry and each remaining validation error gets its own WARNING. Placeholder Dialogs and a signed input, whose migrated copy is unsigned, are logged too.

The metric `conserver.link.migrate_core_05.count` counts runs by `outcome`: `migrated`, `already_0_5_0` or `error`.

## Keep the 0.4.0 copy

The link replaces the vCon in Redis and keeps no copy of the `0.4.0` version. The report's `removed_dialogs`, the content of each Dialog replaced by `{}`, is logged by index only. To keep the original, list a storage for it in a chain that runs before the one with this link.

## Read both versions downstream

The rest of the server reads and writes both versions. A write keeps `vcon: "0.5.0"` on a `0.5.0` vCon and stamps `0.4.0` on anything else, and `add_tag` scopes its attachment for the version it finds. Elasticsearch, Mongo and Utopia storage index Sessions where they index Dialogs. See [the vCon lifecycle](../../concepts/vcon-lifecycle.md).

Storage that posts the whole vCon elsewhere, such as `vcon_mcp` and `webhook`, sends `0.5.0` once this link has run, so the receiver must accept it. `EGRESS_FORMAT_VERSION` converts field names for `0.0.1` consumers and does not turn Sessions back into `0.4.0` Dialogs.

## Copy a configuration example

```yaml
links:
  to_core_05:
    module: links.migrate_core_05
    options:
      on_error: continue

chains:
  main:
    links:
      - to_core_05
      - transcribe
    storages:
      - postgres
    ingress_lists:
      - default
    enabled: 1
```
