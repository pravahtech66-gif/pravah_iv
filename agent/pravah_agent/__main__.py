import logging
import os
import sys

from pravah_agent.config.settings_loader import AgentSettingsError, load_agent_settings
from pravah_agent.iot.aws_iot_mqtt_client import AwsIotMqttClient
from pravah_agent.services.ping_reply_service import PingReplyService

log = logging.getLogger("pravah_agent")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = load_agent_settings(os.environ)
    except AgentSettingsError as failure:
        log.error("%s", failure)
        sys.exit(1)
    mqtt_client = AwsIotMqttClient(settings)
    PingReplyService(mqtt_client, settings.box_id)
    mqtt_client.run_forever()


if __name__ == "__main__":
    main()
