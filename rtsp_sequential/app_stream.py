from streaming.config import (
    RESULTS_ROOT,
    STREAM_TMP,
    SENSOR_CONFIG_PATH,
    BUFFER_DIR,
    PREVIEW_PATH,
    GCP_REFERENCE_PATH,
    SNAPSHOT_CLIP_COUNT,
    SNAPSHOT_MIN_WIDTH_PX,
    SNAPSHOT_MAX_WIDTH_PX,
    SNAPSHOT_DIR,
    ensure_dirs,
    clear_session_files,
    clear_work_directory,
    discard_unfinished_state_writes,
    _check_ffmpeg,
)

import atexit
import dataclasses
import sys
import json
import threading
import time
import uuid
from fractions import Fraction

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

from sensor_reader import list_com_ports, read_sensor_once
from streaming.session import (
    session,
    session_lock,
    _snapshot_rec,
    _snapshot_rec_lock,
    _reset_session,
    _slog,
    _session_snapshot,
)
from streaming.recorder import get_camera_recorder
from streaming.durable_write import write_file_durably
from streaming.log_redaction import redact_camera_address_in_request_log
from streaming.clip_manifest import mask_url_password, read_video_stream_info
from streaming.sequential_cycle import _sequential_cycle_thread
from streaming.camera_address import (
    is_camera_address, known_camera_address, load_station_state_or_default, replace_camera_address,
    station_change_lock,
)
from streaming.single_frame import grab_single_frame
from streaming.live_view import LIVE_VIEW_MIMETYPE, stream_live_view
from streaming.snapshot_capture import SnapshotUnavailableError, capture_gcp_snapshot
from streaming.station_state import load_station_state, save_station_state
from streaming.gcp_apply import GcpApplyError, build_pipeline_config
from streaming.gcp_candidate import keep_previous_reference_for_candidate, new_gcp_candidate
from streaming.results_outbox import (
    ResultPhotoChangedError, acknowledge_result, discard_result_photo, list_result_photos, list_unreported_results, read_result_photo,
)
from streaming.arrow_photo_interval import (
    ARROW_PHOTO_INTERVAL_MINUTES_MAXIMUM, ARROW_PHOTO_INTERVAL_MINUTES_MINIMUM, is_valid_arrow_photo_interval_minutes,
    load_arrow_photo_interval_minutes,
    save_arrow_photo_interval_minutes,
)
from streaming.processor import _processor_thread

sys.dont_write_bytecode = True

PREVIEW_FRESH_S = 5
PROBE_WAIT_S = 20

app = Flask(__name__, static_folder="static", template_folder="templates")
redact_camera_address_in_request_log()

from static_mode import static_bp
app.register_blueprint(static_bp)

from camera_routes import camera_bp
app.register_blueprint(camera_bp)


@app.after_request
def add_cors_headers(resp):
    origin = request.headers.get("Origin", "")
    allowed = {
        "http://localhost:5001", "http://127.0.0.1:5001",
        "http://localhost:5002", "http://127.0.0.1:5002",
    }
    if origin in allowed:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return resp


def _storage_disabled_response():
    return jsonify({"error": "disabled in sequential mode: nothing is stored on this machine"}), 403


@app.route("/")
def index():
    try:
        return render_template("index_stream.html")
    except Exception:
        return "<h1>Pravah Stream</h1><p>templates/index_stream.html not found.</p>", 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/api/stream/start", methods=["POST"])
