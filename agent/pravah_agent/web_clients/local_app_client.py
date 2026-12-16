import http.client
import json
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from pravah_agent.datamodels.captured_snapshot import CapturedSnapshot

LOCAL_APP_TIMEOUT_SECONDS = 5
GCP_APPLY_TIMEOUT_SECONDS = 10
CAMERA_REPLACE_TIMEOUT_SECONDS = 10
CAPTURE_SNAPSHOT_PATH = "/api/stream/snapshot/capture"
APPLY_GCPS_PATH = "/api/stream/gcps/apply"
CAMERA_ADDRESS_PATH = "/api/camera/address"
RESULTS_OUTBOX_PATH = "/api/results/outbox"
BOX_STATE_PATH = "/api/box/state"
BOX_STATE_TIMEOUT_SECONDS = 1
FRAME_UNREADABLE_CODE = "frame_unreadable"
KNOWN_REJECTION_CODES = frozenset({"camera_not_live", "frame_unreadable", "snapshot_expired", "no_station_setup"})
RESULT_PHOTOS_PATH = "/api/results/photos"


class SnapshotCaptureError(Exception):
    def __init__(self, status: int, reason: str, rejection_code: Optional[str] = None):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.rejection_code = rejection_code


class LocalAppError(Exception):
    pass


class ResultPhotoChangedError(Exception):
    pass


@dataclass(frozen=True)
class GcpApplyOutcome:
    status: int
    reason: str
    rejection_code: Optional[str] = None


@dataclass(frozen=True)
class CameraReplaceOutcome:
    status: int
    reason: str


