# Box ↔ cloud MQTT contract

The messages the box agent (`agent/`) and `pravah-platform` exchange through AWS IoT
Core. Both sides are built against this file, so a change here is a change to both.

Today it holds five exchanges: **ping**, **snapshot**, **GCP apply**, **camera replace** and **results**. Ping is the
first slice of the Phase 0 contract in the box agent plan, and the topic layout is the one later
features extend.

## Identity

| Who | MQTT client ID | IoT thing | Credential |
|---|---|---|---|
| A box | its `boxId`: the box's IoT thing name. Once the box is registered, this is the lowercase UUID the platform's registry gave it. Before that, any valid thing name, e.g. `pravah-test-box-01` | same as client ID | its own X.509 certificate |
| The platform | `pravah-platform-<environment>`, e.g. `pravah-platform-local` | none | its own X.509 certificate |

A box's client ID must equal its thing name. Its IoT policy only lets it connect under
that name and only on its own topics, so one box's certificate is useless for another.

## Topic layout

```
pravah/boxes/{boxId}/{feature}/{direction}
```

All messages are UTF-8 JSON, camelCase, published at QoS 1. The box connects with a clean session, so
a message sent while it was offline is not kept for it. QoS 1 can still deliver a message twice, or late
after a reconnect, so a box ignores a snapshot or GCP request whose `sentAt` is more than 15 seconds
old: the platform has already given up on it. It also ignores one whose `sentAt` is more than 15 seconds
in the future, which can only mean a wrong clock on one side. Either way the box sends no reply and logs
how far `sentAt` is from its own clock, so a box clock that is off shows in its log. A request with no
readable `sentAt` is processed. A GCP request delivered twice is applied twice; the second changes
nothing, because the same points are installed again.

Both checks compare the platform's clock (`sentAt`) with the box's, so they are only as good as the box's
NTP sync (see the rollout checklist in `deploy/iot/README.md`).

