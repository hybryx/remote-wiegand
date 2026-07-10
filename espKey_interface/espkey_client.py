"""
espkey_client.py - HTTP client for the ESPKey device API.

Wraps all known ESPKey HTTP endpoints with a clean Python interface.
Handles optional basic auth, timeouts, and connection error handling.

ESPKey endpoints (from source analysis of ESPKey.ino):
    GET  /log.txt          - Raw Wiegand log data (text, "Now" header = current millis)
    GET  /version          - JSON: {"version", "log_name", "ChipID"}
    GET  /all              - JSON: {"heap", "analog", "gpio"}
    GET  /config.json      - JSON: full device configuration
    GET  /txid?v=HEX:BITS  - Transmit/replay a Wiegand credential
    GET  /dos              - Assert D0 line (denial of service)
    GET  /list?dir=/       - JSON: list of files on SPIFFS
    GET  /restart          - Restart the device
    POST /edit             - Upload a file (multipart form-data)
    PUT  /edit             - Create a file
    DELETE /edit           - Delete a file
    DELETE /format         - Format SPIFFS filesystem
    POST /update           - OTA firmware update
"""

import requests
import json
import time
from typing import Optional
from dataclasses import dataclass


@dataclass
class ESPKeyResponse:
    """Wrapper for ESPKey HTTP responses with metadata."""
    success: bool
    status_code: int
    text: str = ""
    json_data: Optional[dict] = None
    headers: Optional[dict] = None
    error: Optional[str] = None
    response_time_ms: float = 0.0


