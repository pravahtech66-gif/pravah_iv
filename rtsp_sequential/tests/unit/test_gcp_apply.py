import cv2
import numpy as np
import pytest

from streaming import config as streaming_config
from streaming.gcp_apply import GcpApplyError, build_pipeline_config

SNAPSHOT_ID = "ab" * 16


def store_snapshot(snapshot_id, width_px, height_px):
    streaming_config.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    frame = np.zeros((height_px, width_px, 3), dtype=np.uint8)
    encoded_ok, jpeg = cv2.imencode(".jpg", frame)
    assert encoded_ok
    (streaming_config.SNAPSHOT_DIR / f"{snapshot_id}.jpg").write_bytes(jpeg.tobytes())


@pytest.fixture()
def stored_snapshot(monkeypatch, tmp_path):
    monkeypatch.setattr(streaming_config, "SNAPSHOT_DIR", tmp_path / "snapshots")
    store_snapshot(SNAPSHOT_ID, 2000, 1000)


def valid_body(**changes):
    body = {
        "snapshot_id": SNAPSHOT_ID,
        "image_width_px": 1000,
        "image_height_px": 500,
        "gcp_pixels": [[100, 100], [900, 100], [900, 400], [100, 400]],
        "gcp_world": [[0, 0, 0], [8, 0, 0.1], [8, 6, 0.2], [0, 6, 0]],
        "lens_position": [3.0, -4.0, 5.5],
        "water_surface_elevation": 1.25,
        "aoi_corners": [[200, 150], [800, 150], [800, 350], [200, 350]],
    }
    body.update(changes)
    return body


def test_pixels_are_scaled_up_to_the_stored_frame(stored_snapshot):
    config = build_pipeline_config(valid_body())

    assert config["frame_width"] == 2000
    assert config["frame_height"] == 1000
    assert config["gcps"]["src"] == [[200.0, 200.0], [1800.0, 200.0], [1800.0, 800.0], [200.0, 800.0]]
    assert config["aoi_corners"] == [[400.0, 300.0], [1600.0, 300.0], [1600.0, 700.0], [400.0, 700.0]]


def test_the_config_has_the_shape_the_pipeline_reads(stored_snapshot):
    config = build_pipeline_config(valid_body())

    assert config["gcps"]["dst"] == [[0.0, 0.0, 0.0], [8.0, 0.0, 0.1], [8.0, 6.0, 0.2], [0.0, 6.0, 0.0]]
    assert config["gcps"]["z_0"] == 1.25
    assert config["gcps"]["h_ref"] == 1.25
    assert config["h_a"] == 1.25
    assert config["lens_position"] == [3.0, -4.0, 5.5]
    assert set(config) == {"frame_width", "frame_height", "gcps", "lens_position", "h_a", "aoi_corners"}


def test_a_picture_at_the_stored_size_is_not_scaled(stored_snapshot):
    config = build_pipeline_config(valid_body(
        image_width_px=2000, image_height_px=1000,
        gcp_pixels=[[100.5, 100.25], [900, 100], [900, 400], [100, 400]],
    ))

    assert config["gcps"]["src"][0] == [100.5, 100.25]


def assert_refused(body, status, reason_part):
    with pytest.raises(GcpApplyError) as failure:
        build_pipeline_config(body)
    assert failure.value.status == status
    assert reason_part in failure.value.reason


@pytest.mark.parametrize("snapshot_id", [None, "", "../../etc/passwd", "AB" * 16, "ab" * 15, 5])
def test_a_snapshot_id_that_is_not_32_hex_characters_is_400(stored_snapshot, snapshot_id):
    assert_refused(valid_body(snapshot_id=snapshot_id), 400, "snapshot_id")


def test_a_snapshot_the_box_does_not_hold_is_404(stored_snapshot):
    assert_refused(valid_body(snapshot_id="cd" * 16), 404, "snapshot")


def test_an_unreadable_stored_snapshot_is_404(stored_snapshot):
    (streaming_config.SNAPSHOT_DIR / f"{SNAPSHOT_ID}.jpg").write_bytes(b"not a jpeg")

    assert_refused(valid_body(), 404, "readable")


@pytest.mark.parametrize("field", ["image_width_px", "image_height_px"])
@pytest.mark.parametrize("value", [0, -5, 1.5, "1000", None, True])
def test_a_bad_picture_size_is_400(stored_snapshot, field, value):
    assert_refused(valid_body(**{field: value}), 400, field)


def test_fewer_than_four_gcps_is_400(stored_snapshot):
    assert_refused(valid_body(gcp_pixels=[[1, 1]] * 3, gcp_world=[[0, 0, 0]] * 3), 400, "gcp_pixels")


def test_pixels_and_world_of_different_lengths_is_400(stored_snapshot):
    assert_refused(valid_body(gcp_world=[[0, 0, 0]] * 5), 400, "same length")


@pytest.mark.parametrize("bad_world", [[[0, 0]] * 4, [[0, 0, 0, 0]] * 4, [[0, 0, "a"]] * 4, [[0, 0, float("nan")]] * 4])
def test_world_points_must_be_three_finite_numbers(stored_snapshot, bad_world):
    assert_refused(valid_body(gcp_world=bad_world), 400, "gcp_world")


@pytest.mark.parametrize("bad_pixels", [[[1]] * 4, [[1, 2, 3]] * 4, [[1, None]] * 4, "text"])
def test_pixel_points_must_be_two_finite_numbers(stored_snapshot, bad_pixels):
    assert_refused(valid_body(gcp_pixels=bad_pixels), 400, "gcp_pixels")


def test_a_pixel_outside_the_picture_is_400(stored_snapshot):
    assert_refused(valid_body(gcp_pixels=[[100, 100], [1001, 100], [900, 400], [100, 400]]), 400, "outside")


def test_an_aoi_corner_outside_the_picture_is_400(stored_snapshot):
    assert_refused(valid_body(aoi_corners=[[200, 150], [800, 150], [800, 501], [200, 350]]), 400, "outside")


@pytest.mark.parametrize("corners", [[[1, 1]] * 3, [[1, 1]] * 5, None])
def test_the_aoi_needs_exactly_four_corners(stored_snapshot, corners):
    assert_refused(valid_body(aoi_corners=corners), 400, "aoi_corners")


@pytest.mark.parametrize("lens_position", [None, [1, 2], [1, 2, 3, 4], [1, 2, "z"]])
def test_the_lens_position_must_be_three_numbers(stored_snapshot, lens_position):
    assert_refused(valid_body(lens_position=lens_position), 400, "lens_position")


@pytest.mark.parametrize("elevation", [None, "1.2", float("inf"), True])
def test_the_water_level_must_be_a_finite_number(stored_snapshot, elevation):
    assert_refused(valid_body(water_surface_elevation=elevation), 400, "water_surface_elevation")


def test_a_picture_of_a_different_shape_is_400(stored_snapshot):
    assert_refused(valid_body(image_width_px=1000, image_height_px=600), 400, "shape")


def test_a_rounding_sized_difference_in_shape_is_accepted(stored_snapshot):
    build_pipeline_config(valid_body(image_width_px=1000, image_height_px=501))
