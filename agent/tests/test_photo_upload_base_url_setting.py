import pathlib
from urllib.parse import urlsplit

import pytest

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


def test_the_shipped_example_photo_store_address_cannot_belong_to_anyone():
    example_path = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "agent.env.example"
    example_settings = dict(line.split("=", 1) for line in example_path.read_text().splitlines() if "=" in line)

    assert urlsplit(example_settings["PRAVAH_PHOTO_UPLOAD_BASE_URL"]).hostname.endswith(".invalid")
