# PR #5 follow-up: decisions for the owner

Items from the PR #5 review that need a product decision. None is built; current behaviour is
unchanged until the owner picks.

## 1. Which pipeline failures reject a new GCP set (review item 2)

Today `reject_gcp_candidate` runs for any exception from `run_pipeline` on the first clip measured
with new GCPs (`processor._processor_thread`). A failure unrelated to the GCPs (a decode error, out of
memory, a corrupt clip) throws away a good set and restores the previous one.

- **(a) Only geometry/rectification errors reject.** `piv.run_pipeline` would need to raise a distinct
  exception type (for example `GeometryFitError`) from the camera fit and ortho steps, and the
  processor would reject only on that type. Any other error leaves the trial open for the next clip.
  Changes: `rtsp/piv/` (exception type at the fit step, a number-neutral change), `processor.py`,
  `gcp_candidate.py` docs, tests. Risk: a GCP problem that surfaces as some other exception (a NaN
  later on, an empty grid) would never reject, and every clip would fail with the bad set.
- **(b) Reject after N consecutive failures** with the candidate (for example N = 3). Any success
  confirms it. Changes: a failure counter in the candidate (saved in `station_state.json` so a reboot
  keeps it), `processor.py`, tests. No change in `rtsp/piv/`. Cost: a bad set costs N clips of
  measurements before the fallback, and N one-off failures in a row would still reject a good set.
- **(a) + (b):** geometry errors reject at once, other errors after N in a row.

## 2. Camera state before the user clicks (review item 3)

Today the console learns the camera is not live only when a snapshot or apply comes back with
`code: camera_not_live`.

- **Proposal:** add `cameraLive` (bool) and `previewAgeSeconds` (number, or `null` when there is no
  preview) to the `ping/reply` payload, and have the console ping when the station page opens, so it
  can grey out "Capture" and "Apply" and say "camera not live" up front.
- **Changes:** box agent (`ping_reply_service.py` asks the local app, for example a new
  `GET /api/stream/camera_state`), the local app route, `docs/MQTT_CONTRACT.md`, and on the platform
  the ping handler, its HTTP response and the console page. The ping reply stops being answered from
  the agent alone, so a hung local app would slow pings unless the call has a short timeout and a
  fallback (`cameraLive: null`).
- The `ping/reply` payload is unchanged until the owner agrees.

## 3. Reporting the box clock to the platform (review item 5)

The agent now logs the clock's sync state and offset every hour
(`agent/pravah_agent/services/clock_sync_monitor.py`). Nothing is sent to the platform.

- **Option A, in `ping/reply`:** add `clockSynced` (bool or `null` when it cannot be checked) and
  `clockOffsetSeconds` (number or `null`). Cheap, visible whenever someone pings; a box nobody pings
  is not noticed.
- **Option B, on each results report:** the same two fields on every `results/report`. Every stored
  measurement then says whether its `measuredAt` can be trusted, and a box whose sync stopped shows up
  without anyone pinging. Costs a few bytes per report and a platform schema change.
- **Option C:** both.
- Each changes `docs/MQTT_CONTRACT.md` and the platform. No payload changes until the owner agrees.

## 4. For pravah-platform: a `box_events` table (review item 7)

Not part of this repo. Suggested for the platform PR description:

- One row per event about a box and its station, separate from measurement results: box id, station
  id, event type, when it happened (box time), when the platform received it, and a small JSON
  `details` field.
- Event types: run timed out (the new `timed_out` report), payment info changed, AOI or GCPs changed
  (applied, and rejected via `gcp_rejected`), box restarted, box went off, box came on.
- "Box off" and "box on": the box cannot report its own power loss. The platform can take them from
  AWS IoT Core's lifecycle events (connected/disconnected on `$aws/events/presence/...`), which needs
  the platform's IoT policy to allow subscribing to those topics.
- "Box restarted": the box agent could send an event on start-up. That is a new topic and a box IoT
  policy change, so it is a contract change too.

## 5. Open question: `rtsp/sensor_config.json` is tracked in git

The box now writes its sensor settings and the `_enabled` flag to `rtsp/sensor_config.json` (the
Start route and `POST /api/sensor/config`), and the background reader depends on it. The file is
tracked in git, so a box's settings show as a local change, and a `git pull` or checkout that touches
the file could overwrite them or be refused. Options: move it under `rtsp/recordings/` (next to
`station_state.json`) with a one-time migration, or untrack it and ship `sensor_config.example.json`.
The file is not moved until the owner decides.