**Recommended for the platform: publish `snapshot/request` and `gcp/apply` with an MQTT 5 message
expiry interval of 15 seconds.** IoT Core then discards a request it has not delivered within 15 seconds,
whatever either clock says. The box keeps the `sentAt` check as a second guard. What AWS's MQTT page
(developer guide, "MQTT 5 supported features", Message expiry; read 2026-12-15) says: a message not sent
to the subscribers within the interval expires and is removed; the subscriber receives the remaining
interval; the minimum is 1 second; and a queued QoS 1 message for an offline persistent session that
expires is not delivered when the session resumes. The box connects with a clean start, so it has no
persistent session and IoT Core keeps nothing for it while it is offline; the expiry matters for delivery
delays while it is connected. It has not been tested against IoT Core from this repo. Timestamps are ISO-8601 in UTC
with a trailing `Z`, with any number of fractional-second digits (the box agent sends
milliseconds, the platform's Java clock up to microseconds). A receiver ignores fields it does
not use.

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
  "boxTime": "2026-12-04T10:15:30.410Z",
  "bootId": "0d9f1c4e-7a2b-4c1d-9e3f-5b6a7c8d9e0f",
  "cameraLive": true,
  "previewAgeSeconds": 1.2,
  "sensorFault": false,
  "sensorFaultSinceEpochSeconds": null,
  "clockSynced": true,
  "clockOffsetSeconds": 0.25
}
```

- `bootId` changes every time the box starts, and only then. A box that cannot read it leaves it out.

- `requestId` is copied from the request unchanged, as a string. The platform sends a UUID and
  matches replies on it.
- `sentAt` is informational for ping. The box does not read it.
- `status` is always `200`. A box that is down sends nothing, and the platform reports the
  silence itself.
- `boxTime` is the box's own clock when it handled the request.
- `cameraLive` is true when the box has a fresh camera picture, the test the snapshot and GCP apply
  calls use (`camera_not_live` otherwise). `previewAgeSeconds` is the age of that picture in seconds,
  or `null` when the box has no picture. If the local app does not answer the box within 1 second,
  `cameraLive` and `previewAgeSeconds` are `null` (unknown), not false.
- `sensorFault` is true while the water level sensor's scheduled read is failing; the box then keeps
  using its last good reading. `sensorFaultSinceEpochSeconds` is the Unix time (seconds) of the first
  failed read of this fault, and `null` when there is no fault. Both are `null` when the local app
  does not answer.
- `clockSynced` (bool) says whether the box clock is NTP-synchronised, and `clockOffsetSeconds` is how
  far it is from NTP time in seconds (positive means the box clock is fast). Either is `null` when the
  box cannot check its clock, and `clockOffsetSeconds` is `null` when only the sync state is known. The
  box reads the clock state at most once a minute.
- The six fields above are additions: a platform must treat an absent field as unknown, as a box
  running older software sends the first three fields only.
- A request without a `requestId`, or that is not valid JSON, gets no reply.

### Platform HTTP endpoints

Both send the same ping and return the same body. Neither returns the box's id, so the
UUID never reaches the console.

| Route | Who | Names the box by |
|---|---|---|
| `POST /api/stations/{stationId}/ping` | A site admin, from the console (session cookie) | The station it serves, at the admin's own site |
| `POST /api/internal/boxes/{thingName}/ping` | Pravah staff, for testing (`X-Internal-Token`) | Its IoT thing name, registered or not |

| Outcome | Status | Body |
|---|---|---|
| Box replied | 200 | `{"boxReplyStatus": 200, "boxTime", "roundTripMillis"}` |
| Station unknown or another site's (admin route) | 404 | `station_not_found` |
| Station has no box (admin route) | 404 | `box_not_found` |
| Not an admin (admin route) | 403 | `admin_only` |
| Thing name outside AWS's rule, 1–128 of `a-zA-Z0-9:_-` (staff route) | 422 | `validation_failed` |
| IoT Core did not accept the request: the platform is disconnected from it, or IoT Core refused the publish | 502 | `iot_publish_failed`, at once, without waiting |
| IoT Core accepted the request, but no reply within the timeout (default 5 s), including a name nothing is listening on | 504 | `box_not_responding` |
| The platform has no IoT Core settings | 503 | `iot_not_configured` |

`roundTripMillis` is measured on the platform's own clock, from publishing the request to
receiving the reply. It does not depend on the box's clock being right. `boxTime` does, so a
`boxTime` far from the platform's time means the box's NTP sync is off.

## Snapshot

Gets the camera's latest picture to the user within about 3 seconds, so GCPs can be marked on it. While a box is
processing it has no recent picture and opens the camera for one, which takes up to 4 seconds (it waits for a
keyframe), so the platform's snapshot timeout should be at least 8 seconds.
The request travels over MQTT. The picture does not: it is far larger than IoT Core's 128 KB
message limit, so the box uploads it over HTTPS to the platform, which hands it to the user whose
click started the request.

### Request: platform → box

Topic: `pravah/boxes/{boxId}/snapshot/request`

```json
{
  "requestId": "0b9f6f0e-7a0c-4d57-a8a5-2f3a6f4d9c11",
  "uploadToken": "k3Jp0m...random, at least 128 bits...",
  "maxWidth": 1920,
  "sentAt": "2026-12-11T10:15:30.120Z"
}
```

- `uploadToken` is a random secret for this request and this box only. It is valid for the
  platform's snapshot timeout (`IOT_SNAPSHOT_TIMEOUT_SECONDS`, default 3 seconds) and accepted once. The box sends it back as the upload's bearer token and never logs it.
- `maxWidth` is the widest picture wanted, in pixels, from 320 to 8192. The box scales down
  keeping the aspect ratio, never up. Absent means 1920. The platform sets it globally (`IOT_SNAPSHOT_MAX_WIDTH`).
- A request without a `requestId` or `uploadToken`, with a `maxWidth` that is not a whole
  number, or that is not valid JSON, gets no reply.

### Upload: box → platform

The box builds the address from its own `PRAVAH_PLATFORM_BASE_URL` setting. The request carries
no address, so a forged message cannot send the picture elsewhere.

```
POST {platformBaseUrl}/api/boxes/{boxId}/snapshots/{requestId}
Authorization: Bearer {uploadToken}
Content-Type: image/jpeg
X-Snapshot-Id: 3f9c...
X-Source-Width: 2592
X-Source-Height: 1944
X-Image-Width: 1920
X-Image-Height: 1440
```

The body is the JPEG. `X-Snapshot-Id` names the full-resolution frame the box keeps (its last 5).
The box keeps them in RAM, so a box reboot discards every held snapshot: a GCP apply naming one
then gets 404 (`snapshot_expired`), and the platform must take a new snapshot.
`X-Source-*` is that frame's size and `X-Image-*` the size of the picture sent. A click at (x, y) on
the sent picture is at (x, y) × `X-Source-Width` / `X-Image-Width` on the stored frame.

| Platform answer | Meaning |
|---|---|
| 204 | Accepted. The waiting user gets this picture. |
| 404 | Unknown, expired, already used, or wrong token. One answer for all four. |
| 413 / 415 | Too large, or not a JPEG. |

### Failure reply: box → platform

Topic: `pravah/boxes/{boxId}/snapshot/reply`. Sent only when the box cannot upload, so the platform
need not wait out the timeout.

```json
{ "requestId": "0b9f6f0e-7a0c-4d57-a8a5-2f3a6f4d9c11", "status": 503, "reason": "the camera has no recent frame", "code": "camera_not_live" }
```

`status` is 503 when the camera has no recent frame, 502 when the upload failed, and 500 for
anything else. `code` is one of the [rejection codes](#rejection-codes) and is present only when one
applies: `camera_not_live` or `frame_unreadable` with a 503.

### Platform HTTP endpoint

| Route | Who | Names the box by |
|---|---|---|
| `POST /api/stations/{stationId}/snapshot` | A site admin, from the console (session cookie) | The station it serves, at the admin's own site |

It answers with the JPEG and the `X-Snapshot-Id`, `X-Source-*` and `X-Image-*` headers. Users at the
same station share one request: a click while a request for that station is in flight waits for the
same picture and gets the same `X-Snapshot-Id`, so everyone marks GCPs on one frame. No upload
within 3 seconds is a 504 `box_not_responding`, a failure reply becomes its own status, and a
station without a box is a 404 `box_not_found`, as for ping.

## GCP apply

Gives the box the ground control points, camera position, water level and area of interest a user
entered on a snapshot, so the algorithm can run. The box saves them, keeps them across restarts,
and starts or continues processing with them.

### Request: platform → box

Topic: `pravah/boxes/{boxId}/gcp/apply`

```json
{
  "requestId": "5d1c6c0e-1d2f-4a4e-9f0b-7a3c1e2b9d40",
  "snapshotId": "3f9c0a1b...",
  "imageWidth": 1920,
  "imageHeight": 1440,
  "gcps": {
    "pixels": [[412.5, 880.0], [1500.0, 902.25], [1440.0, 300.5], [380.0, 310.0]],
    "world": [[0, 0, 0], [12.4, 0.3, 0.1], [11.9, 8.2, 0.2], [0.2, 7.9, 0.0]]
  },
  "lensPosition": [3.1, -4.2, 5.6],
  "waterSurfaceElevation": 1.234,
  "aoiCorners": [[500.0, 400.0], [1400.0, 410.0], [1380.0, 850.0], [520.0, 840.0]],
  "sentAt": "2026-12-11T10:15:30.120Z"
}
```

- `snapshotId`, `imageWidth` and `imageHeight` are the `X-Snapshot-Id`, `X-Image-Width` and
  `X-Image-Height` of the picture the user marked. `gcps.pixels` and `aoiCorners` are positions on
  that picture. The box scales them to the full-resolution frame it stored under `snapshotId`. The
  picture's shape must match the stored frame's within 1 percent, or the request is refused.
- `gcps.world` is in metres, relative to the GCP chosen as the origin, so the origin is `[0, 0, 0]`.
  `gcps.pixels` and `gcps.world` have the same length, at least 4, and each world point has 3
  numbers. `lensPosition` is the camera's position in the same frame, in metres.
- `waterSurfaceElevation` is the water surface's height in the same frame, in metres. It is the
  survey level (the water level when the GCPs were marked) and stays so. It is also the level used
  for the measurement until the box's water-level sensor, if it has one turned on, gives a reading:
  from then on each clip is measured with the latest sensor reading (read every 30 minutes).
- `aoiCorners` has exactly 4 points.
- A request that is not valid JSON, or has no `requestId`, gets no reply.

### Reply: box → platform

Topic: `pravah/boxes/{boxId}/gcp/reply`

```json
{ "requestId": "5d1c6c0e-1d2f-4a4e-9f0b-7a3c1e2b9d40", "status": 200, "reason": "applied" }
```

| `status` | `code` | Meaning |
|---|---|---|
| 200 | | Saved. Processing is running with the new settings from the next clip. |
| 400 | | The request is invalid. `reason` says which field. |
| 404 | `snapshot_expired` | The box no longer holds `snapshotId` (it keeps the last 5). Take a new snapshot. |
| 503 | `camera_not_live` | The camera is not live. Nothing was changed. |
| 503 | `no_station_setup` | The box is stopped and has no camera address saved. Nothing was changed. |
| 503 | | The session is stopping, stopped while applying, or already starting; ffmpeg is missing; or processing could not start. Nothing was changed. Try again. |
| 500 | | Anything else. |

`reason` is for logs and support, not for users. `code` is present only when one of the
[rejection codes](#rejection-codes) applies.

The box checks the camera first, after the request's fields are validated and before anything is
changed. **An apply on a stopped box whose camera is live starts processing** with the new settings
(and the camera address and clip length saved on the box). An apply on a box whose camera is not
live changes nothing and starts nothing, whether processing was running or not.

### Rejection codes

One fixed list, shared by `snapshot/reply` and `gcp/reply`. A reply carries `code` only when one of
these applies; the console must also handle a reply without one.

| `code` | Sent with | Meaning | The console shows |
|---|---|---|---|
| `camera_not_live` | snapshot 503, GCP 503 | The camera's latest frame is more than 5 seconds old: the camera or its network is down, or the box's recorder is not running (for example it was stopped before a reboot, or never set up locally). The box does not try to bring the camera up. | "The camera is not live" |
| `frame_unreadable` | snapshot 503 | The camera is live but its latest frame could not be read. Rare; asking again usually works. | A retry message |
| `snapshot_expired` | GCP 404 | The box no longer holds the snapshot the points were marked on. | "Take a new snapshot" |
| `no_station_setup` | GCP 503 | The box is stopped and has never been set up with a camera address. | "The box has not been set up" |

### Platform HTTP endpoint

| Route | Who | Names the box by |
|---|---|---|
| `POST /api/stations/{stationId}/gcps` | A site admin, from the console (session cookie) | The station it serves, at the admin's own site |

The body is the request above without `requestId` and `sentAt`. Statuses 200 and 400 pass through,
404 is `snapshot_expired`, 503 is `box_cannot_start`, and no reply within the platform's GCP timeout
(`IOT_GCP_APPLY_TIMEOUT_SECONDS`, default 5 seconds) is a 504
`box_not_responding`. A second apply for a station while one is in flight is a 409
`gcp_apply_in_progress`. The platform does not keep the GCPs; the box does.

## Camera replace

Gives the box a new camera address, for a camera that was replaced or whose address changed. The first address
is a setting on the box (`PRAVAH_CAMERA_ADDRESS`); this message replaces it.

### Request: platform → box

Topic: `pravah/boxes/{boxId}/camera/replace`

```json
{
  "requestId": "8b0e1d52-6a3f-4f0c-9c55-2f4b7e0a9d11",
  "cameraUrl": "rtsp://user:password@192.168.1.64:554/stream1",
  "sentAt": "2026-12-14T10:15:30.120Z"
}
```

`cameraUrl` contains the camera password: neither side may log it. The box ignores a request whose `sentAt`
is more than 15 seconds old, as it does for snapshot and GCP requests.

### Reply: box → platform

Topic: `pravah/boxes/{boxId}/camera/reply`

```json
{ "requestId": "8b0e1d52-6a3f-4f0c-9c55-2f4b7e0a9d11", "status": 200, "reason": "replaced" }
```

| `status` | Meaning |
|---|---|
| 200 | Saved. The next clip is recorded from the new address. |
| 400 | `cameraUrl` is not an `rtsp://` or `rtsps://` address. |
| 503 | The box got no picture from the new address and kept the old one, or is stopping. Also sent when the box app did not answer; the address may then have been saved. |
| 500 | Anything else. |

