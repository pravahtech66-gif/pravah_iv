# Box ↔ cloud MQTT contract

The messages the box agent (`agent/`) and `pravah-platform` exchange through AWS IoT
Core. Both sides are built against this file, so a change here is a change to both.

Today it holds one exchange: **ping**. It is the first slice of the Phase 0 contract
in the box agent plan, and the topic layout is the one later features extend.

## Identity

| Who | MQTT client ID | IoT thing | Credential |
|---|---|---|---|
| A box | its `boxId`: the lowercase UUID the platform's box registry gave it | same as client ID | its own X.509 certificate |
| The platform | `pravah-platform-<environment>`, e.g. `pravah-platform-local` | none | its own X.509 certificate |

A box's client ID must equal its thing name. Its IoT policy only lets it connect under
that name and only on its own topics, so one box's certificate is useless for another.

## Topic layout

```
pravah/boxes/{boxId}/{feature}/{direction}
```

All messages are UTF-8 JSON, camelCase, published at QoS 1. Timestamps are ISO-8601 in UTC
with a trailing `Z`.

## Ping

Checks that a box is connected and answering, end to end through IoT Core.

### Request: platform → box

Topic: `pravah/boxes/{boxId}/ping/request`

```json
{
  "requestId": "6f1c2b1e-3a4d-4f7e-9b2a-1c0d5e6f7a8b",
  "sentAt": "2026-12-04T10:15:30.120Z"
}
```

### Reply: box → platform

Topic: `pravah/boxes/{boxId}/ping/reply`

```json
{
  "requestId": "6f1c2b1e-3a4d-4f7e-9b2a-1c0d5e6f7a8b",
  "status": 200,
  "boxTime": "2026-12-04T10:15:30.410Z"
}
```

- `requestId` is copied from the request unchanged. The platform matches replies on it.
- `status` is always `200`. A box that is down sends nothing, and the platform reports the
  silence itself.
- `boxTime` is the box's own clock when it handled the request.
- A request without a `requestId`, or that is not valid JSON, gets no reply.

### Platform HTTP endpoint

`POST /api/internal/boxes/{boxId}/ping` with the `X-Internal-Token` header.

| Outcome | Status | Body |
|---|---|---|
| Box replied | 200 | `{"boxId", "boxReplyStatus": 200, "boxTime", "roundTripMillis"}` |
| No box with that ID in the registry | 404 | `box_not_found` |
| No reply within the timeout (default 5 s) | 504 | `box_not_responding` |
| The platform has no IoT Core settings | 503 | `iot_not_configured` |

`roundTripMillis` is measured on the platform's own clock, from publishing the request to
receiving the reply. It does not depend on the box's clock being right. `boxTime` does, so a
`boxTime` far from the platform's time means the box's NTP sync is off.

## IoT policies

The policy documents both sides need are in [`deploy/iot/`](../deploy/iot/).
