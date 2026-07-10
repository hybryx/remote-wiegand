"""
config.py - Configuration handling for the ESPKey interface tool.

Manages connection settings and tool preferences. Configuration is loaded
from config.ini (in the same directory as this file, or at /opt/espkey/config.ini),
with CLI arguments taking precedence over file values.

To configure: copy config.ini.example to config.ini and fill in your values.
The [wifi] section is consumed by deploy.sh only — this module reads [espkey].
"""

import os
import configparser
from dataclasses import dataclass
from typing import Optional


# ESPKey defaults (from ESPKey.ino source)
DEFAULT_HOST = "192.168.4.1"
DEFAULT_PORT = 80
DEFAULT_TIMEOUT = 10.0
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_EXPORT_DIR = "/opt/espkey/exports"

# Search paths for config.ini, in order of preference
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_SEARCH_PATHS = [
    os.path.join(_SCRIPT_DIR, "config.ini"),
    "/opt/espkey/config.ini",
]


def _find_config_file() -> Optional[str]:
    """Return the path of the first config.ini found, or None."""
    for path in CONFIG_SEARCH_PATHS:
        if os.path.exists(path):
            return path
    return None


def _load_ini(path: str) -> configparser.ConfigParser:
    """Parse a config.ini file and return the ConfigParser object."""
    parser = configparser.ConfigParser(
        interpolation=None,   # disable % interpolation — passwords may contain %
        inline_comment_prefixes=("#",),
    )
    parser.read(path)
    return parser


@dataclass
class ESPKeyConfig:
    """Configuration for the ESPKey interface tool."""

    # Connection
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    username: str = ""
    password: str = ""
    timeout: float = DEFAULT_TIMEOUT

    # Monitoring
    poll_interval: float = DEFAULT_POLL_INTERVAL

    # Export
    export_dir: str = DEFAULT_EXPORT_DIR

    @classmethod
    def load(cls, filepath: Optional[str] = None) -> "ESPKeyConfig":
        """Load configuration from config.ini.

        Searches CONFIG_SEARCH_PATHS if no path is given.
        Falls back to built-in defaults if no config file is found.
        Only the [espkey] section is read — [wifi] is for deploy.sh.
        """
        path = filepath or _find_config_file()
        if path is None:
            return cls()

        parser = _load_ini(path)

        if "espkey" not in parser:
            return cls()

        sec = parser["espkey"]

        return cls(
            host=sec.get("host", DEFAULT_HOST).strip(),
            port=int(sec.get("port", str(DEFAULT_PORT)).strip()),
            username=sec.get("username", "").strip(),
            password=sec.get("password", "").strip(),
            timeout=float(sec.get("timeout", str(DEFAULT_TIMEOUT)).strip()),
            poll_interval=float(sec.get("poll_interval", str(DEFAULT_POLL_INTERVAL)).strip()),
            export_dir=sec.get("export_dir", DEFAULT_EXPORT_DIR).strip(),
        )

    @classmethod
    def from_args(cls, args) -> "ESPKeyConfig":
        """Create config from CLI argument namespace, layered on top of file config.

        CLI arguments override file/default values where provided.
        """
        config = cls.load()

        if hasattr(args, "host") and args.host:
            config.host = args.host
        if hasattr(args, "port") and args.port:
            config.port = args.port
        if hasattr(args, "username") and args.username:
            config.username = args.username
        if hasattr(args, "password") and args.password:
            config.password = args.password
        if hasattr(args, "timeout") and args.timeout:
            config.timeout = args.timeout
        if hasattr(args, "interval") and args.interval:
            config.poll_interval = args.interval

        return config
