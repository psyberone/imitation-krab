from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import imitation_krab.config as config
from imitation_krab import cli
from imitation_krab.db import Database
from imitation_krab.http_api import make_server


class HostAllowlistConfigTests(unittest.TestCase):
    def test_absent_allowlists_preserve_loopback_only_defaults(self) -> None:
        self.assertEqual(
            config.parse_host_allowlist(None, variable="KRAB_ALLOWED_HOSTS"),
            frozenset(),
        )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KRAB_ALLOWED_HOSTS", None)
            os.environ.pop("KRAB_ALLOWED_SERVER_HOSTS", None)
            self.assertEqual(config.server_allowed_hosts(), frozenset())
            self.assertEqual(config.client_allowed_server_hosts(), frozenset())

    def test_exact_ascii_dns_names_are_normalized_and_bounded(self) -> None:
        self.assertEqual(
            config.parse_host_allowlist(
                " Krab,reviewer-1.internal ", variable="KRAB_ALLOWED_HOSTS"
            ),
            frozenset({"krab", "reviewer-1.internal"}),
        )
        largest = ",".join(
            f"seat-{index}" for index in range(config.MAX_ADDITIONAL_HOSTS)
        )
        self.assertEqual(
            len(
                config.parse_host_allowlist(
                    largest, variable="KRAB_ALLOWED_HOSTS"
                )
            ),
            config.MAX_ADDITIONAL_HOSTS,
        )

    def test_empty_duplicate_wildcard_ip_and_malformed_entries_fail_closed(
        self,
    ) -> None:
        invalid = (
            "",
            "krab,",
            "krab,,reviewer",
            "krab,KRAB",
            "localhost",
            "127.0.0.1",
            "172.18.0.2",
            "*.internal",
            "bad_name",
            "bad..name",
            "-bad",
            "bad-",
            "équipe",
            "a" * 64,
            ".".join(["a" * 63] * 4),
            ",".join(
                f"seat-{index}"
                for index in range(config.MAX_ADDITIONAL_HOSTS + 1)
            ),
        )
        for value in invalid:
            with self.subTest(value=repr(value)), self.assertRaisesRegex(
                ValueError, "KRAB_ALLOWED_HOSTS"
            ):
                config.parse_host_allowlist(
                    value, variable="KRAB_ALLOWED_HOSTS"
                )

    def test_server_and_client_environment_settings_are_independent(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "KRAB_ALLOWED_HOSTS": "krab",
                "KRAB_ALLOWED_SERVER_HOSTS": "worker-gateway",
            },
        ):
            self.assertEqual(config.server_allowed_hosts(), frozenset({"krab"}))
            self.assertEqual(
                config.client_allowed_server_hosts(),
                frozenset({"worker-gateway"}),
            )


