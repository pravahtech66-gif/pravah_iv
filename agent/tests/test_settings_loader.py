import pytest

from pravah_agent.config.settings_loader import AgentSettingsError, load_agent_settings

COMPLETE_ENVIRONMENT = {
    "PRAVAH_BOX_ID": "pravah-test-box-01",
    "PRAVAH_IOT_ENDPOINT": "example-ats.iot.ap-south-1.amazonaws.com",
    "PRAVAH_IOT_CERTIFICATE_PATH": "/etc/pravah/iot/certificate.pem.crt",
    "PRAVAH_IOT_PRIVATE_KEY_PATH": "/etc/pravah/iot/private.pem.key",
}


def test_complete_settings_load():
    settings = load_agent_settings(COMPLETE_ENVIRONMENT)

    assert settings.box_id == "pravah-test-box-01"
    assert settings.iot_endpoint == "example-ats.iot.ap-south-1.amazonaws.com"


@pytest.mark.parametrize("environment_variable", sorted(COMPLETE_ENVIRONMENT))
def test_a_missing_or_blank_setting_stops_startup_and_names_its_variable(environment_variable):
    environment = {**COMPLETE_ENVIRONMENT, environment_variable: "  "}

    with pytest.raises(AgentSettingsError, match=environment_variable):
        load_agent_settings(environment)


@pytest.mark.parametrize("box_id", ["box+01", "box#", "pravah/boxes", "x" * 129])
def test_a_box_id_that_is_not_a_thing_name_stops_startup(box_id):
    environment = {**COMPLETE_ENVIRONMENT, "PRAVAH_BOX_ID": box_id}

    with pytest.raises(AgentSettingsError, match="PRAVAH_BOX_ID"):
        load_agent_settings(environment)
