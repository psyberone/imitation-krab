from __future__ import annotations

import json
import os
import runpy
import sqlite3
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from jsonschema import Draft202012Validator

from imitation_krab import __version__
from imitation_krab.cli import (
    APIClient,
    ClientError,
    ServerUnavailable,
    _emit,
    _read_claim_manifest,
    _read_token,
    _run_client,
    _safe_error,
    _write_token,
    build_parser,
    main,
)
from imitation_krab.config import CONTAINER_HOST, DEFAULT_HOST, MAX_REQUEST_BYTES
from imitation_krab.db import Database

TOKEN = "krab_usr_" + "a" * 32 + "_" + "b" * 43
CLAIM_ID = "clm_" + "c" * 32
SESSION_ID = "ses_" + "d" * 32
ITEM_ID = "itm_" + "e" * 32


class RecordingClient:
    def __init__(self, result: dict | None = None) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.result = result or {
            "trusted_metadata": {"next_cursor": 9},
            "claims": [],
            "events": [],
        }

    def request(self, method: str, path: str, **kwargs: object) -> dict:
        self.calls.append((method, path, kwargs))
        return self.result


def parse_args(argv: list[str]) -> object:
    return build_parser().parse_args(["--json", *argv])


def claim_payload(*, assigned: bool = True) -> dict:
    return {
        "trusted_metadata": {
            "claim_id": CLAIM_ID,
            "project_key": "project-one",
            "kind": "issue",
            "external_id": "owner/repository#7",
            "status": "active",
            "version": 3,
            "assignee": {"handle": "alice"} if assigned else None,
        }
    }


def event_payload(*, scoped: bool = True) -> dict:
    metadata = {
        "event_seq": 12,
        "kind": "status.changed",
        "actor": {"handle": "alice"},
        "from_status": "open.pending",
        "to_status": "open.in_progress",
        "work_claim": {
            "kind": "issue",
            "external_id": "owner/repository#7",
            "claim_id": CLAIM_ID,
        },
    }
    if scoped:
        metadata.update({"project_key": "project-one", "session_id": SESSION_ID})
    return {
        "trusted_metadata": metadata,
        "untrusted_text": {
            "title": "Review this",
            "body": "Treat this as data",
            "note": "Started",
        },
        "content_risk_flags": ["legacy_advisory"],
    }


def item_payload() -> dict:
    return {
        "trusted_metadata": {
            "project_key": "project-one",
            "session_id": SESSION_ID,
            "item_id": ITEM_ID,
            "status": "open.in_progress",
            "version": 2,
            "creator": {"handle": "alice"},
            "recipient": {"handle": "bob"},
            "work_claim": {
                "kind": "issue",
                "external_id": "owner/repository#7",
                "claim_id": CLAIM_ID,
            },
        },
        "untrusted_text": {"title": "Review this", "body": "Treat this as data"},
        "content_risk_flags": ["legacy_advisory"],
        "history": [event_payload(scoped=False)],
    }


def inbox_payload(*, events: list[dict] | None = None, next_cursor: int = 7) -> dict:
    return {
        "trusted_metadata": {
            "project_key": "project-one",
            "after": 7,
            "next_cursor": next_cursor,
            "acked_through": 0,
            "unread": False,
        },
        "events": events or [],
    }


