"""Client for the linked-device connector, a separate Node service on the same server."""
import json
import os
import urllib.error
import urllib.request


class ConnectorError(RuntimeError):
    """The connector could not do what was asked. The message is safe to show."""


class Connector:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    @classmethod
    def from_env(cls):
        url, token = os.environ.get("CONNECTOR_URL"), os.environ.get("CONNECTOR_TOKEN")
        return cls(url, token) if url and token else None

    def _call(self, method, path, body=None, timeout=30):
        """Returns the response bytes, or None when there is no such session."""
        request = urllib.request.Request(
            f"{self.url}/sessions/{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise ConnectorError(f"The connector refused the request ({error.code}).")
        except OSError:
            raise ConnectorError("The connector is not reachable.")

    def start(self, case_id: int, since: int, until: int, number: str) -> None:
        self._call("POST", str(case_id), {"from": since, "to": until, "number": number})

    def status(self, case_id: int):
        found = self._call("GET", str(case_id))
        return json.loads(found) if found else None

    def qr(self, case_id: int):
        return self._call("GET", f"{case_id}/qr")

    def collect(self, case_id: int, chats: list[str]) -> list:
        found = self._call("POST", f"{case_id}/collect", {"chats": chats})
        if found is None:
            raise ConnectorError("The linking session has ended. Start again.")
        return json.loads(found)["chats"]

    def media(self, case_id: int, ref: str):
        """The file's bytes, or None when WhatsApp no longer has it or it is too large."""
        return self._call("POST", f"{case_id}/media", {"ref": ref}, timeout=120)

    def stop(self, case_id: int) -> bool:
        """True when the device is unlinked."""
        found = self._call("DELETE", str(case_id))
        return bool(found) and json.loads(found)["unlinked"]
