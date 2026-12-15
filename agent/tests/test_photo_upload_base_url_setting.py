import pathlib

import pytest

from fake_iot_mqtt_client import FakeIotMqttClient
from pravah_agent import __main__ as agent_main
from pravah_agent.config.settings_loader import AgentSettingsError, load_agent_settings

COMPLETE_ENVIRONMENT = {
    "PRAVAH_BOX_ID": "pravah-test-box-01",
    "PRAVAH_IOT_ENDPOINT": "example-ats.iot.ap-south-1.amazonaws.com",
    "PRAVAH_IOT_CERTIFICATE_PATH": "/etc/pravah/iot/certificate.pem.crt",
    "PRAVAH_IOT_PRIVATE_KEY_PATH": "/etc/pravah/iot/private.pem.key",
}


def test_the_photo_store_address_is_optional_and_defaults_to_blank():
    assert load_agent_settings(COMPLETE_ENVIRONMENT).photo_upload_base_url == ""


def test_the_photo_store_address_loses_a_trailing_slash():
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PHOTO_UPLOAD_BASE_URL": " https://photos.example.com/arrow/ "}

    assert load_agent_settings(environment).photo_upload_base_url == "https://photos.example.com/arrow"


def test_a_plain_http_photo_store_address_is_refused_unless_it_is_this_machine():
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PHOTO_UPLOAD_BASE_URL": "http://photos.example.com"}

    with pytest.raises(AgentSettingsError, match="PRAVAH_PHOTO_UPLOAD_BASE_URL must use https"):
        load_agent_settings(environment)


def test_a_photo_store_address_that_is_not_a_web_address_stops_startup():
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PHOTO_UPLOAD_BASE_URL": "photos.example.com"}

    with pytest.raises(AgentSettingsError, match="PRAVAH_PHOTO_UPLOAD_BASE_URL must be a web address"):
        load_agent_settings(environment)


def test_the_shipped_example_leaves_the_photo_store_address_blank():
    example_path = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "agent.env.example"
    example_settings = dict(line.split("=", 1) for line in example_path.read_text().splitlines() if "=" in line)

    assert example_settings["PRAVAH_PHOTO_UPLOAD_BASE_URL"] == ""


class RecordingService:
    def __init__(self, *arguments, **keyword_arguments):
        self.keyword_arguments = keyword_arguments
        type(self).created.append(self)

    def start(self):
        type(self).started.append(self)


class SilentMqttClient(FakeIotMqttClient):
    def __init__(self, settings):
        super().__init__()

    def run_forever(self):
        pass


def test_a_blank_photo_store_address_neither_reports_photo_keys_nor_starts_the_uploader(monkeypatch):
    class RecordingReportService(RecordingService):
        created, started = [], []

    class RecordingPhotoService(RecordingService):
        created, started = [], []

    for environment_variable, value in {**COMPLETE_ENVIRONMENT, "PRAVAH_PHOTO_UPLOAD_BASE_URL": ""}.items():
        monkeypatch.setenv(environment_variable, value)
    monkeypatch.delenv("PRAVAH_PLATFORM_BASE_URL", raising=False)
    monkeypatch.setattr(agent_main, "AwsIotMqttClient", SilentMqttClient)
    monkeypatch.setattr(agent_main, "ResultsReportService", RecordingReportService)
    monkeypatch.setattr(agent_main, "ResultPhotoUploadService", RecordingPhotoService)

    agent_main.main()

    assert RecordingReportService.created[0].keyword_arguments["report_photo_keys"] is False
    assert RecordingPhotoService.created == []


@pytest.mark.parametrize("base_url, folder", [
    ("https://store/arrow-photos", "arrow-photos"),
    ("https://store/arrow-photos/", "arrow-photos"),
    ("https://store/a/b", "a/b"),
    ("https://store", ""),
    ("", ""),
])
def test_the_photo_store_folder_is_the_path_of_the_store_address(base_url, folder):
    from pravah_agent.web_clients.result_photo_uploader import photo_store_folder

    assert photo_store_folder(base_url) == folder


def test_a_photo_store_address_with_a_folder_gives_the_report_service_that_folder(monkeypatch):
    class RecordingReportService(RecordingService):
        created, started = [], []

    class RecordingPhotoService(RecordingService):
        created, started = [], []

    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PHOTO_UPLOAD_BASE_URL": "https://store.example.com/arrow-photos/"}
    for environment_variable, value in environment.items():
        monkeypatch.setenv(environment_variable, value)
    monkeypatch.delenv("PRAVAH_PLATFORM_BASE_URL", raising=False)
    monkeypatch.setattr(agent_main, "AwsIotMqttClient", SilentMqttClient)
    monkeypatch.setattr(agent_main, "ResultsReportService", RecordingReportService)
    monkeypatch.setattr(agent_main, "ResultPhotoUploadService", RecordingPhotoService)

    agent_main.main()

    assert RecordingReportService.created[0].keyword_arguments["report_photo_keys"] is True
    assert RecordingReportService.created[0].keyword_arguments["photo_store_folder"] == "arrow-photos"
