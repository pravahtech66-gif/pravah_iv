import pytest

from pravah_agent.config.settings_loader import AgentSettingsError, load_agent_settings

COMPLETE_ENVIRONMENT = {
    "PRAVAH_BOX_ID": "pravah-test-box-01",
    "PRAVAH_IOT_ENDPOINT": "example-ats.iot.ap-south-1.amazonaws.com",
    "PRAVAH_IOT_CERTIFICATE_PATH": "/etc/pravah/iot/certificate.pem.crt",
    "PRAVAH_IOT_PRIVATE_KEY_PATH": "/etc/pravah/iot/private.pem.key",
}


def test_the_platform_address_is_optional_and_defaults_to_blank():
    assert load_agent_settings(COMPLETE_ENVIRONMENT).platform_base_url == ""


def test_the_platform_address_loses_a_trailing_slash():
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PLATFORM_BASE_URL": " https://platform.example.com/ "}

    assert load_agent_settings(environment).platform_base_url == "https://platform.example.com"


@pytest.mark.parametrize("address", ["http://platform.example.com", "http://10.0.0.5:8080"])
def test_a_plain_http_platform_address_is_refused_unless_it_is_this_machine(address):
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PLATFORM_BASE_URL": address}

    with pytest.raises(AgentSettingsError, match="https"):
        load_agent_settings(environment)


@pytest.mark.parametrize("address", ["http://localhost:8080", "http://127.0.0.1:8080"])
def test_a_plain_http_platform_address_on_this_machine_is_accepted(address):
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PLATFORM_BASE_URL": address}

    assert load_agent_settings(environment).platform_base_url == address


@pytest.mark.parametrize("address", ["platform.example.com", "ftp://platform.example.com", "https://"])
def test_a_platform_address_that_is_not_a_web_address_stops_startup(address):
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_PLATFORM_BASE_URL": address}

    with pytest.raises(AgentSettingsError, match="PRAVAH_PLATFORM_BASE_URL"):
        load_agent_settings(environment)
