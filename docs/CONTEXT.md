# CONTEXT.md — rationale harvested from source comments

This repo enforces a no-comments rule in code. This file is where the "why" that used to live
in comments/docstrings now lives, organised by file path. Anchors are function/class/section
names, not line numbers (lines move; names don't).

---

## rtsp/app_stream.py

- **`GET /api/box/state`** (`api_box_state`) answers `cameraLive` (the preview picture is fresh, the
  same test the snapshot and apply routes use, but computed from the one file age the reply reports, so
  `cameraLive` and `previewAgeSeconds` cannot disagree near `PREVIEW_FRESH_S`), `previewAgeSeconds` (`null` when
  there is no preview file), `sensorFault` and `sensorFaultSinceEpochSeconds`. It takes no lock and
  reads only a file time and a flag, so it answers while a session starts or stops. The box agent
  reads it for `ping/reply`; the box screen reads it for the sensor banner.

Flask app, HTTP routes and worker-thread wiring only — engine logic lives in `streaming/` and
`piv/`. Entry point unchanged: `python app_stream.py` → `localhost:5002`.

- Site camera config used during development: Matrix SATATYA MIBR50FL40CWP at `192.168.1.126`,
  user `admin`, password `Admin@161` (URL-encoded `Admin%40161`), RTSP path
  `rtsp://admin:Admin%40161@192.168.1.126:554/unicaststream/4` — Profile 4, MJPEG, 1920×1080,
  25 fps. Laptop Ethernet must be set to `192.168.1.100 / 255.255.255.0` (no gateway) to reach it.
- `from streaming.config import (...)` must be the first project import: `streaming.config` sets
  `OPENCV_FFMPEG_CAPTURE_OPTIONS` before `import cv2` and re-exports `cv2` for the whole app —
  this ordering is load-bearing (see `streaming/config.py` and WALKTHROUGH.md).
- `PREVIEW_FRESH_S = 5`: the recorder rewrites the preview on every keyframe (~1 s); a preview
  file older than 5 s means no video is currently arriving from the camera.
- Streaming default `use_stabilization=False`: fixed-mount cameras don't shake, so per-frame
  template-matching stabilization is skipped — it is expensive and unnecessary for this
  deployment; the user can still override it via `config`.
- `add_cors_headers`: CORS is restricted to an explicit allow-list of `localhost:5001/5002` (both
  `http`/`127.0.0.1` variants) — any other Origin gets no CORS headers at all, which surfaces to
  the browser as an opaque network failure, not a CORS error message.
- `api_stream_snapshot`: the returned JPEG is deliberately the same full-resolution keyframe the
  GCPs get marked on, and is written to `GCP_REFERENCE_PATH` so the fitness check
  (`clip_fitness.py`) has a fixed reference to detect camera movement against.
- `api_stream_probe`: waits up to `PROBE_WAIT_S = 20` s for a fresh preview before giving up, then
  reads codec/fps/resolution off the newest buffer piece via `ffprobe`.

### Known issues (PIV-CONSISTENCY, from `fix/piv-consistency-prep`, unmerged)

- **[A3, fixed for stream mode]** The sensor used to be read once, at session start, with `h_a`
  frozen for the whole session. Stream mode now reads it every 30 minutes in the background
  (`streaming/water_level_sensor.py`) and the processor sets `h_a` per clip. Static mode still
  reads it once per run.
- **[A10]** `api_stream_config` sets `_drop_current_batch = True`, but nothing reads that key, and
  `warn_duration_changed` is never set — so the dashboard's "current batch dropped and restarted"
  message is currently unreachable. The recorder simply picks up the new duration at its next loop
  iteration. This is pinned by `tests/api/test_routes.py`; don't change the behaviour without
  updating that test.

---

### `api_stream_start`

- **A sensor setting that cannot be saved does not stop Start.** `save_sensor_enabled_setting` raises
  `OSError` when `/var/lib/pravah` (or `PRAVAH_STATE_DIR`) is missing or unwritable; the route logs it
  once with `_slog` and starts the session anyway, using the sensor read or the manual `h_a`.
  `tests/api/test_sensor_settings_unwritable.py` pins it.

- **Sensor settings are saved on the box, then read through `water_level_sensor`.** When the Start
  request carries `sensor_enabled`, the route saves it (and, when on, the request's `sensor_config`)
  to `sensor_config.json` under `_enabled`, so the background reader uses it every 30 minutes and it
  survives a reboot. The local UI never posts to `/api/sensor/config`, so the Start request is the only
  way the UI's sensor settings reach the box. A request without `sensor_enabled` (an API client)
  leaves the saved setting as it is. The route then takes one reading at once through
  `read_water_level_sensor_now`, the only function that reads the sensor, so `sensor_fallback` still
  says at start whether the read failed, and `h_a` saved in `station_state.json` is the sensor's.
- **Nothing about the sensor changes unless the launch is claimed.** The route takes the launch claim
  (`_claimed_session_launch`) first, then saves the sensor setting, takes the reading (or clears it)
  and starts the session inside it, so a refused Start (409) leaves the saved setting and the latest
  reading as they were. The sensor read therefore happens while the claim is held; an apply on a
  stopped box during that read gets 503 "already starting".
- **A failed read at Start clears the latest reading** (`clear_latest_water_level_reading`). The route
  then reports the fallback to the manual `h_a`, and the clips agree with it: they use the manual
  level until the next successful background read, not a reading kept from before the Start. A failed
  background read does not clear it; there is still no age limit on a reading (owner's decision).
- **`_launch_session` claims the launch atomically.** `_session_launch_lock` is taken without waiting
  and the status is checked under `session_lock`; a second launch while one is in progress, or while a
  session is running or stopping, raises `SessionAlreadyRunningError` at once instead of starting a
  second recorder and processor. The local Start answers it with its existing 409 "Session already
  running"; a GCP apply on a stopped box answers 503 "the session is already starting; try again".
  The work itself is in `_start_claimed_session`. No new session status was added, so the dashboard
  and `api_stream_stop` see the same states as before.
- **`SessionStateNotSavedError`** (an `OSError`) is raised by `_start_claimed_session` when the threads
  are already running but `station_state.json` could not be written. The local Start lets it become a
  500, as an `OSError` did before; a GCP apply answers 500 and leaves the new session and its picture
  as they are (see `_apply_pipeline_config` below).

### `api_sensor_config_save` and `api_sensor_test`

- **A save that fails with `OSError` answers JSON 500** (`error`: "Sensor settings could not be saved: ..."),
  not the HTML error page the UI cannot parse.
- **Saving sensor settings keeps the saved `_enabled`** when the posted settings do not carry it, so
  editing the settings never turns the 30-minute reader off by accident. The read, merge and write
  happen in `water_level_sensor.save_sensor_settings_keeping_enabled`, under `sensor_settings_lock`,
  written atomically. The route passes its own `SENSOR_CONFIG_PATH`, the name tests patch.
- **`api_sensor_test` reads under `water_level_sensor.sensor_read_lock`**, so a test read and a
  background read never use the serial port at the same time.

### `api_stream_stop`

- **Stopping is one step under `session_lock`:** set `stopping`, set the stop event and save
  `running: false` from the session's own settings (camera address, clip length, config and GCP
  candidate). The old route did a load-modify-write of `station_state.json` (`mark_station_stopped`)
  outside the lock, so a GCP rejection landing in between was overwritten with the config it had just
  replaced. The stop event is now set before a manual recording is stopped; that is safe because the
  manual recording uses the always-on camera recorder, which the stop event does not stop.
  `station_state.mark_station_stopped` is no longer called by the app but is kept: its tests pin it.
- **A failed save still stops.** If `station_state.json` cannot be written, the session is already
  `stopping` and its stop event set, so Stop still stops a manual recording and answers 500
  `{"ok": false}` saying the stop was not saved. The file may still say `running: true`, so the box
  would start again after a reboot; the 500 tells the caller to retry.

- Reads `session.get("is_recording", False)`. The key only exists once a manual recording has run,
  so indexing it made Stop return HTTP 500 and left the session stuck in `stopping` with the
  recorder still running (was FOLLOWUPS #1). The key is deliberately not added to
  `_SESSION_DEFAULTS`: `_reset_session()` runs on every stream start and would clear the flag of a
  manual recording already in progress.

## rtsp/modbus_publisher.py

Modbus register formatter for the pipeline's speed/status output — SCADA integration.

- **Current mode is print-only**: `print_modbus_registers(results)` after every `run_pipeline()`
  call prints what a SCADA system polling FC3 would read; no Modbus TCP server actually runs.
  A commented-out `ModbusServer` class (disabled) is the intended future path when SCADA
  integration is wanted — uncomment it, `pip install pymodbus>=3.6`, and call
  `modbus.update_results(results)` instead of the print.
- **Register map** (Modbus TCP, Unit ID 1, port 5020), all `uint16`:
  - `40001` Mean Speed, `40002` Max Speed, `40003` Median Speed — mm/s, scaled ×1000 (÷1000 → m/s)
  - `40004` Status — `0`=IDLE, `1`=RUNNING, `2`=DONE, `3`=ERROR (`build_registers` always writes
    `STATUS_DONE`; nothing currently sets RUNNING/ERROR — see Known issues)
  - `40005`/`40006` Timestamp high/low 16 bits of Unix epoch
  - `40007` Data Quality %, 0–100
- Encoding is scaled integer ×1000 — "industry standard for velocity instruments". Example:
  `1.847 m/s → register 1847 → SCADA reads 1847 ÷ 1000 = 1.847 m/s`. Max encodable speed is
  `65.535 m/s`, "well beyond any real river"; `_ms_to_uint16` clamps to `[0, 65535]` and negative
  speeds (which "should not occur") become 0.

### Known issues

- `build_registers`'s `.get(key, 0.0)` only supplies a default when the key is **absent** — an
  explicit `None` for `mean_speed`/etc. passes straight into `speed_ms * 1000` and raises
  `TypeError`. Pinned in `tests/unit/test_modbus.py`.
- HR3 (status) is hardcoded to `STATUS_DONE` in `build_registers` regardless of input — SCADA can
  never observe RUNNING/ERROR even though the register map defines them. Pinned in
  `tests/unit/test_modbus.py`.
- **[PIV-CONSISTENCY F5]** A redirected stdout on Windows (cp1252 service log) cannot encode the
  Unicode box-drawing characters in the printed table; `print_modbus_registers` degrades to ASCII
  (`output.encode("ascii", "replace").decode("ascii")`) rather than lose the batch that was
  already computed. See also FOLLOWUPS #7.

---

## rtsp/rtsp_simulator.py

Standalone dev tool: pushes a local video file into a MediaMTX RTSP server so the app can connect
to `rtsp://localhost:8554/test` without a physical camera.

- Video is passed through with `-c:v copy` (no re-encode), so source quality is preserved and no
  transcoding artifacts are introduced — matches how the real recorder treats the camera stream.
- `-re` (real-time rate) and `-stream_loop -1` simulate a continuously-live camera from a static
  file.
- GCP coordinate sign convention documented here for anyone calibrating against the simulator:
  origin is any GCP marked as origin in the UI; **X** positive = right in image, **Y** positive =
  into the image (away from camera), **Z** positive = up; values are entered in inches in the UI
  and converted to metres automatically.
- MediaMTX release asset naming convention encoded in `_mediamtx_asset_info`:
  `mediamtx_v*_windows_amd64.zip`, `mediamtx_v*_darwin_{amd64,arm64}.tar.gz`,
  `mediamtx_v*_linux_{amd64,arm64}.tar.gz`.

---

## rtsp/static_mode.py

- **The one-off sensor read takes `water_level_sensor.sensor_read_lock`**, so it cannot use the serial
  port at the same time as the stream mode's background reader.

Static (single-shot) counterpart to the live RTSP stream mode: upload a pre-recorded video, mark
GCPs, run quasi-v2 once. Exposed as a Flask Blueprint so it shares the host app's port (no separate
process/port 5001). Ported from `one_click_calculation/app.py`. There is no pipeline upload —
`from piv import run_pipeline` is a plain module-level import; the old `_load_pipeline_runner`
(dynamic-loading an uploaded `.py` under a unique module name) has been removed along with the
feature.

- `jobs`/`jobs_lock` is an **independent** job registry, deliberately separate from
  `app_stream`'s streaming `session` state — static-mode jobs and a live stream session never
  share state.
- `api_first_frame`: the first frame is decoded **server-side** with OpenCV rather than in the
  browser, because this app's own recordings use a codec (XVID/MPEG-4 ASP) that HTML5 `<video>`
  cannot play but OpenCV can — this lets the upload accept any codec the pipeline itself can read.
- `api_status`: schedules cleanup of the uploaded temp video via a 300 s `threading.Timer` once the
  client has observed a terminal (`done`/`error`) status once — gives the client time to see the
  final state before the file disappears.

### Known issues (PIV-CONSISTENCY)

- **[A3, fixed]** Static mode's sensor read now uses `cfg["h_a"] = cam_z - distance_m`, the same
  formula as `app_stream.py` — the two modes' sensor-derived `h_a` no longer disagree.
- **[A2]** `cfg.setdefault("use_stabilization", False)` deliberately matches `app_stream.py`'s
  stream-mode default, so the *same video* run through either page exercises the same physics.

---

## rtsp/streaming/config.py

- **`SENSOR_CONFIG_PATH` is `/var/lib/pravah/sensor_config.json`** (`SENSOR_SETTINGS_DIR`, overridable
  with `PRAVAH_STATE_DIR`, which a developer's machine needs because it cannot write to `/var/lib`). It
  used to be `rtsp/sensor_config.json`, a git-tracked file the box rewrote, so a box showed a local
  change and a `git pull` could be refused or overwrite the settings. That file is now
  `LEGACY_SENSOR_CONFIG_PATH`: it stays in git, is read once for the migration and is never written.
  Deploy note: create `/var/lib/pravah` owned by the user the LSPIV app runs as (it is created on the
  first save if its parent is writable, which `/var/lib` is not for an ordinary user). The first start
  after the update copies the old file's settings across (`water_level_sensor.migrate_legacy_sensor_settings`);
  after that the old file can be deleted in a later change.

Shared configuration, path constants, and one-time environment setup for the `streaming` package.

- **`OPENCV_FFMPEG_CAPTURE_OPTIONS` must be set before `import cv2`** — this is why
  `streaming.config` must be the first project import anywhere, and why every other module in the
  app imports `cv2` *from* `streaming.config` rather than importing it directly (this makes the
  ordering self-enforcing rather than relying on developer discipline).
- Capture options and why each exists:
  - `rtsp_transport;tcp` — reliable, ordered packets, avoids UDP packet loss on the site's flaky
    PoE link.
  - `timeout;5000000` **and** `stimeout;5000000` (both set, 5,000,000 µs = 5 s) — different FFmpeg
    builds honour different option names; this build's FFmpeg silently rejects `stimeout` and
    keeps the 30 s default if only `timeout` were set, which was previously causing 30 s-blocking
    reads and 1–3 s clips. Setting both is belt-and-braces.
  - `listen_timeout;5000000` — connection-phase timeout.
  - `max_delay;60000000` (60 s) — FFmpeg's internal reorder/demux buffer patience. Too small and
    any network jitter starves the decoder, causing stalls → reconnects → broken continuity. 60 s
    is generous but only costs RAM while actually buffering (~540 MB worst case at 1080p/30fps).
  - Historically this replaced `CAP_PROP_READ_TIMEOUT_MSEC`, which does nothing when set after
    `VideoCapture` construction — FFmpeg only reads these options at open time via the env var.
- Hardware note: captured video quality/continuity depends directly on the camera's encoding
  throughput and sustained network bandwidth. A camera advertising 1080p MJPEG @ 30 fps may not
  sustain it if its encoder or PoE link is underpowered — symptom is bursts of ~27 frames then 30 s
  stalls. Fix by lowering camera fps/resolution, switching to H.264 (~50× more bandwidth-efficient
  than MJPEG), or upgrading hardware.
- `_check_desktop_writable`: does a **real write test**, not just `os.access`, because
  `os.access` "can lie on Windows".
- `SNAPSHOT_CLIP_COUNT = 1`: number of clips saved per probe-triggered (Record button) run.
- `BATCH_COOLDOWN_S = 300`: fixed 5-minute gap between LSPIV batch recordings.

---

## rtsp/streaming/recorder.py

The always-on camera recorder — the **only** component in the app that opens the RTSP URL. One
ffmpeg process copies the stream (no decode/re-encode) into rolling 10-second MKV pieces, and in
the same process decodes only keyframes (~1/s) into a full-resolution preview JPEG. Every other
feature (Record button, LSPIV batches, manual recording, live preview, GCP capture) reads from the
buffer or the preview — the camera only ever serves one connection, and recording never depends on
CPU load.

- **Why MKV, not MP4**: an MP4 cut off mid-write is unreadable (no index); MKV stays readable.
- **Why timestamps reset per piece**: ffmpeg's concat demuxer assumes every input starts at 0 —
  without the reset, joined clips come out short.
- A piece counts as **finished** only once ffmpeg lists it in the run's CSV segment list, which
  also gives its exact stream-time span for contiguity checks.
- `read_run_pieces`: the **first piece of every run is skipped** — it starts mid-GOP (partial
  group-of-pictures), so its timeline begins at a non-zero offset that the concat join would turn
  into a gap.
- `PIECE_SECONDS = 10`; `MIN_RETENTION_S = 600` covers the default 60 s clip many times over — the
  UI allows clips up to 600 s, which need room for a whole clip plus the one currently being
  written.
- `STALL_TIMEOUT_S = 15`: ffmpeg's own `-timeout` does **not** reliably fire — observed on site as
  a recording frozen for 4+ minutes. If neither the newest piece nor the preview has changed for
  15 s, the process is killed and restarted.
- `PID_FILE_NAME = "recorder.pid"`: ffmpeg survives if the app process dies; the PID is persisted
  so the next start can stop that orphan instead of opening a second camera connection.
  `stop_orphaned_recorder` only kills the PID if its command line actually writes into this app's
  buffer directory — guards against a reused PID hitting an unrelated process.
- `reserve_clip_length`: retention floor becomes `max(MIN_RETENTION_S, 2 * clip_s)` — keeps at
  least two clips' worth of buffer for the requested clip length.
- `hold_pieces_since(wall_ts)`: never deletes pieces newer than `wall_ts` (used during manual
  recording); `None` releases the hold.
- `_prune_buffer`: the file-count cap (`retention_s // PIECE_SECONDS + 6`) is a safety net against
  clock-based pruning misbehaving on a clock jump, independent of the time-based cutoff.
- `build_recorder_command`: `-skip_frame nokey` only affects the keyframe-decode side (preview);
  the copied (`-c:v copy`) output is untouched by it.

---

## rtsp/streaming/batch_recorder.py

LSPIV batch thread: cuts one batch per cycle from the always-on recorder's buffer, rejects clips
that fail the quick integrity check, and queues clean batches for the pipeline processor.

- `not_before = time.time()` at the start of each cycle (and reset after every reject): only
  footage recorded **after** this point is eligible, so a batch never accidentally reuses stale
  buffered video from before the cycle began or from a previous rejected attempt.
- `MAX_FAILURES = 3`: after 3 consecutive rejected batch attempts the whole session is set to
  `error` rather than retrying forever.
- Fixed cooldown (`BATCH_COOLDOWN_S`, 5 min) between batches: processing runs within this window,
  and the next recording only starts once the cooldown expires — gives the pipeline plenty of time
  and keeps the cycle predictable for the operator.

---

## rtsp/streaming/processor.py

Pipeline processor thread: works through the clip queue oldest-first, running integrity → fitness
→ PIV for each queued batch.

- Pipeline timeout is `5 × batch_duration_s` (minimum `PIPELINE_TIMEOUT_MINIMUM_SECONDS = 120`):
  "PIV is CPU-heavy but should finish well within this window; if it doesn't, something is stuck."
  The minimum is a named constant so a test can shorten it.
- **A timeout is reported to the platform** through the results outbox, as a `timed_out` report with
  the batch index, the time and `timeoutSeconds`, so it survives a reboot or lost link like any
  result. It is not added to `session["results"]` (the local dashboard lists measurements), and it
  neither confirms nor rejects a GCP candidate.
- **`h_a` is set per clip from the latest sensor reading** (`apply_latest_water_level`), on the clip's
  own copy of the config, after the copy is taken under `session_lock`. Only `h_a` changes;
  `gcps.z_0` and `gcps.h_ref` are the level when the GCPs were marked. Without a reading (no sensor,
  sensor off, or no successful read yet) the config's own `h_a` is used.
- Fitness-check failures are swallowed (`_assess_fitness_or_none`): if the fitness check throws,
  PIV still runs, just without a fitness verdict — a broken fitness check must never block
  measurement.

### Known issues (PIV-CONSISTENCY)

- **[A7]** On pipeline timeout, the worker thread is **not actually killed** (Python cannot kill
  threads) — only `job_state["cancel"] = True` is set, which the pipeline only checks *between*
  steps. Step 5 (`get_piv()`) is the long step, so the "zombie" keeps burning CPU after
  `_processor_busy` is cleared and the next batch starts a **second concurrent pipeline** — this
  means a shared numpy global RNG, doubled CPU time, and more timeouts cascading. The `finally`
  block's `_cleanup_file(batch_path)` also races the zombie thread's own file reads.

---

## rtsp/streaming/clip_cutter.py

Cuts clips out of the recorder's rolling buffer by joining consecutive pieces with ffmpeg's concat
demuxer and stream copy — a clip is bit-identical to the camera's stream (no re-encode, no seam at
joins).

- `CONTIGUITY_TOLERANCE_S = 0.05`: pieces from one ffmpeg run are contiguous when one starts where
  the previous ended, within 0.05 s to allow for rounding in the segment list.
- `group_contiguous_pieces`: only pieces that follow each other with **no gap** are ever joined; a
  missing/broken piece or a run restart splits the buffer into separate chains, and a clip is never
  cut across a split.
- `cut_window_clips` (manual recording): a clip starts at a piece boundary, so up to one piece
  (10 s) **before** the requested start is included in the result; a gap in the buffer produces
  `_part1`, `_part2`, … outputs.

---

## rtsp/streaming/clip_fitness.py

Provisional "fit for LSPIV" score (0–10) for one river clip: does the clip have visible surface
texture, no glare, enough light, and an actually-moving pattern inside the area of interest; also
detects camera movement against the GCP reference frame.

- **Provisional / unvalidated**: thresholds and penalties come from "a small exploratory
  comparison (calm canal with stationary reflections vs. a turbulent river)" and have **not** been
  validated against measured discharge — treat the score as a triage hint, not a quality guarantee.
- Measured numbers behind the thresholds:
  - `VERY_STATIONARY_CORRELATION = 0.9` / `STATIONARY_CORRELATION = 0.7`: "calm canal measured
    ~0.99, turbulent river ~0.39" frame-to-frame correlation.
  - `MAX_CAMERA_SHIFT_PX = 3.0`: beyond this the GCP pixel positions no longer match the ground.
  - `PAIR_COUNT = 12` frame pairs, `FRAME_GAP = 10` frames apart — enough pairs to average out
    momentary waves/glints while staying cheap to decode; the gap is long enough for flowing water
    to visibly change between the two frames of a pair.
  - `WINDOW_PX = 64`: chosen to be comparable to an actual LSPIV interrogation window.
  - `MIN_WINDOW_INSIDE = 0.75`: windows mostly outside the AOI would measure the bank, not the
    water, so they're excluded from texture sampling.
  - `FLAT_STD = 3.0`: grey-level std below this is sensor noise, nothing trackable.
  - `SATURATED_GREY = 250`: pixels this bright are clipped glare with no pattern.
- `_read_frame_pairs`: decodes sequentially rather than seeking, because "seeking is slow and
  inexact on H.264"; stops decoding once the last needed frame is reached.
- `_score_surface`: a pattern that vanished completely between the two frames of a pair (zero std
  in the second frame) counts as correlation `0.0` rather than undefined — "a pattern that vanished
  completely has not 'stayed put'".
- `_camera_shift_px`: the water inside the AOI is blanked to the image mean in both the reference
  and current frame before phase correlation, because the water moves *by design* — only the
  static banks/structures should drive the shift estimate.
- `assess_clip_fitness`: with no `aoi_corners` configured, the whole frame is treated as water and
  blanked, so there is nothing static left to compare against — camera-movement checking is skipped
  and a reason is logged instead.

---

## rtsp/streaming/clip_integrity.py

"Is the file intact" checks, run on a finished clip, never during recording. The PIV pipeline
assumes a fixed time step `dt = 1/fps` between frames (`piv/pipeline.py` reads
`CAP_PROP_FPS`) — every check here protects that assumption or the picture content:

- **Duration** — ffmpeg can exit early on a network timeout.
- **Missing frames** (`MAX_MISSING_FRACTION = 0.005`) — a missing frame doubles one pair's real
  `dt`; averaged over the whole clip the resulting velocity bias is roughly the missing fraction,
  kept well under LSPIV's typical 5–10% uncertainty budget.
- **Max gap** (`MAX_GAP_S = 0.5`) — a stall signature, carried over from the old capture engine's
  intent.
- **Frame rate** (`MAX_FPS_ERROR_FRACTION = 0.005`) — the fps value OpenCV reports off the file
  metadata **is** the `dt` PIV will use; any mismatch with the frames' real arrival rate is a
  direct velocity bias.
- `measure_clip_timing` measures the real frame rate over the WHOLE clip,
  `(intervals + missing_frames) / (last_pts - first_pts)`, and uses the median interval only for gap
  detection. The recorder writes Matroska pieces, whose time base is 1 ms, so at 60 fps the stored
  intervals are 17/17/16 ms; the old `1 / median_interval` read 58.82 fps (2 % off) and rejected
  every 60 fps clip, and every 30 fps clip too (33/33/34 ms reads 30.30 fps, 1 % off). Only 25 or
  50 fps cameras passed. Found on 2026-09-29 by running a stream session against
  `rtsp_simulator.py` with a constant-60 fps stream. Pinned by the three `measure_clip_timing` tests
  and `test_clean_60fps_matroska_clip_passes` in `rtsp/tests/component/test_clip_integrity.py`. A
  camera that uniformly delivers fewer frames than it claims is still rejected.
- **Decoding** — one H.264 decode error smears until the next keyframe and can look like texture to
  PIV. ffmpeg's `"non monotonically increasing dts"` stderr lines are muxer timestamp warnings, not
  picture damage, and are explicitly excluded from the error count (`MUXER_WARNING`).
- The LSPIV recorder runs the quick check (`run_decode_check=False`, no decode pass) before
  queueing; the Record button and the processor run the full check (with decode pass).

---

## rtsp/streaming/clip_manifest.py

Writes a JSON record (`<clip>.json`) next to every kept clip — lets anyone judge a clip later
without the app: which camera settings, which software version, what the integrity/fitness checks
said, and the water level the LSPIV run assumed.

- `mask_url_password`: `rtsp://user:secret@host/...` → `rtsp://user:***@host/...` — the manifest
  and API responses never leak the camera password.
- `manifest_path.write_text(..., default=str)`: fitness metrics may hold numpy scalars, which
  `json.dumps` can't serialize directly — `default=str` degrades them instead of crashing the
  write.
- `read_software_version`: reads `git rev-parse --short HEAD`, cached with
  `functools.lru_cache(maxsize=1)` for the process lifetime.

---

## rtsp/streaming/clip_queue.py

Clips waiting for the LSPIV processor, one file per clip in `QUEUE_DIR`.

- Files are named `batch_<index>.mp4` with a zero-padded index specifically so that **filename
  sort order equals recording order** — the processor always takes the lexicographically-first
  (oldest) clip.
- `discard_queued_clips`: clips left over from an earlier session are deleted at the start of a new
  one, because they were recorded under a different configuration and their batch numbers would
  collide with the new session's numbering.

---

## rtsp/streaming/camera_onvif.py

Camera stream settings over ONVIF: read, compare against recommended, apply, and clock-sync.
Stdlib only (`urllib` + `xml.etree`).

- Every authenticated call sequence starts with an **unauthenticated** `GetSystemDateAndTime` call,
  because WS-Security `PasswordDigest` is checked against the **camera's** clock, and the site
  camera's clock "has been observed far off real time" — the offset must be measured before any
  signed request can succeed.
- `RECOMMENDED_STREAM_SETTINGS` rationale:
  - fixed **25 fps**: PIV needs a constant, known `dt` between frames.
  - **GOP 25**: one keyframe per second, so every 10 s buffer piece starts cleanly on a keyframe.
  - maximum **constant** bitrate (16384 kbps): the camera only offers H.264 Baseline profile, and a
    site measurement showed only "0.054 bits/pixel/frame at 8 Mbps" — compression artefacts wash
    out the surface texture PIV tracks at lower bitrates.
- Resolution and codec are **reported but never changed automatically** — changing either would
  invalidate the existing GCP calibration (`apply_recommended_stream_settings`,
  `describe_settings_mismatches` both enforce this; they only report a mismatch, never a fix).
- `MAX_CLOCK_OFFSET_S = 60`: camera clock drift beyond ±60 s from this machine is flagged as a
  mismatch.
- `_build_set_encoder_request`: sends the **full current configuration** with only the changed
  fields replaced (not a partial patch) — some cameras reject partial `SetVideoEncoderConfiguration`
  requests; `ForcePersistence` is set `true` so the change survives a camera reboot.

### Testing notes

- `tests/unit/test_camera_onvif.py`'s `FakeCamera` replays **real SOAP responses captured from the
  site camera** (Matrix MIBR50FL40CWP, firmware 4.5.0), stored under `tests/fixtures/onvif/` —
  these are recorded fixtures, not hand-written stubs, and `urlopen` is hard-blocked so no test can
  ever reach the real network.

---

## rtsp/streaming/session.py

Shared session + snapshot-recording state, locks, and the UI log — single owner of this state.

- `_MAX_LOG_ENTRIES = 200`: `_slog` trims `session["log"]` to the last 200 entries to prevent
  unbounded memory growth over a long-running session.
- `_MAX_RESULTS_IN_POLL = 50`: `_session_snapshot` sends only the most recent 50 results to the
  client per poll, to keep the response small; `total_batches_processed` still reflects the
  untrimmed count.
- `_session_snapshot` strips every key starting with `_` before sending to the client (internal
  signals like `_stop_event`, `_pipeline_config` never leak to the frontend).
- **Consume-once warning flags**: `warn_batch_dropped` and `warn_duration_changed` are read then
  immediately reset to `False` inside `_session_snapshot` — if the frontend polls twice before
  rendering the warning, the second poll misses it. Don't add more flags of this shape without
  understanding this pattern (also documented in WALKTHROUGH.md).
- `_reset_session` uses `session.update(deepcopy(_SESSION_DEFAULTS))`, which does **not** clear
  keys first — a key created at runtime but absent from `_SESSION_DEFAULTS` (e.g. `is_recording`,
  set by `_start_manual_recording`) **survives** a session reset. Production code relies on this
  in-place update rather than reassignment/clear (pinned in `tests/unit/test_session.py`).

---

## rtsp/streaming/manual_recorder.py

Manual recording: holds the recorder's buffer between Start and Stop, then saves the window.

- `STOP_WAIT_S = 15`: the buffer piece that will contain the stop moment is still being written
  when Stop is pressed (pieces are 10 s) — the stop handler waits for it to finish so the
  recording's tail is not lost.

---

## rtsp/streaming/snapshot_capture.py

- **Does not touch `GCP_REFERENCE_PATH`.** The older `api_stream_snapshot` overwrites the reference
  on every call, which is right for one local user but wrong once several people can open "Enter
  GCP" at a station: a later click would replace the frame an earlier user is still marking. Each
  capture is instead stored full-resolution as `recordings/snapshots/{snapshotId}.jpg`; applying
  GCPs (a later feature) will copy the named snapshot to `GCP_REFERENCE_PATH`.
- **Only the newest `SNAPSHOT_KEEP_COUNT = 5` are kept**, which bounds disk use and is enough for
  one marking session per station.
- **The frame sent is scaled down, never up**, with `INTER_AREA` at JPEG quality
  `SNAPSHOT_SENT_JPEG_QUALITY = 75`. At 1920 px wide that was about 300 to 400 KB for a 2592×1944
  frame, which uploads in about a second on a 4 Mbps link. The headers give both sizes so a click on
  the sent picture can be scaled back to the stored frame.
- **Width limits 320 to 8192** (`SNAPSHOT_MIN_WIDTH_PX`, `SNAPSHOT_MAX_WIDTH_PX`) reject nonsense
  from the platform with a 400 instead of producing a tiny or enormous picture.
- **A stale or unreadable preview is a 503**, as in `api_stream_snapshot`. The capture route adds a
  `code`: `camera_not_live` for a stale preview, `frame_unreadable` for `SnapshotUnavailableError`
  (fresh but unreadable). The second is not `camera_not_live` because the camera is live; telling the
  user otherwise would send them to check a working camera. The preview file is
  rewritten by ffmpeg about once a second, so a read can rarely catch it half written; the caller
  asks again.

## rtsp/streaming/station_state.py

- **What it is for:** the box runs unattended, and until now its settings lived only in the memory of
  one session, started by a person clicking Start. `station_state.json` holds the camera address, clip
  length, pipeline config (GCPs, AOI, lens position, water level) and whether processing was running,
  so the app can resume after a reboot or power cut and so a remote GCP apply has a camera address to
  start with.
- **Written on every successful start** (local or remote) and marked `running: false` by
  `api_stream_stop`, so an operator's stop is not undone by the next boot, while a crash or power cut
  (which never reaches the stop route) leaves `running: true` and is resumed.
- **Atomic write** (temporary file plus `os.replace`): a power cut mid-write must leave the old file,
  not a half-written one that would stop the app resuming.
- **It contains the camera password** inside `rtsp_url`. That is how the local UI already uses it
  (the URL is typed there), and the box is a locked-down single-purpose machine; do not copy
  `recordings/` off the box or into a bug report.
- **Not saved here:** the sensor settings. They live in `sensor_config.json`; a resumed session gets
  sensor-based `h_a` per clip from the background reader, like any session.

## rtsp/streaming/gcp_apply.py

- **Builds the config the pipeline already reads** (`frame_width`, `frame_height`, `gcps.src/dst/z_0/
  h_ref`, `lens_position`, `h_a`, `aoi_corners`), the same shape `buildStreamConfig` makes in the local
  UI, so `quasi-v2` is untouched.
- **Pixels are scaled to the stored frame, not the sent picture.** The user marked GCPs on a smaller
  picture; the pipeline and the camera-moved check work on the full frame stored under `snapshotId`.
  Each coordinate is multiplied by source width over picture width (and likewise for height) and rounded
  to 2 decimals, as the UI does. A picture whose shape differs from the stored frame by more than 1
  percent is refused: it would mean the user marked a different frame.
- **`water_surface_elevation` is used for `z_0`, `h_ref` and `h_a`**, as the local UI does with its
  manual water level. When the box's sensor is on, the processor replaces `h_a` per clip with the
  latest reading; `z_0` and `h_ref` stay as given.
- **`GcpApplyError.rejection_code`** carries one of `streaming/rejection_codes.py`'s codes when the
  console must tell the rejection apart (`snapshot_expired` for both 404s here).
- **`snapshot_id` must be 32 lowercase hex characters** before it is turned into a file name, so a
  crafted id cannot read another path.
- **Everything is validated before anything is changed** (reference image, saved state, running
  session), so a 400 or 404 leaves the box as it was.

## rtsp/streaming/results_outbox.py

- **`waterLevelSensorFault: true` is added to a report queued while the water level sensor is faulty**
  (`water_level_sensor.sensor_fault_since_epoch_seconds`), and is absent otherwise. It is decided when
  the result is queued, so a report resent after the sensor recovers still says it was measured with a
  stale level.
- **A directory of one JSON file per result** (`recordings/results_outbox/{resultId}.json`), written
  atomically, deleted on acknowledgement. Files, not memory, so a result survives a restart and a long
  offline period.
- **Capped at 10 000** (`RESULTS_OUTBOX_MAX_COUNT`, about 7 days at one result a minute); the oldest are
  dropped first. The cap bounds disk use on a box whose link has been down for a long time.
- **`camera_moved`** is reported when the fitness check judged the clip `invalid`: the processor already
  skips PIV then and records null speeds. Clips rejected by the integrity check produce no result and
  nothing is reported, as before.
- **`timeoutSeconds` is added only to `timed_out` reports** (when the result has `timeout_seconds`), so
  every other report keeps its shape.
- **Written by `processor._queue_result_for_report_or_log`**, which logs and continues if the disk write
  fails: a full disk must not stop measurements being taken.
- **No discharge yet.** `Q_m3s` is computed only when the config has a `transect`, which no screen
  collects, and the processor's result dict has never carried it.

## rtsp/streaming/gcp_candidate.py

- **Only geometry failures reject a candidate** (`is_gcp_geometry_failure`, called by
  `processor._processor_thread`). `piv/errors.py` defines `GcpGeometryError`, a `RuntimeError` subclass
  that `piv/pipeline.py` raises, with the same messages as before, at exactly seven sites: the GCP count
  and dimension checks, "ERROR building CameraConfig", "ERROR setting lens position", "ERROR setting AOI
  corners" and "ERROR in frames.project()". The classifier is `isinstance(failure, GcpGeometryError)`, so
  rewording a message cannot silently stop a rejection. Being a `RuntimeError`, it is handled everywhere
  else exactly as before, and no number the pipeline computes changes. Everything else leaves the trial
  open for the next clip: a timeout (already handled before this check), "Job cancelled", unreadable or
  missing video, decode and PIV errors ("ERROR in video.get_frames()", "ERROR in frames.get_piv()"), "No
  valid velocity vectors survived filtering" (a blurry or motionless clip) and non-`RuntimeError`
  exceptions raised outside the fit steps. A `MemoryError` inside `frames.project()` is caught there and
  re-raised as `GcpGeometryError("ERROR in frames.project(): ...")`; the classifier looks at the error's
  `__context__` and does not reject when it is a `MemoryError` or `OSError`, because an out-of-memory or
  disk fault on one clip says nothing about the GCPs. A `MemoryError` raised anywhere else also leaves the
  trial open. Risk accepted by the owner: a bad set that fails some other
  way (for example a fit that succeeds but yields no vectors on every clip) never rejects. The tests
  `test_every_geometry_failure_in_the_pipeline_raises_the_geometry_error` and
  `test_only_geometry_failures_raise_the_geometry_error_in_the_pipeline` fail if one of the seven raise
  sites stops using the class or another raise starts using it. They do not catch a raise site that no
  longer runs on the fit path, or a new geometry failure raised as a plain `RuntimeError`.
- **A newly applied GCP set is a candidate until one clip is measured with it.** The apply reply means
  "read, validated and installed", not "the algorithm accepts it": the camera fit runs inside
  `piv.run_pipeline`, on the next clip, minutes later. So the previous config and reference picture are
  kept, and if `run_pipeline` raises on the first clip measured with the candidate, the box puts the
  previous ones back and queues a `gcp_rejected` report. A successful measurement confirms the
  candidate and drops the fallback.
- **Only an exception from `run_pipeline` rejects.** `camera_moved` (fitness invalid) and the
  pipeline timeout do not: the first is the camera, not the GCPs, and the second may be load. (A
  timeout is reported as `timed_out`; see `processor.py`.) Which exceptions should count is an open
  decision: `docs/PR5_FOLLOWUP_PROPOSALS.md`.
- **Each candidate has an id and the processor acts only on the id it started the clip with**, so a
  clip that began before a new apply cannot confirm or reject the newer candidate.
- **Applying again before proof keeps the last proven config as the fallback**, not the unproven one.
  The previous reference picture is copied only when a fresh candidate begins, for the same reason.
- **The candidate is stored in `station_state.json`**, so a reboot between apply and the first clip
  still knows what to fall back to.
- **`confirm_gcp_candidate` and `reject_gcp_candidate` decide and save inside `session_lock`**, and save
  `running: false` only when the session is `stopping` or `stopped`. Any other status saves
  `running: true`, including `error`, which the batch recorder sets after too many failed recordings
  without setting the stop event; such a box was not stopped by anyone, so it must still resume after
  a reboot. Without
  this a Stop pressed while the trial clip was being measured had its `running: false` overwritten, and
  the box started again on the next reboot. When stopped, the outcome is still recorded: the candidate
  is cleared, and a rejection still restores the previous config and reference picture and queues the
  `gcp_rejected` report.
- **The processor passes its `stop_event`** (`session_stop_event`); a clip from a session that is no
  longer the current one changes nothing. Callers that pass none skip that check.
- **No fallback for the very first GCP set**: with no previous config there is nothing to go back to,
  so a failing first set behaves as before (each clip errors in the log).

## rtsp/app_stream.py (session launch, apply and outbox routes)

- **`_launch_session` is the old body of `api_stream_start`, moved unchanged** so the local route, the
  remote GCP apply and the boot resume start a session the same way. It also writes
  `station_state.json`.
- **`api_stream_gcps_apply` checks the camera first** (`_preview_is_fresh`), after the body is
  validated and before `_apply_pipeline_config` changes anything, and answers 503 `camera_not_live`.
  Validation runs first so a malformed request still says which field is wrong. The check applies to a
  running and a stopped box alike; the box never starts the camera recorder for an apply. A stopped
  box whose camera is live still starts processing, by design.
- **`_apply_pipeline_config` order:** check that processing can run (camera address saved, ffmpeg
  present, not mid-stop) first, then install the reference image, then swap the config or start. A
  running session's config is replaced under `session_lock`; the processor reads it per clip, so a clip
  already being processed finishes with the old one.
- **The running branch checks the session again under `session_lock`, installs the new reference picture,
  replaces the config and writes `station_state.json`, all in that one lock hold.** A processor
  rejection of the previous candidate (which also takes `session_lock`) therefore runs wholly before or
  wholly after; after, its candidate id no longer matches and it changes nothing, so it cannot put the
  previous picture over the new one. `_install_gcp_reference` writes `gcp_reference.install.tmp` and
  the fallback restore in `gcp_candidate.py` writes `gcp_reference.fallback.tmp`, so the two never share
  a temporary file. Without it a Stop between the first status read and
  the state write had its `running: false` overwritten by `running: true`, and the box started again
  on the next reboot. "Same session" is the identity of `_stop_event`, which every launch creates anew.
  If the session stopped or was replaced, the apply answers 503 "the session stopped; try again" and
  saves nothing.
- **The stopped branch first drops the stopped session's GCP candidate from memory, under
  `session_lock`**, before it touches either reference picture. The processor of a stopped session can
  still be finishing a clip; without this, a failing trial on that clip could run
  `reject_gcp_candidate` between the install and the new launch and copy the old picture over the new
  one. With the candidate gone, that reject finds nothing and changes nothing. The candidate is not
  lost: the apply carries the saved one forward into the new session, and if the apply fails the saved
  `station_state.json` still holds it for the next start.
- **Any exception after the backup puts back the reference pictures this apply changed, until the
  session has switched** (`_read_gcp_reference_files` before, `_restore_gcp_reference_files_or_log` on
  failure): of `gcp_reference.jpg` and `gcp_reference_previous.jpg`, only those the apply was about to
  write (`reference_paths_changed_by_apply`) return to their bytes from before the apply, or are
  removed if they did not exist. A file the apply never wrote is left alone, so the restore cannot undo
  a reject that changed it in the meantime. So a 503 (session stopped, launch already in progress, could not
  start), a 404 from the copy or an unexpected error changes nothing on the box. The original exception
  is re-raised; a restore that fails is logged with `_slog` and never replaces it.
- **Once the session runs with the new config, nothing is restored.** If `station_state.json` cannot be
  written after the running config was swapped, or after a stopped box's new session started
  (`SessionStateNotSavedError`), the apply answers 500 saying the settings are in use but not saved.
  Putting the old picture back under the new config would make the camera-moved check compare clips
  against the wrong frame.
- **Applies are serialised** (`_gcp_apply_lock`, held across `_apply_pipeline_config`). A QoS 1 request
  delivered twice, or two HTTP callers, cannot interleave their reference-picture backups and
  restores; the second apply sees the session the first one started and goes down the running
  branch.
- **Rejection codes** (`streaming/rejection_codes.py`): the JSON error body carries `code` only when one
  applies, so other errors keep their old shape.
- **`_resume_saved_session` runs only from `__main__`**, before the server starts, so importing the
  module (tests) never starts a session.
- **`tests/conftest.py::isolate_station_files`** points the state file and the outbox at a temporary
  directory for every test, so no test writes `running: true` where a developer's next app start would
  resume it.

## rtsp/streaming/rejection_codes.py

The fixed list of machine-readable codes the console uses to tell rejections apart:
`camera_not_live`, `frame_unreadable`, `snapshot_expired`, `no_station_setup`. The agent keeps the
same list (`local_app_client.KNOWN_REJECTION_CODES`); add a code to both and to
`docs/MQTT_CONTRACT.md` together.

## rtsp/streaming/water_level_sensor.py

- **`migrate_legacy_sensor_settings` runs once at start-up in `__main__`**, before the reader starts.
  It copies the legacy file's settings to the new path only when the new file is absent and the legacy
  one exists; an existing new file is never overwritten. A failed copy is logged and the box starts with
  no sensor settings (sensor off), as on a new box. `_write_sensor_settings_atomically` creates the
  directory, so the first save works without a prior mkdir.
- **A sensor fault is a flag beside the last good reading, not a replacement for it.** A failed read
  (`read_water_level_sensor_now`, from the 30-minute reader or the Start route) calls `_mark_sensor_fault`,
  which records the time of the first failure (`sensor_fault_since_epoch_seconds`) and logs once; a
  further failure keeps that time and does not log again, so a dead sensor does not write a line every
  30 minutes. The next successful read, or the sensor being turned off, clears the flag
  (`_clear_sensor_fault`, logged once). The last good reading keeps being used and is never expired
  (owner's decision); the flag only tells the people looking after the box that it is going stale. The
  fault is exposed through `GET /api/box/state` (the box agent's `ping/reply`, and the box screen's
  banner) and as `waterLevelSensorFault: true` on results queued while it lasts
  (`results_outbox.queue_result_for_report`). The per-read "Sensor read failed" log line is kept.
- **One background reader, started once in `__main__`** (`start_water_level_sensor_reader`, before
  `_resume_saved_session`), reads the sensor every `SENSOR_READ_INTERVAL_SECONDS = 30 * 60`, whether or
  not a session is running, so a session started locally, resumed after a reboot or started by a remote
  GCP apply all use the same readings.
- **Settings come from `sensor_config.json` on every pass** (`load_saved_sensor_settings`), so a change
  takes effect at the next pass without a restart. `_enabled: true` turns it on; the shipped file has
  `_enabled: false`. A disabled sensor is not read and clears the latest reading, so a sensor turned off
  stops affecting `h_a` at once.
- **The latest successful reading is kept** with its time (`WaterLevelReading`). A failed read is
  logged and keeps the previous reading. There is no age limit on a reading; a sensor that fails for
  hours leaves the last good level in use, and the log shows each failure.
- **Any exception from `read_sensor_once` counts as a failed read**, not only `RuntimeError`: the
  pymodbus and pyserial exception sets are not documented, and a reader thread that died would stop
  readings for the life of the process.
- **Writes to `sensor_config.json` are atomic and serialised** (`_write_sensor_settings_atomically`: a
  temporary file in the same folder, then `os.replace`, under `sensor_settings_lock`), so the Start
  route and `POST /api/sensor/config` cannot interleave their read-modify-write, and a power cut never
  leaves a half-written file that would read as "sensor off".
- **`sensor_read_lock`** keeps the background pass, the Start route's immediate read and
  `/api/sensor/test` from using the serial port at the same time. It is public because the test route
  in `app_stream.py` takes it.
- **Every reading is logged** with the time, the distance and the resulting `h_a` for the running
  session's camera height; each clip also logs the `h_a` it was given (`apply_latest_water_level`).
- **`read_clock_epoch_seconds`** is `time.time`, held in a module name so tests can fix the clock
  without patching `time` for the whole process.

## rtsp/streaming/snapshot_recorder.py

Record-button thread: cuts `SNAPSHOT_CLIP_COUNT` clip(s) from the always-on recorder's buffer after
the button press.

- Desktop writability is checked **before** recording anything (top priority) — a doomed recording
  should fail immediately, not after burning a full clip duration.
- Output folder uses `HH-MM` (not `HH:MM:SS`) because colons are not allowed in Windows paths.
- `MAX_SNAPSHOT_ATTEMPTS = 5`: a clip that fails the integrity check is moved to `not_considered/`
  and a fresh clip is cut from footage recorded after the rejection; after 5 failed attempts for one
  clip index the whole run is marked `failed`.

---

## rtsp/piv/defaults.py

Constants carried over "exact from `piv_runner_v3.py`" — i.e. deliberately kept identical to the
predecessor pipeline's tuning rather than re-derived: `PIV_CORR_MIN = 0.15`, `PIV_S2N_MIN = 1.15`,
`RESOLUTION = 0.05` m/px, `PIV_WINDOW_SIZE = 10`, `PIV_OVERLAP = 5`.

---

## rtsp/piv/geometry.py

`normalize_aoi_corners`: canonicalises 4 AOI corners into a consistent winding order (angle-sort
around the centroid → roll so the point with minimum `x+y` is first → flip to clockwise if needed)
regardless of the order corners were originally clicked in. `sanitize_dist_coeffs` zero-pads or
truncates any distortion-coefficient input to exactly 5 values for OpenCV. Both are pure/stateless;
their exact corner-ordering behaviour is pinned by `tests/unit/test_geometry.py` as "a
behaviour-preserving pin, not a spec for 'correct' geometry" — i.e. the ordering is whatever the
algorithm produces, not independently justified.

---

## rtsp/piv/flow_direction.py

Estimates the dominant flow direction automatically from the PIV velocity field — no manual
upstream/downstream marking required.

- `compute_flow_direction_auto`: uses **magnitude-weighted PCA** on the `(v_x, v_y)` cloud — the
  principal eigenvector of the weighted covariance is the dominant flow axis. The axis is 180°
  ambiguous by construction; the sign (upstream vs downstream) is resolved separately using the
  weighted **net** vector. When a per-cell correlation field is supplied, cells are additionally
  weighted by correlation so noisy vectors contribute less.
- `coherence` return value is in `[0.5, 1.0]`: the fraction of variance along the principal axis.
  Near 1.0 = sharply defined direction; near 0.5 = the field has no clear flow axis. Coherence
  `>= 0.7` is logged as "well-defined", otherwise "weak — interpret v_along with caution".
- `project_velocities_along_flow`: decomposes each cell's vector into along-flow (`v_along`) and
  cross-flow (`v_cross`) components against the estimated unit vector.

---

## rtsp/piv/water_mask.py

- `restrict_grid_to_water` (P₁): masks out PIV grid cells outside the water area, using the first
  orthorectified frame's non-NaN mask (NaN = outside the AOI after projection) resized to PIV grid
  resolution with nearest-neighbour interpolation. Purpose: "prevents fake near-zero velocities
  from contaminating the average" — land/vegetation cells would otherwise pull the mean toward
  zero. It reads the first frame as `frames_proj[0].values`, never `frames_proj.values[0]`:
  `frames_proj` is a lazy dask-backed array, and `.values` on the whole array decodes and
  orthorectifies **every** frame of the clip just to keep one. On the Rishikesh Day 2 clip
  (2592×1944, 101 frames) that hidden recompute cost ~6 s on a 16-thread i5-12500H and far more
  on 4 slow cores; the first frame is identical either way.
- `compute_sa_from_spots` (P₂, quasi-automated mode only): computes the PIV searching-area size
  from manually spotted particle displacements. Paper formula: `SA_downstream = 2 ×
  max_streamwise_displacement`, `SA_spanwise = 2 × max_spanwise_displacement`, `SA_upstream = 1`
  pixel (always, per paper). Falls back to `{40, 1, 20}` px if no spots are provided.

---

## rtsp/piv/discharge.py

`compute_discharge`: velocity-area method per **ISO 748:2021**, as used in Bodart 2024.

- For each transect point: find the nearest PIV grid cell, take `sqrt(vx²+vy²)` (or the
  caller-supplied along-flow speed grid, preferred when available since it's directionally
  correct), depth-averaged velocity = `alpha × surface_speed`.
- **Mid-section method**: `Q = Σ v_depth[i] × depth[i] × width_segment[i]`, where each point's
  width segment is the average of its left and right half-widths to its transect neighbours.
- Missing (NaN) interior transect points are linearly interpolated from neighbouring valid points;
  **both endpoints are forced to `v = 0`** — the standard zero-velocity-at-bank assumption.
- Requires at least 2 transect points and at least 2 valid (non-NaN) PIV cells along the transect,
  else discharge is skipped (empty dict returned) rather than raising.

---

## rtsp/piv/filters.py

`quality_filter_piv`: v2-style `corr`/`s2n` threshold mask — used only as a **fallback** when
pyorc's own `velocimetry` mask accessor is unavailable (`pipeline.py` prefers pyorc's own mask
chain when present).

`filter_velocity_field`: safety-net time-averaged-cell filter (thresholds are the "relaxed v3
thresholds" — deliberately looser than an earlier stricter version). Rejects, in order: exact-zero
cells, noise (`speed < 0.001` and not already zero/NaN), and spikes (`speed > 5.0 × median` of the
surviving valid cells, only evaluated when that median is `> 0.001`).

`apply_spatial_coherence_filter` (F₀ — Westerweel & Scarano 2005 median test, applied **per
timestep**, before time-averaging): for each vector, compare it to the median of its 8 neighbours;
normalize the residual by the neighbours' own residual-median (`+ epsilon` to avoid divide-by-zero);
flag as outlier when the normalized residual exceeds `residual_threshold` (default `2.0`). The
`_median_test_2d_fast` implementation deliberately replaced an earlier "pure-Python triple nested
loop" (O(rows×cols×9) per timestep) with `scipy.ndimage.generic_filter`, on the belief that it
"runs fully in C". It does not when the filter function is a Python callable: `generic_filter`
calls back into Python once per cell, so the median test cost ~780k Python calls per run (two
filters × two velocity components × every cell × every timestep) — 10.7 s of a 34.5 s run on the
Rishikesh Day 2 clip, single-threaded. It now builds every cell's 3×3 neighbourhood at once with
`sliding_window_view` over an edge-padded field (`np.pad(..., mode="edge")` is what
`generic_filter`'s `mode="nearest"` did) and takes the medians with vectorised `np.median`.
Same arithmetic, same outliers: `test_spatial_coherence_matches_scipy_generic_filter_reference`
pins it against the old `generic_filter` implementation. Note the neighbourhood is the full 3×3
block **including the centre vector** (9 values), as it always was in code — not the "8
neighbours" of the textbook median test described above.

`_compute_adaptive_quality_thresholds`: derives `corr_min`/`s2n_min` from the **actual PIV output
distribution** for this run rather than using fixed constants — "fixed thresholds ... may be too
tight or too loose for a specific site." Uses the `(1 − keep_fraction)` percentile (default
`keep_fraction = 0.85` → 15th-percentile cutoff, i.e. drop the bottom 15% of cells) as the
rejection threshold, clamped to `corr_min ∈ [0.05, 0.60]`, `s2n_min ∈ [1.05, 2.00]`. Falls back to
the module defaults (`PIV_CORR_MIN`, `PIV_S2N_MIN`) when fewer than 10 valid cells are available.

---

## rtsp/piv/auto_params.py

`compute_auto_resolution` (P₀): `r_ortho = sqrt(A_m / A_pixel)` — real-world convex-hull area of
the GCP destination points divided by pixel convex-hull area of the GCP source points, i.e. metres
per pixel implied by GCP density. Clamped to `[0.01, 0.5]` m/px; falls back to the default
`RESOLUTION` (0.05) on any failure (degenerate hull, etc.).

- **[A4/A11 investigation finding, now fixed]**: with 3-D GCP world points (what the UI always
  sends), `dst[:, :2]` was a non-contiguous array, `cv2.convexHull` raised, and the bare `except`
  silently returned the 0.05 m/px fallback — so P₀ never actually ran in production. Fixed with
  `np.ascontiguousarray` on the 2-D slice. On the Kunah fixture P₀ now gives 0.01 m/px (the clip
  floor) instead of the 0.05 fallback. Pinned by `rtsp/tests/unit/test_auto_params.py`.
- **Known limitation**: `compute_auto_framestep`'s base PIV run uses a fixed `test_ia = 40` px test
  window; if the ortho image is smaller than that (a very fine P₀ resolution on a small AOI), P₃
  fails and silently falls back to `max_framestep` (≈1 s temporal gap) — this is exactly what
  happened on the Kunah fixture before the P₀ fix above landed.

`compute_auto_framestep` (P₃ — Bodart 2024 §3.1, "faithfully reproduced"): iteratively finds the
smallest framestep where enough PIV cells show sufficient pixel displacement.

- Two distinct thresholds per the paper: `spurious_threshold_px = 0.75` px pre-filters out
  near-zero spurious vectors entirely before the target check; `min_displacement_px = 3.0` px is
  the actual target. `target_fraction = 0.50` (median of *surviving* cells > 3 px) — deliberately
  **relaxed** from Bodart's stricter 0.75-fraction/first-quartile rule, because "a field with
  normal spatial speed variation almost never meets" the strict rule, which would make the search
  always fall through to `max_framestep` instead of converging.
- `max_framestep` auto-computed as `max(30, round(fps))` when not given: allows up to ~1 s of
  temporal lag at any frame rate — needed for slow flows (worked example: 0.3 m/s at 60 fps needs
  framestep ≈ 36 to reach 3 px displacement at 0.05 m/px).
- **Performance optimization**: PIV is run **once** at framestep=1 (not once per candidate
  framestep, which would be O(max_framestep²) in frames processed) — velocity from pyorc is in m/s,
  independent of framestep, so `disp_px(fs) = speed_ms / resolution × fs / fps` scales linearly;
  displacement at every other candidate framestep is derived by scaling the fs=1 result rather than
  re-running PIV.
- `fps_override` (passed from `pipeline.py` only when `CAP_PROP_FPS` was out of range and forced to
  25.0) is threaded through so the P₃ search and pyorc's own time axis agree on fps.

`compute_auto_piv_params`: auto-sizes the PIV interrogation window.
- With a P₃ speed estimate: **1/4-rule** — `window >= 4 × displacement_px`, rounded up to the next
  power of 2, clamped to `[16, 128]` px (so the tracked particle stays inside the window).
- Without a speed estimate (fallback): `target_ia_metres (0.3 m) / resolution`, clamped to
  `[8, 64]` px.
- Overlap is always 50% of the window size in both cases.
- `corr_min`/`s2n_min` are **not** set here — computed adaptively from the real PIV output
  afterwards (see `filters.py`).

---

### `_print_computed_params` output encoding

- The summary table uses box-drawing characters. When stdout cannot encode them (a Windows service
  log on cp1252, or any redirected stdout), the print falls back to ASCII instead of raising
  `UnicodeEncodeError` after the numbers already exist, which used to lose the whole batch. Same
  fix as `print_modbus_registers`. Pinned by
  `test_computed_params_summary_survives_a_stdout_that_cannot_encode_unicode`.

## rtsp/piv/pipeline.py

`run_pipeline` — Assisted / Quasi-Automated LSPIV per **Bodart, J. et al. (2024), "A framework for
quasi-automated large-scale particle image velocimetry (LSPIV) discharge measurements," Water
Resources Research**, https://doi.org/10.1029/2023WR036198. Same `run_pipeline()` signature as the
predecessor `piv_runner_v3.py` (drop-in replacement contract).

- Three workflow modes (`config["lspiv_workflow"]`, default `"quasi_automated"` so omitting the key
  never silently degrades to manual): `"manual"` (identical to v3, no auto tools), `"assisted"`
  (P₀ auto resolution, P₁ water-only grid, P₃ auto framestep, F₀ spatial coherence, F₅
  time-median), `"quasi_automated"` (all of the above **plus** P₂ SA-from-spots).
  `quasi_automated` is **always** fully automated even if the config is internally inconsistent
  (`is_auto = is_quasi or workflow == "assisted"`).
- Water height: `water_height_method = "staff_gauge"` path calls an optional
  `staff_gauge_reader.staff_gauge_estimator.StaffGaugeEstimator`; if its confidence is
  `< 0.4`, it falls back to the config's manual `h_a` if present, else raises. If the
  `staff_gauge_reader` package itself can't be imported, same fallback-or-raise logic applies. This
  keeps staff-gauge auto-detection strictly optional infrastructure.
- GCP mode: 3D calibration needs `>= 6` pairs in pyorc; with 3D destination points but fewer than 6
  pairs, the pipeline auto-downgrades to 2D rather than failing.
- `_prelim_window`/`CameraConfig(window_size=...)` is **ortho-grid metadata only**, refined later —
  it is *not* the actual PIV window; the real PIV window comes from the explicit `window_size=`
  argument to `get_piv()`. Do not conflate the two (also called out in WALKTHROUGH.md).
- Frame-budget guard: warns (does not fail) when the achievable frame-pair count at the chosen
  framestep is `< 25`, since "time aggregate may be noisy" below that.
- The "angle" pyorc mask (directional filtering) is deliberately **skipped** in the pre-aggregation
  mask chain, because the flow direction is only known **after** aggregation (it's estimated from
  the aggregated field itself, not before).
- **F₅ time aggregation**: median for `assisted`/`quasi_automated` ("robust to outliers"), mean for
  `manual` (matches v3 exactly).
- **Final surface speed = "signed-magnitude along flow"**: for every frame, take the vector
  *magnitude* and give it the *sign* of its along-flow-direction dot product, then aggregate that
  scalar over time (median or mean per F₅). Rationale: at low displacement, frame-to-frame angular
  scatter is mostly PIV correlation noise, so a noise-jittered vector should still contribute its
  full speed (stays positive); only a genuine >90° reversal (a real back-eddy) flips negative and
  correctly subtracts. This avoids the directional-cancellation under-estimate that plain
  `|time-mean vector|` magnitude produces — the vector-magnitude value is kept only as a reference
  (`vector_mean_speed`/`vector_median_speed`), explicitly noted in logs as "under-reads when
  noisy".
- `print_modbus_registers(...)` (import from `modbus_publisher`) is called unconditionally at the
  end of every run — this is the print-only SCADA-format snapshot, not a live server (see
  `modbus_publisher.py`).

### Fixes ported from the run-to-run inconsistency investigation (`docs/INCONSISTENCY_FINDINGS.md`)

- **[A1] `lens_position` is passed INTO `pyorc.CameraConfig(...)`**, not only set afterwards via
  `set_lens_position()`. pyorc runs its focal-length calibration inside `CameraConfig.__init__`;
  a later `set_lens_position()` call only assigns an attribute the calibration never reads. Without
  the camera position as a constraint, the focal-length fit saw only coplanar GCPs and landed
  arbitrarily. `set_lens_position()` is still called afterwards for parity/plotting helpers, but the
  constrained fit already happened inside `__init__`.
- **[A1]** The `CameraConfig` build is wrapped in `_seeded_numpy_rng(INTRINSICS_RNG_SEED)`
  (`piv/defaults.py`, seed `0`): pyorc's focal-length fit is `scipy.differential_evolution` called
  with no seed, so it draws from numpy's **global** `RandomState`. The context manager seeds that
  global state for the build and restores the previous state afterwards, even on exception, so `fx`
  becomes a pure function of the config instead of whatever the caller's RNG state happened to be.
  Pinned by `rtsp/tests/unit/test_intrinsics_determinism.py` (real pyorc, no video needed).
- **[A3]** `resolve_h_ref(config, h_a)`: precedence is top-level `config["h_ref"]` > nested
  `config["gcps"]["h_ref"]` (what both UIs write, see `static/js/shared/config.js`) > `h_a`. pyorc
  places the water plane at `z_0 + (h_a - h_ref)`; before this fix the nested key was never read, so
  a sensor-updated `h_a` never moved the plane. Pinned by `test_pipeline_config.py`.
- **[A2]** Stabilization is off unless `config["use_stabilization"]` is `true`. pyorc's `stabilize`
  polygon marks everything **outside** it as rigid land for feature tracking, and the app passes the
  AOI (a rectangle inside the river) as that polygon — so with stabilization on, open water outside
  the AOI gets tracked as "stable" ground. A WARNING is logged when a caller enables it anyway.
  Both `app_stream.py` and `static_mode.py` `setdefault("use_stabilization", False)`, so the two
  modes agree by default.
- **fps sanitising**: `cv2.CAP_PROP_FPS` outside `1..240` is treated as unreliable — forced to
  `25.0` with a WARNING — and that forced value is then passed both to `pyorc.Video(fps=...)` and
  into P₃'s `compute_auto_framestep(..., fps_override=...)`, so the auto-framestep search and
  pyorc's own time axis agree on what fps means. When the file's reported fps is sane, nothing is
  forced and pyorc reads its own time coordinate as usual.
- **pyorc import guard**: at import time, if the installed `pyorc` package has no `CameraConfig`
  attribute, it's the wrong PyPI package (Apache ORC, not pyOpenRiverCam) — raises immediately with
  the install fix (`pip uninstall pyorc && pip install pyopenrivercam`) instead of failing later with
  a confusing `AttributeError`.
- `visualize()` failures are caught and logged as a WARNING rather than losing an already-computed
  batch; `result_image_path`/`camera_overlay_path` in the returned dict are `None` when the
  corresponding file wasn't written, rather than a stale/missing path.
- If no velocity vector survives filtering (`mean_surface` is NaN), the pipeline still writes the
  per-run debug JSON before raising a clear `RuntimeError` ("No valid velocity vectors survived
  filtering…") — this replaces the old obscure `ValueError: cannot convert float NaN to integer`
  that used to surface from the Modbus register conversion further downstream.

---

## rtsp/piv/diagnostics.py

Log-only diagnostics gathered around each pipeline run — **never changes the numbers**, purely
observability added by the run-to-run inconsistency investigation
(`docs/INCONSISTENCY_FINDINGS.md`).

- `env_versions`/`config_sha1`: Python/numpy/cv2/pyorc(/scipy) versions and a sha1 of the run's
  config — the same config hash across two runs means the same inputs reached the pipeline, which
  narrows "why did the number change" to code or RNG rather than a silently different config.
- `rng_fingerprint`: a sha1 of numpy's global `RandomState` right before the `CameraConfig` build,
  logged alongside a note that the build itself runs under the fixed `INTRINSICS_RNG_SEED`, so this
  fingerprint is informational, not a source of variance any more (see [A1] in `pipeline.py`).
- `log_camera_model`: solved camera intrinsics (fx/fy/cx/cy, distortion coeffs); solved-vs-entered
  camera position with a WARNING when they differ by `> 0.5` m; per-GCP reprojection error with a
  WARNING when any point is `> 10` px off; the solved water plane `z_a`. Per **[A11]**, with exactly
  4 GCPs pyorc uses `cv2.SOLVEPNP_P3P`, which fits 3 points exactly and dumps all residual error onto
  the 4th — a 5th GCP lets pyorc switch to iterative least squares and spread the residual instead.
- `log_time_axis`: frame-count/span/dt min-median-max for the video's time coordinate, and a count of
  gaps `> 1.5×` the median dt — surfaces dropped-frame gaps in the recorded file without changing how
  pyorc uses the (correct, per-pair) dt.
- `log_piv_stats`: PIV validity stats (valid fraction, cells valid in all pairs / in `< half` /
  in none, corr/s2n percentiles) — called once on the raw PIV output and once after masking, so a
  log diff shows exactly what the mask chain removed.
- `write_debug_json`: writes `<video stem>_debug.json` next to the result PNG in the run's output
  directory, and its resolved path is returned from `run_pipeline` as `debug_json_path`.

---

## rtsp/static/js/shared/config.js

`buildStreamConfig`: assembles the PIV config JSON the backend consumes, converting all user input
from inches to metres (`_inToM`, `× 0.0254`) and offsetting every GCP destination point so the
chosen origin GCP becomes `(0, 0, 0)`.

### Known issues (PIV-CONSISTENCY)

- **[A3, fixed]** `z_0`/`h_ref`/`h_a` semantics: `z_0` = water elevation when the GCPs were
  surveyed; `h_ref` = gauge reading at that survey time; `h_a` = gauge reading for *this* video.
  This file writes `h_ref` nested inside `gcps` (not at the top level); the backend
  (`rtsp/piv/pipeline.py`'s `resolve_h_ref`) now reads top-level `h_ref` first, then falls back to
  this nested `gcps.h_ref`, then to `h_a` — so the value this file sends is read correctly.

---

## rtsp/static/js/shared/state.js

Single shared mutable-state object (`S`) used across every ES module. Under native ES modules, a
plain `import { x }` binding is read-only for the importer, so all cross-module reads/writes go
through properties of this one object instead of individual top-level `let`s.

---

## rtsp/static/js/static_mode/main.js, upload.js, preview.js, results.js

Static-mode page composition, ported from the original single-file `index_static.html`. There is no
`pipeline.js` here — pipeline upload was removed from both frontend and backend; the Pipeline bar
shows a fixed `quasi-v2 (Bodart 2024)` tag.

- The entire live-dashboard JS (charts, feed, badges, status polling, save-bar, RTSP probe/preview
  machinery, session-end overlay, warning banner, step-2 raw recording, `patchDuration`,
  `stopStream`) and a top-level `#rtspUrl` keydown listener that used to throw at load are
  deliberately **excluded** from static mode — none of it is reachable from any static-page inline
  handler or the init/`DOMContentLoaded` code.
- `results.js` `startStream` (static): does **one run** of quasi-v2 on the uploaded video and
  creates a single result card. `escapeHtml` lives here too, used only by `createResultCard`.
- Static mode starts directly at the video-upload step (`showStep(2)`) — there is no RTSP
  mode-select step in this flow.

---

## rtsp/static/js/shared/sensor.js

- **The sensor-fault banner** (`pollSensorFault`) polls `/api/box/state` every 10 s and shows
  `#sensorFaultBanner` ("Height sensor is not working. Using the last good reading.") while
  `sensorFault` is true. It runs only where the banner element exists (the stream page), so the
  static-mode page, which shares this file, is unaffected.
- **The sensor toggle starts in the saved state.** On load the page reads `/api/sensor/config`; when it
  has `_enabled: true` the toggle is switched on and its panel opened. Without this the toggle always
  loaded off, and a local Start after a page reload saved `_enabled: false`, turning the box's
  30-minute reader off for good. This applies only on the stream page, recognised by its `#rtspUrl`
  camera-address field; the static-mode page (same shared file, no `#rtspUrl`) keeps its toggle off
  until the user turns it on, so a static run reads the sensor only when asked.

## rtsp/static/js/stream/camera_settings.js

Camera ONVIF settings panel, shown after a successful RTSP probe.

- Writes (apply recommended settings / sync clock) only happen after a `window.confirm()` that
  states exactly which fields will change — no silent camera writes.
- If the camera doesn't answer ONVIF at all, only a muted "unavailable" line is shown; the rest of
  the wizard is never blocked by a missing ONVIF response.

## rtsp/static/js/stream/recorder_status.js

Polls `/api/stream/recorder_status` every 3 s to render the always-on recorder's health in the
page header. `RECORDER_STALL_AGE_S = 20` / `RECORDER_FIRST_PIECE_GRACE_S = 30`: before the very
first piece has ever arrived, the "stalled" warning is suppressed for 30 s (grace period) rather
than immediately firing; after at least one piece has arrived, staleness is judged by the newest
piece's age exceeding 20 s. The RTSP URL in the response is deliberately never displayed (avoids
leaking camera credentials into the UI even though the server already masks the password).

---

## rtsp/static/assets/colors_and_type.css

Design-system token file. Palette philosophy stated in the file's own opening banner: "Instrument-
grade authority, inspired by water" — neutrals are warm/sand-tinted, "never cold grey"; the brand
water palette is "named like hydrology strata: shallow → deep." The `--flow-*` scale is
specifically for heatmaps ("Velocity / data scale ... Cool → warm, reads as flow speed").

---

## rtsp/templates/index_static.html, index_stream.html

Both pages retired a former "step 5" — its sensor configuration UI was merged into step 4b, so the
step numbering intentionally has a gap (`step5 retired`) rather than being renumbered.

---

## Application/run_app.bat, Application/run_app.sh

Both scripts `cd` to the repo root first (`cd /d "%~dp0.."` / `cd "$(dirname "$0")/.."`) because
they live inside `Application/` but need to run `pip install -r requirements.txt` from the repo
root and then `cd rtsp && python app_stream.py` — the relative path assumption depends on the
script's own location, not the caller's working directory.

---

## pytest.ini

`golden` marker is excluded by default (`addopts = -m "not golden"`) — it is a "slow
numeric-stability test running the real pyorc pipeline on the Kunah fixture video," opt-in via
`pytest -m golden`.

---

## .gitignore

- `rtsp/static/*` is ignored wholesale, with `!rtsp/static/css/` and `!rtsp/static/js/`
  re-included — `rtsp/static` mixes generated output (`results/`) with tracked frontend source
  (`css/`, `js/`), so the blanket ignore plus explicit un-ignores is intentional, not an oversight.
- `rtsp/recordings/` (recorder buffer, queued clips, manual recordings) is ignored — all generated
  video, never committed.

---

## .github/workflows/tests.yml

- `push` runs only on `master` (post-merge check); PR branches run once via the `pull_request`
  trigger — avoids double-running the same commit on every push to an open PR branch.
- `opencv-python` (non-headless) needs `libgl1`/`libglib2.0-0` installed on a bare Ubuntu runner —
  without them, the import fails at collection time, not at first use.
- The golden test tier is excluded by `pytest.ini`'s default `-m "not golden"`, and additionally
  self-skips without the Kunah fixture video (which is intentionally not in git) — CI never
  attempts to run it even by accident.

---

## rtsp/tests/conftest.py

- `RTSP_DIR` is inserted onto `sys.path` so `import app_stream`, `import piv`, `import streaming`
  work when pytest is invoked from the repo root rather than from inside `rtsp/`.
- The `client` fixture deliberately does **not** enable Flask `TESTING` mode, so unhandled
  exceptions surface as HTTP 500 exactly as in production — several tests pin that exact behaviour
  (see `rtsp/tests/api/` known-bug tests below).
- `clean_state` resets `session`, `_snapshot_rec` and `static_mode.jobs` to their fresh-process
  shapes **before and after** each test — specifically to `deepcopy(_SESSION_DEFAULTS)` with *no
  extra keys*, matching what a truly fresh interpreter looks like (e.g. `is_recording` does not
  exist yet, matching the FOLLOWUPS #1 bug precondition).
- `isolate_sensor_settings` (autouse) points `SENSOR_CONFIG_PATH` (in `streaming.config` and the copy
  `app_stream` imported) at a temporary file and clears the sensor reader's latest reading, so no
  test writes the git-tracked `rtsp/sensor_config.json`, reads a real Modbus sensor, or inherits a
  reading from another test.

---

## rtsp/tests/api/ (test_camera_routes.py, test_recorder_routes.py, test_routes.py, test_static_routes.py)

API contract tests — every test **pins** current route behaviour (status codes, JSON shape, the
session state machine) with all hardware/worker threads faked out; no source file is ever modified
by a test, and known bugs are pinned, not fixed, with a comment pointing at `FOLLOWUPS.md`.

- Monkeypatching happens in the `app_stream`/`static_mode` module namespace (not the original
  defining module) because those files use `from ... import X`, which imports the *name* into
  their own namespace — route bodies resolve it as `app_stream.X`, so patching has to target that.
- `test_stop_before_manual_recording_500s_KNOWN_BUG_FOLLOWUP_1`: deliberately reaches the branch
  where `session["is_recording"]` is read before that key has ever been created, reproducing
  FOLLOWUPS #1's `KeyError` → HTTP 500. Explicitly must be updated when that followup is fixed.
- `test_write_*` tests confirm `/api/camera/settings/apply` and `/api/camera/clock/sync` both
  refuse any write unless the JSON body has `"confirm": true` exactly (boolean `True`, not
  `"true"`/`1`) — a deliberate anti-accidental-write gate at the validation layer.
- Static-mode's fake pipeline/tests redirect `RESULTS_ROOT` to a `tmp_path` so real uploads/results
  are never touched or polluted by test runs.
- `test_gcp_apply_camera_live_and_stop_race.py::test_a_stop_between_the_status_read_and_the_state_write_keeps_the_box_stopped`
  presses Stop from inside the apply (wrapping `_install_gcp_reference`) on a second thread with its
  own test client: Flask's test client cannot run a request inside another on the same thread
  ("Popped wrong request context"). It fails on the code before the fix (the apply answered 200).

## rtsp/tests/unit/test_processor_sensor_and_timeout.py

Runs the real `_processor_thread` on a short list of fake clips (integrity, fitness, cleanup and
`run_pipeline` replaced), stopping when the list is empty. The timeout test sets
`PIPELINE_TIMEOUT_MINIMUM_SECONDS` to 0 and a 0.02 s clip length, so the limit is 0.1 s; the hanging
fake pipeline thread ends by itself 2 s later.

---

## rtsp/tests/component/ (test_clip_cutter.py, test_clip_integrity.py, test_recorder.py)

- `test_clip_cutter.py` builds fake recorder runs with real ffmpeg (`testsrc` lavfi source,
  `-bf 0` to match the camera's no-B-frames profile), then renames pieces into the recorder's
  wall-clock naming scheme — verifies the join produces the exact expected frame count and a
  max-gap equal to one frame interval.
- `test_recorder.py`'s watchdog test stands a **real subprocess** in for ffmpeg (a Python process
  that writes nothing and exits on stdin `"q"`, mirroring ffmpeg's own graceful-quit protocol) to
  verify the stall-restart loop end-to-end without needing a camera. A regression test specifically
  covers `start_recording` no longer deleting the orphan's PID file before checking it (which used
  to let a crashed app's ffmpeg survive and give the camera two connections).

---

## rtsp/tests/unit/ (test_camera_onvif.py, test_clip_fitness.py, test_filters.py, test_geometry.py, test_modbus.py, test_session.py, test_static_mode.py)

- `test_static_mode.py`'s **absolute rule**: never call the real PIV pipeline — every runner used
  in these tests is either a fake callable passed via `runner_func`, or a tiny throwaway `.py`
  script written to `tmp_path`, never the real pipeline module.
- `test_filters.py` pins `filter_velocity_field`'s actual thresholds: noise `< 0.001` (strict),
  spike `> 5×` median (strict), spike removal disabled entirely when the valid-cell median is
  `<= 0.001`.
- `test_geometry.py` explicitly frames itself as pinning *whatever the algorithm produces*, not an
  independently-derived "correct" geometry spec.
- `test_modbus.py` pins the `None`-vs-absent-key `TypeError` and the hardcoded `STATUS_DONE` — both
  cross-referenced to `modbus_publisher.py`'s Known issues above.

---

## rtsp/tests/golden/ (generate_expected.py, test_pipeline_golden.py)

Tier-4 "golden" numeric-stability test: runs the real pipeline on a real field video (`Kunah_1.mp4`,
187 MB, deliberately not committed — resolved via `$PRAVAH_GOLDEN_VIDEO` or
`~/Desktop/Kunah_1.mp4`) against a frozen `expected.json` snapshot, to catch "I accidentally changed
the numbers."

- Determinism: stabilization uses RANSAC (randomly seeded) and can swing summary speeds by ~20%
  run-to-run — the golden test forces `use_stabilization=False` (matching stream mode's own
  production default for a fixed-mount camera) and seeds both `cv2.setRNGSeed(0)` and
  `np.random.seed(0)` belt-and-braces.
- `generate_expected.py` must only ever be run "on code you know produces correct numbers (e.g.
  right after a manually-validated release)" — it overwrites the frozen snapshot other tests
  compare against.

---

## agent/pravah_agent/iot/aws_iot_mqtt_client.py

The box's MQTT 5 connection to AWS IoT Core, on `paho-mqtt` 2.1. It follows the same rules as
`pravah-platform`'s `com.pravah.platform.iot.AwsIotMqttClient`, so both ends of the contract
behave alike; keep the two in step when either changes.

- **Python and `paho-mqtt`, not Java or AWS's SDK.** The box is short of CPU and memory, and it
  already runs Python for LSPIV. A JVM idled at roughly 150–200 MB and spent seconds of full CPU on
  every start; this process is a small fraction of that and starts in under a second. `paho-mqtt`
  is pure Python with no native code, where AWS's `awsiotsdk` brings in the large `awscrt`
  library.
- **Mutual TLS from the two PEM files** (`run_forever`, `tls_set`). The server certificate is
  checked against the system's CA store, which on Ubuntu includes Amazon Root CA 1. Port 8883.
- **paho retries on its own.** `connect_async` plus `loop_forever(retry_first_connection=True)`
  keeps trying with backoff from 1 to 120 seconds, so a box that boots without network connects
  when the network arrives.
- **Clean start, set explicitly** (`clean_start=True`). The next point depends on it.
- **Resubscribe on every connection** (`_handle_connect`). With a clean start the broker forgets
  subscriptions when the connection drops. Subscribing only once would leave a box that
  reconnected after a network blip deaf to pings, and it would look offline. A connection IoT Core
  refuses (CONNACK reason code from `0x80` up) is logged and sends no subscription.
- **Nothing queued while disconnected.** `publish_message` fails at once when not connected, and a
  disconnect fails every publish IoT Core had not yet acknowledged (`_handle_disconnect`). paho
  itself may still resend such a message after reconnecting, and has no public way to drop it. For
  a ping reply that is harmless: the platform ignores a reply whose `requestId` it is no longer
  waiting for. Its late acknowledgement is discarded (`_abandoned_publish_ids`) rather than
  settling an unrelated publish that later reuses the message ID.
- **The publish future reports IoT Core's answer** (`_settle_publish_result`). MQTT 5 reason codes
  from `0x80` up are refusals (e.g. `Not authorized` when the policy denies the topic). Acceptance
  is IoT Core's word only: it says nothing about whether the platform received the message.
- **An acknowledgement can arrive before `publish` returns** (`_early_publish_results`). paho calls
  `on_publish` from its network thread while holding its own lock, so `publish_message` cannot hold
  a lock across `publish` without risking a deadlock. Instead whichever side comes second settles
  the future. A ping reply is published from the network thread itself, where this cannot happen;
  later features that publish from other threads can.
- **A refused subscription is logged as an error** (`_handle_subscribe_result`), because it is the
  one failure that leaves a connected box silently deaf.
- **An exception in a handler does not stop the agent** (`suppress_exceptions = True`). paho logs
  it and keeps the connection, instead of ending `loop_forever`.
- **QoS 1.** Payloads are tiny, and a lost request or reply would read as a box being down.
- **Topic routing is paho's** (`message_callback_add`), with MQTT wildcard rules (`+` one level, `#`
  everything below).

## agent/pravah_agent/services/ping_reply_service.py

- **The reply carries camera, sensor and clock state when it is given the collaborators for them.**
  With a `LocalAppClient` it adds `cameraLive`, `previewAgeSeconds`, `sensorFault` and
  `sensorFaultSinceEpochSeconds` from `GET /api/box/state`; with a `ClockSyncMonitor` it adds
  `clockSynced` and `clockOffsetSeconds`. A local app that does not answer within 1 s gives `null` for
  the four app fields, so a hung app slows a ping by at most that second and never loses it. Without the
  collaborators the reply is the original three fields.
- **`requestId` is a string, echoed exactly as received.** The platform sends a UUID today, but the
  contract says "copied unchanged", and parsing it as a UUID would drop a reply over its format or
  change its case. A `requestId` that is missing, blank or not a string gets no reply.
- **`sentAt` is not read.** The box has no use for it, and reading it would let a malformed
  timestamp stop a reply.
- **Each reason for ignoring a request is logged separately** (`_read_ping_request`): not valid
  JSON, not a JSON object, or no `requestId`.
- **`boxTime` is UTC with millisecond precision** (`_format_box_time`), whatever time zone the box is
  set to.
- **"Answered ping" is logged only once IoT Core accepts the reply** (`_log_reply_outcome`). A
  refused or unsent reply logs a warning instead, so the log never claims an answer that did not
  leave the box.
- **Injected clock.** `current_time` defaults to the system clock; tests pass a fixed time.

## agent/pravah_agent/services/snapshot_upload_service.py

- **The picture goes over HTTPS, the request over MQTT.** A full camera frame (886 KB measured on
  the Rishikesh camera at 2592×1944) is far over IoT Core's 128 KB message limit, and chunking it
  would cap throughput near the per-connection limit. The upload is one POST to the platform with
  the request's one-time token. See the Snapshot section of `docs/MQTT_CONTRACT.md`.
- **The upload address is never read from the message.** The service builds it from
  `PRAVAH_PLATFORM_BASE_URL`, so a forged or replayed MQTT message cannot make the box send a
  camera picture to another host. The request carries only `requestId`, `uploadToken` and
  `maxWidth`.
- **The platform connection is opened while the picture is captured** (`_PendingConnection`). On
  cellular, DNS, TCP and TLS cost about 3 round trips, which is a large share of the 3-second
  budget; overlapping them with the capture hides most of it. A capture that fails closes the
  connection unused.
- **Work runs on its own small thread pool** (`MAX_CONCURRENT_SNAPSHOTS = 2`), never in paho's
  callback thread, so a slow capture or upload cannot stall the MQTT connection or a ping reply.
  The platform sends one request per station at a time, so two workers are plenty.
- **A failure is reported over MQTT** (`snapshot/reply`, status 503, 502 or 500) so the platform
  answers the user at once instead of waiting out the timeout. A 503 carries the app's `code`
  (`camera_not_live` or `frame_unreadable`) when the app sent one; the `reason` text is unchanged. A success sends no MQTT reply: the
  upload is the answer. A late upload the platform refuses (404) is reported the same way and is
  harmless.
- **The upload token is never logged.**
- **Disabled without `PRAVAH_PLATFORM_BASE_URL`.** The agent logs that snapshot requests are not
  answered and still answers pings. The setting is optional so a box installed before this feature
  keeps running after the code is updated.

## agent/pravah_agent/services/request_freshness.py

- **`describe_request_timing_problem`** is what the snapshot and GCP services call. It returns why a
  request is dropped, with the skew in seconds between `sentAt` and the box clock, so a box clock that is
  off is easy to spot in the log; `None` means process it.
- **A `sentAt` more than `MAX_REQUEST_AHEAD_SECONDS = 15` in the future is dropped too.** It can only come
  from a wrong clock, and accepting it let a box whose clock is behind take old requests as fresh.
  `request_is_stale` still answers only "older than 15 s"; a future request is not stale, it is invalid.
- **No readable `sentAt` is still processed**, as before.

## agent/pravah_agent/services/clock_sync_monitor.py

- **`current_clock_report_fields` serves pings and result reports and never runs a command.** A ping
  reply runs on paho's callback thread, which also handles `gcp/apply`, so a `chronyc` that hangs (5 s
  timeout each, two commands) there would stall all MQTT handling. The daemon thread started from
  `__main__` refreshes the cached status (`refresh_clock_status`) every `CLOCK_STATUS_REFRESH_SECONDS`
  (60); `current_clock_report_fields` only returns the cached value, under a lock held just for the
  assignment, so it cannot wait on a running check. Before the first check finishes both fields are
  `null`. `clockSynced` and `clockOffsetSeconds` are also `null` when the clock cannot be checked, and
  `clockOffsetSeconds` is `null` under `timedatectl` alone, which gives no offset. Positive means the box
  clock is fast. `test_a_hanging_clock_check_does_not_block_reporting_the_clock` pins this.
- **Reads the clock's sync state, never sets the clock.** chrony or systemd-timesyncd keeps the clock
  right (`deploy/iot/README.md`); the agent only reports when that stops working.
- **`chronyc tracking` first, then `timedatectl show -p NTPSynchronized`.** chrony gives the offset
  (`System time : N seconds fast|slow of NTP time`; fast is positive) and the sync state
  (`Leap status : Not synchronised` means unsynced). timedatectl gives only synced or not. A command
  that is missing, exits non-zero (for example `chronyc` with no `chronyd` running) or takes more than
  5 s counts as no answer, and the next one is tried.
- **Warnings:** not synced, or synced but more than `CLOCK_OFFSET_WARNING_SECONDS = 5` off. If neither
  tool answers, one warning for the life of the process, then nothing; the agent never fails over it.
- **Refreshed at start and every minute, logged at start and every hour** (`CLOCK_CHECK_INTERVAL_SECONDS`),
  on its own daemon thread, so a sync that quietly stops is logged within the hour while the cached
  value reported to the platform is at most a minute old.
- **`_check_clock_sync_forever` catches any exception from a check**, logs it with its traceback and
  carries on, so one surprising output cannot end the checks for the life of the agent.
- **Not sent to the platform.** Whether `clockOffsetSeconds`/`clockSynced` should go into `ping/reply`
  or the results is an open decision: `docs/PR5_FOLLOWUP_PROPOSALS.md`.

## agent/pravah_agent/services/gcp_apply_service.py

- **A pure relay.** It renames the request's fields to the local app's (`snapshotId` to
  `snapshot_id`, `gcps.pixels` to `gcp_pixels`, and so on) and hands them to
  `POST /api/stream/gcps/apply`. All validation lives in the app (`gcp_apply.py`), so there is one set
  of rules; a request with missing fields reaches the app and comes back as its 400.
- **The app's HTTP status becomes the reply's `status`** (200, 400, 404, 503), anything else is 500.
  A local app that is not running is 503, which the platform shows as "box cannot start".
- **The app's `code` goes into the reply as `code`** when it is on the fixed list; otherwise the
  reply has no `code`.
- **One worker.** Applies are serialised, so two requests cannot race to start processing.

## agent/pravah_agent/services/results_report_service.py

- **Each published report gets `clockSynced` and `clockOffsetSeconds` at publish time** (when given a
  `ClockSyncMonitor`), on a copy, so the app's outbox file is unchanged. A resent report carries the
  clock state at the resend, not at the measurement: the fields say whether the box clock can be trusted
  now, which is what the platform needs to judge `measuredAt` and notice a box whose sync has stopped.
- **At-least-once delivery.** The app keeps each result in its outbox until the platform's
  acknowledgement. The service polls the outbox every 5 s, publishes what is there, and publishes an
  unacknowledged result again after 60 s. A QoS 1 PUBACK only means IoT Core took the message, not
  that the platform stored it, so the acknowledgement is the only proof of delivery.
- **The platform must tolerate duplicates** (it keys on `resultId`). A duplicate is expected whenever
  an acknowledgement is lost or the app could not delete the result.
- **A refused publish (disconnected) is retried on the next poll** instead of waiting out the 60 s,
  so a result queued while offline goes out within about 5 s of the connection returning.
- **Polling, not a shared directory.** The agent and the app are separate processes, and reading the
  outbox over the app's HTTP API means the agent needs no path or file permissions.
- **The acknowledgement handler does not call the app on paho's thread**: it uses a one-worker pool,
  so a hung app cannot stall the MQTT connection.
- **IoT policy first.** The box must be allowed to subscribe to `gcp/apply` and `results/ack` before
  this agent version runs, or IoT Core refuses those subscriptions. Update the `pravah-box` policy in
  AWS, then deploy.

## agent/pravah_agent/web_clients/local_app_client.py

- **`read_box_state` reads `GET /api/box/state` with a 1 s timeout** and returns `None` on any failure
  or non-200 answer. A field of the wrong type becomes `null` rather than being passed on.
- **Talks to the LSPIV app on `127.0.0.1:5002`** (`POST /api/stream/snapshot/capture`), so the agent
  does no image work and needs no OpenCV. 503 from the app means the camera has no recent frame.
- **Rejection codes are read from the app's JSON body and passed on only if they are in
  `KNOWN_REJECTION_CODES`**, so the reply never carries a code outside the contract's list.
- **`capture_snapshot` gives `frame_unreadable` its own reason**, "the box could not read the camera's
  latest frame"; every other 503 keeps "the camera has no recent frame".
- **`apply_gcps` never raises**: an unreachable app is reported as a 503 outcome, because the platform
  is waiting for a reply and must always get one. The two results calls do raise `LocalAppError`,
  because their caller is a polling loop that retries anyway.

## agent/pravah_agent/web_clients/platform_snapshot_uploader.py

- **Plain `http.client`**, so the agent keeps its single dependency. `https` addresses are verified
  against the system's certificate authorities. `open_connection` is separate from
  `upload_snapshot` so the connection can be opened early.

## agent/pravah_agent/config/settings_loader.py

- **`PRAVAH_PLATFORM_BASE_URL` is optional** and must start with `https://` or `http://` (a trailing
  slash is dropped). It is checked at startup so a typo is not found when a user clicks.
- **The four IoT settings are required at startup**, and a missing or blank one names its environment
  variable. `__main__` logs it and exits with status 1.
- **`PRAVAH_BOX_ID` must be a valid IoT thing name** (1–128 of `a-zA-Z0-9:_-`). It is the MQTT client
  ID and part of every topic, so a `+`, `#` or `/` would change what the box subscribes to. The IoT
  policy would refuse it anyway; failing at startup says why.

## agent/tests/test_aws_iot_mqtt_client.py

Exercises the production client without a broker: paho's `is_connected`, `publish` and `subscribe`
are replaced on the real paho client, and the connection callbacks are called directly.
`test_a_received_message_reaches_the_handler_for_its_topic_only` calls paho's private
`_handle_on_message`, because it is the only way to check the handler wiring without a broker. If
a paho upgrade renames it, the test fails loudly rather than passing wrongly.

## deploy/pravah-agent.service

- **Its own process, its own virtualenv** (`/opt/pravah/agent/.venv`). A crash, hang or broken
  dependency upgrade in LSPIV cannot take the agent with it, and it starts on boot on its own.
- **`OOMScoreAdjust=-500`:** when memory runs out, Linux kills the LSPIV process before the agent,
  so the box stays reachable and can report what happened.
- **Hardening:** `NoNewPrivileges`, `ProtectSystem=full` (read-only `/usr`, `/boot`, `/etc`),
  `ProtectHome`, `PrivateTmp`. Not `ProtectSystem=strict` yet: later agent features will write
  state to disk, and `strict` would need each path listed.
- **Memory is not capped.** Measure it on the box first (`systemctl status pravah-agent`,
  `Memory:`) before setting `MemoryMax`.
