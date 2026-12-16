import http.client
from urllib.parse import quote, unquote, urlsplit

PHOTO_UPLOAD_TIMEOUT_SECONDS = 30


class ResultPhotoUploadError(Exception):
    pass


def photo_store_folder(base_url: str) -> str:
    return unquote(urlsplit(base_url).path).strip("/")


class ResultPhotoUploader:
    def __init__(self, base_url: str, box_id: str):
        self._box_id = box_id
        address = urlsplit(base_url)
        self._connection_class = (
            http.client.HTTPSConnection if address.scheme == "https" else http.client.HTTPConnection
        )
        self._host = address.hostname
        self._port = address.port
        self._path_prefix = address.path.rstrip("/")

    def upload_photo(self, photo_name: str, photo_bytes: bytes) -> None:
        path = f"{self._path_prefix}/{quote(self._box_id, safe='')}/{quote(photo_name, safe='')}"
        connection = self._connection_class(self._host, self._port, timeout=PHOTO_UPLOAD_TIMEOUT_SECONDS)
        try:
            connection.request("PUT", path, body=photo_bytes, headers={"Content-Type": "image/png"})
            response = connection.getresponse()
            response.read()
        except (OSError, http.client.HTTPException) as failure:
            raise ResultPhotoUploadError(f"the photo store did not answer: {failure}") from failure
        finally:
            connection.close()
        if not 200 <= response.status < 300:
            raise ResultPhotoUploadError(f"the photo store answered {response.status}")