The box takes up to 4 seconds to check the new address, so the platform should wait at least 8 seconds.

Send this message after a camera swap even if the address and password stay the same.

The box keeps its GCPs and tries them on the new camera. If they do not fit (the view moved, the resolution
differs), it reports `camera_moved` results until new GCPs are applied. If the measurement fails or times out
instead, it reports `camera_replaced_unproven` results until a clip measures successfully: the cause may be night
or fog and not the GCPs. On `camera_replaced_unproven` the platform should show "camera replaced, waiting for a
usable clip" and should NOT ask for new GCPs. `fitnessReasons` says which; after a failed or timed out
measurement, `fitnessScore` and `fitnessStatus` are `null`. If GCPs applied just before the change had not yet measured a clip, a failure reports `gcp_rejected`
first, as described under Results. A similar view with a different lens can pass these checks, so after a camera change the platform should ask the user to
confirm the GCPs on a new snapshot.

## Restart

Reboots the box. The app and agent start again on their own, and a measurement session that was running
resumes. The clip being recorded and clips waiting to be measured are lost; ground control points and
results not yet acknowledged are kept.

### Request: platform → box

Topic: `pravah/boxes/{boxId}/restart/request`

```json
{ "requestId": "4c2a9e10-7b1d-4c55-8f0e-1a2b3c4d5e6f", "sentAt": "2026-12-14T10:15:30.120Z" }
```