def api_stream_start():
    if request.content_type and "multipart" in request.content_type:
        rtsp_url = request.form.get("rtsp_url", "").strip()
        batch_duration_s = int(request.form.get("batch_duration_s", 60))
        try:
            config = json.loads(request.form.get("config", "{}"))
        except json.JSONDecodeError:
            return jsonify({"error": "Malformed config JSON"}), 400
        sensor_enabled = request.form.get("sensor_enabled") == "true"
        try:
            sensor_config = json.loads(request.form.get("sensor_config", "null"))
        except json.JSONDecodeError:
            sensor_config = None
    else:
        body = request.get_json(force=True) or {}
        rtsp_url = body.get("rtsp_url", "").strip()
        batch_duration_s = int(body.get("batch_duration_s", 60))
        config = body.get("config", {})
        sensor_enabled = body.get("sensor_enabled") is True
        sensor_config = body.get("sensor_config")

    with session_lock:
        current_status = session["status"]

    if current_status in ("running", "stopping"):
        return jsonify({"error": "Session already running"}), 409

    if not rtsp_url:
        return jsonify({"error": "rtsp_url is required"}), 400

    batch_duration_s = max(30, min(batch_duration_s, 600))

    if not isinstance(config, dict):
        return jsonify({"error": "config must be a JSON object"}), 400

    if not _check_ffmpeg():
        return jsonify({"error": "ffmpeg not found. Install ffmpeg and add it to PATH."}), 500

    sensor_fallback = False
    sensor_fallback_reason = None
    if sensor_enabled and isinstance(sensor_config, dict) and sensor_config:
        try:
            distance_m, _ = read_sensor_once(sensor_config)
            cam_z = config.get("lens_position", [0, 0, 0])[2]
            config["h_a"] = cam_z - distance_m
            _slog(f"Sensor: distance={distance_m:.4f} m, camZ={cam_z:.4f} m → h_a={config['h_a']:.4f}")
        except RuntimeError as e:
            sensor_fallback = True
            sensor_fallback_reason = str(e)
            _slog(f"Sensor fallback ({e}), using manual h_a={config.get('h_a')}")

    session_id = _launch_session(
        rtsp_url, batch_duration_s, config, sensor_fallback, sensor_fallback_reason
    )
    return jsonify({"ok": True, "session_id": session_id})


def _launch_session(
    rtsp_url, batch_duration_s, config, sensor_fallback=False, sensor_fallback_reason=None, gcp_candidate=None
):
    config.setdefault("use_stabilization", False)

    get_camera_recorder().stop_recording()
    clear_session_files()
    ensure_dirs()

    session_id = uuid.uuid4().hex[:8]
    output_dir = RESULTS_ROOT / f"stream_{session_id}"
    output_dir.mkdir(parents=True, exist_ok=True)

    stop_event = threading.Event()
    batch_ready_event = threading.Event()

    with session_lock:
        _reset_session()
        session.update({
            "status": "running",
            "rtsp_url": rtsp_url,
            "batch_duration_s": batch_duration_s,
            "sensor_fallback": sensor_fallback,
            "sensor_fallback_reason": sensor_fallback_reason,
            "_stop_event": stop_event,
            "_batch_ready_event": batch_ready_event,
            "_output_dir": output_dir,
            "_audit_dir": None,
            "_pipeline_config": config,
            "_gcp_candidate": gcp_candidate,
        })

    cycle = threading.Thread(
        target=_sequential_cycle_thread, args=(rtsp_url, stop_event), daemon=True
    )
    processor = threading.Thread(
        target=_processor_thread, args=(stop_event, batch_ready_event), daemon=True
    )
    cycle.start()
    processor.start()

    with session_lock:
        if session["_stop_event"] is stop_event:
            _save_session_station_state(running=session["status"] == "running")
    _slog(f"Session {session_id} started — batch_duration={batch_duration_s}s")
    return session_id


def _save_session_station_state(running):
    save_station_state(
        session["rtsp_url"], session["batch_duration_s"], session["_pipeline_config"], running=running,
        gcp_candidate=session["_gcp_candidate"],
    )


@app.route("/api/stream/stop", methods=["POST"])
def api_stream_stop():
    with station_change_lock:
        with session_lock:
            if session["status"] not in ("running",):
                return jsonify({"error": "No active session"}), 400
            session["status"] = "stopping"
            stop_event = session["_stop_event"]
            if stop_event is not None:
                stop_event.set()
            _save_session_station_state(running=False)

    _slog("Stop requested by client")
    return jsonify({"ok": True})


@app.route("/api/stream/record_snapshot", methods=["POST"])
def api_record_snapshot():
    return _storage_disabled_response()


@app.route("/api/stream/snapshot_status", methods=["GET"])
def api_snapshot_status():
    with _snapshot_rec_lock:
        return jsonify(dict(_snapshot_rec))


@app.route("/api/stream/save_batch", methods=["POST"])
def api_stream_save_batch():
    return _storage_disabled_response()


@app.route("/api/stream/status", methods=["GET"])
def api_stream_status():
    snap = _session_snapshot()
    return jsonify(snap)


@app.route("/api/stream/config", methods=["PATCH"])
def api_stream_config():
    body = request.get_json(force=True) or {}
    new_duration = body.get("batch_duration_s")
    if new_duration is None:
        return jsonify({"error": "batch_duration_s required"}), 400

    new_duration = int(new_duration)
    new_duration = max(30, min(new_duration, 600))

    with station_change_lock:
        with session_lock:
            session["batch_duration_s"] = new_duration
            session["_drop_current_batch"] = True
            if session["status"] == "running":
                _save_session_station_state(running=True)

    _slog(f"Batch duration changed to {new_duration}s")
    return jsonify({"ok": True})