class ESPKeyClient:
    """HTTP client for interacting with an ESPKey device."""

    def __init__(
        self,
        host: str = "192.168.4.1",
        port: int = 80,
        username: Optional[str] = None,
        password: Optional[str] = None,
        timeout: float = 10.0,
    ):
        """Initialize the ESPKey client.

        Args:
            host: IP address or hostname of the ESPKey device.
            port: HTTP port (default 80).
            username: Basic auth username (None = no auth).
            password: Basic auth password (None = no auth).
            timeout: Request timeout in seconds.
        """
        self.base_url = f"http://{host}:{port}" if port != 80 else f"http://{host}"
        self.timeout = timeout
        self.session = requests.Session()

        if username and password:
            self.session.auth = (username, password)

    def _request(self, method: str, path: str, **kwargs) -> ESPKeyResponse:
        """Make an HTTP request to the ESPKey.

        Args:
            method: HTTP method (GET, POST, PUT, DELETE).
            path: URL path (e.g., "/log.txt").
            **kwargs: Additional arguments passed to requests.

        Returns:
            ESPKeyResponse with result data.
        """
        url = self.base_url + path
        kwargs.setdefault("timeout", self.timeout)

        start = time.monotonic()
        try:
            resp = self.session.request(method, url, **kwargs)
            elapsed = (time.monotonic() - start) * 1000

            result = ESPKeyResponse(
                success=(resp.status_code == 200),
                status_code=resp.status_code,
                text=resp.text,
                headers=dict(resp.headers),
                response_time_ms=elapsed,
            )

            # Try to parse JSON if content-type suggests it
            content_type = resp.headers.get("Content-Type", "")
            if "json" in content_type:
                try:
                    result.json_data = resp.json()
                except ValueError:
                    pass

            return result

        except requests.exceptions.ConnectionError as e:
            return ESPKeyResponse(
                success=False, status_code=0,
                error=f"Connection failed: {e}",
                response_time_ms=(time.monotonic() - start) * 1000,
            )
        except requests.exceptions.Timeout as e:
            return ESPKeyResponse(
                success=False, status_code=0,
                error=f"Request timed out after {self.timeout}s: {e}",
                response_time_ms=(time.monotonic() - start) * 1000,
            )
        except requests.exceptions.RequestException as e:
            return ESPKeyResponse(
                success=False, status_code=0,
                error=f"Request error: {e}",
                response_time_ms=(time.monotonic() - start) * 1000,
            )

    # ─── Core Data Endpoints ──────────────────────────────────────────

    def get_log(self) -> ESPKeyResponse:
        """Fetch the raw credential/event log from the ESPKey.

        Returns ESPKeyResponse where:
            - .text contains the raw log content
            - .headers["Now"] contains the ESP's current millis() value
        """
        return self._request("GET", "/log.txt")

    def get_log_with_millis(self) -> tuple:
        """Fetch the log and extract the ESP millis timestamp.

        Returns:
            Tuple of (raw_log_text, esp_now_millis) where esp_now_millis
            may be None if the header is missing.
        """
        resp = self.get_log()
        if not resp.success:
            return resp.text, None

        esp_now = None
        if resp.headers and "Now" in resp.headers:
            try:
                esp_now = int(resp.headers["Now"])
            except (ValueError, TypeError):
                pass

        return resp.text, esp_now

    # ─── Device Info Endpoints ────────────────────────────────────────

    def get_version(self) -> ESPKeyResponse:
        """Get device version info.

        Returns JSON: {"version": "131", "log_name": "Alpha", "ChipID": "..."}
        """
        return self._request("GET", "/version")

    def get_status(self) -> ESPKeyResponse:
        """Get device status (heap, analog, GPIO).

        Returns JSON: {"heap": <int>, "analog": <int>, "gpio": <int>}
        """
        return self._request("GET", "/all")

    # ─── Configuration ────────────────────────────────────────────────

    def get_config(self) -> ESPKeyResponse:
        """Read the device configuration.

        Returns JSON with all config keys (log_name, ap_enable, station_ssid, etc.)
        """
        return self._request("GET", "/config.json")

    def set_config(self, config: dict) -> ESPKeyResponse:
        """Write a new configuration to the device.

        This uploads config.json via the file editor endpoint, matching
        the behavior of the ESPKey's config.htm page.

        Args:
            config: Dictionary of configuration values.

        Returns:
            ESPKeyResponse indicating success/failure.
        """
        config_json = json.dumps(config) + "\n"
        # The ESPKey expects multipart form-data file upload to /edit
        files = {
            "f": ("config.json", config_json, "text/plain"),
        }
        return self._request("POST", "/edit", files=files)

    # ─── Credential Operations ────────────────────────────────────────

    def transmit(self, hex_value: str, bit_count: int) -> ESPKeyResponse:
        """Transmit (replay) a Wiegand credential.

        Args:
            hex_value: Hex string of the credential (e.g., "0044e517").
            bit_count: Number of bits (e.g., 26).

        Returns:
            ESPKeyResponse indicating success/failure.
        """
        value = f"{hex_value}:{bit_count}"
        return self._request("GET", "/txid", params={"v": value})

    def transmit_raw(self, credential_str: str) -> ESPKeyResponse:
        """Transmit a credential from its raw hex:bits string.

        Args:
            credential_str: Raw credential string (e.g., "0044e517:26").
        """
        return self._request("GET", "/txid", params={"v": credential_str})

    def dos(self) -> ESPKeyResponse:
        """Activate denial-of-service mode (drain D0 line).

        This holds D0 low, preventing any Wiegand communication.
        The ESPKey must be restarted to exit this mode.
        """
        return self._request("GET", "/dos")

    # ─── File System ──────────────────────────────────────────────────

    def list_files(self, directory: str = "/") -> ESPKeyResponse:
        """List files on the ESPKey's SPIFFS filesystem.

        Args:
            directory: Directory path to list (default "/").

        Returns:
            JSON array of {"type": "file"|"dir", "name": "..."}
        """
        return self._request("GET", "/list", params={"dir": directory})

    def upload_file(self, filename: str, content: str) -> ESPKeyResponse:
        """Upload a file to the ESPKey's SPIFFS filesystem.

        Args:
            filename: Destination path on SPIFFS (e.g., "/auth.txt").
            content: File content as string.
        """
        files = {
            "f": (filename, content, "text/plain"),
        }
        return self._request("POST", "/edit", files=files)

    def delete_file(self, filename: str) -> ESPKeyResponse:
        """Delete a file from the ESPKey's SPIFFS filesystem.

        Args:
            filename: File path to delete (e.g., "/log.txt").
        """
        return self._request("DELETE", "/edit", data=filename)

    # ─── Device Control ───────────────────────────────────────────────

    def restart(self) -> ESPKeyResponse:
        """Restart the ESPKey device."""
        return self._request("GET", "/restart")

    # ─── Connectivity ─────────────────────────────────────────────────

    def ping(self) -> bool:
        """Quick connectivity check.

        Returns True if the device responds to /version within timeout.
        """
        resp = self.get_version()
        return resp.success

    def get_full_status(self) -> dict:
        """Get a combined status report from multiple endpoints.

        Returns dict with keys: version, status, config, files, reachable.
        """
        result = {"reachable": False}

        ver_resp = self.get_version()
        if ver_resp.success:
            result["reachable"] = True
            result["version"] = ver_resp.json_data

        status_resp = self.get_status()
        if status_resp.success:
            result["status"] = status_resp.json_data

        config_resp = self.get_config()
        if config_resp.success:
            result["config"] = config_resp.json_data

        files_resp = self.list_files()
        if files_resp.success:
            result["files"] = files_resp.json_data

        return result
