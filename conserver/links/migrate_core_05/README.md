# migrate_core_05 Link

Reference: [`links.migrate_core_05`](../../../docs/reference/links/migrate-core-05.md)

Migrates a stored vCon from syntax `0.4.0` (core-04) to `0.5.0` (core-05) with vcon-lib's `migrate_0_4_0_to_0_5_0`, completes the server's `tags` attachment, keeps `extensions` current and stores the result. A vCon that is already `0.5.0` passes through.

```yaml
links:
  to_core_05:
    module: links.migrate_core_05
    options:
      strict: false        # raise instead of using a documented fallback
      on_error: continue   # continue | halt | raise
```

The link keeps no copy of the `0.4.0` version. Put a storage step ahead of it if you need one.
