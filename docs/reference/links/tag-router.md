# tag_router

Pushes the vCon's uuid to other Redis lists according to its tags.

Module: `links.tag_router`

## Set the options

| Option | Type | Default | Description |
|---|---|---|---|
| `tag_routes` | dict | `{}` | Tag name, or full `name:value` tag, to target Redis list |
| `forward_original` | bool | `true` | Continues the current chain after routing |

## Follow the processing steps

1. Load the vCon. If `tag_routes` is empty, log a warning and pass the vCon on.
2. Collect tags from every attachment with `purpose` or legacy `type` of `tags`. In a list body, each `name:value` string splits on its first colon, so a value may contain colons. A string with no colon is ignored. In a dict body, the keys are the names and the values, as strings, are the values.
3. Match each tag against `tag_routes` and push the uuid to each matched target list once.

A route key without a colon matches on the tag name, whatever the value. `escalate` matches `escalate:yes` and `escalate:no`. A key with a colon matches the full tag, name and value. `escalate:yes` matches only `escalate:yes`. Both kinds can sit in one `tag_routes` map.

Each target list receives the uuid at most once per vCon. A vCon with `department:sales` and `department:support` pushes once to the `department` route. A name key and a `name:value` key that point at the same list also push once. Before value routing, the link pushed once per matching tag.

In YAML, quote a key that holds a colon, such as `"escalate:yes"`.

The target list receives the uuid only, through `VconQueue` in `lib.queue`. To process the vCon there, make the list an `ingress_lists` entry of a chain.

## Read the return value

| Case | Returns |
|---|---|
| vCon missing | `None` |
| `tag_routes` empty | The uuid, whatever `forward_original` says |
| Otherwise, `forward_original` true | The uuid |
| Otherwise, `forward_original` false | `None`, even if no route matched |

With `forward_original: false`, the chain stops here, so this chain's storages and egress lists do not run.

## Inspect the vCon changes

None.

## Copy a configuration example

```yaml
links:
  route_by_tag:
    module: links.tag_router
    options:
      tag_routes:
        urgent: urgent_vcons
        department: department_vcons
        "escalate:yes": escalated_vcons
      forward_original: false
```

## Track the metrics

`conserver.link.tag_router.routes_matched` and `conserver.link.tag_router.routed_count`. See [Metrics](../metrics.md).