Unlike other requests, `sentAt` is required, with a time zone: the box ignores a restart without it, or
one more than 15 seconds before the box's own time, without replying. A `sentAt` more than 15 seconds
after the box's own time is answered with 425 (below).

### Reply: box → platform

Topic: `pravah/boxes/{boxId}/restart/reply`

```json
{ "requestId": "4c2a9e10-7b1d-4c55-8f0e-1a2b3c4d5e6f", "status": 200, "reason": "restarting" }
```

| `status` | Meaning |
|---|---|
| 200 | The box is about to reboot. |
| 503 | The box is not permitted to reboot itself and stays up (`reboot_not_permitted`). |
| 429 | The box booted less than 30 minutes ago (`restart_too_soon`). The box stays up; ask again later. |
| 409 | The system package manager is running (`package_upgrade_running`). The box stays up; ask again later. |
| 425 | The request's `sentAt` is more than 15 seconds ahead of the box's clock, so the box clock is behind (`clock_skew`). The reply also carries `clockSkewSeconds`, the whole seconds `sentAt` is ahead. The box stays up. |

The box checks in this order: permission (503), then uptime (429), then package manager (409). The first
refusal that applies is the one sent. The 425 comes before all of them, from the `sentAt` check, and
nothing else is checked after it.

Only a box clock that is behind is reported. A request whose `sentAt` is more than 15 seconds in the box's
past still gets no reply: it could be an old request replayed, or a box clock that is ahead, and the box
cannot tell which. The platform treats a missing reply together with an unchanged `bootId` as failed.