class LocalAppClient:
    def __init__(self, base_url: str):
        address = urlsplit(base_url)
        self._host = address.hostname
        self._port = address.port or 80

    def capture_snapshot(self, max_width_px: int) -> CapturedSnapshot:
        connection = http.client.HTTPConnection(
            self._host, self._port, timeout=LOCAL_APP_TIMEOUT_SECONDS
        )
        try:
            connection.request(
                "POST",
                CAPTURE_SNAPSHOT_PATH,
                body=json.dumps({"max_width_px": max_width_px}),
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            body = response.read()
        except (OSError, http.client.HTTPException) as failure:
            raise SnapshotCaptureError(500, f"the local app did not answer: {failure}") from failure
        finally:
            connection.close()
        if response.status == 503:
            rejection_code = _read_rejection_code(body)
            if rejection_code == FRAME_UNREADABLE_CODE:
                raise SnapshotCaptureError(503, "the box could not read the camera's latest frame", rejection_code)
            raise SnapshotCaptureError(503, "the camera has no recent frame", rejection_code)
        if response.status != 200:
            raise SnapshotCaptureError(500, f"the local app answered {response.status}")
        snapshot_id = response.getheader("X-Snapshot-Id")
        try:
            if not snapshot_id:
                raise ValueError("X-Snapshot-Id")
            return CapturedSnapshot(
                snapshot_id=snapshot_id,
                source_width_px=int(response.getheader("X-Source-Width")),
                source_height_px=int(response.getheader("X-Source-Height")),
                image_width_px=int(response.getheader("X-Image-Width")),
                image_height_px=int(response.getheader("X-Image-Height")),
                jpeg=body,
            )
        except (TypeError, ValueError) as failure:
            raise SnapshotCaptureError(500, "the local app returned an incomplete snapshot") from failure


    def apply_gcps(self, request_body: dict) -> GcpApplyOutcome:
        try:
            status, response_body = self._call_json(
                "POST", APPLY_GCPS_PATH, request_body, GCP_APPLY_TIMEOUT_SECONDS
            )
        except LocalAppError as failure:
            return GcpApplyOutcome(503, str(failure))
        if status == 200:
            return GcpApplyOutcome(200, "applied")
        if status in (400, 404, 503):
            return GcpApplyOutcome(
                status, str(response_body.get("error", "")), _known_rejection_code(response_body.get("code"))
            )
        return GcpApplyOutcome(500, f"the local app answered {status}")

    def read_box_state(self) -> Optional[dict]:
        try:
            status, response_body = self._call_json("GET", BOX_STATE_PATH, timeout_seconds=BOX_STATE_TIMEOUT_SECONDS)
        except LocalAppError:
            return None
        if status != 200:
            return None
        camera_live = response_body.get("cameraLive")
        preview_age_seconds = response_body.get("previewAgeSeconds")
        sensor_fault = response_body.get("sensorFault")
        sensor_fault_since_epoch_seconds = response_body.get("sensorFaultSinceEpochSeconds")
        return {
            "cameraLive": camera_live if isinstance(camera_live, bool) else None,
            "previewAgeSeconds": _number_or_none(preview_age_seconds),
            "sensorFault": sensor_fault if isinstance(sensor_fault, bool) else None,
            "sensorFaultSinceEpochSeconds": _number_or_none(sensor_fault_since_epoch_seconds),
        }

    def replace_camera_address(self, camera_url) -> CameraReplaceOutcome:
        try:
            status, response_body = self._call_json(
                "POST", CAMERA_ADDRESS_PATH, {"rtsp_url": camera_url}, CAMERA_REPLACE_TIMEOUT_SECONDS
            )
        except LocalAppError as failure:
            return CameraReplaceOutcome(503, str(failure))
        if status == 200:
            return CameraReplaceOutcome(200, "replaced")
        if status in (400, 503):
            return CameraReplaceOutcome(status, str(response_body.get("error", "")))
        return CameraReplaceOutcome(500, f"the local app answered {status}")

    def list_unreported_results(self, limit: int) -> list:
        status, response_body = self._call_json("GET", f"{RESULTS_OUTBOX_PATH}?limit={limit}&order=newest")
        results = response_body.get("results")
        if status != 200 or not isinstance(results, list):
            raise LocalAppError(f"the local app answered {status} to the results list")
        return results

    def acknowledge_result(self, result_id: str) -> None:
        status, _ = self._call_json("DELETE", f"{RESULTS_OUTBOX_PATH}/{result_id}")
        if status not in (200, 404):
            raise LocalAppError(f"the local app answered {status} to the result acknowledgement")

    def list_result_photos(self, limit: int) -> list:
        status, response_body = self._call_json("GET", f"{RESULT_PHOTOS_PATH}?limit={limit}")
        photos = response_body.get("photos")
        if status != 200 or not isinstance(photos, list):
            raise LocalAppError(f"the local app answered {status} to the photo list")
        return photos

    def read_result_photo(self, photo_name: str) -> bytes:
        connection = http.client.HTTPConnection(self._host, self._port, timeout=LOCAL_APP_TIMEOUT_SECONDS)
        try:
            connection.request("GET", f"{RESULT_PHOTOS_PATH}/{photo_name}")
            response = connection.getresponse()
            photo_bytes = response.read()
        except (OSError, http.client.HTTPException) as failure:
            raise LocalAppError(f"the local app did not answer: {failure}") from failure
        finally:
            connection.close()
        if response.status != 200:
            raise LocalAppError(f"the local app answered {response.status} to the photo read")
        return photo_bytes

    def discard_result_photo(self, photo_name: str, photo_sha256: str) -> None:
        status, _ = self._call_json("DELETE", f"{RESULT_PHOTOS_PATH}/{photo_name}?sha256={photo_sha256}")
        if status == 409:
            raise ResultPhotoChangedError(photo_name)
        if status not in (200, 404):
            raise LocalAppError(f"the local app answered {status} to the photo discard")

    def _call_json(self, method: str, path: str, request_body=None, timeout_seconds=LOCAL_APP_TIMEOUT_SECONDS):
        connection = http.client.HTTPConnection(self._host, self._port, timeout=timeout_seconds)
        try:
            connection.request(
                method,
                path,
                body=None if request_body is None else json.dumps(request_body),
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            raw_body = response.read()
        except (OSError, http.client.HTTPException) as failure:
            raise LocalAppError(f"the local app did not answer: {failure}") from failure
        finally:
            connection.close()
        try:
            parsed_body = json.loads(raw_body) if raw_body else {}
        except ValueError:
            parsed_body = {}
        return response.status, parsed_body if isinstance(parsed_body, dict) else {}


def _number_or_none(value) -> Optional[float]:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _read_rejection_code(raw_body: bytes) -> Optional[str]:
    try:
        parsed_body = json.loads(raw_body) if raw_body else {}
    except ValueError:
        return None
    return _known_rejection_code(parsed_body.get("code")) if isinstance(parsed_body, dict) else None


def _known_rejection_code(rejection_code) -> Optional[str]:
    return rejection_code if isinstance(rejection_code, str) and rejection_code in KNOWN_REJECTION_CODES else None
