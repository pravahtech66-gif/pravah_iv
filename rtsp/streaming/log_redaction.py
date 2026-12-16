import logging
import re

CAMERA_ADDRESS_QUERY_PATTERN = re.compile(r"(rtsp_url=)[^& ]+")


class CameraAddressRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted_message = CAMERA_ADDRESS_QUERY_PATTERN.sub(r"\1***", message)
        if redacted_message != message:
            record.msg, record.args = redacted_message, ()
        return True


def redact_camera_address_in_request_log() -> None:
    logging.getLogger("werkzeug").addFilter(CameraAddressRedactingFilter())