The 30-minute rule keeps a box that is already restarting, or whose restart did not fix it, from being
rebooted again in a loop. Only a 200 is followed by a reboot.

A 200 is sent before the reboot, so it does not prove the box came back. The platform confirms that by
pinging until a reply's `bootId` differs from the one it had before, within a few minutes of the 200. A
`bootId` that has not changed by then means the restart failed; the platform treats it as failed and does
not send the request again by itself.

The platform must not retry a restart request on its own, whether no reply came or the reply was lost:
every fresh request the box receives reboots it again. A restart is confirmed only by a changed `bootId`
in a later ping reply, never by sending the request again.

## Results

The box reports each measurement as soon as it is made. Delivery is at least once: the box keeps
every result until the platform acknowledges it, and sends it again if no acknowledgement comes,
so the platform must tolerate a result arriving twice.

### Report: box → platform

Topic: `pravah/boxes/{boxId}/results/report`

```json
{
  "resultId": "a2f0c3b4d5e64718a9b0c1d2e3f40516",
  "batch": 12,
  "measuredAt": "2026-12-11T10:15:30.120Z",
  "status": "ok",
  "meanSpeed": 0.52,
  "medianSpeed": 0.5,
  "maxSpeed": 0.91,
  "fitnessScore": 0.93,
  "fitnessStatus": "ok",
  "fitnessReasons": [],
  "waterSurfaceElevation": 1.234,
  "arrowPhotoKey": "arrow-photos/pravah-test-box-01/1796644800-360.png"
}
```

A `timed_out` report adds `"timeoutSeconds": 300`.

Every report also carries `"clockSynced": true` and `"clockOffsetSeconds": 0.25`, the box clock's
state when the report was published. A report queued while the water level sensor read is failing adds
`"waterLevelSensorFault": true`; the field is absent otherwise.

