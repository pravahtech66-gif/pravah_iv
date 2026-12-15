import math
import re
from typing import Any, Optional

import cv2
import numpy as np

from streaming import config as streaming_config
from streaming.rejection_codes import SNAPSHOT_EXPIRED

SNAPSHOT_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
MIN_GCP_COUNT = 4
AOI_CORNER_COUNT = 4
ASPECT_RATIO_TOLERANCE = 0.01


class GcpApplyError(Exception):
    def __init__(self, status: int, reason: str, rejection_code: Optional[str] = None):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.rejection_code = rejection_code


def build_pipeline_config(request_body: dict) -> dict:
    snapshot_id = request_body.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID_PATTERN.fullmatch(snapshot_id):
        raise GcpApplyError(400, "snapshot_id must be 32 lowercase hexadecimal characters")
    image_width_px = _require_positive_integer(request_body, "image_width_px")
    image_height_px = _require_positive_integer(request_body, "image_height_px")
    gcp_pixels = _require_points(request_body, "gcp_pixels", 2, minimum_count=MIN_GCP_COUNT)
    gcp_world = _require_points(request_body, "gcp_world", 3, minimum_count=MIN_GCP_COUNT)
    if len(gcp_pixels) != len(gcp_world):
        raise GcpApplyError(400, "gcp_pixels and gcp_world must have the same length")
    lens_position = _require_points([request_body.get("lens_position")], "lens_position", 3, 1, 1)[0]
    water_surface_elevation = _require_finite_number(
        request_body.get("water_surface_elevation"), "water_surface_elevation"
    )
    aoi_corners = _require_points(
        request_body, "aoi_corners", 2, minimum_count=AOI_CORNER_COUNT, maximum_count=AOI_CORNER_COUNT
    )
    for point in gcp_pixels + aoi_corners:
        if not (0 <= point[0] <= image_width_px and 0 <= point[1] <= image_height_px):
            raise GcpApplyError(400, "a pixel position lies outside the picture")

    source_width_px, source_height_px = _read_stored_snapshot_size(snapshot_id)
    stored_aspect_ratio = source_width_px / source_height_px
    marked_aspect_ratio = image_width_px / image_height_px
    if abs(marked_aspect_ratio - stored_aspect_ratio) / stored_aspect_ratio > ASPECT_RATIO_TOLERANCE:
        raise GcpApplyError(400, "the picture's shape does not match the stored frame")

    horizontal_scale = source_width_px / image_width_px
    vertical_scale = source_height_px / image_height_px

    def to_source_frame(point: list) -> list:
        return [round(point[0] * horizontal_scale, 2), round(point[1] * vertical_scale, 2)]

    return {
        "frame_width": source_width_px,
        "frame_height": source_height_px,
        "gcps": {
            "src": [to_source_frame(point) for point in gcp_pixels],
            "dst": gcp_world,
            "z_0": water_surface_elevation,
            "h_ref": water_surface_elevation,
        },
        "lens_position": lens_position,
        "h_a": water_surface_elevation,
        "aoi_corners": [to_source_frame(point) for point in aoi_corners],
    }


def _read_stored_snapshot_size(snapshot_id: str) -> tuple:
    snapshot_path = streaming_config.SNAPSHOT_DIR / f"{snapshot_id}.jpg"
    try:
        stored_jpeg = snapshot_path.read_bytes()
    except OSError:
        raise GcpApplyError(404, "the box no longer holds that snapshot", SNAPSHOT_EXPIRED) from None
    stored_image = cv2.imdecode(np.frombuffer(stored_jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if stored_image is None:
        raise GcpApplyError(404, "the stored snapshot is not readable", SNAPSHOT_EXPIRED)
    height_px, width_px = stored_image.shape[:2]
    return width_px, height_px


def _require_positive_integer(request_body: dict, field_name: str) -> int:
    value = request_body.get(field_name)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise GcpApplyError(400, f"{field_name} must be a positive whole number")
    return value


def _require_finite_number(value: Any, field_name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise GcpApplyError(400, f"{field_name} must be a finite number")
    return float(value)


def _require_points(
    source: Any, field_name: str, dimensions: int, minimum_count: int, maximum_count: int = 10000
) -> list:
    points = source.get(field_name) if isinstance(source, dict) else source
    if not isinstance(points, list) or not minimum_count <= len(points) <= maximum_count:
        raise GcpApplyError(400, f"{field_name} must be a list of {minimum_count} or more points")
    checked_points = []
    for point in points:
        if not isinstance(point, list) or len(point) != dimensions:
            raise GcpApplyError(400, f"every point in {field_name} must have {dimensions} numbers")
        checked_points.append([_require_finite_number(coordinate, field_name) for coordinate in point])
    return checked_points