@app.route("/api/stream/results", methods=["GET"])
def api_stream_results():
    with session_lock:
        results = list(session["results"])
    return jsonify({"results": results})


def _preview_is_fresh() -> bool:
    try:
        return time.time() - PREVIEW_PATH.stat().st_mtime < PREVIEW_FRESH_S
    except OSError:
        return False


def _grab_frame_from_known_camera() -> bool:
    rtsp_url = known_camera_address()
    return rtsp_url is not None and grab_single_frame(rtsp_url, PREVIEW_PATH)


@app.route("/api/stream/probe", methods=["GET"])
def api_stream_probe():
    rtsp_url = request.args.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"ok": False, "error": "rtsp_url query param required"})

    recorder = get_camera_recorder()
    recorder.start_recording(rtsp_url)
    deadline = time.time() + PROBE_WAIT_S
    while not _preview_is_fresh():
        if time.time() > deadline:
            return jsonify({"ok": False, "error": recorder.describe_recorder_status().last_error
                            or "no video from camera"})
        time.sleep(0.5)

    pieces = sorted(BUFFER_DIR.glob("*.mkv"), key=lambda p: p.stat().st_mtime)
    info = read_video_stream_info(pieces[-1]) if pieces else None
    if info is None:
        return jsonify({"ok": False, "error": "no video from camera"})
    rate = info["avg_frame_rate"] or "0/1"
    fps = float(Fraction(rate)) if not rate.endswith("/0") else 0.0
    return jsonify({"ok": True, "fps": fps, "width": info["width"], "height": info["height"],
                    "codec": info["codec"]})


@app.route("/api/stream/recorder_status", methods=["GET"])
def api_stream_recorder_status():
    status = dataclasses.asdict(get_camera_recorder().describe_recorder_status())
    status["rtsp_url"] = mask_url_password(status["rtsp_url"])
    return jsonify(status)


@app.route("/api/stream/record/start", methods=["POST"])
def api_stream_record_start():
    return _storage_disabled_response()


@app.route("/api/stream/record/stop", methods=["POST"])
def api_stream_record_stop():
    return _storage_disabled_response()


@app.route("/api/stream/snapshot", methods=["GET"])
def api_stream_snapshot():
    rtsp_url = request.args.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"ok": False, "error": "rtsp_url query param required"}), 400

    get_camera_recorder().start_recording(rtsp_url)
    if not _preview_is_fresh():
        return jsonify({"ok": False, "error": "no recent frame from camera"}), 502
    try:
        jpeg = PREVIEW_PATH.read_bytes()
    except OSError as e:
        return jsonify({"ok": False, "error": f"could not read preview: {e}"}), 502
    write_file_durably(GCP_REFERENCE_PATH, jpeg)
    return Response(jpeg, mimetype="image/jpeg")


@app.route("/api/stream/snapshot/capture", methods=["POST"])
def api_stream_snapshot_capture():
    body = request.get_json(silent=True) or {}
    max_width_px = body.get("max_width_px")
    if (not isinstance(max_width_px, int) or isinstance(max_width_px, bool)
            or not SNAPSHOT_MIN_WIDTH_PX <= max_width_px <= SNAPSHOT_MAX_WIDTH_PX):
        return jsonify({"ok": False, "error": (
            f"max_width_px must be an integer from {SNAPSHOT_MIN_WIDTH_PX} to {SNAPSHOT_MAX_WIDTH_PX}")}), 400
    if not _preview_is_fresh() and not _grab_frame_from_known_camera():
        return jsonify({"ok": False, "error": "no recent frame from camera"}), 503
    try:
        snapshot = capture_gcp_snapshot(max_width_px)
    except SnapshotUnavailableError as failure:
        return jsonify({"ok": False, "error": str(failure)}), 503
    response = Response(snapshot.sent_jpeg, mimetype="image/jpeg")
    response.headers["X-Snapshot-Id"] = snapshot.snapshot_id
    response.headers["X-Source-Width"] = str(snapshot.source_width_px)
    response.headers["X-Source-Height"] = str(snapshot.source_height_px)
    response.headers["X-Image-Width"] = str(snapshot.image_width_px)
    response.headers["X-Image-Height"] = str(snapshot.image_height_px)
    return response


