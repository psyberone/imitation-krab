from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path

APP_NAME = "imitation-krab"
DEFAULT_HOST = "127.0.0.1"
# Explicit opt-in for bridge networking; validate_bind_host guards every use.
CONTAINER_HOST = "0.0.0.0"  # nosec B104
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = frozenset({DEFAULT_HOST, "localhost"})
MAX_ADDITIONAL_HOSTS = 16
MAX_REQUEST_BYTES = 32 * 1024
MAX_TITLE_BYTES = 512
MAX_BODY_BYTES = 16 * 1024
MAX_NOTE_BYTES = 4 * 1024
MAX_LABEL_BYTES = 256
MAX_EXTERNAL_ID_BYTES = 256
MAX_QUEUE_LIMIT = 100
MAX_LONG_POLL_SECONDS = 30
MAX_LONG_POLLS_PER_USER = 2
MAX_OPEN_ITEMS_PER_ROUTE = 100
OPEN_ITEM_WARNING_THRESHOLD = 80
MAX_ACTIVE_SESSIONS_PER_USER = 50
MAX_EVENTS_PER_ITEM = 128
MAX_WORK_CLAIMS_PER_PROJECT = 10_000
MAX_CLAIM_IMPORT_ENTRIES = 100
MAX_DATABASE_BYTES = 256 * 1024 * 1024
REMINDER_COOLDOWN_SECONDS = 60

_HOST_LABEL_RE = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")


def parse_host_allowlist(
    raw: str | None,
    *,
    variable: str,
) -> frozenset[str]:
    """Parse a bounded list of exact, non-loopback ASCII DNS names."""
    if raw is None:
        return frozenset()
    if not raw.strip():
        raise ValueError(f"{variable} must contain at least one hostname")

    entries = raw.split(",")
    if len(entries) > MAX_ADDITIONAL_HOSTS:
        raise ValueError(
            f"{variable} accepts at most {MAX_ADDITIONAL_HOSTS} hostnames"
        )

    normalized: set[str] = set()
    for raw_entry in entries:
        hostname = raw_entry.strip().lower()
        if not hostname:
            raise ValueError(f"{variable} contains an empty hostname")
        if not hostname.isascii() or len(hostname) > 253:
            raise ValueError(f"{variable} contains an invalid hostname")
        labels = hostname.split(".")
        if any(not _HOST_LABEL_RE.fullmatch(label) for label in labels):
            raise ValueError(f"{variable} contains an invalid hostname")
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            raise ValueError(f"{variable} does not accept IP addresses")
        if all(character.isdigit() or character == "." for character in hostname):
            raise ValueError(f"{variable} does not accept numeric hostnames")
        if hostname in LOOPBACK_HOSTS:
            raise ValueError(
                f"{variable} must not repeat an implicit loopback hostname"
            )
        if hostname in normalized:
            raise ValueError(f"{variable} contains a duplicate hostname")
        normalized.add(hostname)
    return frozenset(normalized)


def server_allowed_hosts() -> frozenset[str]:
    return parse_host_allowlist(
        os.environ.get("KRAB_ALLOWED_HOSTS"),
        variable="KRAB_ALLOWED_HOSTS",
    )


def client_allowed_server_hosts() -> frozenset[str]:
    return parse_host_allowlist(
        os.environ.get("KRAB_ALLOWED_SERVER_HOSTS"),
        variable="KRAB_ALLOWED_SERVER_HOSTS",
    )


def default_state_dir() -> Path:
    override = os.environ.get("KRAB_STATE_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg).expanduser() / APP_NAME
    return Path.home() / ".local" / "state" / APP_NAME


def default_db_path() -> Path:
    override = os.environ.get("KRAB_DB")
    if override:
        return Path(override).expanduser()
    return default_state_dir() / "krab.db"


def default_pepper_path(db_path: Path | None = None) -> Path:
    override = os.environ.get("KRAB_PEPPER_FILE")
    if override:
        return Path(override).expanduser()
    return (db_path or default_db_path()).parent / "pepper.key"


def default_token_file() -> Path:
    override = os.environ.get("KRAB_TOKEN_FILE")
    if override:
        return Path(override).expanduser()
    config_home = os.environ.get("XDG_CONFIG_HOME")
    root = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return root / APP_NAME / "token"


def default_server_url() -> str:
    return os.environ.get(
        "KRAB_SERVER", f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
    ).rstrip("/")
