import json

from fake_iot_mqtt_client import FakeIotMqttClient
from pravah_agent.services.ping_reply_service import PingReplyService
from pravah_agent.system.box_power_controller import read_box_boot_id


def test_the_boot_id_is_read_from_the_kernel(tmp_path):
    boot_id_file = tmp_path / "boot_id"
    boot_id_file.write_text("0d9f1c4e-7a2b-4c1d-9e3f-5b6a7c8d9e0f\n")

    assert read_box_boot_id(boot_id_file) == "0d9f1c4e-7a2b-4c1d-9e3f-5b6a7c8d9e0f"


def test_a_machine_without_a_boot_id_has_none(tmp_path):
    assert read_box_boot_id(tmp_path / "missing") is None


def test_a_ping_reply_carries_the_boot_id():
    mqtt_client = FakeIotMqttClient()
    PingReplyService(mqtt_client, "pravah-test-box-01", boot_id="0d9f1c4e")

    mqtt_client.deliver_message("pravah/boxes/pravah-test-box-01/ping/request", '{"requestId":"r-1"}')

    assert json.loads(mqtt_client.published_messages[0][1])["bootId"] == "0d9f1c4e"
