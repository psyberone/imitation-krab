from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from . import __version__
from .config import (
    CONTAINER_HOST,
    DEFAULT_HOST,
    DEFAULT_PORT,
    LOOPBACK_HOSTS,
    MAX_BODY_BYTES,
    MAX_CLAIM_IMPORT_ENTRIES,
    MAX_LONG_POLL_SECONDS,
    MAX_QUEUE_LIMIT,
    MAX_REQUEST_BYTES,
    client_allowed_server_hosts,
    default_db_path,
    default_pepper_path,
    default_server_url,
    default_token_file,
    server_allowed_hosts,
)
from .db import TOKEN_RE, Database, DatabaseError, TokenDeliveryReceipt
from .http_api import serve
from .io_utils import write_all
from .sanitize import ValidationError, terminal_lines, validate_external_id

STATUS_ALIASES = {
    "pending": "open.pending",
    "in-progress": "open.in_progress",
    "under-review": "open.under_review",
    "needs-changes": "open.needs_changes",
    "approved": "open.approved",
    "closed-approved": "closed.approved",
    "closed-rejected": "closed.rejected",
    "handled": "closed.handled",
}
OPEN_STATUS_ALIASES = {
    name: status
    for name, status in STATUS_ALIASES.items()
    if status.startswith("open.")
}

CLAIM_KIND_PATHS = {"issue": "issues", "pr": "pull-requests"}
CLAIM_STATUS_ALIASES = {
    "available": "available",
    "claimed": "claimed",
    "active": "active",
    "held": "held",
    "under-review": "under_review",
    "done": "done",
}


class ClientError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "client_validation_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def error_document(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            error["details"] = self.details
        return {"error": error}


class ServerUnavailable(ClientError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="transport_error")


class InvalidServerResponse(ClientError):
    def __init__(
        self, message: str, *, http_status: int | None = None
    ) -> None:
        details = {"http_status": http_status} if http_status is not None else None
        super().__init__(
            message,
            code="invalid_server_response",
            details=details,
        )


