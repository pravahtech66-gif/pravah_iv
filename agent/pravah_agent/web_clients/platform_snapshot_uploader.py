import http.client
from typing import Union
from urllib.parse import quote, urlsplit

from pravah_agent.datamodels.captured_snapshot import CapturedSnapshot

PLATFORM_TIMEOUT_SECONDS = 10

PlatformConnection = Union[http.client.HTTPConnection, http.client.HTTPSConnection]


class SnapshotUploadError(Exception):
    pass


class PlatformSnapshotUploader:
    def __init__(self, base_url: str, box_id: str):
        self._box_id = box_id
        address = urlsplit(base_url)
        self._connection_class = (
            http.client.HTTPSConnection if address.scheme == "https" else http.client.HTTPConnection
        )
        self._host = address.hostname
        self._port = address.port
        self._path_prefix = address.path.rstrip("/")

    def open_connection(self) -> PlatformConnection:
        connection = self._connection_class(self._host, self._port, timeout=PLATFORM_TIMEOUT_SECONDS)
        connection.connect()
        return connection

    def upload_snapshot(
        self,
        connection: PlatformConnection,
        request_id: str,
        upload_token: str,
        snapshot: CapturedSnapshot,
    ) -> None:
        path = f"{self._path_prefix}/api/boxes/{quote(self._box_id, safe='')}/snapshots/{quote(request_id, safe='')}"
        headers = {
            "Authorization": f"Bearer {upload_token}",
            "Content-Type": "image/jpeg",
            "X-Snapshot-Id": snapshot.snapshot_id,
            "X-Source-Width": str(snapshot.source_width_px),
            "X-Source-Height": str(snapshot.source_height_px),
            "X-Image-Width": str(snapshot.image_width_px),
            "X-Image-Height": str(snapshot.image_height_px),
        }
        try:
            connection.request("POST", path, body=snapshot.jpeg, headers=headers)
            response = connection.getresponse()
            response.read()
        except (OSError, http.client.HTTPException) as failure:
            raise SnapshotUploadError(f"the platform did not answer: {failure}") from failure
        finally:
            connection.close()
        if not 200 <= response.status < 300:
            raise SnapshotUploadError(f"the platform answered {response.status}")
