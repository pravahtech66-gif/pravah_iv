import logging
import os
import sys

from pravah_agent.config.settings_loader import AgentSettingsError, load_agent_settings
from pravah_agent.iot.aws_iot_mqtt_client import AwsIotMqttClient
from pravah_agent.services.clock_sync_monitor import ClockSyncMonitor
from pravah_agent.services.gcp_apply_service import GcpApplyService
from pravah_agent.services.ping_reply_service import PingReplyService
from pravah_agent.services.results_report_service import ResultsReportService
from pravah_agent.services.snapshot_upload_service import SnapshotUploadService
from pravah_agent.web_clients.local_app_client import LocalAppClient
from pravah_agent.web_clients.platform_snapshot_uploader import PlatformSnapshotUploader

log = logging.getLogger("pravah_agent")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = load_agent_settings(os.environ)
    except AgentSettingsError as failure:
        log.error("%s", failure)
        sys.exit(1)
    clock_sync_monitor = ClockSyncMonitor()
    clock_sync_monitor.start()
    mqtt_client = AwsIotMqttClient(settings)
    local_app_client = LocalAppClient(settings.local_app_base_url)
    PingReplyService(
        mqtt_client, settings.box_id, local_app_client=local_app_client, clock_sync_monitor=clock_sync_monitor
    )
    GcpApplyService(mqtt_client, settings.box_id, local_app_client)
    ResultsReportService(
        mqtt_client, settings.box_id, local_app_client, clock_sync_monitor=clock_sync_monitor
    ).start()
    if settings.platform_base_url:
        SnapshotUploadService(
            mqtt_client,
            settings.box_id,
            local_app_client,
            PlatformSnapshotUploader(settings.platform_base_url, settings.box_id),
        )
    else:
        log.info("PRAVAH_PLATFORM_BASE_URL is not set: snapshot requests are not answered")
    mqtt_client.run_forever()


if __name__ == "__main__":
    main()