class RemoteAPIError(ClientError):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, Any] | None,
    ) -> None:
        super().__init__(message, code=code, details=details)
        self.status = status

    def __str__(self) -> str:
        suffix = (
            "; details="
            + json.dumps(
                self.details,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
            if self.details is not None
            else ""
        )
        return f"{self.code}: {self.message}{suffix}"


class CLIUsageError(ValueError):
    pass


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CLIUsageError(message)


SERVER_VERSION_RE = re.compile(r"\A[0-9A-Za-z][0-9A-Za-z.+-]{0,63}\Z")
WATCH_RETRY_SECONDS = (1, 2, 4, 8, 15)
WAIT_DEFAULT_SECONDS = 60 * 60
WAIT_MAX_SECONDS = 24 * 60 * 60


def _server_address(base_url: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(base_url)
        hostname = parsed.hostname
        allowed_hosts = LOOPBACK_HOSTS | client_allowed_server_hosts()
    except ValueError as exc:
        raise ClientError(str(exc)) from exc
    if (
        parsed.scheme != "http"
        or hostname is None
        or hostname.lower() not in allowed_hosts
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ClientError(
            "server URL must be an HTTP origin whose host is loopback or "
            "explicitly listed in KRAB_ALLOWED_SERVER_HOSTS, without "
            "credentials or a path"
        )
    try:
        parsed_port = parsed.port
    except ValueError as exc:
        raise ClientError("server URL contains an invalid port") from exc
    port = DEFAULT_PORT if parsed_port is None else parsed_port
    if not 1 <= port <= 65535:
        raise ClientError("server URL contains an invalid port")
    normalized_hostname = hostname.lower()
    host = DEFAULT_HOST if normalized_hostname == "localhost" else normalized_hostname
    return host, port


def _health_request(base_url: str) -> dict[str, Any]:
    host, port = _server_address(base_url)
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request("GET", "/v1/health", headers={
            "Accept": "application/json",
            "User-Agent": f"imitation-krab/{__version__}",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ClientError(
                f"health check failed: HTTP {response.status}",
                code="http_error",
                details={"http_status": response.status},
            )
        raw = response.read(MAX_REQUEST_BYTES + 1)
        version = response.getheader("X-Krab-Version")
    except (OSError, TimeoutError, http.client.HTTPException) as exc:
        raise ServerUnavailable(f"server unavailable: {exc}") from None
    finally:
        connection.close()
    if len(raw) > MAX_REQUEST_BYTES:
        raise InvalidServerResponse("server returned an oversized health response")
    try:
        result = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InvalidServerResponse("server returned invalid health JSON") from exc
    if not isinstance(result, dict) or result.get("status") != "ok":
        raise InvalidServerResponse("server returned an unexpected health response")
    if version is not None and (
        not isinstance(version, str) or not SERVER_VERSION_RE.fullmatch(version)
    ):
        raise InvalidServerResponse("server returned an invalid Krab version")
    return {"status": "ok", "server_version": version}


class APIClient:
    def __init__(self, base_url: str, token: str, idempotency_key: str | None = None):
        self.host, self.port = _server_address(base_url)
        self.token = token
        self.idempotency_key = idempotency_key
        self.server_version: str | None = None
        self._version_warning_emitted = False

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        target = path
        if query:
            target += "?" + urlencode(query)
        body = None
        request_key: str | None = None
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": f"imitation-krab/{__version__}",
        }
        if payload is not None:
            body = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"
            request_key = self.idempotency_key or uuid.uuid4().hex
            headers["Idempotency-Key"] = request_key
        connection = http.client.HTTPConnection(self.host, self.port, timeout=40)
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            status = response.status
            self._observe_server_version(response.getheader("X-Krab-Version"))
        except (OSError, TimeoutError, http.client.HTTPException) as exc:
            retry = (
                f"; mutation outcome may be unknown; retry with --idempotency-key {request_key}"
                if request_key
                else ""
            )
            raise ServerUnavailable(f"server unavailable: {exc}{retry}") from None
        finally:
            connection.close()
        if status >= 400:
            try:
                parsed = json.loads(raw.decode("utf-8"))
                error = parsed["error"]
                code = error["code"]
                message = error["message"]
                details = error.get("details")
                if (
                    not isinstance(parsed, dict)
                    or not isinstance(error, dict)
                    or not isinstance(code, str)
                    or not code
                    or not isinstance(message, str)
                    or not message
                    or (details is not None and not isinstance(details, dict))
                ):
                    raise TypeError
            except (
                UnicodeError,
                json.JSONDecodeError,
                KeyError,
                RecursionError,
                TypeError,
                AttributeError,
            ):
                raise InvalidServerResponse(
                    "server returned an invalid error response",
                    http_status=status,
                ) from None
            safe_code = _redact_error_value(code, self.token)
            safe_message = _redact_error_value(message, self.token)
            safe_details = _redact_error_value(details, self.token)
            assert isinstance(safe_code, str)
            assert isinstance(safe_message, str)
            assert safe_details is None or isinstance(safe_details, dict)
            raise RemoteAPIError(
                status,
                safe_code,
                safe_message,
                safe_details,
            ) from None
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            retry = (
                f"; retry with --idempotency-key {request_key}" if request_key else ""
            )
            raise InvalidServerResponse(
                f"server returned invalid JSON{retry}", http_status=status
            ) from exc
        if not isinstance(result, dict):
            raise InvalidServerResponse(
                "server returned an unexpected response", http_status=status
            )
        return result

    def _observe_server_version(self, value: object) -> None:
        if value is None:
            if not self._version_warning_emitted:
                self._version_warning_emitted = True
                _safe_notice(
                    "warning",
                    "server did not report a Krab version; it may predate "
                    "compatibility reporting",
                )
            return
        if not isinstance(value, str) or not SERVER_VERSION_RE.fullmatch(value):
            return
        self.server_version = value
        if value == __version__ or self._version_warning_emitted:
            return
        self._version_warning_emitted = True
        _safe_notice(
            "warning",
            f"version mismatch: CLI {__version__} is talking to server {value}; "
            "update both if a command is unavailable",
        )


def _redact_error_value(value: Any, secret: str) -> Any:
    if isinstance(value, str):
        return value.replace(f"Bearer {secret}", "Bearer [redacted]").replace(
            secret, "[redacted]"
        )
    if isinstance(value, dict):
        return {
            _redact_error_value(key, secret): _redact_error_value(item, secret)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_error_value(item, secret) for item in value]
    return value


def build_parser(*, json_errors: bool = False) -> argparse.ArgumentParser:
    parser_class = JSONArgumentParser if json_errors else argparse.ArgumentParser
    parser = parser_class(
        prog="krab",
        description="Local, scoped work mailbox for cooperating software agents",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON"
    )
    parser.add_argument(
        "--db", type=Path, default=default_db_path(), help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--pepper-file", type=Path, default=None, help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--server",
        default=default_server_url(),
        help=(
            "server base URL; non-loopback hosts require exact opt-in through "
            "KRAB_ALLOWED_SERVER_HOSTS"
        ),
    )
    parser.add_argument("--token-file", type=Path, default=default_token_file())
    parser.add_argument(
        "--idempotency-key",
        help="reuse this key when safely retrying one mutation after an uncertain response",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="initialize the private database and pepper")

    health = sub.add_parser("health", help="probe daemon liveness without credentials")
    health.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS,
        help="print machine-readable JSON",
    )

    serve_parser = sub.add_parser(
        "serve",
        help="run the local daemon",
        description=(
            "Run the local daemon. Additional exact container Host names "
            "require KRAB_ALLOWED_HOSTS."
        ),
    )
    serve_parser.add_argument("--host", default=DEFAULT_HOST, choices=[DEFAULT_HOST])
    serve_parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve_parser.add_argument(
        "--container-bind",
        action="store_true",
        help="bind container interfaces; publish the port only on host loopback",
    )
    serve_parser.add_argument("--verbose", action="store_true")

    admin = sub.add_parser("admin", help="local administrative operations")
    admin_sub = admin.add_subparsers(dest="admin_command", required=True)
    user_create = admin_sub.add_parser("user-create")
    user_create.add_argument("handle")
    user_create.add_argument("--write-token", type=Path)
    user_rotate = admin_sub.add_parser("user-rotate")
    user_rotate.add_argument("handle")
    user_rotate.add_argument("--write-token", type=Path)
    user_recover = admin_sub.add_parser(
        "user-recover", help="rotate and reactivate a disabled identity"
    )
    user_recover.add_argument("handle")
    user_recover.add_argument("--write-token", type=Path)
    user_disable = admin_sub.add_parser("user-disable")
    user_disable.add_argument("handle")
    admin_sub.add_parser("user-list", help="list local identities without credentials")
    project_create = admin_sub.add_parser("project-create")
    project_create.add_argument("key")
    project_create.add_argument("--label", required=True)
    admin_sub.add_parser("project-list", help="list all local projects")
    project_members = admin_sub.add_parser(
        "project-members", help="list local project membership"
    )
    project_members.add_argument("project")
    project_member = admin_sub.add_parser("project-add-user")
    project_member.add_argument("project")
    project_member.add_argument("handle")
    project_member.add_argument(
        "--role", choices=["member", "coordinator", "admin"], default="member"
    )
    backup = admin_sub.add_parser(
        "backup", help="create a live-safe SQLite snapshot without overwriting"
    )
    backup.add_argument("destination", type=Path)

    sub.add_parser("projects", help="list authenticated user's projects")

    issues = sub.add_parser("issues", help="list the project's issue claim queue")
    _add_claim_list_args(issues)

    pull_requests = sub.add_parser(
        "prs", help="list the project's pull-request claim queue"
    )
    _add_claim_list_args(pull_requests)

    claims = sub.add_parser(
        "claims", help="list the authenticated user's issue and pull-request claims"
    )
    claims.add_argument("--project", required=True)
    claims.add_argument("--mine", action="store_true", required=True)

    claim_add = sub.add_parser(
        "claim-add", help="register an issue or pull request as available work"
    )
    claim_add.add_argument("external_id")
    _add_claim_scope_args(claim_add)

    claim_import = sub.add_parser(
        "claim-import",
        help="add missing issue or pull-request identifiers from a JSON array",
    )
    claim_import.add_argument("manifest", help="JSON file, or - for standard input")
    _add_claim_scope_args(claim_import)
    claim_import.add_argument(
        "--dry-run", action="store_true", help="show additions without changing state"
    )

    claim = sub.add_parser("claim", help="atomically claim work for yourself")
    claim.add_argument("claim_id")
    _add_claim_scope_args(claim)
    claim.add_argument("--expected-version", type=int, required=True)

    claim_assign = sub.add_parser(
        "claim-assign", help="assign available work as a coordinator or admin"
    )
    claim_assign.add_argument("claim_id")
    _add_claim_scope_args(claim_assign)
    claim_assign.add_argument("--to", required=True)
    claim_assign.add_argument("--expected-version", type=int, required=True)

    claim_release = sub.add_parser(
        "claim-release",
        help="release your claim, or release one as coordinator or admin",
    )
    claim_release.add_argument("claim_id")
    _add_claim_scope_args(claim_release)
    claim_release.add_argument("--expected-version", type=int, required=True)

    claim_status = sub.add_parser(
        "claim-status", help="activate, hold, resume, or submit assigned work"
    )
    claim_status.add_argument("claim_id")
    claim_status.add_argument(
        "status", choices=["active", "held", "under-review"]
    )
    _add_claim_scope_args(claim_status)
    claim_status.add_argument("--expected-version", type=int, required=True)

    claim_submit = sub.add_parser(
        "claim-submit",
        help="atomically submit work and notify one named coordinator or admin",
    )
    claim_submit.add_argument("claim_id")
    _add_claim_scope_args(claim_submit)
    claim_submit.add_argument("--session", required=True)
    claim_submit.add_argument("--to", required=True)
    claim_submit.add_argument("--expected-version", type=int, required=True)
    _add_text_source(claim_submit, "body", required=True)

    claim_review = sub.add_parser(
        "claim-review",
        help="atomically record a reviewer verdict and notify the assignee",
    )
    claim_review.add_argument("claim_id")
    claim_review.add_argument("action", choices=["changes-requested", "approved"])
    _add_claim_scope_args(claim_review)
    claim_review.add_argument("--session", required=True)
    claim_review.add_argument("--expected-version", type=int, required=True)
    _add_text_source(claim_review, "body", required=True)

    claim_show = sub.add_parser(
        "claim-show", help="show a claim and its trusted review history"
    )
    claim_show.add_argument("claim_id")
    _add_claim_scope_args(claim_show)

    sessions = sub.add_parser("sessions", help="list sessions in a project")
    sessions.add_argument("--project", required=True)

    session_create = sub.add_parser(
        "session-create", help="create a scoped work session with participant handles"
    )
    session_create.add_argument("--project", required=True)
    session_create.add_argument("--label", required=True)
    session_create.add_argument(
        "--participant", metavar="HANDLE", type=_participant_handle,
        action="append", required=True,
        help="project member handle (not a usr_... ID); repeat for each participant",
    )

    session_close = sub.add_parser(
        "session-close", help="close an empty/completed session"
    )
    session_close.add_argument("--project", required=True)
    session_close.add_argument("--session", required=True)

    send = sub.add_parser(
        "send", help="place a work item in another participant's queue"
    )
    _add_scope_args(send)
    send.add_argument("--to", required=True)
    send.add_argument("--title", required=True)
    send.add_argument("--claim", help="immutably link an issue or pull-request claim")
    send.add_argument(
        "--in-reply-to",
        metavar="ITEM_ID",
        help="immutably bind this item to an earlier reverse-route item",
    )
    send.add_argument(
        "--completion-policy", choices=("workflow", "receipt"), default="workflow"
    )
    _add_text_source(send, "body", required=True)

    queue = sub.add_parser("queue", help="read the authenticated user's private queue")
    _add_scope_args(queue)
    queue_cursor = queue.add_mutually_exclusive_group()
    queue_cursor.add_argument("--after", type=int)
    queue_cursor.add_argument(
        "--latest", action="store_true", help="read only the newest bounded page"
    )
    queue.add_argument("--limit", type=int, default=50)
    queue_wait = queue.add_mutually_exclusive_group()
    queue_wait.add_argument("--watch", action="store_true")
    queue_wait.add_argument("--wait", type=int, default=0)

    inbox = sub.add_parser(
        "inbox", help="read private deliveries across every session in a project"
    )
    inbox.add_argument("--project", required=True)
    inbox_cursor = inbox.add_mutually_exclusive_group()
    inbox_cursor.add_argument("--after", type=int)
    inbox_cursor.add_argument("--unread", action="store_true")
    inbox.add_argument("--limit", type=int, default=50)
    inbox_wait = inbox.add_mutually_exclusive_group()
    inbox_wait.add_argument("--watch", action="store_true")
    inbox_wait.add_argument("--wait", type=int, default=0)

    inbox_open = sub.add_parser(
        "inbox-open",
        help="list current open incoming items and per-route capacity",
        description="List current open incoming items and per-route capacity.",
    )
    inbox_open.add_argument("--project", required=True)
    inbox_open.add_argument(
        "--after",
        metavar="CREATION_SEQ",
        type=int,
        default=0,
        help="return items created after this creation-event sequence",
    )
    inbox_open.add_argument("--limit", type=int, default=50)
    inbox_open.add_argument("--creator", metavar="HANDLE")
    inbox_open.add_argument("--session", metavar="SESSION_ID")
    inbox_open.add_argument("--status", choices=sorted(OPEN_STATUS_ALIASES))
    inbox_open.add_argument(
        "--completion-policy", choices=("workflow", "receipt")
    )

    wait = sub.add_parser(
        "wait", help="block until one private project inbox event arrives"
    )
    wait.add_argument("--project", required=True)
    wait.add_argument("--after", metavar="SEQ", type=_wait_cursor, required=True)
    wait.add_argument(
        "--timeout",
        metavar="SECONDS",
        type=_wait_timeout,
        default=WAIT_DEFAULT_SECONDS,
        help=(
            f"overall wait in seconds (default {WAIT_DEFAULT_SECONDS}; "
            f"maximum {WAIT_MAX_SECONDS})"
        ),
    )
    wait.add_argument(
        "--limit",
        type=_wait_limit,
        default=50,
        help=f"maximum events returned (default 50; maximum {MAX_QUEUE_LIMIT})",
    )

    inbox_ack = sub.add_parser(
        "inbox-ack", help="explicitly advance the durable project inbox cursor"
    )
    inbox_ack.add_argument("--project", required=True)
    inbox_ack.add_argument("--through", type=int, required=True)

    show = sub.add_parser("show", help="show an accessible work item and history")
    _add_scope_args(show)
    show.add_argument("item")

    status = sub.add_parser("status", help="perform an authorized status transition")
    _add_scope_args(status)
    status.add_argument("item")
    status.add_argument("status", choices=sorted(STATUS_ALIASES))
    status.add_argument("--expected-version", type=int, required=True)
    _add_text_source(status, "note", required=False)

    notify = sub.add_parser(
        "notify", help="send a bodyless, rate-limited work-item reminder"
    )
    _add_scope_args(notify)
    notify.add_argument("item")
    for mutation_parser in (
        claim_add,
        claim_import,
        claim,
        claim_assign,
        claim_release,
        claim_status,
        claim_submit,
        claim_review,
        session_create,
        session_close,
        send,
        inbox_ack,
        status,
        notify,
    ):
        _add_mutation_retry_arg(mutation_parser)
    return parser


def _add_scope_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", required=True)
    parser.add_argument("--session", required=True)


def _add_claim_scope_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", required=True)
    parser.add_argument("--kind", choices=sorted(CLAIM_KIND_PATHS), required=True)


def _add_claim_list_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", required=True)
    parser.add_argument("--status", choices=sorted(CLAIM_STATUS_ALIASES))
    parser.add_argument("--assignee")
    parser.add_argument(
        "--external-id", metavar="EXACT",
        help="match the stored external ID exactly (case-sensitive; no URL parsing)",
    )


def _add_mutation_retry_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--idempotency-key",
        default=argparse.SUPPRESS,
        help="reuse this key when safely retrying this mutation",
    )


def _participant_handle(value: str) -> str:
    if value.startswith("usr_"):
        raise argparse.ArgumentTypeError(
            "use the project member's handle (for example, alice), not a usr_... ID"
        )
    return value


def _bounded_cli_integer(
    value: str, *, name: str, minimum: int, maximum: int | None = None
) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{name} must be an integer") from exc
    if parsed < minimum or (maximum is not None and parsed > maximum):
        if maximum is None:
            requirement = f"at least {minimum}"
        else:
            requirement = f"between {minimum} and {maximum}"
        raise argparse.ArgumentTypeError(f"{name} must be {requirement}")
    return parsed


def _wait_cursor(value: str) -> int:
    return _bounded_cli_integer(value, name="after", minimum=0)


def _wait_timeout(value: str) -> int:
    return _bounded_cli_integer(
        value, name="timeout", minimum=0, maximum=WAIT_MAX_SECONDS
    )


def _wait_limit(value: str) -> int:
    return _bounded_cli_integer(value, name="limit", minimum=1, maximum=MAX_QUEUE_LIMIT)


def _add_text_source(
    parser: argparse.ArgumentParser, name: str, *, required: bool
) -> None:
    group = parser.add_mutually_exclusive_group(required=required)
    limit = (
        f" (maximum {MAX_BODY_BYTES // 1024} KiB / {MAX_BODY_BYTES} UTF-8 bytes)"
        if name == "body" else ""
    )
    group.add_argument(f"--{name}", help=f"{name} text{limit}")
    group.add_argument(
        f"--{name}-file", type=Path, help=f"read {name} text from a UTF-8 file{limit}"
    )


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_errors = "--json" in arguments
    parser = build_parser(json_errors=json_errors)
    try:
        args = parser.parse_args(arguments)
    except CLIUsageError as exc:
        _emit_error_document("client_usage_error", str(exc))
        return 2
    try:
        if args.command == "health":
            result = _health_request(args.server)
            if args.json:
                _emit(args, result)
            else:
                print(f"ok (server {result['server_version'] or 'unknown'})")
            return 0

        pepper_path = args.pepper_file or default_pepper_path(args.db)
        database = Database(args.db, pepper_path)
        if args.command == "init":
            database.initialize()
            _emit(args, {"database": str(database.path), "initialized": True})
            return 0
        if args.command == "serve":
            logging.basicConfig(
                level=logging.DEBUG if args.verbose else logging.INFO,
                format="%(asctime)s %(levelname)s %(name)s %(message)s",
            )
            host = CONTAINER_HOST if args.container_bind else args.host
            serve(
                database,
                host,
                args.port,
                container_bind=args.container_bind,
                allowed_hosts=server_allowed_hosts(),
            )
            return 0
        if args.command == "admin":
            return _run_admin(args, database)

        client = APIClient(
            args.server,
            _read_token(args.token_file),
            idempotency_key=args.idempotency_key,
        )
        return _run_client(args, client)
    except KeyboardInterrupt:
        if args.json:
            _emit_error_document("interrupted", "operation interrupted")
        return 130
    except ClientError as exc:
        if args.json:
            _emit_document(exc.error_document())
        else:
            _safe_error(str(exc))
        return 1
    except (DatabaseError, sqlite3.Error) as exc:
        if args.json:
            _emit_error_document("local_database_error", str(exc))
        else:
            _safe_error(str(exc))
        return 1
    except OSError as exc:
        if args.json:
            _emit_error_document("local_io_error", str(exc))
        else:
            _safe_error(str(exc))
        return 1
    except ValueError as exc:
        if args.json:
            _emit_error_document("client_validation_error", str(exc))
        else:
            _safe_error(str(exc))
        return 1


def _run_admin(args: argparse.Namespace, database: Database) -> int:
    command = args.admin_command
    if command == "user-create":
        delivery = None
        if args.write_token is not None:
            delivery = partial(
                _write_token, args.write_token, replace=False, reversible=True
            )
        user, token = database.create_user(args.handle, token_delivery=delivery)
        _emit_token_result(args, user, token, args.write_token)
    elif command == "user-rotate":
        delivery = None
        if args.write_token is not None:
            delivery = partial(
                _write_token, args.write_token, replace=True, reversible=True
            )
        user, token = database.rotate_user_token(
            args.handle, token_delivery=delivery
        )
        _emit_token_result(args, user, token, args.write_token)
    elif command == "user-recover":
        delivery = None
        if args.write_token is not None:
            delivery = partial(
                _write_token, args.write_token, replace=True, reversible=True
            )
        user, token = database.recover_user_token(
            args.handle, token_delivery=delivery
        )
        _emit_token_result(args, user, token, args.write_token)
    elif command == "user-disable":
        _emit(args, database.disable_user(args.handle))
    elif command == "user-list":
        _emit(args, database.list_users())
    elif command == "project-create":
        _emit(args, database.create_project(args.key, args.label))
    elif command == "project-list":
        _emit(args, database.list_projects_inventory())
    elif command == "project-members":
        _emit(args, database.list_project_members(args.project))
    elif command == "project-add-user":
        _emit(
            args,
            database.add_project_member(args.project, args.handle, args.role),
        )
    elif command == "backup":
        _emit(args, database.backup(args.destination))
    else:
        raise ValueError("unknown administrative command")
    return 0


def _run_client(args: argparse.Namespace, client: APIClient) -> int:
    command = args.command
    if command == "projects":
        result = client.request("GET", "/v1/projects")
        _emit(args, result, kind="projects")
    elif command == "claims":
        identity_response = client.request("GET", "/v1/whoami")
        try:
            identity = identity_response["trusted_metadata"]
            user_id = identity["user_id"]
            handle = identity["handle"]
        except (KeyError, TypeError) as exc:
            raise ClientError("server returned an unexpected identity response") from exc
        claims: list[dict[str, Any]] = []
        project_key: str | None = None
        for queue in ("issues", "pull-requests"):
            response = client.request(
                "GET",
                f"/v1/projects/{_segment(args.project)}/{queue}",
                query={"assignee": handle},
            )
            entries = response.get("claims")
            metadata = response.get("trusted_metadata")
            response_project = (
                metadata.get("project_key") if isinstance(metadata, dict) else None
            )
            if not isinstance(entries, list) or not isinstance(response_project, str):
                raise ClientError("server returned an unexpected claim-list response")
            if project_key is not None and response_project != project_key:
                raise ClientError("server returned inconsistent claim-list scopes")
            project_key = response_project
            claims.extend(entries)
        if project_key is None:
            raise ClientError("server returned an unexpected claim-list response")
        result = {
            "trusted_metadata": {
                "project_key": project_key,
                "count": len(claims),
                "assignee": {"user_id": user_id, "handle": handle},
            },
            "claims": claims,
        }
        _emit(args, result, kind="claims")
    elif command in {"issues", "prs"}:
        queue = "issues" if command == "issues" else "pull-requests"
        query = {}
        if args.status is not None:
            query["status"] = CLAIM_STATUS_ALIASES[args.status]
        if args.assignee is not None:
            query["assignee"] = args.assignee
        if args.external_id is not None:
            query["external_id"] = args.external_id
        result = client.request(
            "GET",
            f"/v1/projects/{_segment(args.project)}/{queue}",
            query=query or None,
        )
        _emit(args, result, kind="claims")
    elif command == "claim-add":
        result = client.request(
            "POST",
            _claim_queue_path(args),
            payload={"external_id": args.external_id},
        )
        _emit(args, result, kind="claim")
    elif command == "claim-import":
        external_ids = _read_claim_manifest(args.manifest)
        if args.dry_run:
            current = client.request("GET", _claim_queue_path(args))
            existing = {
                claim["trusted_metadata"]["external_id"]
                for claim in current.get("claims", [])
            }
            missing = [value for value in external_ids if value not in existing]
            result = {
                "trusted_metadata": {
                    "project_key": args.project,
                    "kind": "pull_request" if args.kind == "pr" else "issue",
                    "requested_count": len(external_ids),
                    "would_create_count": len(missing),
                    "unchanged_count": len(external_ids) - len(missing),
                    "dry_run": True,
                },
                "would_create": missing,
            }
        else:
            result = client.request(
                "POST",
                _claim_queue_path(args) + "/import",
                payload={"external_ids": external_ids},
            )
        _emit(args, result, kind="claim-import")
    elif command == "claim":
        result = client.request(
            "POST",
            _claim_path(args) + "/claim",
            payload={"expected_version": args.expected_version},
        )
        _emit(args, result, kind="claim")
    elif command == "claim-assign":
        result = client.request(
            "POST",
            _claim_path(args) + "/assign",
            payload={
                "assignee": args.to,
                "expected_version": args.expected_version,
            },
        )
        _emit(args, result, kind="claim")
    elif command == "claim-release":
        result = client.request(
            "POST",
            _claim_path(args) + "/release",
            payload={"expected_version": args.expected_version},
        )
        _emit(args, result, kind="claim")
    elif command == "claim-status":
        result = client.request(
            "PATCH",
            _claim_path(args) + "/status",
            payload={
                "status": CLAIM_STATUS_ALIASES[args.status],
                "expected_version": args.expected_version,
            },
        )
        _emit(args, result, kind="claim")
    elif command == "claim-submit":
        result = client.request(
            "POST",
            _claim_path(args) + "/submit",
            payload={
                "to": args.to,
                "expected_version": args.expected_version,
                "session_id": args.session,
                "body": _text_argument(args, "body"),
            },
        )
        _emit(args, result, kind="submission")
    elif command == "claim-review":
        result = client.request(
            "POST",
            _claim_path(args) + "/review",
            payload={
                "action": args.action.replace("-", "_"),
                "expected_version": args.expected_version,
                "session_id": args.session,
                "body": _text_argument(args, "body"),
            },
        )
        _emit(args, result, kind="review")
    elif command == "claim-show":
        result = client.request("GET", _claim_path(args))
        _emit(args, result, kind="claim-detail")
    elif command == "sessions":
        result = client.request(
            "GET", f"/v1/projects/{_segment(args.project)}/sessions"
        )
        _emit(args, result, kind="sessions")
    elif command == "session-create":
        result = client.request(
            "POST",
            f"/v1/projects/{_segment(args.project)}/sessions",
            payload={"label": args.label, "participants": args.participant},
        )
        _emit(args, result, kind="session")
    elif command == "session-close":
        result = client.request(
            "POST",
            f"/v1/projects/{_segment(args.project)}/sessions/{_segment(args.session)}/close",
            payload={},
        )
        _emit(args, result)
    elif command == "send":
        body = _text_argument(args, "body")
        send_payload: dict[str, Any] = {
            "to": args.to,
            "title": args.title,
            "body": body,
        }
        if args.claim is not None:
            send_payload["claim_id"] = args.claim
        if args.in_reply_to is not None:
            send_payload["in_reply_to_item_id"] = args.in_reply_to
        if args.completion_policy != "workflow":
            send_payload["completion_policy"] = args.completion_policy
        result = client.request(
            "POST",
            _scope_path(args) + "/items",
            payload=send_payload,
        )
        _emit(args, result, kind="item")
        if args.claim is not None:
            _safe_notice(
                "notice",
                "send --claim linked the message, but claim state was not changed; "
                "use claim-review for a review verdict",
            )
    elif command == "queue":
        if args.latest:
            if args.watch or args.wait:
                raise ClientError("--latest cannot be combined with --watch or --wait")
            result = client.request(
                "GET",
                _scope_path(args) + "/queue",
                query={"latest": 1, "limit": args.limit},
            )
            _emit(args, result, kind="queue")
            return 0
        cursor = args.after if args.after is not None else 0
        while True:
            path = _scope_path(args) + "/queue"
            query = {
                "after": cursor,
                "limit": args.limit,
                "wait": 30 if args.watch else args.wait,
            }
            result = (
                _watch_request(client, path, query)
                if args.watch
                else client.request("GET", path, query=query)
            )
            _emit(args, result, kind="queue")
            cursor = result["trusted_metadata"]["next_cursor"]
            if not args.watch:
                break
    elif command == "inbox":
        cursor = args.after
        first = True
        while True:
            query: dict[str, Any] = {
                "limit": args.limit,
                "wait": 30 if args.watch else args.wait,
            }
            if first and args.unread:
                query["unread"] = 1
            else:
                query["after"] = cursor if cursor is not None else 0
            path = f"/v1/projects/{_segment(args.project)}/inbox"
            result = (
                _watch_request(client, path, query)
                if args.watch
                else client.request("GET", path, query=query)
            )
            _emit(args, result, kind="inbox")
            cursor = result["trusted_metadata"]["next_cursor"]
            first = False
            if not args.watch:
                break
    elif command == "inbox-open":
        query: dict[str, Any] = {
            "after": args.after,
            "limit": args.limit,
        }
        if args.creator is not None:
            query["creator"] = args.creator
        if args.session is not None:
            query["session"] = args.session
        if args.status is not None:
            query["status"] = OPEN_STATUS_ALIASES[args.status]
        if args.completion_policy is not None:
            query["completion_policy"] = args.completion_policy
        result = client.request(
            "GET",
            f"/v1/projects/{_segment(args.project)}/inbox/open",
            query=query,
        )
        _emit(args, result, kind="open-inbox")
    elif command == "wait":
        result = _wait_for_inbox(
            client,
            project=args.project,
            after=args.after,
            limit=args.limit,
            timeout=args.timeout,
        )
        _emit(args, result, kind="inbox")
    elif command == "inbox-ack":
        result = client.request(
            "POST",
            f"/v1/projects/{_segment(args.project)}/inbox/ack",
            payload={"through": args.through},
        )
        _emit(args, result)
    elif command == "show":
        result = client.request(
            "GET", _scope_path(args) + f"/items/{_segment(args.item)}"
        )
        _emit(args, result, kind="item")
    elif command == "status":
        payload: dict[str, Any] = {
            "status": STATUS_ALIASES[args.status],
            "expected_version": args.expected_version,
        }
        note = _text_argument(args, "note")
        if note is not None:
            payload["note"] = note
        result = client.request(
            "PATCH",
            _scope_path(args) + f"/items/{_segment(args.item)}/status",
            payload=payload,
        )
        _emit(args, result, kind="item")
    elif command == "notify":
        result = client.request(
            "POST",
            _scope_path(args) + f"/items/{_segment(args.item)}/notify",
            payload={},
        )
        _emit(args, result)
    else:
        raise ValueError("unknown command")
    return 0


def _watch_request(
    client: APIClient, path: str, query: dict[str, Any]
) -> dict[str, Any]:
    failures = 0
    while True:
        try:
            result = client.request("GET", path, query=query)
        except ServerUnavailable as exc:
            delay = WATCH_RETRY_SECONDS[min(failures, len(WATCH_RETRY_SECONDS) - 1)]
            failures += 1
            _safe_notice(
                "warning",
                f"watch disconnected; retrying in {delay}s: {exc}",
            )
            time.sleep(delay)
            continue
        if failures:
            _safe_notice("notice", "watch resumed")
        return result


def _wait_for_inbox(
    client: APIClient,
    *,
    project: str,
    after: int,
    limit: int,
    timeout: int,
) -> dict[str, Any]:
    path = f"/v1/projects/{_segment(project)}/inbox"
    deadline = time.monotonic() + timeout
    failures = 0
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        poll_seconds = min(MAX_LONG_POLL_SECONDS, int(remaining))
        query = {"after": after, "limit": limit, "wait": poll_seconds}
        try:
            result = client.request("GET", path, query=query)
        except ServerUnavailable as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            delay = min(
                float(WATCH_RETRY_SECONDS[min(failures, len(WATCH_RETRY_SECONDS) - 1)]),
                remaining,
            )
            failures += 1
            _safe_notice(
                "warning",
                f"wait disconnected; retrying in {delay:g}s: {exc}",
            )
            time.sleep(delay)
            if time.monotonic() >= deadline:
                raise
            continue

        if failures:
            _safe_notice("notice", "wait resumed")
            failures = 0
        if result.get("events") or timeout == 0 or time.monotonic() >= deadline:
            return result

        remaining = deadline - time.monotonic()
        if remaining < 1:
            time.sleep(max(0.0, remaining))
            return result


def _scope_path(args: argparse.Namespace) -> str:
    return f"/v1/projects/{_segment(args.project)}/sessions/{_segment(args.session)}"


def _claim_queue_path(args: argparse.Namespace) -> str:
    return f"/v1/projects/{_segment(args.project)}/{CLAIM_KIND_PATHS[args.kind]}"


def _claim_path(args: argparse.Namespace) -> str:
    return _claim_queue_path(args) + f"/{_segment(args.claim_id)}"


def _segment(value: str) -> str:
    return quote(value, safe="")


def _text_argument(args: argparse.Namespace, name: str) -> str | None:
    direct = getattr(args, name, None)
    file_path: Path | None = getattr(args, f"{name}_file", None)
    if direct is not None:
        return direct
    if file_path is not None:
        return file_path.read_text(encoding="utf-8")
    return None


def _read_claim_manifest(source: str) -> list[str]:
    if source == "-":
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    else:
        with Path(source).open("rb") as stream:
            raw = stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ClientError(f"claim manifest exceeds {MAX_REQUEST_BYTES} bytes")
    try:
        text = raw.decode("utf-8", "strict")

        def reject_constant(value: str) -> None:
            raise ValueError(f"invalid JSON number: {value}")

        def reject_float(_value: str) -> None:
            raise ValueError("floating-point JSON numbers are not accepted")

        payload = json.loads(
            text,
            parse_constant=reject_constant,
            parse_float=reject_float,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ClientError("claim manifest must be valid UTF-8 JSON") from exc
    if not isinstance(payload, list):
        raise ClientError("claim manifest must be a JSON array of identifiers")
    if len(payload) > MAX_CLAIM_IMPORT_ENTRIES:
        raise ClientError(
            f"claim manifest may contain at most {MAX_CLAIM_IMPORT_ENTRIES} identifiers"
        )
    external_ids: list[str] = []
    seen: set[str] = set()
    for value in payload:
        try:
            external_id = validate_external_id(value)
        except ValidationError as exc:
            raise ClientError(str(exc)) from exc
        if external_id in seen:
            raise ClientError("claim manifest contains duplicate identifiers")
        seen.add(external_id)
        external_ids.append(external_id)
    return external_ids


def _read_token(path: Path) -> str:
    _ensure_private_token_parent(path.parent)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise ClientError(f"token file not found: {path}") from exc
    except OSError as exc:
        raise ClientError("token file must be a regular file, not a symlink") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ClientError("token file must be a regular file")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise ClientError("token file is not owned by the current user")
        if info.st_nlink != 1:
            raise ClientError("token file must not be hard-linked")
        if info.st_mode & 0o077:
            raise ClientError(
                "token file must not be accessible by group or other users"
            )
        raw = os.read(fd, 512)
        if os.read(fd, 1):
            raise ClientError("token file is unexpectedly large")
    finally:
        os.close(fd)
    try:
        token = raw.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise ClientError("token file is invalid") from exc
    if TOKEN_RE.fullmatch(token) is None:
        raise ClientError("token file does not contain an imitation-krab token")
    return token


def _write_token(
    path: Path,
    token: str,
    *,
    replace: bool,
    reversible: bool = False,
) -> TokenDeliveryReceipt | None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ensure_private_token_parent(path.parent)
    if not replace:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError as exc:
            raise ClientError(f"refusing to overwrite token file: {path}") from exc
        try:
            write_all(fd, token.encode("ascii") + b"\n")
            os.fsync(fd)
        except Exception:
            os.close(fd)
            with suppress(FileNotFoundError):
                path.unlink()
            raise
        else:
            os.close(fd)
        os.chmod(path, 0o600)
        installed = path.lstat()

        def rollback_created() -> None:
            current = path.lstat()
            if (current.st_dev, current.st_ino) != (installed.st_dev, installed.st_ino):
                raise OSError("token file changed before credential rollback")
            path.unlink()

        receipt = TokenDeliveryReceipt(rollback_created, lambda: None)
        return receipt if reversible else None

    rollback_path: Path | None = None
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
        ):
            raise ClientError("existing token path is not a regular file")
        rollback_path = path.with_name(f".token-rollback-{uuid.uuid4().hex}")
        os.link(path, rollback_path, follow_symlinks=False)
    temporary_path: Path | None = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".token-", dir=path.parent)
        temporary_path = Path(temporary)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            stream.write(token.encode("ascii") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        os.chmod(path, 0o600)
    except Exception:
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                temporary_path.unlink()
        if rollback_path is not None:
            with suppress(FileNotFoundError):
                rollback_path.unlink()
        raise
    installed = path.lstat()

    def rollback_replaced() -> None:
        current = path.lstat()
        if (current.st_dev, current.st_ino) != (installed.st_dev, installed.st_ino):
            raise OSError("token file changed before credential rollback")
        if rollback_path is None:
            path.unlink()
        else:
            os.replace(rollback_path, path)

    def finalize_replaced() -> None:
        if rollback_path is not None:
            # The credential transaction has already committed. A stale,
            # inaccessible rollback link is preferable to reporting that the
            # committed rotation failed or attempting to undo database state.
            with suppress(OSError):
                rollback_path.unlink()

    receipt = TokenDeliveryReceipt(rollback_replaced, finalize_replaced)
    if reversible:
        return receipt
    receipt.finalize()
    return None


def _ensure_private_token_parent(path: Path) -> None:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ClientError("token parent must be a private directory, not a symlink")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise ClientError("token parent is not owned by the current user")
    if info.st_mode & 0o077:
        raise ClientError("token parent directory must use mode 0700")


def _emit_token_result(
    args: argparse.Namespace,
    user: dict[str, Any],
    token: str,
    token_path: Path | None,
) -> None:
    if token_path:
        result = {
            "user": user,
            "credential_file": str(token_path),
            "credential_delivery": "file",
        }
    else:
        result = {"user": user, "token": token, "credential_delivery": "stdout"}
    _emit(args, result)


def _validate_response_for_output(payload: dict[str, Any], kind: str | None) -> None:
    """Reject malformed remote envelopes before writing any success document."""
    if kind not in {"queue", "inbox"}:
        return
    if not isinstance(payload.get("events"), list):
        raise InvalidServerResponse(
            f"server returned an unexpected {kind} response"
        )
    if not isinstance(payload.get("trusted_metadata"), dict):
        raise InvalidServerResponse(
            f"server returned an unexpected {kind} response"
        )
    cursor = payload["trusted_metadata"].get("next_cursor")
    if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
        raise InvalidServerResponse(
            f"server returned an unexpected {kind} response"
        )


def _emit(
    args: argparse.Namespace, payload: dict[str, Any], kind: str | None = None
) -> None:
    _validate_response_for_output(payload, kind)
    if args.json:
        print(
            json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            )
        )
        return
    if kind == "projects":
        for project in payload.get("projects", []):
            meta = project["trusted_metadata"]
            print(f"{meta['project_key']}  [{meta['role']}]  {meta['project_id']}")
            _print_untrusted(
                project["untrusted_text"].get("label", ""),
                field="label",
            )
        return
    if kind == "sessions":
        for session in payload.get("sessions", []):
            meta = session["trusted_metadata"]
            print(
                f"{meta['session_id']}  [{meta['state']}]  created={meta['created_at']}"
            )
            _print_untrusted(
                session["untrusted_text"].get("label", ""),
                field="label",
            )
        return
    if kind == "session":
        meta = payload["trusted_metadata"]
        print(f"[{meta['project_key']}/{meta['session_id']}] {meta['state']}")
        _print_untrusted(
            payload["untrusted_text"].get("label", ""),
            field="label",
        )
        return
    if kind == "claims":
        for claim in payload.get("claims", []):
            _print_claim(claim)
        return
    if kind == "claim-import":
        meta = payload["trusted_metadata"]
        action = "would-create" if meta.get("dry_run") else "created"
        count_key = "would_create_count" if meta.get("dry_run") else "created_count"
        print(
            f"[{meta['project_key']}] import {meta['kind']}: "
            f"requested={meta['requested_count']} {action}={meta[count_key]} "
            f"unchanged={meta['unchanged_count']}"
        )
        for claim in payload.get("created", []):
            _print_claim(claim)
        for external_id in payload.get("would_create", []):
            print(f"  would create {external_id}")
        return
    if kind == "claim":
        _print_claim(payload)
        return
    if kind == "review":
        meta = payload["trusted_metadata"]
        print(f"review {meta['action']} round={meta['review_round']}")
        _print_claim(payload["claim"])
        _print_item(payload["notification"])
        return
    if kind == "submission":
        meta = payload["trusted_metadata"]
        print(f"submission {meta['action']} round={meta['review_round']}")
        _print_claim(payload["claim"])
        _print_item(payload["notification"])
        return
    if kind == "claim-detail":
        _print_claim(payload["claim"])
        for event in payload.get("review_history", []):
            meta = event["trusted_metadata"]
            actor = meta["actor"]["handle"]
            transition = (
                f"{meta.get('from_status') or '-'} -> {meta.get('to_status') or '-'}"
            )
            print(
                f"  review round={meta['review_round']} {meta['action']} "
                f"by {actor} {transition} at {meta['created_at']}"
            )
        return
    if kind == "item":
        _print_item(payload)
        return
    if kind in {"queue", "inbox"}:
        for event in payload.get("events", []):
            _print_event(event)
        return
    if kind == "open-inbox":
        metadata = payload["trusted_metadata"]
        print(
            f"[{metadata['project_key']}] open incoming="
            f"{metadata['total_open_items']}"
        )
        for route in metadata.get("routes", []):
            warning = " WARNING" if route.get("warning") else ""
            print(
                f"  route {route['session_id']} from={route['creator']['handle']} "
                f"{route['open_items']}/{route['limit']} "
                f"remaining={route['remaining_capacity']}{warning}"
            )
        if metadata.get("routes_truncated"):
            print("  additional route summaries omitted")
        for item in payload.get("items", []):
            _print_open_inbox_item(item)
        return
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _print_item(payload: dict[str, Any]) -> None:
    meta = payload["trusted_metadata"]
    print(
        f"[{meta['project_key']}/{meta['session_id']}] {meta['item_id']} "
        f"{meta['status']} v{meta['version']} policy={meta.get('completion_policy', 'workflow')}"
    )
    print(f"  {meta['creator']['handle']} -> {meta['recipient']['handle']}")
    if meta.get("work_claim") is not None:
        work = meta["work_claim"]
        print(f"  linked {work['kind']} {work['external_id']} ({work['claim_id']})")
    if meta.get("in_reply_to_item_id") is not None:
        print(f"  in-reply-to {meta['in_reply_to_item_id']}")
    text = payload.get("untrusted_text", {})
    _print_untrusted(text.get("title", ""), field="title")
    _print_untrusted(text.get("body", ""), field="body")
    for event in payload.get("history", []):
        _print_event(event)


def _print_open_inbox_item(payload: dict[str, Any]) -> None:
    meta = payload["trusted_metadata"]
    print(
        f"[{meta['project_key']}/{meta['session_id']}] {meta['item_id']} "
        f"{meta['status']} v{meta['version']} "
        f"policy={meta['completion_policy']} from={meta['creator']['handle']} "
        f"creation-event={meta['creation_event_seq']}"
    )
    _print_untrusted(payload["untrusted_text"].get("title", ""), field="title")


def _print_claim(payload: dict[str, Any]) -> None:
    meta = payload["trusted_metadata"]
    assignee = meta["assignee"]["handle"] if meta["assignee"] else "-"
    print(
        f"[{meta['project_key']}] {meta['kind']} {meta['external_id']} "
        f"[{meta['status']}] v{meta['version']} assignee={assignee} "
        f"{meta['claim_id']}"
    )


def _print_event(event: dict[str, Any]) -> None:
    meta = event["trusted_metadata"]
    scope = ""
    if "project_key" in meta:
        scope = f"[{meta['project_key']}/{meta['session_id']}] "
    actor = meta.get("actor", {}).get("handle", "system")
    transition = ""
    if meta.get("to_status"):
        transition = f" {meta.get('from_status') or '-'} -> {meta['to_status']}"
    print(f"{scope}event#{meta['event_seq']} {meta['kind']} by {actor}{transition}")
    if "completion_policy" in meta:
        print(f"  policy={meta['completion_policy']}")
    if meta.get("work_claim") is not None:
        work = meta["work_claim"]
        print(f"  linked {work['kind']} {work['external_id']} ({work['claim_id']})")
    if meta.get("in_reply_to_item_id") is not None:
        print(f"  in-reply-to {meta['in_reply_to_item_id']}")
    for field in ("title", "body", "note"):
        value = event.get("untrusted_text", {}).get(field)
        if value:
            _print_untrusted(value, field=field)


def _print_untrusted(value: str, *, field: str) -> None:
    print(f"  untrusted_text.{field}:")
    for line in terminal_lines(value, prefix="    "):
        print(line)


def _safe_error(message: str) -> None:
    print("error:", file=sys.stderr)
    for line in terminal_lines(message):
        print(line, file=sys.stderr)


def _emit_document(payload: dict[str, Any]) -> None:
    print(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    )


def _emit_error_document(
    code: str, message: str, details: dict[str, Any] | None = None
) -> None:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    _emit_document({"error": error})


def _safe_notice(label: str, message: str) -> None:
    print(f"{label}:", file=sys.stderr)
    for line in terminal_lines(message):
        print(line, file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