- `arrowPhotoKey` is present only for a measured clip (`status` `ok`) whose run produced a velocity-vector picture, on
  a box whose photo store is set up. It is the full object path of that picture as stored, to be used as it is. The
  picture belongs to the **run**: the key is `<folder>/<boxId>/run-<runStartEpochSeconds>.png`, where
  `runStartEpochSeconds` is normally the time the clip began recording, in whole epoch seconds, and `<folder>` is the path of
  the photo store address with its leading and trailing slashes removed. The box uploads the PNG with an HTTP `PUT` to
  `<photo store address>/<boxId>/run-<runStartEpochSeconds>.png`. Example: store address `https://store/arrow-photos/`,
  box `box-12`, a run that began recording at epoch second `1796644800` gives
  `arrow-photos/box-12/run-1796644800.png`. If the address has no path the key is `<boxId>/<name>.png`. The platform
  finds the object at the root of the store's host with this key.
- **Not every measured clip has a picture.** The box does not draw the picture for every clip. It wants one picture
  every interval (default 6 hours, set on the box, never below 30 minutes): the next target is the finish time of the
  last chosen picture plus the interval now set on the box, or, before any picture, the next multiple of the interval
  from the epoch. Only runs that begin recording within 5 minutes before the target, or later, produce a picture, and
  of those the box keeps the one whose result was produced closest to the target (the earlier one on a tie) and
  uploads only that one. A result whose run did not draw a picture, or whose picture lost to a closer run when the
  result was produced, carries no key.
- **A reported key can name an object that never arrives.** A run reports its key as soon as its result is produced, but
  it is the closest run to the target that is kept. If a later run, still before the target, is closer, the earlier
  picture is deleted and its key will never have an object. The platform must treat a missing object as "not there
  yet or never", never as an error. The box keeps at most 500 waiting pictures and drops the oldest. Pictures already
  waiting on a box under the older names (`<slotStartEpochSeconds>-<intervalMinutes>.png`, `<32 hex>.png`) are still
  uploaded, and results already reported with those keys keep them.
- `resultId` is unique per result and never reused. The platform keeps it and ignores a second
  report with the same one.
- `status` is `ok` for a measurement, or `camera_moved` when the clip was judged unfit and the
  algorithm was skipped; the speeds are then `null` and the station needs its GCPs entered again.
  After a camera replace, a clip where the algorithm failed or timed out on the new camera is reported as
  `camera_replaced_unproven` instead: the speeds are `null`, `fitnessReasons` holds the failure text, and the
  platform should show "camera replaced, waiting for a usable clip" and not ask for new GCPs.
  `gcp_rejected` means the GCPs applied most recently made the algorithm fail on a clip, so the box
  went back to the previous GCPs and reference picture; `fitnessReasons` holds the failure text,
  the speeds are `null`, and `waterSurfaceElevation` is the previous set's. The platform should tell
  the user the new points do not work. The apply call itself was already answered 200.
  `timed_out` means the algorithm did not finish on a clip within the box's time limit, so that clip
  has no measurement; the box carries on with the next clip and keeps the current GCPs. The speeds
  and fitness fields are `null`, and `timeoutSeconds` (only on this status) is the limit in seconds
  (5 × the clip length, at least 120).
- `clockSynced` and `clockOffsetSeconds` mean the same as in the ping reply and are read when the box
  publishes the report, which for a report sent again later is not when it was measured. They say
  whether `measuredAt` can be trusted; `null` means the box could not check. A box running older
  software omits them.
- `waterLevelSensorFault: true` means the clip was queued while the sensor read was failing, so `waterSurfaceElevation` may be the last good reading, not a current one. Absent means no
  fault.
- Speeds are surface speeds in metres per second. `fitnessStatus` is `ok`, `low_confidence` or
  `invalid`, and `fitnessScore` and `fitnessReasons` explain it. Any of the three may be `null`
  when the fitness check could not run.
- `waterSurfaceElevation` is the level the clip was measured with: the latest sensor reading when the
  box has a sensor turned on, otherwise the level given with the GCPs or in the local UI.
- Clips that fail the integrity check produce no result and no report.
- Discharge is not reported yet.

### Acknowledgement: platform → box

Topic: `pravah/boxes/{boxId}/results/ack`

```json
{ "resultId": "a2f0c3b4d5e64718a9b0c1d2e3f40516" }
```

Sent after the platform has stored the result, and again for a duplicate. A report that can never
be stored (it fails the platform's range checks) is also acknowledged, and logged on the platform
side, so one malformed report cannot hold up the ones behind it. The box then deletes it. Until then the box resends it about once a minute. A box keeps at most 10 000 unacknowledged
results and drops the oldest beyond that.

## IoT policies

The policy documents both sides need are in [`deploy/iot/`](../deploy/iot/).
