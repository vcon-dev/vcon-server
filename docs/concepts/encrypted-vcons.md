# Store an encrypted vCon

The server takes a vCon in its encrypted form, stores it exactly as sent and hands it back unchanged. It never decrypts one, and it holds no keys. This page says what the server checks, what it skips and what it leaves to you.

The encrypted form is the General JWE JSON Serialization that draft-ietf-vcon-vcon-core-05 defines in section 6.3. Section 6.4 tells the forms apart: a JSON object with both `ciphertext` and `recipients` is an encrypted vCon.

## Know who checks the lawful basis

The server stores an encrypted vCon without checking its lawful basis. The `lawful_basis` attachment, if there is one, sits inside the ciphertext, and the server cannot read it.

- The sender is responsible for the lawful basis of what it sends.
- Whoever decrypts the vCon runs the check they would run on any vCon.
- The server logs the gap. Each encrypted vCon it takes in writes one INFO line that contains `lawful basis was NOT checked`.

For what the server does with a lawful basis it can read, see [lawful basis](lawful-basis.md).

## Send it to its own route

| Route | Auth | Success |
|---|---|---|
| `POST /vcon/encrypted` | API key | `201`, with the body as sent |
| `POST /vcon/external-ingress/encrypted` | Ingress API key | `204`, no body |

Both take encrypted vCons only and answer `422` with the reason for anything else, including an unsigned or signed vCon. `POST /vcon` and `POST /vcon/external-ingress` keep taking unsigned vCons only. They answer `422` for an encrypted vCon, with a message that names the two routes above. See the [API reference](../reference/api.md#store-an-encrypted-vcon).

## Meet the body rules

The server checks the JWE structure and never the cryptography.

| Member | Rule |
|---|---|
| `ciphertext`, `iv`, `tag` | Required. Unpadded BASE64URL strings |
| `protected`, `aad` | Optional. Unpadded BASE64URL strings. `protected` must decode to a JSON object |
| `recipients` | Required. A non-empty array of objects |
| `recipients[].encrypted_key` | Optional. Leave it out when the JWE Encrypted Key is empty, as with direct key agreement. An unpadded BASE64URL string when present. The empty string that some JOSE libraries write is accepted |
| `recipients[].header` | Optional. An object |
| `enc` | Required, in the protected header or in `unprotected`, and not in both. Refused in a recipient `header`, as core-05 section 6.3 places it in those two only |
| `alg` | Required, in the protected header, in `unprotected` or in the `header` of every recipient, and in one of those places only |
| `unprotected.uuid` | Required by this server. A UUID, with or without hyphens, in either case |

The draft makes `unprotected.uuid` a SHOULD. This server requires it because it has nothing else to key the vCon by.

The body must be UTF-8 JSON, must not repeat a member name within one object, and must not contain `NaN` or `Infinity`. The server stores the text it was sent, so the text has to mean the same to every parser that reads it later. Members the server does not know are kept.

## Find it under one key

The Redis key is `vcon:<uuid>` with the UUID in lower case and hyphenated, the form an unsigned vCon is keyed by. The same vCon sent with and without hyphens is one stored vCon, and the later POST replaces the earlier one. `unprotected.uuid` itself stays as sent. `GET /vcon/{vcon_uuid}` and `DELETE /vcon/{vcon_uuid}` accept either spelling.

## Know what the server leaves alone

| Step | What happens to an encrypted vCon |
|---|---|
| Redis | Holds the request body byte for byte, with the `VCON_REDIS_EXPIRY` expiry |
| `GET /vcon/{vcon_uuid}` | Answers with those bytes. `EGRESS_FORMAT_VERSION` does not apply |
| `GET /vcons` | Answers with the same members and values, serialized again as part of the list |
| Sorted set | Scored by the time the server received it. `created_at` is inside the ciphertext |
| Search index | Not indexed. `GET /vcons/search` never finds it, and `GET /index_vcons` passes over it |
| `VconRedis` reads and writes | No rename, no `vcon` stamp, no body normalization |
| Links | Skipped. The worker logs the skipped links at INFO |
| Storage | Written only by adapters that accept encrypted vCons. See [storage adapters](../reference/storage-adapters/index.md#store-encrypted-vcons) |
| Egress lists | The UUID is forwarded as for any vCon. See [egress lists](#expect-it-on-egress-lists) |
| `api/vcon_hook.py` | `on_vcon_created` receives the encrypted vCon. See [the create hook](#check-your-create-hook) |

A storage adapter parses the vCon and writes it again, so a copy read back from storage after the Redis key expires has the same members and values but not always the same bytes. The JWE still decrypts, since its values are unchanged.

## Expect it on egress lists

Skipping the links does not stop the chain. `VconChainRequest._wrap_up` still pushes the UUID of an encrypted vCon to every list in the chain's `egress_lists`, before the storage writes, as it does for any vCon.

A consumer of an egress list therefore gets UUIDs of encrypted vCons too. When it calls `GET /vcon/{vcon_uuid}` for one, it reads the encrypted body, with `ciphertext` and `recipients` and none of `parties`, `dialog`, `analysis` or `attachments`. A consumer that cannot decrypt has to tell the forms apart and pass over it. A chain that takes the egress list as its ingress list skips its links for the vCon in the same way.

## Check your create hook

`vcon_hook.on_vcon_created` in `api/vcon_hook.py` runs for an encrypted vCon too. It receives the storage key form of the UUID, the encrypted vCon as a dict and the ingress lists. The API ignores any error the hook raises, so a hook that reads `parties` or `dialog` finds nothing and fails without a trace.
