# Tag Router Link

Reference: [`links.tag_router`](../../../docs/reference/links/tag-router.md)

The Tag Router link is a specialized plugin that routes vCon objects to different Redis lists based on their tags. It provides a flexible way to organize and distribute vCons to different processing queues or storage locations based on their tag content.

## Features

- Route vCons to different Redis lists based on tag content
- Route on the tag name alone, or on the tag name and value
- Support for multiple tag formats (list and dictionary)
- Each target list receives a vCon at most once
- Configurable forwarding behavior
- Flexible tag-based routing rules
- Efficient Redis list management
- Integrates with vCon processing chains

## Configuration Options

```python
default_options = {
    "tag_routes": {
        "important": "important_vcons",       # Any "important" tag, whatever its value
        "urgent": "urgent_vcons",             # Any "urgent" tag, whatever its value
        "escalate:yes": "escalated_vcons",    # Only the tag "escalate:yes"
    },
    "forward_original": True  # Whether to continue normal processing after routing
}
```

### Options Description

- `tag_routes`: A dictionary mapping tags to target Redis list names. A key without a colon matches the tag name, whatever the value. A key with a colon matches the full `name:value` tag. When a vCon has a tag matching a key in this dictionary, its UUID is pushed to the corresponding Redis list, at most once per list.
- `forward_original`: A boolean indicating whether to continue normal processing after routing. If False, the link will return None to stop further processing.

## Usage

The link processes vCons by:
1. Retrieving the vCon from Redis
2. Extracting tags from attachments
3. Matching tags against configured routes
4. Pushing vCon UUIDs to appropriate Redis lists
5. Optionally continuing normal processing

## Tag Format

The link supports two tag formats in attachments:
1. List format: `["tag_name:value", "another_tag:value"]`
2. Dictionary format: `{"tag_name": "value", "another_tag": "value"}`

In list format, each entry splits on its first colon, so a value may itself contain colons. In dictionary format, each key is the name and its value, as a string, is the value.

Both formats match the same way:
- A route key without a colon, such as `escalate`, matches the tag name. It routes `escalate:yes` and `escalate:no` alike. Configurations written before value routing keep working unchanged.
- A route key with a colon, such as `escalate:yes`, matches name and value. It routes `escalate:yes` and `{"escalate": "yes"}`, and not `escalate:no`.

If several tags, or both a name key and a `name:value` key, point at the same list, the vCon is pushed to that list once. Earlier versions pushed once per matching tag.

In YAML, quote a key that holds a colon:

```yaml
tag_routes:
  urgent: urgent_vcons
  "escalate:yes": escalated_vcons
```

## Error Handling

- Graceful handling of missing tag routes configuration
- Logs debug information about the routing process
- Continues processing even if some tags don't have matching routes
- Proper handling of missing or malformed tags

## Dependencies

- Redis for vCon storage and list management
- Custom utilities:
  - vcon_redis
  - logging_utils

## Requirements

- Redis connection must be configured
- Appropriate permissions for vCon access and storage
- Tags must be present in vCon attachments
- Target Redis lists must be accessible

## Common Use Cases

- Distributing vCons to different processing queues based on priority
- Organizing vCons into category-specific lists
- Implementing tag-based workflow routing
- Creating separate storage locations for different types of conversations
- Building tag-based notification systems 