@app.route("/api/camera/address", methods=["POST"])
def api_camera_address_replace():
    body = request.get_json(silent=True)
    rtsp_url = body.get("rtsp_url") if isinstance(body, dict) else None
    if not is_camera_address(rtsp_url):
        return jsonify({"ok": False, "error": "the camera address must start with rtsp://"}), 400
    with session_lock:
        session_status = session["status"]
    if session_status == "stopping":
        return jsonify({"ok": False, "error": "the session is stopping; try again shortly"}), 503
    if not grab_single_frame(rtsp_url, PREVIEW_PATH):
        return jsonify({"ok": False, "error": "no picture from the new address; the old address is kept"}), 503
    replace_camera_address(rtsp_url)
    _slog("Camera address replaced")
    return jsonify({"ok": True})


@app.route("/api/camera/live_view", methods=["GET"])
def api_camera_live_view():
    rtsp_url = known_camera_address()
    if not rtsp_url:
        return jsonify({"ok": False, "error": "no camera address is set on this box"}), 503
    return Response(stream_with_context(stream_live_view(rtsp_url)), mimetype=LIVE_VIEW_MIMETYPE)


@app.route("/api/stream/gcps/apply", methods=["POST"])
def api_stream_gcps_apply():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "request body must be a JSON object"}), 400
    try:
        pipeline_config = build_pipeline_config(body)
        with station_change_lock:
            _apply_pipeline_config(pipeline_config, body["snapshot_id"])
    except GcpApplyError as failure:
        return jsonify({"ok": False, "error": failure.reason}), failure.status
    return jsonify({"ok": True})


def _apply_pipeline_config(pipeline_config, snapshot_id):
    with session_lock:
        session_status = session["status"]
        if session_status == "running":
            _apply_pipeline_config_to_running_session(pipeline_config, snapshot_id)
    if session_status == "running":
        _slog(f"GCPs from snapshot {snapshot_id} applied to the running session")
        return
    if session_status == "stopping":
        raise GcpApplyError(503, "the session is stopping; try again shortly")
    saved_state = load_station_state_or_default()
    if saved_state is None:
        raise GcpApplyError(503, "no camera address is saved on the box")
    if not _check_ffmpeg():
        raise GcpApplyError(503, "ffmpeg not found on the box")

    gcp_candidate = _gcp_candidate_for_new_config(saved_state["pipeline_config"], saved_state.get("gcp_candidate"))
    _install_gcp_reference(snapshot_id)
    try:
        _launch_session(
            saved_state["rtsp_url"], saved_state["batch_duration_s"], pipeline_config, gcp_candidate=gcp_candidate
        )
    except OSError as failure:
        raise GcpApplyError(503, f"could not start processing: {failure}") from failure


@app.route("/api/arrow-photo/interval", methods=["GET"])
def api_arrow_photo_interval_get():
    return jsonify({"interval_minutes": load_arrow_photo_interval_minutes()})


@app.route("/api/arrow-photo/interval", methods=["PUT"])
def api_arrow_photo_interval_save():
    body = request.get_json(force=True, silent=True)
    interval_minutes = body.get("interval_minutes") if isinstance(body, dict) else None
    if not is_valid_arrow_photo_interval_minutes(interval_minutes):
        return jsonify(
            {"error": f"interval_minutes must be a whole number from {ARROW_PHOTO_INTERVAL_MINUTES_MINIMUM} to {ARROW_PHOTO_INTERVAL_MINUTES_MAXIMUM}"}
        ), 400
    save_arrow_photo_interval_minutes(interval_minutes)
    return jsonify({"ok": True, "interval_minutes": interval_minutes})


def _apply_pipeline_config_to_running_session(pipeline_config, snapshot_id):
    gcp_candidate = _gcp_candidate_for_new_config(session["_pipeline_config"], session["_gcp_candidate"])
    _install_gcp_reference(snapshot_id)
    session["_pipeline_config"] = pipeline_config
    session["_gcp_candidate"] = gcp_candidate
    _save_session_station_state(running=True)


def _gcp_candidate_for_new_config(previous_pipeline_config, unproven_candidate):
    if unproven_candidate:
        return {
            "id": new_gcp_candidate({})["id"],
            "previous_pipeline_config": unproven_candidate["previous_pipeline_config"],
        }
    if previous_pipeline_config:
        candidate = new_gcp_candidate(previous_pipeline_config)
        keep_previous_reference_for_candidate()
        return candidate
    return None