class ContainerOriginClientTests(unittest.TestCase):
    def test_non_loopback_origin_stays_rejected_without_configuration(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KRAB_ALLOWED_SERVER_HOSTS", None)
            with self.assertRaisesRegex(cli.ClientError, "explicitly listed"):
                cli._server_address("http://krab:8765")

    def test_non_loopback_origin_requires_exact_client_opt_in(self) -> None:
        with mock.patch.dict(
            os.environ, {"KRAB_ALLOWED_SERVER_HOSTS": "krab"}
        ):
            self.assertEqual(
                cli._server_address("http://krab:8765"), ("krab", 8765)
            )
            with self.assertRaisesRegex(cli.ClientError, "explicitly listed"):
                cli._server_address("http://reviewer:8765")

        with mock.patch.dict(
            os.environ,
            {"KRAB_ALLOWED_SERVER_HOSTS": "reviewer"},
        ):
            with self.assertRaisesRegex(cli.ClientError, "explicitly listed"):
                cli._server_address("http://krab:8765")

    def test_opt_in_does_not_weaken_other_origin_checks(self) -> None:
        invalid = (
            "https://krab:8765",
            "http://user@krab:8765",
            "http://krab:8765/path",
            "http://krab:8765?query=1",
            "http://krab:8765#fragment",
        )
        with mock.patch.dict(
            os.environ, {"KRAB_ALLOWED_SERVER_HOSTS": "krab"}
        ):
            for value in invalid:
                with self.subTest(value=value), self.assertRaises(cli.ClientError):
                    cli._server_address(value)

        with mock.patch.dict(
            os.environ, {"KRAB_ALLOWED_SERVER_HOSTS": "krab"}
        ):
            for value in ("http://krab:0", "http://krab:65536"):
                with self.subTest(value=value), self.assertRaisesRegex(
                    cli.ClientError, "invalid port"
                ):
                    cli._server_address(value)

    def test_malformed_client_allowlist_is_a_client_validation_error(self) -> None:
        with mock.patch.dict(
            os.environ, {"KRAB_ALLOWED_SERVER_HOSTS": "krab,*"}
        ), self.assertRaisesRegex(cli.ClientError, "KRAB_ALLOWED_SERVER_HOSTS"):
            cli._server_address("http://krab:8765")

    def test_health_uses_allowed_container_hostname_without_credentials(self) -> None:
        output = StringIO()
        with (
            mock.patch.dict(
                os.environ, {"KRAB_ALLOWED_SERVER_HOSTS": "krab"}
            ),
            mock.patch("imitation_krab.cli.http.client.HTTPConnection") as connection,
            redirect_stdout(output),
            redirect_stderr(StringIO()),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"status":"ok"}'
            response.getheader.return_value = "0.8.3"
            result = cli.main(
                ["--server", "http://krab:8765", "health", "--json"]
            )
        self.assertEqual(result, 0)
        self.assertEqual(connection.call_args.args, ("krab", 8765))
        self.assertEqual(json.loads(output.getvalue())["status"], "ok")

    def test_serve_forwards_only_the_server_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
            os.environ,
            {
                "KRAB_ALLOWED_HOSTS": "krab",
                "KRAB_ALLOWED_SERVER_HOSTS": "worker-gateway",
            },
        ), mock.patch("imitation_krab.cli.serve") as run_server:
            result = cli.main(
                [
                    "--db",
                    str(Path(directory) / "krab.db"),
                    "serve",
                    "--container-bind",
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(run_server.call_args.kwargs["allowed_hosts"], {"krab"})

    def test_real_server_installs_only_validated_additional_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(root / "krab.db", root / "pepper.key")
            database.initialize()
            server = make_server(
                database,
                host=config.CONTAINER_HOST,
                port=0,
                container_bind=True,
                allowed_hosts=frozenset({"KrAb"}),
            )
            try:
                self.assertEqual(
                    server.allowed_hosts,
                    config.LOOPBACK_HOSTS | {"krab"},
                )
            finally:
                server.server_close()

            with self.assertRaisesRegex(ValueError, "allowed_hosts"):
                make_server(
                    database,
                    host=config.CONTAINER_HOST,
                    port=0,
                    container_bind=True,
                    allowed_hosts=frozenset({"*"}),
                )

    def test_malformed_server_allowlist_refuses_startup(self) -> None:
        error = StringIO()
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
            os.environ, {"KRAB_ALLOWED_HOSTS": "krab,*"}
        ), mock.patch("imitation_krab.cli.serve") as run_server, redirect_stderr(
            error
        ):
            result = cli.main(
                [
                    "--db",
                    str(Path(directory) / "krab.db"),
                    "serve",
                    "--container-bind",
                ]
            )
        self.assertEqual(result, 1)
        self.assertIn("KRAB_ALLOWED_HOSTS", error.getvalue())
        run_server.assert_not_called()

    def test_cli_help_names_both_operator_settings(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            cli.main(["--help"])
        self.assertIn("KRAB_ALLOWED_SERVER_HOSTS", output.getvalue())

        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            cli.main(["serve", "--help"])
        self.assertIn("KRAB_ALLOWED_HOSTS", output.getvalue())


if __name__ == "__main__":
    unittest.main()