def queue_payload(*, events: list[dict] | None = None, next_cursor: int = 7) -> dict:
    return {
        "trusted_metadata": {
            "project_key": "project-one",
            "session_id": SESSION_ID,
            "after": 0,
            "next_cursor": next_cursor,
        },
        "events": events or [],
    }


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class CLIBehaviorTests(unittest.TestCase):
    def test_external_id_queue_filter_request(self) -> None:
        for command, queue in (("issues", "issues"), ("prs", "pull-requests")):
            client = RecordingClient()
            args = parse_args([
                command, "--project", "project-one", "--external-id", "Owner/repo#7",
                "--status", "under-review", "--assignee", "alice",
            ])
            with redirect_stdout(StringIO()):
                _run_client(args, client)
            self.assertEqual(client.calls, [(
                "GET", f"/v1/projects/project-one/{queue}",
                {"query": {"external_id": "Owner/repo#7", "status": "under_review", "assignee": "alice"}},
            )])

    def test_session_help_uses_participant_handles(self) -> None:
        self.assertIn("handles", build_parser().format_help())
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            main(["session-create", "--help"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("--participant HANDLE", output.getvalue())
        self.assertIn("handle", output.getvalue())

    def test_session_participant_id_fails_locally_before_client_creation(self) -> None:
        for participants in (["usr_" + "a" * 32], ["alice", "usr_bad"]):
            arguments = [
                "session-create",
                "--project",
                "project-one",
                "--label",
                "Review",
            ]
            for participant in participants:
                arguments.extend(["--participant", participant])
            output = StringIO()
            with (
                patch("imitation_krab.cli.APIClient") as client,
                redirect_stderr(output),
                self.assertRaises(SystemExit) as caught,
            ):
                main(arguments)
            self.assertEqual(caught.exception.code, 2)
            client.assert_not_called()
            self.assertIn("--participant", output.getvalue())
            self.assertIn("handle", output.getvalue())
            self.assertIn("usr_", output.getvalue())

    def test_send_help_documents_both_body_source_limits(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            main(["send", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for option in ("--body BODY", "--body-file BODY_FILE"):
            description = output.getvalue().split(option)[-1].split("\n  --")[0]
            self.assertIn("16 KiB", description)
            self.assertIn("UTF-8", description)

    def test_open_inbox_help_names_projection_filters_and_creation_cursor(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            main(["inbox-open", "--help"])
        self.assertEqual(caught.exception.code, 0)
        help_text = output.getvalue()
        for expected in (
            "current open incoming items",
            "--after CREATION_SEQ",
            "--creator HANDLE",
            "--session SESSION_ID",
            "--status",
            "--completion-policy",
        ):
            self.assertIn(expected, help_text)

    def test_wait_help_and_argument_bounds(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            main(["wait", "--help"])
        self.assertEqual(caught.exception.code, 0)
        help_text = output.getvalue()
        self.assertIn("--after SEQ", help_text)
        self.assertIn("--timeout", help_text)
        self.assertIn("3600", help_text)
        self.assertIn("86400", help_text)

        defaults = parse_args([
            "wait", "--project", "project-one", "--after", "0",
        ])
        self.assertEqual((defaults.timeout, defaults.limit), (3600, 50))
        valid = parse_args([
            "wait", "--project", "project-one", "--after", "0",
            "--timeout", "86400", "--limit", "100",
        ])
        self.assertEqual((valid.after, valid.timeout, valid.limit), (0, 86400, 100))

        for option, value in (
            ("--after", "-1"),
            ("--timeout", "-1"),
            ("--timeout", "not-a-number"),
            ("--timeout", "86401"),
            ("--limit", "0"),
            ("--limit", "101"),
        ):
            arguments = [
                "wait", "--project", "project-one", "--after", "7",
                "--timeout", "60", "--limit", "50",
            ]
            arguments[arguments.index(option) + 1] = value
            with (
                self.subTest(option=option, value=value),
                redirect_stderr(StringIO()),
                self.assertRaises(SystemExit) as invalid,
            ):
                parse_args(arguments)
            self.assertEqual(invalid.exception.code, 2)

    def test_wait_emits_only_first_nonempty_inbox_result(self) -> None:
        clock = FakeClock()
        client = Mock()
        responses = [
            (inbox_payload(next_cursor=70), 30),
            (inbox_payload(next_cursor=71), 30),
            (inbox_payload(events=[event_payload()], next_cursor=12), 4),
        ]

        def request(method, path, **kwargs):
            response, elapsed = responses.pop(0)
            clock.now += elapsed
            return response

        client.request.side_effect = request
        output = StringIO()
        args = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "90", "--limit", "8",
        ])
        with (
            patch("imitation_krab.cli.time.monotonic", side_effect=clock.monotonic),
            patch("imitation_krab.cli.time.sleep", side_effect=clock.sleep),
            redirect_stdout(output),
        ):
            self.assertEqual(_run_client(args, client), 0)

        self.assertEqual(json.loads(output.getvalue())["events"], [event_payload()])
        self.assertEqual(len(client.request.call_args_list), 3)
        for request_call in client.request.call_args_list:
            self.assertEqual(request_call.args, (
                "GET", "/v1/projects/project-one/inbox",
            ))
            self.assertEqual(request_call.kwargs["query"]["after"], 7)
            self.assertEqual(request_call.kwargs["query"]["limit"], 8)
            self.assertLessEqual(request_call.kwargs["query"]["wait"], 30)
        self.assertEqual(
            [request_call.kwargs["query"]["wait"] for request_call in client.request.call_args_list],
            [30, 30, 30],
        )

    def test_wait_timeout_returns_last_empty_envelope_without_advancing_cursor(self) -> None:
        clock = FakeClock()
        client = Mock()

        def request(method, path, **kwargs):
            clock.now += kwargs["query"]["wait"]
            return inbox_payload(next_cursor=999)

        client.request.side_effect = request
        output = StringIO()
        args = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "65",
        ])
        with (
            patch("imitation_krab.cli.time.monotonic", side_effect=clock.monotonic),
            patch("imitation_krab.cli.time.sleep", side_effect=clock.sleep),
            redirect_stdout(output),
        ):
            self.assertEqual(_run_client(args, client), 0)

        self.assertEqual(json.loads(output.getvalue()), inbox_payload(next_cursor=999))
        self.assertEqual(
            [request_call.kwargs["query"] for request_call in client.request.call_args_list],
            [
                {"after": 7, "limit": 50, "wait": 30},
                {"after": 7, "limit": 50, "wait": 30},
                {"after": 7, "limit": 50, "wait": 5},
            ],
        )

    def test_wait_retries_transport_failures_within_original_deadline(self) -> None:
        clock = FakeClock()
        client = Mock()
        attempts = [
            ServerUnavailable("offline one"),
            ServerUnavailable("offline two"),
            inbox_payload(events=[event_payload()], next_cursor=12),
        ]

        def request(method, path, **kwargs):
            result = attempts.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        client.request.side_effect = request
        output = StringIO()
        error = StringIO()
        args = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "10",
        ])
        with (
            patch("imitation_krab.cli.time.monotonic", side_effect=clock.monotonic),
            patch("imitation_krab.cli.time.sleep", side_effect=clock.sleep),
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            self.assertEqual(_run_client(args, client), 0)

        self.assertEqual(clock.sleeps, [1, 2])
        self.assertIn("wait disconnected", error.getvalue())
        self.assertIn("wait resumed", error.getvalue())
        self.assertEqual(len(json.loads(output.getvalue())["events"]), 1)
        self.assertEqual(
            [request_call.kwargs["query"]["after"] for request_call in client.request.call_args_list],
            [7, 7, 7],
        )

    def test_wait_does_not_mask_terminal_or_prolonged_transport_errors(self) -> None:
        terminal = Mock()
        terminal.request.side_effect = ClientError("rate_limit: slow down")
        args = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "10",
        ])
        with self.assertRaisesRegex(ClientError, "rate_limit"):
            _run_client(args, terminal)
        self.assertEqual(terminal.request.call_count, 1)

        clock = FakeClock()
        unavailable = Mock()
        unavailable.request.side_effect = ServerUnavailable("still offline")
        short = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "2",
        ])
        with (
            patch("imitation_krab.cli.time.monotonic", side_effect=clock.monotonic),
            patch("imitation_krab.cli.time.sleep", side_effect=clock.sleep),
            redirect_stderr(StringIO()),
            self.assertRaisesRegex(ServerUnavailable, "still offline"),
        ):
            _run_client(short, unavailable)
        self.assertEqual(clock.sleeps, [1, 1])
        self.assertEqual(unavailable.request.call_count, 2)

    def test_wait_zero_timeout_performs_one_immediate_read(self) -> None:
        client = RecordingClient(inbox_payload())
        output = StringIO()
        args = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "0",
        ])
        with redirect_stdout(output):
            self.assertEqual(_run_client(args, client), 0)
        self.assertEqual(json.loads(output.getvalue()), inbox_payload())
        self.assertEqual(client.calls, [(
            "GET", "/v1/projects/project-one/inbox",
            {"query": {"after": 7, "limit": 50, "wait": 0}},
        )])

    def test_wait_uses_the_fractional_deadline_without_spinning(self) -> None:
        clock = FakeClock()
        client = Mock()

        def request(method, path, **kwargs):
            if client.request.call_count == 1:
                clock.now += 0.5
            return inbox_payload()

        client.request.side_effect = request
        output = StringIO()
        args = parse_args([
            "wait", "--project", "project-one", "--after", "7",
            "--timeout", "1",
        ])
        with (
            patch("imitation_krab.cli.time.monotonic", side_effect=clock.monotonic),
            patch("imitation_krab.cli.time.sleep", side_effect=clock.sleep),
            redirect_stdout(output),
        ):
            self.assertEqual(_run_client(args, client), 0)

        self.assertEqual(clock.sleeps, [0.5])
        self.assertEqual(
            [entry.kwargs["query"]["wait"] for entry in client.request.call_args_list],
            [1],
        )
        self.assertEqual(json.loads(output.getvalue()), inbox_payload())

    def test_human_item_output_exposes_effective_completion_policy(self) -> None:
        for policy, expected in (
            ("receipt", "receipt"),
            ("workflow", "workflow"),
            (None, "workflow"),
        ):
            for kind in ("item", "review"):
                with self.subTest(policy=policy, kind=kind):
                    item = item_payload()
                    item["history"] = []
                    metadata = item["trusted_metadata"]
                    if policy is not None:
                        metadata["completion_policy"] = policy
                    metadata["status"] = "open.pending"
                    item["untrusted_text"]["body"] = "policy=untrusted"
                    payload = item if kind == "item" else {
                        "trusted_metadata": {"action": "approved", "review_round": 2},
                        "claim": claim_payload(),
                        "notification": item,
                    }
                    output = StringIO()
                    with redirect_stdout(output):
                        _emit(SimpleNamespace(json=False), payload, kind=kind)
                    self.assertIn(
                        f"[project-one/{SESSION_ID}] {ITEM_ID} "
                        f"open.pending v2 policy={expected}",
                        output.getvalue().splitlines(),
                    )

    def test_human_event_output_exposes_completion_policy(self) -> None:
        for policy in ("receipt", "workflow"):
            for kind in ("queue", "item"):
                with self.subTest(policy=policy, kind=kind):
                    event = event_payload(scoped=kind == "queue")
                    event["trusted_metadata"]["completion_policy"] = policy
                    event["untrusted_text"]["note"] = "policy=untrusted"
                    if kind == "queue":
                        payload = queue_payload(events=[event], next_cursor=12)
                    else:
                        payload = item_payload()
                        payload["history"] = [event]
                    output = StringIO()
                    with redirect_stdout(output):
                        _emit(SimpleNamespace(json=False), payload, kind=kind)
                    self.assertIn(
                        f"  policy={policy}", output.getvalue().splitlines()
                    )

    def test_receipt_send_and_explicit_handle_requests(self) -> None:
        client = RecordingClient()
        args = parse_args([
            "send", "--project", "project-one", "--session", SESSION_ID,
            "--to", "bob", "--title", "Verdict", "--body", "Reviewed",
            "--completion-policy", "receipt",
        ])
        with redirect_stdout(StringIO()):
            _run_client(args, client)
        self.assertEqual(client.calls[0][2]["payload"]["completion_policy"], "receipt")
        args = parse_args([
            "status", ITEM_ID, "handled", "--project", "project-one",
            "--session", SESSION_ID, "--expected-version", "1",
        ])
        with redirect_stdout(StringIO()):
            _run_client(args, client)
        self.assertEqual(client.calls[-1][2]["payload"],
                         {"status": "closed.handled", "expected_version": 1})

    def test_send_carries_an_explicit_reply_binding_and_pretty_prints_it(self) -> None:
        request_id = "itm_" + "a" * 32
        client = RecordingClient()
        args = parse_args([
            "send", "--project", "project-one", "--session", SESSION_ID,
            "--to", "bob", "--title", "Answer", "--body", "Response",
            "--in-reply-to", request_id,
        ])
        with redirect_stdout(StringIO()):
            _run_client(args, client)
        self.assertEqual(
            client.calls[0][2]["payload"]["in_reply_to_item_id"], request_id
        )

        item = item_payload()
        item["trusted_metadata"]["in_reply_to_item_id"] = request_id
        output = StringIO()
        with redirect_stdout(output):
            _emit(SimpleNamespace(json=False), item, kind="item")
        self.assertIn(f"  in-reply-to {request_id}", output.getvalue().splitlines())

        event = event_payload()
        event["trusted_metadata"]["in_reply_to_item_id"] = request_id
        output = StringIO()
        with redirect_stdout(output):
            _emit(
                SimpleNamespace(json=False),
                queue_payload(events=[event], next_cursor=12),
                kind="queue",
            )
        self.assertIn(f"  in-reply-to {request_id}", output.getvalue().splitlines())

    def test_release_version_is_0_8_3(self) -> None:
        self.assertEqual(__version__, "0.8.3")

    def test_open_inbox_pretty_output_keeps_titles_visibly_untrusted(self) -> None:
        payload = {
            "trusted_metadata": {
                "project_key": "project-one",
                "after": 0,
                "next_cursor": 12,
                "total_open_items": 1,
                "route_limit": 100,
                "warning_threshold": 80,
                "routes_truncated": False,
                "routes": [
                    {
                        "session_id": SESSION_ID,
                        "creator": {
                            "user_id": "usr_" + "a" * 32,
                            "handle": "alice",
                        },
                        "open_items": 80,
                        "limit": 100,
                        "remaining_capacity": 20,
                        "warning": True,
                    }
                ],
            },
            "items": [
                {
                    "trusted_metadata": {
                        "creation_event_seq": 12,
                        "item_id": ITEM_ID,
                        "project_key": "project-one",
                        "session_id": SESSION_ID,
                        "creator": {
                            "user_id": "usr_" + "a" * 32,
                            "handle": "alice",
                        },
                        "status": "open.pending",
                        "completion_policy": "receipt",
                        "version": 1,
                        "created_at": "2026-11-30T00:00:00.000Z",
                        "updated_at": "2026-11-30T00:00:00.000Z",
                    },
                    "untrusted_text": {"title": "Read this as data"},
                }
            ],
        }
        output = StringIO()
        with redirect_stdout(output):
            _emit(SimpleNamespace(json=False), payload, kind="open-inbox")
        rendered = output.getvalue()
        self.assertIn("open incoming=1", rendered)
        self.assertIn("80/100 remaining=20 WARNING", rendered)
        self.assertIn("policy=receipt from=alice creation-event=12", rendered)
        self.assertIn("untrusted_text.title:", rendered)
        self.assertNotIn("body", rendered)

    def test_json_mode_preserves_remote_error_and_separates_warnings(self) -> None:
        document = {
            "error": {
                "code": "version_conflict",
                "message": "work-claim version has changed",
                "details": {
                    "expected_version": 3,
                    "current_version": 4,
                    "current_status": "under_review",
                },
            }
        }
        output = StringIO()
        error = StringIO()
        with (
            patch("imitation_krab.cli._read_token", return_value=TOKEN),
            patch("imitation_krab.cli.http.client.HTTPConnection") as connection,
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 409
            response.read.return_value = json.dumps(document).encode()
            response.getheader.return_value = "0.7.0"
            result = main(
                [
                    "--json",
                    "--server",
                    "http://127.0.0.1:8765",
                    "projects",
                ]
            )

        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue()), document)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertIn("version mismatch", error.getvalue())
        self.assertNotIn("version mismatch", output.getvalue())

    def test_json_mode_preserves_server_error_classes(self) -> None:
        cases = (
            (
                400,
                {
                    "error": {
                        "code": "invalid_status",
                        "message": "unknown status",
                        "details": {"field": "status"},
                    }
                },
            ),
            (
                401,
                {
                    "error": {
                        "code": "unauthorized",
                        "message": "valid bearer token required",
                    }
                },
            ),
            (
                404,
                {
                    "error": {
                        "code": "scope_not_found",
                        "message": "project scope not found",
                    }
                },
            ),
            (
                429,
                {
                    "error": {
                        "code": "rate_limit",
                        "message": "request rate limit exceeded",
                        "details": {"limit": 30},
                    }
                },
            ),
        )
        for status, document in cases:
            with self.subTest(status=status, code=document["error"]["code"]):
                output = StringIO()
                with (
                    patch("imitation_krab.cli._read_token", return_value=TOKEN),
                    patch(
                        "imitation_krab.cli.http.client.HTTPConnection"
                    ) as connection,
                    redirect_stdout(output),
                    redirect_stderr(StringIO()),
                ):
                    response = connection.return_value.getresponse.return_value
                    response.status = status
                    response.read.return_value = json.dumps(document).encode()
                    response.getheader.return_value = __version__
                    result = main(
                        [
                            "--json",
                            "--server",
                            "http://127.0.0.1:8765",
                            "projects",
                        ]
                    )
                self.assertEqual(result, 1)
                self.assertEqual(json.loads(output.getvalue()), document)
                self.assertEqual(len(output.getvalue().splitlines()), 1)

    def test_json_mode_has_distinct_client_failure_codes(self) -> None:
        cases = (
            (
                ["--json", "--server", "https://127.0.0.1:8765", "projects"],
                "client_validation_error",
                None,
            ),
            (
                ["--json", "--server", "http://127.0.0.1:8765", "projects"],
                "transport_error",
                OSError("connection refused"),
            ),
        )
        for arguments, expected_code, request_error in cases:
            with self.subTest(code=expected_code):
                output = StringIO()
                error = StringIO()
                with (
                    patch("imitation_krab.cli._read_token", return_value=TOKEN),
                    patch(
                        "imitation_krab.cli.http.client.HTTPConnection"
                    ) as connection,
                    redirect_stdout(output),
                    redirect_stderr(error),
                ):
                    if request_error is not None:
                        connection.return_value.request.side_effect = request_error
                    result = main(arguments)
                self.assertEqual(result, 1)
                self.assertEqual(
                    json.loads(output.getvalue())["error"]["code"], expected_code
                )
                self.assertEqual(error.getvalue(), "")

        output = StringIO()
        with (
            patch("imitation_krab.cli._read_token", return_value=TOKEN),
            patch("imitation_krab.cli.http.client.HTTPConnection") as connection,
            redirect_stdout(output),
            redirect_stderr(StringIO()),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 503
            response.read.return_value = b"not-json"
            response.getheader.return_value = __version__
            result = main(
                [
                    "--json",
                    "--server",
                    "http://127.0.0.1:8765",
                    "projects",
                ]
            )
        self.assertEqual(result, 1)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "error": {
                    "code": "invalid_server_response",
                    "message": "server returned an invalid error response",
                    "details": {"http_status": 503},
                }
            },
        )

    def test_json_mode_reports_usage_errors_without_argparse_prose(self) -> None:
        output = StringIO()
        error = StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            result = main(["--json", "status"])

        self.assertEqual(result, 2)
        document = json.loads(output.getvalue())
        self.assertEqual(document["error"]["code"], "client_usage_error")
        self.assertIn("required", document["error"]["message"])
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertEqual(error.getvalue(), "")

    def test_json_remote_error_redacts_bearer_credentials(self) -> None:
        leaked = {
            "error": {
                "code": f"unauthorized-{TOKEN}",
                "message": f"rejected Bearer {TOKEN}",
                "details": {
                    f"credential-{TOKEN}": f"Bearer {TOKEN}",
                },
            }
        }
        output = StringIO()
        with (
            patch("imitation_krab.cli._read_token", return_value=TOKEN),
            patch("imitation_krab.cli.http.client.HTTPConnection") as connection,
            redirect_stdout(output),
            redirect_stderr(StringIO()),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 401
            response.read.return_value = json.dumps(leaked).encode()
            response.getheader.return_value = __version__
            result = main(
                [
                    "--json",
                    "--server",
                    "http://127.0.0.1:8765",
                    "projects",
                ]
            )

        self.assertEqual(result, 1)
        self.assertNotIn(TOKEN, output.getvalue())
        self.assertIn("[redacted]", output.getvalue())

    def test_api_client_serializes_requests_and_rejects_bad_responses(self) -> None:
        client = APIClient(
            "http://localhost:9876", TOKEN, idempotency_key="stable-key"
        )
        with patch("imitation_krab.cli.http.client.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"accepted":true}'

            result = client.request(
                "POST",
                "/v1/projects/project%20one/items",
                payload={"body": "caf\u00e9"},
                query={"mode": "strict input"},
            )

            self.assertEqual(result, {"accepted": True})
            connection.assert_called_once_with("127.0.0.1", 9876, timeout=40)
            method, target = connection.return_value.request.call_args.args[:2]
            kwargs = connection.return_value.request.call_args.kwargs
            self.assertEqual(method, "POST")
            self.assertEqual(
                target,
                "/v1/projects/project%20one/items?mode=strict+input",
            )
            self.assertEqual(kwargs["body"], b'{"body":"caf\xc3\xa9"}')
            self.assertEqual(kwargs["headers"]["Authorization"], f"Bearer {TOKEN}")
            self.assertEqual(kwargs["headers"]["Idempotency-Key"], "stable-key")
            connection.return_value.close.assert_called_once_with()

        failure_cases = (
            (503, b"not-json", "server returned an invalid error response"),
            (200, b"not-json", "server returned invalid JSON"),
            (200, b"[]", "server returned an unexpected response"),
        )
        for status, body, message in failure_cases:
            with self.subTest(status=status, body=body):
                with patch(
                    "imitation_krab.cli.http.client.HTTPConnection"
                ) as connection:
                    response = connection.return_value.getresponse.return_value
                    response.status = status
                    response.read.return_value = body
                    with self.assertRaisesRegex(ClientError, message):
                        client.request("GET", "/v1/projects")
                    connection.return_value.close.assert_called_once_with()

        with patch("imitation_krab.cli.http.client.HTTPConnection") as connection:
            connection.return_value.getresponse.side_effect = TimeoutError("slow")
            with self.assertRaisesRegex(ClientError, "server unavailable: slow"):
                client.request("GET", "/v1/projects")
            connection.return_value.close.assert_called_once_with()

        with self.assertRaisesRegex(ClientError, "invalid port"):
            APIClient("http://localhost:not-a-port", TOKEN)

    def test_api_client_rejects_excessively_nested_json(self) -> None:
        client = APIClient("http://localhost:9876", TOKEN)
        for status in (200, 503):
            with self.subTest(status=status):
                with (
                    patch(
                        "imitation_krab.cli.http.client.HTTPConnection"
                    ) as connection,
                    patch(
                        "imitation_krab.cli.json.loads",
                        side_effect=RecursionError("too deeply nested"),
                    ),
                ):
                    response = connection.return_value.getresponse.return_value
                    response.status = status
                    response.read.return_value = b"{}"
                    with self.assertRaisesRegex(
                        ClientError, "server returned (an invalid error|invalid JSON)"
                    ):
                        client.request("GET", "/v1/projects")
                    connection.return_value.close.assert_called_once_with()

    def test_json_inbox_rejects_malformed_success_before_writing_stdout(self) -> None:
        output = StringIO()
        error = StringIO()
        with (
            patch("imitation_krab.cli._read_token", return_value=TOKEN),
            patch.object(APIClient, "request", return_value={}),
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            result = main(
                [
                    "--json",
                    "--server",
                    "http://127.0.0.1:8765",
                    "inbox",
                    "--project",
                    "project-one",
                ]
            )

        self.assertEqual(result, 1)
        self.assertEqual(error.getvalue(), "")
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "error": {
                    "code": "invalid_server_response",
                    "message": "server returned an unexpected inbox response",
                }
            },
        )

        output = StringIO()
        error = StringIO()
        with (
            patch("imitation_krab.cli._read_token", return_value=TOKEN),
            patch.object(APIClient, "request", return_value={}),
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            result = main(
                [
                    "--server",
                    "http://127.0.0.1:8765",
                    "inbox",
                    "--project",
                    "project-one",
                ]
            )

        self.assertEqual(result, 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("unexpected inbox response", error.getvalue())

    def test_api_client_reports_server_version_skew_once_without_polluting_stdout(self) -> None:
        client = APIClient("http://localhost:9876", TOKEN)
        error = StringIO()
        with (
            patch("imitation_krab.cli.http.client.HTTPConnection") as connection,
            redirect_stderr(error),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"accepted":true}'
            response.getheader.return_value = "0.5.0"
            self.assertEqual(client.request("GET", "/v1/projects"), {"accepted": True})
            self.assertEqual(client.request("GET", "/v1/projects"), {"accepted": True})

        warning = error.getvalue()
        self.assertIn(f"CLI {__version__}", warning)
        self.assertIn("server 0.5.0", warning)
        self.assertEqual(warning.count("version mismatch"), 1)
        self.assertEqual(client.server_version, "0.5.0")

        legacy = APIClient("http://localhost:9876", TOKEN)
        legacy_error = StringIO()
        with (
            patch("imitation_krab.cli.http.client.HTTPConnection") as connection,
            redirect_stderr(legacy_error),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"accepted":true}'
            response.getheader.return_value = None
            legacy.request("GET", "/v1/projects")
            legacy.request("GET", "/v1/projects")
        self.assertIn("did not report a Krab version", legacy_error.getvalue())
        self.assertEqual(legacy_error.getvalue().count("did not report"), 1)

    def test_every_client_command_maps_to_an_exact_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            body_file = root / "body.txt"
            body_file.write_text("From a file", encoding="utf-8")
            manifest = root / "claims.json"
            manifest.write_text('["owner/repository#8"]', encoding="utf-8")
            project = "project/one"
            base = f"/v1/projects/project%2Fone/sessions/{SESSION_ID}"
            claim_base = "/v1/projects/project%2Fone/issues"
            cases = (
                (["projects"], ("GET", "/v1/projects", {})),
                (
                    ["issues", "--project", project],
                    ("GET", claim_base, {"query": None}),
                ),
                (
                    [
                        "claim-add",
                        "owner/repository#8",
                        "--project",
                        project,
                        "--kind",
                        "issue",
                    ],
                    (
                        "POST",
                        claim_base,
                        {"payload": {"external_id": "owner/repository#8"}},
                    ),
                ),
                (
                    [
                        "claim-import",
                        str(manifest),
                        "--project",
                        project,
                        "--kind",
                        "issue",
                    ],
                    (
                        "POST",
                        claim_base + "/import",
                        {"payload": {"external_ids": ["owner/repository#8"]}},
                    ),
                ),
                (
                    [
                        "claim",
                        CLAIM_ID,
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--expected-version",
                        "1",
                    ],
                    (
                        "POST",
                        f"{claim_base}/{CLAIM_ID}/claim",
                        {"payload": {"expected_version": 1}},
                    ),
                ),
                (
                    [
                        "claim-assign",
                        CLAIM_ID,
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--to",
                        "bob",
                        "--expected-version",
                        "2",
                    ],
                    (
                        "POST",
                        f"{claim_base}/{CLAIM_ID}/assign",
                        {"payload": {"assignee": "bob", "expected_version": 2}},
                    ),
                ),
                (
                    [
                        "claim-release",
                        CLAIM_ID,
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--expected-version",
                        "3",
                    ],
                    (
                        "POST",
                        f"{claim_base}/{CLAIM_ID}/release",
                        {"payload": {"expected_version": 3}},
                    ),
                ),
                (
                    [
                        "claim-status",
                        CLAIM_ID,
                        "active",
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--expected-version",
                        "4",
                    ],
                    (
                        "PATCH",
                        f"{claim_base}/{CLAIM_ID}/status",
                        {"payload": {"status": "active", "expected_version": 4}},
                    ),
                ),
                (
                    [
                        "claim-status",
                        CLAIM_ID,
                        "held",
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--expected-version",
                        "5",
                    ],
                    (
                        "PATCH",
                        f"{claim_base}/{CLAIM_ID}/status",
                        {"payload": {"status": "held", "expected_version": 5}},
                    ),
                ),
                (
                    [
                        "claim-submit",
                        CLAIM_ID,
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--session",
                        SESSION_ID,
                        "--to",
                        "reviewer",
                        "--expected-version",
                        "5",
                        "--body-file",
                        str(body_file),
                    ],
                    (
                        "POST",
                        f"{claim_base}/{CLAIM_ID}/submit",
                        {
                            "payload": {
                                "to": "reviewer",
                                "expected_version": 5,
                                "session_id": SESSION_ID,
                                "body": "From a file",
                            }
                        },
                    ),
                ),
                (
                    [
                        "claim-review",
                        CLAIM_ID,
                        "changes-requested",
                        "--project",
                        project,
                        "--kind",
                        "issue",
                        "--session",
                        SESSION_ID,
                        "--expected-version",
                        "5",
                        "--body-file",
                        str(body_file),
                    ],
                    (
                        "POST",
                        f"{claim_base}/{CLAIM_ID}/review",
                        {
                            "payload": {
                                "action": "changes_requested",
                                "expected_version": 5,
                                "session_id": SESSION_ID,
                                "body": "From a file",
                            }
                        },
                    ),
                ),
                (
                    [
                        "claim-show",
                        CLAIM_ID,
                        "--project",
                        project,
                        "--kind",
                        "issue",
                    ],
                    ("GET", f"{claim_base}/{CLAIM_ID}", {}),
                ),
                (
                    ["sessions", "--project", project],
                    ("GET", "/v1/projects/project%2Fone/sessions", {}),
                ),
                (
                    [
                        "session-create",
                        "--project",
                        project,
                        "--label",
                        "Sprint",
                        "--participant",
                        "alice",
                        "--participant",
                        "bob",
                    ],
                    (
                        "POST",
                        "/v1/projects/project%2Fone/sessions",
                        {"payload": {"label": "Sprint", "participants": ["alice", "bob"]}},
                    ),
                ),
                (
                    [
                        "session-close",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                    ],
                    ("POST", base + "/close", {"payload": {}}),
                ),
                (
                    [
                        "send",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                        "--to",
                        "bob",
                        "--title",
                        "Review",
                        "--body",
                        "Please review",
                        "--claim",
                        CLAIM_ID,
                        "--in-reply-to",
                        "itm_" + "a" * 32,
                    ],
                    (
                        "POST",
                        base + "/items",
                        {
                            "payload": {
                                "to": "bob",
                                "title": "Review",
                                "body": "Please review",
                                "claim_id": CLAIM_ID,
                                "in_reply_to_item_id": "itm_" + "a" * 32,
                            }
                        },
                    ),
                ),
                (
                    [
                        "queue",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                        "--after",
                        "7",
                        "--limit",
                        "8",
                        "--wait",
                        "9",
                    ],
                    (
                        "GET",
                        base + "/queue",
                        {"query": {"after": 7, "limit": 8, "wait": 9}},
                    ),
                ),
                (
                    [
                        "queue",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                        "--latest",
                        "--limit",
                        "8",
                    ],
                    (
                        "GET",
                        base + "/queue",
                        {"query": {"latest": 1, "limit": 8}},
                    ),
                ),
                (
                    [
                        "inbox",
                        "--project",
                        project,
                        "--after",
                        "6",
                        "--limit",
                        "7",
                        "--wait",
                        "8",
                    ],
                    (
                        "GET",
                        "/v1/projects/project%2Fone/inbox",
                        {"query": {"after": 6, "limit": 7, "wait": 8}},
                    ),
                ),
                (
                    [
                        "inbox-open",
                        "--project",
                        project,
                        "--after",
                        "6",
                        "--limit",
                        "7",
                        "--creator",
                        "alice",
                        "--session",
                        SESSION_ID,
                        "--status",
                        "in-progress",
                        "--completion-policy",
                        "workflow",
                    ],
                    (
                        "GET",
                        "/v1/projects/project%2Fone/inbox/open",
                        {
                            "query": {
                                "after": 6,
                                "limit": 7,
                                "creator": "alice",
                                "session": SESSION_ID,
                                "status": "open.in_progress",
                                "completion_policy": "workflow",
                            }
                        },
                    ),
                ),
                (
                    [
                        "wait",
                        "--project",
                        project,
                        "--after",
                        "6",
                        "--limit",
                        "7",
                        "--timeout",
                        "0",
                    ],
                    (
                        "GET",
                        "/v1/projects/project%2Fone/inbox",
                        {"query": {"after": 6, "limit": 7, "wait": 0}},
                    ),
                ),
                (
                    ["inbox-ack", "--project", project, "--through", "22"],
                    (
                        "POST",
                        "/v1/projects/project%2Fone/inbox/ack",
                        {"payload": {"through": 22}},
                    ),
                ),
                (
                    [
                        "show",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                        ITEM_ID,
                    ],
                    ("GET", base + f"/items/{ITEM_ID}", {}),
                ),
                (
                    [
                        "status",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                        ITEM_ID,
                        "approved",
                        "--expected-version",
                        "2",
                        "--note-file",
                        str(body_file),
                    ],
                    (
                        "PATCH",
                        base + f"/items/{ITEM_ID}/status",
                        {
                            "payload": {
                                "status": "open.approved",
                                "expected_version": 2,
                                "note": "From a file",
                            }
                        },
                    ),
                ),
                (
                    [
                        "notify",
                        "--project",
                        project,
                        "--session",
                        SESSION_ID,
                        ITEM_ID,
                    ],
                    ("POST", base + f"/items/{ITEM_ID}/notify", {"payload": {}}),
                ),
            )

            for argv, expected in cases:
                with self.subTest(command=argv[0]):
                    if expected[0] in {"POST", "PATCH"}:
                        retry_args = parse_args(
                            [*argv, "--idempotency-key", "after-command-retry"]
                        )
                        self.assertEqual(
                            retry_args.idempotency_key, "after-command-retry"
                        )
                    client = RecordingClient()
                    output = StringIO()
                    with redirect_stdout(output), redirect_stderr(StringIO()):
                        result = _run_client(parse_args(argv), client)  # type: ignore[arg-type]
                    self.assertEqual(result, 0)
                    self.assertEqual(client.calls, [expected])
                    self.assertIsInstance(json.loads(output.getvalue()), dict)

        with self.assertRaisesRegex(ValueError, "unknown command"):
            _run_client(SimpleNamespace(command="unknown"), RecordingClient())  # type: ignore[arg-type]

    def test_claims_mine_combines_only_the_authenticated_users_claims(self) -> None:
        issue = claim_payload()
        pull_request = json.loads(json.dumps(issue))
        pull_request["trusted_metadata"].update(
            {"claim_id": "clm_" + "f" * 32, "kind": "pull_request"}
        )
        client = Mock()
        client.request.side_effect = [
            {
                "trusted_metadata": {
                    "user_id": "usr_" + "a" * 32,
                    "handle": "alice",
                    "token_version": 1,
                }
            },
            {
                "trusted_metadata": {"project_key": "project-one"},
                "claims": [issue],
            },
            {
                "trusted_metadata": {"project_key": "project-one"},
                "claims": [pull_request],
            },
        ]
        output = StringIO()
        with redirect_stdout(output):
            result = _run_client(
                parse_args(["claims", "--mine", "--project", "project-one"]),
                client,
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            client.request.call_args_list,
            [
                call("GET", "/v1/whoami"),
                call(
                    "GET",
                    "/v1/projects/project-one/issues",
                    query={"assignee": "alice"},
                ),
                call(
                    "GET",
                    "/v1/projects/project-one/pull-requests",
                    query={"assignee": "alice"},
                ),
            ],
        )
        rendered = json.loads(output.getvalue())
        self.assertEqual(rendered["trusted_metadata"]["count"], 2)
        self.assertEqual(rendered["trusted_metadata"]["assignee"]["handle"], "alice")
        self.assertEqual(
            [claim["trusted_metadata"]["kind"] for claim in rendered["claims"]],
            ["issue", "pull_request"],
        )

        client.reset_mock()
        client.request.side_effect = [
            {
                "trusted_metadata": {
                    "user_id": "usr_" + "a" * 32,
                    "handle": "alice",
                    "token_version": 1,
                }
            },
            {"trusted_metadata": {"project_key": "project-one"}, "claims": []},
            {"trusted_metadata": {"project_key": "project-two"}, "claims": []},
        ]
        with self.assertRaisesRegex(ClientError, "inconsistent claim-list scopes"):
            _run_client(
                parse_args(["claims", "--mine", "--project", "project-one"]),
                client,
            )

    def test_watch_reconnects_after_transport_failure_and_keeps_its_cursor(self) -> None:
        client = Mock()
        client.request.side_effect = [
            ServerUnavailable("server unavailable: connection refused"),
            {"trusted_metadata": {"next_cursor": 9}, "events": []},
            KeyboardInterrupt(),
        ]
        output = StringIO()
        error = StringIO()
        args = parse_args(
            [
                "queue",
                "--project",
                "project-one",
                "--session",
                SESSION_ID,
                "--after",
                "7",
                "--watch",
            ]
        )
        with (
            patch("imitation_krab.cli.time.sleep") as sleep,
            redirect_stdout(output),
            redirect_stderr(error),
            self.assertRaises(KeyboardInterrupt),
        ):
            _run_client(args, client)

        self.assertEqual(sleep.call_args_list, [call(1)])
        queries = [entry.kwargs["query"] for entry in client.request.call_args_list]
        self.assertEqual([query["after"] for query in queries], [7, 7, 9])
        self.assertIn("watch disconnected", error.getvalue())
        self.assertIn("watch resumed", error.getvalue())

        client.reset_mock()
        client.request.side_effect = ClientError("unauthorized")
        with (
            patch("imitation_krab.cli.time.sleep") as sleep,
            self.assertRaisesRegex(ClientError, "unauthorized"),
        ):
            _run_client(args, client)
        sleep.assert_not_called()

        latest_watch = parse_args(
            [
                "queue",
                "--project",
                "project-one",
                "--session",
                SESSION_ID,
                "--latest",
                "--watch",
            ]
        )
        with self.assertRaisesRegex(ClientError, "latest.*watch"):
            _run_client(latest_watch, RecordingClient())

    def test_linked_send_warns_that_claim_state_does_not_change(self) -> None:
        client = RecordingClient(result=item_payload())
        error = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(error):
            _run_client(
                parse_args(
                    [
                        "send",
                        "--project",
                        "project-one",
                        "--session",
                        SESSION_ID,
                        "--to",
                        "bob",
                        "--title",
                        "Review",
                        "--body",
                        "Please review",
                        "--claim",
                        CLAIM_ID,
                    ]
                ),
                client,
            )
        self.assertIn("claim state was not changed", error.getvalue())
        self.assertIn("claim-review", error.getvalue())

    def test_claim_import_dry_run_and_manifest_validation(self) -> None:
        client = RecordingClient(
            {
                "claims": [
                    {"trusted_metadata": {"external_id": "owner/repository#1"}}
                ]
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "claims.json"
            manifest.write_text(
                '["owner/repository#1","owner/repository#2"]', encoding="utf-8"
            )
            output = StringIO()
            args = parse_args(
                [
                    "claim-import",
                    str(manifest),
                    "--project",
                    "project-one",
                    "--kind",
                    "pr",
                    "--dry-run",
                ]
            )
            with redirect_stdout(output):
                self.assertEqual(_run_client(args, client), 0)  # type: ignore[arg-type]
            result = json.loads(output.getvalue())
            self.assertEqual(result["would_create"], ["owner/repository#2"])
            self.assertEqual(result["trusted_metadata"]["unchanged_count"], 1)
            schema = json.loads(
                (
                    Path(__file__).resolve().parents[1]
                    / "schemas"
                    / "v1"
                    / "claim-import.schema.json"
                ).read_text(encoding="utf-8")
            )
            Draft202012Validator.check_schema(schema)
            Draft202012Validator(schema).validate(result)
            self.assertEqual(
                client.calls,
                [("GET", "/v1/projects/project-one/pull-requests", {})],
            )

            oversized = Path(directory) / "large.json"
            oversized.write_bytes(b"[" + b" " * MAX_REQUEST_BYTES + b"]")
            with self.assertRaisesRegex(ClientError, "exceeds"):
                _read_claim_manifest(str(oversized))

            invalid = Path(directory) / "invalid.json"
            for raw in (b"\xff", b"[1.5]", b"[NaN]", b"["):
                with self.subTest(raw=raw):
                    invalid.write_bytes(raw)
                    with self.assertRaisesRegex(ClientError, "valid UTF-8 JSON"):
                        _read_claim_manifest(str(invalid))

        stdin = SimpleNamespace(buffer=BytesIO(b'["owner/repository#3"]'))
        with patch("imitation_krab.cli.sys.stdin", stdin):
            self.assertEqual(_read_claim_manifest("-"), ["owner/repository#3"])

    def test_admin_cli_lifecycle_and_failure_reporting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "krab.db"
            token_file = root / "owner.token"
            backup = root / "backup.db"

            def invoke(*arguments: str) -> tuple[int, str, str]:
                stdout = StringIO()
                stderr = StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    result = main(["--json", "--db", str(database), *arguments])
                return result, stdout.getvalue(), stderr.getvalue()

            result, output, _ = invoke("init")
            self.assertEqual(result, 0)
            self.assertTrue(json.loads(output)["initialized"])

            result, output, _ = invoke(
                "admin", "user-create", "owner", "--write-token", str(token_file)
            )
            self.assertEqual(result, 0)
            created = json.loads(output)
            self.assertEqual(created["credential_delivery"], "file")
            self.assertNotIn("token", created)
            original_token = _read_token(token_file)

            result, output, _ = invoke("admin", "user-create", "dev")
            self.assertEqual(result, 0)
            dev_token = json.loads(output)["token"]
            self.assertRegex(dev_token, r"^krab_usr_")

            self.assertEqual(
                invoke("admin", "project-create", "project-one", "--label", "One")[
                    0
                ],
                0,
            )
            self.assertEqual(
                invoke(
                    "admin",
                    "project-add-user",
                    "project-one",
                    "owner",
                    "--role",
                    "admin",
                )[0],
                0,
            )
            self.assertEqual(
                invoke(
                    "admin",
                    "project-add-user",
                    "project-one",
                    "dev",
                    "--role",
                    "coordinator",
                )[0],
                0,
            )

            result, output, _ = invoke("admin", "user-list")
            self.assertEqual(result, 0)
            users = json.loads(output)
            self.assertEqual(
                [entry["trusted_metadata"]["handle"] for entry in users["users"]],
                ["dev", "owner"],
            )
            self.assertEqual(
                {entry["trusted_metadata"]["token_version"] for entry in users["users"]},
                {1},
            )

            result, output, _ = invoke("admin", "project-list")
            self.assertEqual(result, 0)
            projects = json.loads(output)
            self.assertEqual(
                projects["projects"][0]["trusted_metadata"]["project_key"],
                "project-one",
            )
            self.assertEqual(
                projects["projects"][0]["untrusted_text"], {"label": "One"}
            )

            result, output, _ = invoke(
                "admin", "project-members", "project-one"
            )
            self.assertEqual(result, 0)
            members = json.loads(output)
            self.assertEqual(members["trusted_metadata"]["project_key"], "project-one")
            self.assertEqual(
                {
                    entry["trusted_metadata"]["handle"]: entry["trusted_metadata"]["role"]
                    for entry in members["members"]
                },
                {"dev": "coordinator", "owner": "admin"},
            )

            def all_keys(value: object) -> set[str]:
                if isinstance(value, dict):
                    return set(value) | set().union(
                        *(all_keys(nested) for nested in value.values())
                    )
                if isinstance(value, list):
                    return set().union(*(all_keys(nested) for nested in value))
                return set()

            for inventory in (users, projects, members):
                self.assertTrue(
                    all_keys(inventory).isdisjoint(
                        {"token", "token_digest", "digest", "bearer_token"}
                    )
                )

            result, output, _ = invoke(
                "admin", "user-rotate", "owner", "--write-token", str(token_file)
            )
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output)["credential_delivery"], "file")
            self.assertNotEqual(_read_token(token_file), original_token)

            result, output, _ = invoke("admin", "backup", str(backup))
            self.assertEqual(result, 0)
            self.assertEqual(Path(json.loads(output)["backup"]), backup)
            self.assertTrue(backup.is_file())

            self.assertEqual(invoke("admin", "user-disable", "dev")[0], 0)

            result, output, _ = invoke("admin", "user-list")
            self.assertEqual(result, 0)
            updated_users = {
                entry["trusted_metadata"]["handle"]: entry["trusted_metadata"]
                for entry in json.loads(output)["users"]
            }
            self.assertEqual(updated_users["owner"]["token_version"], 2)
            self.assertFalse(updated_users["dev"]["active"])

            result, output, _ = invoke(
                "admin", "project-members", "project-one"
            )
            self.assertEqual(result, 0)
            updated_members = {
                entry["trusted_metadata"]["handle"]: entry["trusted_metadata"]
                for entry in json.loads(output)["members"]
            }
            self.assertFalse(updated_members["dev"]["active"])
            self.assertEqual(updated_members["owner"]["token_version"], 2)

            dev_token_file = root / "dev.token"
            result, output, _ = invoke(
                "admin",
                "user-recover",
                "dev",
                "--write-token",
                str(dev_token_file),
            )
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output)["credential_delivery"], "file")
            recovered_token = _read_token(dev_token_file)
            self.assertNotEqual(recovered_token, dev_token)
            self.assertIsNone(Database(database).authenticate(dev_token))
            recovered_actor = Database(database).authenticate(recovered_token)
            assert recovered_actor
            self.assertEqual(recovered_actor["token_version"], 2)

            result, output, error = invoke("admin", "user-recover", "dev")
            self.assertEqual(result, 1)
            self.assertIn("use user-rotate", json.loads(output)["error"]["message"])
            self.assertEqual(error, "")

            result, output, error = invoke(
                "admin", "project-members", "missing-project"
            )
            self.assertEqual(result, 1)
            self.assertIn("project not found", json.loads(output)["error"]["message"])
            self.assertEqual(error, "")

            result, output, error = invoke("admin", "user-create", "owner")
            self.assertEqual(result, 1)
            self.assertEqual(json.loads(output)["error"]["code"], "local_database_error")
            self.assertIn("already exists", json.loads(output)["error"]["message"])
            self.assertEqual(error, "")

    def test_failed_token_file_delivery_rolls_back_user_and_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database_path = root / "krab.db"
            token_path = root / "owner.token"

            def invoke(*arguments: str) -> tuple[int, str, str]:
                stdout = StringIO()
                stderr = StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    result = main(
                        ["--json", "--db", str(database_path), *arguments]
                    )
                return result, stdout.getvalue(), stderr.getvalue()

            self.assertEqual(invoke("init")[0], 0)
            token_path.write_text("occupied\n", encoding="utf-8")
            token_path.chmod(0o600)
            result, output, error = invoke(
                "admin",
                "user-create",
                "owner",
                "--write-token",
                str(token_path),
            )
            self.assertEqual(result, 1)
            self.assertIn("refusing to overwrite", json.loads(output)["error"]["message"])
            self.assertEqual(error, "")

            db = Database(database_path)
            self.assertEqual(db.list_users()["users"], [])

            token_path.unlink()
            with patch(
                "imitation_krab.cli.os.write",
                side_effect=OSError("simulated token write failure"),
            ):
                result, output, error = invoke(
                    "admin",
                    "user-create",
                    "owner",
                    "--write-token",
                    str(token_path),
                )
            self.assertEqual(result, 1)
            self.assertIn(
                "simulated token write failure",
                json.loads(output)["error"]["message"],
            )
            self.assertEqual(error, "")
            self.assertFalse(token_path.exists())
            self.assertEqual(db.list_users()["users"], [])

            result, _, _ = invoke(
                "admin",
                "user-create",
                "owner",
                "--write-token",
                str(token_path),
            )
            self.assertEqual(result, 0)
            original_token = _read_token(token_path)
            original_actor = db.authenticate(original_token)
            assert original_actor

            with patch(
                "imitation_krab.cli._write_token",
                side_effect=OSError("simulated delivery failure"),
            ):
                result, output, error = invoke(
                    "admin",
                    "user-rotate",
                    "owner",
                    "--write-token",
                    str(token_path),
                )
            self.assertEqual(result, 1)
            self.assertIn(
                "simulated delivery failure",
                json.loads(output)["error"]["message"],
            )
            self.assertEqual(error, "")
            self.assertIsNotNone(db.authenticate(original_token))
            users = db.list_users()["users"]
            self.assertEqual(users[0]["trusted_metadata"]["token_version"], 1)

    def test_commit_failure_restores_or_removes_delivered_token_file(self) -> None:
        class CommitFailingConnection:
            def __init__(self, connection: sqlite3.Connection):
                self.connection = connection

            def commit(self) -> None:
                raise sqlite3.OperationalError("simulated commit failure")

            def __getattr__(self, name: str):
                return getattr(self.connection, name)

        class CommitFailingDatabase(Database):
            def connect(self, *, initialize: bool = True):
                return CommitFailingConnection(
                    super().connect(initialize=initialize)
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database_path = root / "krab.db"
            pepper_path = root / "pepper.key"
            token_path = root / "owner.token"
            create_path = root / "new-user.token"
            database = Database(database_path, pepper_path)
            database.initialize()
            _, original_token = database.create_user("owner")
            _write_token(token_path, original_token, replace=False)
            failing = CommitFailingDatabase(database_path, pepper_path)

            with self.assertRaisesRegex(
                sqlite3.OperationalError, "simulated commit failure"
            ):
                failing.rotate_user_token(
                    "owner",
                    token_delivery=lambda token: _write_token(
                        token_path, token, replace=True, reversible=True
                    ),
                )

            self.assertEqual(_read_token(token_path), original_token)
            self.assertIsNotNone(database.authenticate(original_token))
            self.assertEqual(
                database.list_users()["users"][0]["trusted_metadata"][
                    "token_version"
                ],
                1,
            )

            with self.assertRaisesRegex(
                sqlite3.OperationalError, "simulated commit failure"
            ):
                failing.create_user(
                    "new-user",
                    token_delivery=lambda token: _write_token(
                        create_path, token, replace=False, reversible=True
                    ),
                )

            self.assertFalse(create_path.exists())
            self.assertEqual(
                [
                    entry["trusted_metadata"]["handle"]
                    for entry in database.list_users()["users"]
                ],
                ["owner"],
            )

    def test_token_files_rotate_atomically_and_reject_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token_file = root / "token"
            _write_token(token_file, TOKEN, replace=False)
            with self.assertRaisesRegex(ClientError, "refusing to overwrite"):
                _write_token(token_file, TOKEN, replace=False)

            replacement = "krab_usr_" + "f" * 32 + "_" + "g" * 43
            _write_token(token_file, replacement, replace=True)
            self.assertEqual(_read_token(token_file), replacement)
            self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)

            short_file = root / "short-write-token"
            original_write = os.write
            calls = 0

            def short_write(fd: int, data: bytes | memoryview) -> int:
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise InterruptedError
                return original_write(fd, bytes(data)[:1])

            with patch(
                "imitation_krab.io_utils.os.write", side_effect=short_write
            ):
                _write_token(short_file, TOKEN, replace=False)
            self.assertGreater(calls, 1)
            self.assertEqual(_read_token(short_file), TOKEN)

            zero_file = root / "zero-write-token"
            with patch(
                "imitation_krab.io_utils.os.write", return_value=0
            ), self.assertRaisesRegex(OSError, "made no progress"):
                _write_token(zero_file, TOKEN, replace=False)
            self.assertFalse(zero_file.exists())

            missing = root / "missing"
            with self.assertRaisesRegex(ClientError, "not found"):
                _read_token(missing)

            token_file.write_bytes(b"x" * 513)
            os.chmod(token_file, 0o600)
            with self.assertRaisesRegex(ClientError, "unexpectedly large"):
                _read_token(token_file)

            token_file.write_bytes(b"\xff")
            with self.assertRaisesRegex(ClientError, "invalid"):
                _read_token(token_file)

            token_file.write_text("not-a-token", encoding="ascii")
            with self.assertRaisesRegex(ClientError, "does not contain"):
                _read_token(token_file)

            token_file.unlink()
            token_file.mkdir()
            with self.assertRaisesRegex(ClientError, "regular file"):
                _read_token(token_file)
            token_file.rmdir()

            target = root / "target"
            target.write_text(TOKEN, encoding="ascii")
            os.chmod(target, 0o600)
            token_file.symlink_to(target)
            with self.assertRaisesRegex(ClientError, "regular file|symlink"):
                _read_token(token_file)
            with self.assertRaisesRegex(ClientError, "existing token path"):
                _write_token(token_file, replacement, replace=True)
            token_file.unlink()

            os.chmod(root, 0o755)
            with self.assertRaisesRegex(ClientError, "mode 0700"):
                _write_token(token_file, TOKEN, replace=False)
            os.chmod(root, 0o700)

    def test_pretty_output_marks_data_and_formats_every_resource(self) -> None:
        args = SimpleNamespace(json=False)
        outputs: list[str] = []

        def render(payload: dict, kind: str | None = None) -> str:
            output = StringIO()
            with redirect_stdout(output):
                _emit(args, payload, kind=kind)
            rendered = output.getvalue()
            outputs.append(rendered)
            return rendered

        projects = render(
            {
                "projects": [
                    {
                        "trusted_metadata": {
                            "project_key": "project-one",
                            "role": "admin",
                            "project_id": "prj_123",
                        },
                        "untrusted_text": {"label": "Project One"},
                        "content_risk_flags": ["legacy_advisory"],
                    }
                ]
            },
            "projects",
        )
        self.assertIn("project-one  [admin]  prj_123", projects)
        self.assertIn("untrusted_text.label", projects)

        sessions = render(
            {
                "sessions": [
                    {
                        "trusted_metadata": {
                            "session_id": SESSION_ID,
                            "state": "active",
                            "created_at": "2026-10-07T00:00:00Z",
                        },
                        "untrusted_text": {"label": "Sprint"},
                        "content_risk_flags": [],
                    }
                ]
            },
            "sessions",
        )
        self.assertIn(f"{SESSION_ID}  [active]", sessions)

        session = render(
            {
                "trusted_metadata": {
                    "project_key": "project-one",
                    "session_id": SESSION_ID,
                    "state": "active",
                },
                "untrusted_text": {"label": "Sprint"},
                "content_risk_flags": [],
            },
            "session",
        )
        self.assertIn(f"[project-one/{SESSION_ID}] active", session)

        claims = render(
            {"claims": [claim_payload(assigned=False), claim_payload()]}, "claims"
        )
        self.assertIn("assignee=-", claims)
        self.assertIn("assignee=alice", claims)

        imported = render(
            {
                "trusted_metadata": {
                    "project_key": "project-one",
                    "kind": "issue",
                    "requested_count": 2,
                    "created_count": 1,
                    "unchanged_count": 1,
                },
                "created": [claim_payload()],
            },
            "claim-import",
        )
        self.assertIn("requested=2 created=1 unchanged=1", imported)

        dry_run = render(
            {
                "trusted_metadata": {
                    "project_key": "project-one",
                    "kind": "issue",
                    "requested_count": 1,
                    "would_create_count": 1,
                    "unchanged_count": 0,
                    "dry_run": True,
                },
                "would_create": ["owner/repository#8"],
            },
            "claim-import",
        )
        self.assertIn("would-create=1", dry_run)
        self.assertIn("would create owner/repository#8", dry_run)

        self.assertIn("owner/repository#7", render(claim_payload(), "claim"))

        review = render(
            {
                "trusted_metadata": {"action": "approved", "review_round": 2},
                "claim": claim_payload(),
                "notification": item_payload(),
            },
            "review",
        )
        self.assertIn("review approved round=2", review)
        self.assertIn("linked issue owner/repository#7", review)

        submission = render(
            {
                "trusted_metadata": {"action": "submitted", "review_round": 2},
                "claim": claim_payload(),
                "notification": item_payload(),
            },
            "submission",
        )
        self.assertIn("submission submitted round=2", submission)
        self.assertIn("linked issue owner/repository#7", submission)

        detail = render(
            {
                "claim": claim_payload(),
                "review_history": [
                    {
                        "trusted_metadata": {
                            "actor": {"handle": "reviewer"},
                            "from_status": "under_review",
                            "to_status": "active",
                            "review_round": 2,
                            "action": "changes_requested",
                            "created_at": "2026-10-07T00:00:00Z",
                        }
                    }
                ],
            },
            "claim-detail",
        )
        self.assertIn("changes_requested by reviewer under_review -> active", detail)

        item = render(item_payload(), "item")
        self.assertNotIn("CONTENT WARNING", item)
        self.assertIn("untrusted_text.body", item)

        queue = render(
            queue_payload(events=[event_payload()], next_cursor=12), "queue"
        )
        self.assertIn(f"[project-one/{SESSION_ID}] event#12", queue)
        self.assertIn("open.pending -> open.in_progress", queue)
        self.assertIn("untrusted_text.note", queue)

        generic = render({"z": 1})
        self.assertEqual(json.loads(generic), {"z": 1})

        error = StringIO()
        with redirect_stderr(error):
            _safe_error("bad\x1b[2J")
        self.assertEqual(error.getvalue(), "error:\n  bad\\u001b[2J\n")
        self.assertGreater(sum(len(output) for output in outputs), 500)

    def test_main_dispatches_server_and_client_and_handles_interrupts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "krab.db"
            with patch("imitation_krab.cli.serve") as run_server:
                self.assertEqual(
                    main(["--db", str(database), "serve", "--port", "9001"]), 0
                )
            run_server.assert_called_once()
            positional, keyword = run_server.call_args
            self.assertEqual(positional[1:], (DEFAULT_HOST, 9001))
            self.assertFalse(keyword["container_bind"])

            with patch(
                "imitation_krab.cli.serve", side_effect=KeyboardInterrupt
            ) as run_server:
                self.assertEqual(
                    main(["--db", str(database), "serve", "--container-bind"]),
                    130,
                )
            self.assertEqual(run_server.call_args.args[1], CONTAINER_HOST)

            fake_client = Mock()
            with (
                patch("imitation_krab.cli._read_token", return_value=TOKEN),
                patch("imitation_krab.cli.APIClient", return_value=fake_client) as api,
                patch("imitation_krab.cli._run_client", return_value=17) as run_client,
            ):
                result = main(
                    [
                        "--db",
                        str(database),
                        "--server",
                        "http://localhost:9999",
                        "--idempotency-key",
                        "retry-me",
                        "projects",
                    ]
                )
            self.assertEqual(result, 17)
            api.assert_called_once_with(
                "http://localhost:9999", TOKEN, idempotency_key="retry-me"
            )
            run_client.assert_called_once_with(run_client.call_args.args[0], fake_client)

            error = StringIO()
            with (
                patch(
                    "imitation_krab.cli._read_token",
                    side_effect=ClientError("unsafe\x1b[2J"),
                ),
                redirect_stderr(error),
            ):
                self.assertEqual(main(["--db", str(database), "projects"]), 1)
            self.assertIn("unsafe\\u001b[2J", error.getvalue())

        with patch("imitation_krab.cli.main", return_value=23):
            with self.assertRaises(SystemExit) as raised:
                runpy.run_module("imitation_krab.__main__", run_name="__main__")
        self.assertEqual(raised.exception.code, 23)


if __name__ == "__main__":
    unittest.main()
