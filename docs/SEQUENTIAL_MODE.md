# Sequential mode (`rtsp_sequential/`)

A set of files laid over `rtsp/` that changes how the stream app records and stores things, for a box PC that must do nothing
but run the algorithm. `rtsp/` is untouched. `rtsp_sequential/` holds only the files that differ from `rtsp/` (seven app files and the tests that
differ); everything else comes from `rtsp/`. `python deploy/assemble_box_app.py <empty directory>` lays `rtsp_sequential/` over `rtsp/` and writes the
runnable box app there (`--with-tests` keeps the tests; `bin/`, `recordings/`, `static/results` and `rtsp_simulator.py` are left out).
Everything below describes only what differs.

## Behaviour

1. **One clip at a time, nothing recorded while processing.** `streaming/sequential_cycle.py` connects to the camera,
   captures one clip (`duration + 5 s`, stream copy, trimmed to exactly `duration` by a second copy pass because a capture can
   only start at a keyframe), runs the cheap integrity check, queues the clip, then waits until the processor reports the clip
   finished (`batch_finished_event`) before connecting again. The camera link is closed while the box processes. The stream
   source keeps running untouched.
2. **A rejected clip is replaced at once.** An integrity rejection starts the next capture immediately. A capture that fails
   (no video) waits `FAILED_CAPTURE_BACKOFF_S` (5 s) first so a dead stream is not hammered. There is no failure limit: the
   original loop gave up after three failures in a row.
3. **GCP, camera position, water level and AOI are entered once** in the browser wizard (or sent to
   `POST /api/stream/start`). They are used for every clip. The latest proven set is saved to `PRAVAH_STATE_DIR` (the SSD) with the camera address and run state, so a restart or power cut resumes the session; see `docs/CONTEXT.md` under `deploy/pravah-app.service`.
4. **Nothing is kept on the box except the saved state in `PRAVAH_STATE_DIR` (station state, GCP reference photos, unacknowledged results and waiting result pictures).** All temporary files live under `WORK_DIR` (`PRAVAH_WORK_DIR`, default `/dev/shm/pravah_work`, which is
   RAM, falling back to the system temp directory where `/dev/shm` does not exist):
   - the capture and the queued clip (deleted when the clip has been processed or rejected),
   - the per-clip result folder (images and a debug file, emptied after every clip),
   - the font cache (`MPLCONFIGDIR`).
   There is no Desktop audit folder. These routes answer 403 with "nothing is stored on this machine":
   `/api/stream/record_snapshot`, `/api/stream/save_batch`, `/api/stream/record/start`, `/api/stream/record/stop`.
   The processor clears the session folders when it exits. The app removes the whole work directory only at a normal
   interpreter exit (Ctrl+C): systemd stops it with SIGTERM, which skips `atexit`, so under the service the work directory
   stays in RAM until the next session start clears the session folders or the box reboots.
5. **Raw phase timestamps** are added to every entry of `session["results"]` (and so to `/api/stream/status`):
   `capture_started_at`, `capture_finished_at`, `integrity_started_at`, `integrity_finished_at`, `fitness_finished_at`,
   `algorithm_finished_at` (Unix seconds, null when a phase did not happen) and `rejected_reason`. The box computes no durations.
   Clips rejected by the integrity check, the camera-moved check, a pipeline error or a pipeline timeout now also appear
   as results with null speeds and a `rejected_reason`.

## What is not changed

The algorithm (`piv/`), the integrity check, the web pages, static mode and the sensor code are byte-for-byte the
committed `rtsp/` versions. The fitness check is replaced by the overlay copy that reads frames by seeking (see `docs/CONTEXT.md`). Static mode still writes uploaded videos to disk if someone uses it; it is not part of this mode.

## Tests

`rtsp_sequential/tests/` holds only the tests that differ from `rtsp/tests/`, laid over them by the assembly; the new ones are: `component/test_sequential_cycle.py` (no capture while processing, immediate
retry after a rejection, backoff after a failed capture, stop while waiting, command shape), `component/test_processor_results.py`
(phase times, rejected clips, no files left, event set), `unit/test_work_directory.py` (paths, clearing).
Existing tests changed only where the requirement changed:
- `api/test_routes.py`: the fixture patches `_sequential_cycle_thread` instead of `_recorder_thread` and no longer patches the Desktop
  check; the two `save_batch` tests and the three `record_snapshot` tests that asserted the old behaviour became one test each asserting the 403.
- `api/test_recorder_routes.py`: the nine manual-recording tests became one test asserting both routes answer 403.
Run on a machine that has the algorithm libraries: assemble with `--with-tests` into an empty directory, then `cd` there and run `PYTHONPATH=. python -m pytest tests -m "not golden"`.

## Running it

On the box (the directory is the assembled app): `cd ~/Pravah/UI_sequential && PRAVAH_WORK_DIR=/dev/shm/pravah_work DASK_NUM_WORKERS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 python app_stream.py`
(listens on 127.0.0.1:5002 only; reach it through an SSH tunnel). Charts and CPU/RAM/temperature numbers come from the Mac-side tools in
`monitor/` (see `docs/MONITOR.md`); the box only answers reads.

## Limits

- The recorder still starts during the wizard (live preview, probe, frame capture) and writes its pieces to the work directory in RAM.
  Starting a session stops it and clears them.
- A clip needs a few seconds more than its length (RTSP connect, wait for the first keyframe, trim).
- One unprocessed clip at most is held at any time.