def _install_gcp_reference(snapshot_id):
    stored_snapshot = SNAPSHOT_DIR / f"{snapshot_id}.jpg"
    try:
        write_file_durably(GCP_REFERENCE_PATH, stored_snapshot.read_bytes())
    except OSError as failure:
        raise GcpApplyError(404, "the box no longer holds that snapshot") from failure


@app.route("/api/results/outbox", methods=["GET"])
def api_results_outbox_list():
    limit = request.args.get("limit", default=20, type=int)
    newest_first = request.args.get("order") == "newest"
    return jsonify({"results": list_unreported_results(max(1, min(limit, 100)), newest_first)})


@app.route("/api/results/photos", methods=["GET"])
def api_result_photos_list():
    limit = request.args.get("limit", default=10, type=int)
    return jsonify({"photos": list_result_photos(max(1, min(limit, 100)))})


@app.route("/api/results/photos/<photo_name>", methods=["GET"])
def api_result_photo_read(photo_name):
    photo_bytes = read_result_photo(photo_name)
    if photo_bytes is None:
        return jsonify({"error": "unknown photo"}), 404
    return photo_bytes, 200, {"Content-Type": "image/png"}


@app.route("/api/results/photos/<photo_name>", methods=["DELETE"])
def api_result_photo_discard(photo_name):
    try:
        discarded = discard_result_photo(photo_name, request.args.get("sha256"))
    except ResultPhotoChangedError:
        return jsonify({"ok": False, "error": "photo changed since it was read"}), 409
    if not discarded:
        return jsonify({"ok": False, "error": "unknown photo"}), 404
    return jsonify({"ok": True})


@app.route("/api/results/outbox/<result_id>", methods=["DELETE"])
def api_results_outbox_acknowledge(result_id):
    if not acknowledge_result(result_id):
        return jsonify({"ok": False, "error": "unknown result"}), 404
    return jsonify({"ok": True})


@app.route("/api/stream/live", methods=["GET"])
def api_stream_live():
    rtsp_url = request.args.get("rtsp_url", "").strip()
    if not rtsp_url:
        return jsonify({"error": "rtsp_url required"}), 400

    get_camera_recorder().start_recording(rtsp_url)

    def generate():
        last_mtime = None
        while True:
            try:
                mtime = PREVIEW_PATH.stat().st_mtime
                jpeg = PREVIEW_PATH.read_bytes() if mtime != last_mtime else None
            except OSError:
                jpeg = None
            if jpeg:
                last_mtime = mtime
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                       + jpeg + b"\r\n")
            time.sleep(0.25)

    resp = Response(
        stream_with_context(generate()),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@app.route("/api/sensor/config", methods=["GET"])
def api_sensor_config_get():
    if SENSOR_CONFIG_PATH.exists():
        return jsonify(json.loads(SENSOR_CONFIG_PATH.read_text()))
    return jsonify({})


@app.route("/api/sensor/config", methods=["POST"])
def api_sensor_config_save():
    data = request.get_json(force=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected JSON object"}), 400
    SENSOR_CONFIG_PATH.write_text(json.dumps(data, indent=2))
    return jsonify({"ok": True})


@app.route("/api/sensor/test", methods=["POST"])
def api_sensor_test():
    sensor_cfg = request.get_json(force=True)
    try:
        distance_m, raw = read_sensor_once(sensor_cfg)
        return jsonify({"ok": True, "value_m": distance_m, "value_raw": raw, "unit": sensor_cfg.get("unit", "m")})
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/sensor/ports", methods=["GET"])
def api_sensor_ports():
    return jsonify({"ports": list_com_ports()})


def _resume_saved_session():
    saved_state = load_station_state()
    if saved_state is None or not saved_state.get("running"):
        return
    if not _check_ffmpeg():
        _slog("Saved session not resumed: ffmpeg not found")
        return
    try:
        _launch_session(
            saved_state["rtsp_url"], saved_state["batch_duration_s"], saved_state["pipeline_config"],
            gcp_candidate=saved_state.get("gcp_candidate"),
        )
        _slog("Saved session resumed after restart")
    except OSError as failure:
        _slog(f"Saved session not resumed: {failure}")


if __name__ == "__main__":
    ensure_dirs()
    atexit.register(clear_work_directory)
    discard_unfinished_state_writes()
    _resume_saved_session()
    banner = "\n".join([
        "",
        "================================================",
        "  Pravah Stream Mode — Local Server",
        "================================================",
        "  http://localhost:5002",
        "  Press Ctrl+C to stop.",
        "================================================",
    ])
    print(banner)
    app.run(host="127.0.0.1", port=5002, debug=False, threaded=True)
