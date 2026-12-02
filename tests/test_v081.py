from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from imitation_krab.config import MAX_OPEN_ITEMS_PER_ROUTE
from imitation_krab.db import SCHEMA_VERSION, Database, DatabaseError
from imitation_krab.service import Service, ServiceError


class V081ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.db = Database(root / "krab.db", root / "pepper.key")
        self.db.initialize()
        actors: dict[str, dict] = {}
        for handle in ("owner", "sender-two", "receiver", "other-recipient"):
            _, token = self.db.create_user(handle)
            actors[handle] = self.db.authenticate(token)
        _, outsider_token = self.db.create_user("outsider")
        self.db.create_project("project-one", "Project One")
        self.db.create_project("project-two", "Project Two")
        self.db.add_project_member("project-one", "owner", "admin")
        for handle in ("sender-two", "receiver", "other-recipient"):
            self.db.add_project_member("project-one", handle, "member")
        self.db.add_project_member("project-two", "outsider", "admin")
        self.owner = actors["owner"]
        self.sender_two = actors["sender-two"]
        self.receiver = actors["receiver"]
        self.other_recipient = actors["other-recipient"]
        self.outsider = self.db.authenticate(outsider_token)
        assert all(
            (
                self.owner,
                self.sender_two,
                self.receiver,
                self.other_recipient,
                self.outsider,
            )
        )
        self.service = Service(self.db)
        first = self.service.create_session(
            self.owner,
            "project-one",
            {
                "label": "Primary",
                "participants": ["sender-two", "receiver", "other-recipient"],
            },
            "v081-session-primary-0001",
        )
        second = self.service.create_session(
            self.owner,
            "project-one",
            {"label": "Secondary", "participants": ["receiver"]},
            "v081-session-secondary-0001",
        )
        self.session_id = first.payload["trusted_metadata"]["session_id"]
        self.second_session_id = second.payload["trusted_metadata"]["session_id"]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _send(
        self,
        actor: dict,
        recipient: str,
        session_id: str,
        suffix: str,
        *,
        policy: str = "workflow",
    ) -> dict:
        return self.service.create_item(
            actor,
            "project-one",
            session_id,
            {
                "to": recipient,
                "title": f"Title {suffix}",
                "body": f"PRIVATE BODY {suffix}",
                "completion_policy": policy,
            },
            f"v081-send-{suffix}",
        ).payload

    def test_current_open_inbox_is_private_filterable_and_cleanup_safe(self) -> None:
        first = self._send(
            self.owner, "receiver", self.session_id, "first-workflow"
        )
        first_id = first["trusted_metadata"]["item_id"]
        first_seq = first["trusted_metadata"]["event_seq"]
        self.service.change_status(
            self.receiver,
            "project-one",
            self.session_id,
            first_id,
            {"status": "open.in_progress", "expected_version": 1},
            "v081-start-first-0001",
        )
        second = self._send(
            self.sender_two,
            "receiver",
            self.session_id,
            "second-receipt",
            policy="receipt",
        )
        third = self._send(
            self.owner, "receiver", self.second_session_id, "third-workflow"
        )
        hidden = self._send(
            self.owner, "other-recipient", self.session_id, "hidden-item"
        )

        with closing(self.db.connect()) as conn:
            event_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        page_one = self.service.get_open_inbox(
            self.receiver, "project-one", after=0, limit=1
        )
        metadata = page_one["trusted_metadata"]
        self.assertEqual(metadata["total_open_items"], 3)
        self.assertEqual(metadata["after"], 0)
        self.assertEqual(metadata["next_cursor"], first_seq)
        self.assertEqual(metadata["route_limit"], MAX_OPEN_ITEMS_PER_ROUTE)
        self.assertEqual(metadata["warning_threshold"], 80)
        self.assertEqual(
            {
                (route["session_id"], route["creator"]["handle"]): (
                    route["open_items"],
                    route["remaining_capacity"],
                    route["warning"],
                )
                for route in metadata["routes"]
            },
            {
                (self.session_id, "owner"): (1, 99, False),
                (self.session_id, "sender-two"): (1, 99, False),
                (self.second_session_id, "owner"): (1, 99, False),
            },
        )
        self.assertEqual(len(page_one["items"]), 1)
        first_projection = page_one["items"][0]
        self.assertEqual(
            first_projection["trusted_metadata"],
            {
                "creation_event_seq": first_seq,
                "item_id": first_id,
                "project_key": "project-one",
                "session_id": self.session_id,
                "creator": {
                    "user_id": self.owner["id"],
                    "handle": "owner",
                },
                "status": "open.in_progress",
                "completion_policy": "workflow",
                "version": 2,
                "created_at": first["trusted_metadata"]["created_at"],
                "updated_at": first_projection["trusted_metadata"]["updated_at"],
            },
        )
        self.assertEqual(
            first_projection["untrusted_text"], {"title": "Title first-workflow"}
        )
        serialized = json.dumps(page_one, sort_keys=True)
        for forbidden in (
            "PRIVATE BODY",
            '"body"',
            '"note"',
            '"history"',
            "content_risk_flags",
            hidden["trusted_metadata"]["item_id"],
            "other-recipient",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, serialized)
        with closing(self.db.connect()) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], event_count
            )

        exclusive_page_two = self.service.get_open_inbox(
            self.receiver, "project-one", after=first_seq, limit=1
        )
        self.assertEqual(
            exclusive_page_two["items"][0]["trusted_metadata"]["item_id"],
            second["trusted_metadata"]["item_id"],
        )
        self.assertGreater(
            exclusive_page_two["trusted_metadata"]["next_cursor"], first_seq
        )

        self.service.change_status(
            self.receiver,
            "project-one",
            self.session_id,
            first_id,
            {
                "status": "closed.rejected",
                "expected_version": 2,
                "note": "PRIVATE CLOSE NOTE",
            },
            "v081-close-first-0001",
        )
        page_two = self.service.get_open_inbox(
            self.receiver, "project-one", after=first_seq, limit=1
        )
        self.assertEqual(page_two["trusted_metadata"]["total_open_items"], 2)
        self.assertEqual(
            page_two["items"][0]["trusted_metadata"]["item_id"],
            second["trusted_metadata"]["item_id"],
        )
        self.assertGreater(page_two["trusted_metadata"]["next_cursor"], first_seq)

        filters = (
            ({"creator": "owner"}, [third]),
            ({"session_id": self.session_id}, [second]),
            ({"status": "open.pending"}, [second, third]),
            ({"completion_policy": "receipt"}, [second]),
            (
                {
                    "creator": "owner",
                    "session_id": self.second_session_id,
                    "status": "open.pending",
                    "completion_policy": "workflow",
                },
                [third],
            ),
        )
        for kwargs, expected in filters:
            with self.subTest(kwargs=kwargs):
                result = self.service.get_open_inbox(
                    self.receiver, "project-one", **kwargs
                )
                self.assertEqual(
                    [entry["trusted_metadata"]["item_id"] for entry in result["items"]],
                    [entry["trusted_metadata"]["item_id"] for entry in expected],
                )
                self.assertEqual(result["trusted_metadata"]["total_open_items"], 2)

        other_view = self.service.get_open_inbox(
            self.other_recipient, "project-one"
        )
        self.assertEqual(other_view["trusted_metadata"]["total_open_items"], 1)
        self.assertEqual(
            other_view["items"][0]["trusted_metadata"]["item_id"],
            hidden["trusted_metadata"]["item_id"],
        )
        with self.assertRaises(ServiceError) as caught:
            self.service.get_open_inbox(self.outsider, "project-one")
        self.assertEqual(
            (caught.exception.status, caught.exception.code),
            (404, "scope_not_found"),
        )

    def test_open_inbox_validation_is_bounded_and_exact(self) -> None:
        invalid = (
            ({"after": -1}, "invalid_cursor"),
            ({"after": True}, "invalid_cursor"),
            ({"limit": 0}, "invalid_limit"),
            ({"limit": 101}, "invalid_limit"),
            ({"creator": "usr_" + "a" * 32}, "validation_error"),
            ({"session_id": "not-a-session"}, "validation_error"),
            ({"status": "closed.rejected"}, "invalid_status"),
            ({"status": "pending"}, "invalid_status"),
            ({"completion_policy": "anything"}, "invalid_completion_policy"),
        )
        for kwargs, code in invalid:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ServiceError) as caught:
                    self.service.get_open_inbox(
                        self.receiver, "project-one", **kwargs
                    )
                self.assertEqual(caught.exception.code, code)

    def test_capacity_warning_boundaries_and_full_route_are_metadata_only(self) -> None:
        created: list[dict] = []
        for number in range(79):
            created.append(
                self._send(
                    self.owner,
                    "receiver",
                    self.session_id,
                    f"capacity-{number:03d}",
                )
            )
        before = self.service.get_project_inbox(
            self.receiver,
            "project-one",
            after=created[-1]["trusted_metadata"]["event_seq"],
        )
        self.assertEqual(before["events"], [])
        self.assertEqual(before["trusted_metadata"].get("capacity_warnings", []), [])

        eightieth = self._send(
            self.owner, "receiver", self.session_id, "capacity-079"
        )
        created.append(eightieth)
        at_threshold = self.service.get_project_inbox(
            self.receiver,
            "project-one",
            after=eightieth["trusted_metadata"]["event_seq"],
        )
        self.assertEqual(at_threshold["events"], [])
        self.assertEqual(
            at_threshold["trusted_metadata"]["capacity_warnings"],
            [
                {
                    "session_id": self.session_id,
                    "creator": {
                        "user_id": self.owner["id"],
                        "handle": "owner",
                    },
                    "open_items": 80,
                    "limit": 100,
                    "remaining_capacity": 20,
                }
            ],
        )

        first = created[0]["trusted_metadata"]
        self.service.change_status(
            self.receiver,
            "project-one",
            self.session_id,
            first["item_id"],
            {
                "status": "closed.rejected",
                "expected_version": 1,
                "note": "Handled",
            },
            "v081-capacity-close-0001",
        )
        below_again = self.service.get_project_inbox(
            self.receiver, "project-one", after=10_000_000
        )
        self.assertEqual(
            below_again["trusted_metadata"].get("capacity_warnings", []), []
        )

        for number in range(80, 101):
            created.append(
                self._send(
                    self.owner,
                    "receiver",
                    self.session_id,
                    f"capacity-{number:03d}",
                )
            )
        full = self.service.get_open_inbox(
            self.receiver, "project-one", limit=1
        )
        self.assertEqual(full["trusted_metadata"]["total_open_items"], 100)
        self.assertEqual(
            full["trusted_metadata"]["routes"],
            [
                {
                    "session_id": self.session_id,
                    "creator": {
                        "user_id": self.owner["id"],
                        "handle": "owner",
                    },
                    "open_items": 100,
                    "limit": 100,
                    "remaining_capacity": 0,
                    "warning": True,
                }
            ],
        )
        with self.assertRaises(ServiceError) as caught:
            self._send(
                self.owner, "receiver", self.session_id, "capacity-overflow"
            )
        self.assertEqual(caught.exception.code, "queue_limit")
        self.assertEqual(
            caught.exception.details,
            {"limit": 100, "open_items": 100},
        )
        with closing(self.db.connect()) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM items "
                    "WHERE recipient_id = ? AND status LIKE 'open.%'",
                    (self.receiver["id"],),
                ).fetchone()[0],
                100,
            )


class V081MigrationTests(unittest.TestCase):
    def test_schema_ten_adds_the_open_inbox_index_and_query_plan_uses_it(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 10)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root / "krab.db", root / "pepper.key")
            db.initialize()
            with closing(db.connect()) as conn:
                conn.execute("DROP INDEX idx_items_open_inbox")
                conn.execute("UPDATE schema_meta SET version = 9")

            db.initialize()
            with closing(db.connect()) as conn:
                self.assertEqual(
                    conn.execute("SELECT version FROM schema_meta").fetchone()[0], 10
                )
                self.assertIsNotNone(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'index' "
                        "AND name = 'idx_items_open_inbox'"
                    ).fetchone()
                )
                plan = "\n".join(
                    row["detail"]
                    for row in conn.execute(
                        """
                        EXPLAIN QUERY PLAN
                        SELECT created.seq, i.id
                        FROM items i INDEXED BY idx_items_open_inbox
                        JOIN events created INDEXED BY idx_events_item
                          ON created.item_id = i.id
                         AND created.kind = 'item.created'
                        WHERE i.recipient_id = ? AND i.project_id = ?
                          AND i.status LIKE 'open.%' AND created.seq > ?
                        ORDER BY created.seq
                        LIMIT ?
                        """,
                        ("usr_" + "a" * 32, "prj_" + "b" * 32, 0, 50),
                    )
                )
                self.assertIn("idx_items_open_inbox", plan)
                self.assertIn("idx_events_item", plan)
                self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_schema_ten_rejects_missing_open_inbox_index_prerequisites(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "krab.db"
            pepper = root / "pepper.key"
            Database(path, pepper).initialize()
            path.unlink()
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE schema_meta(version INTEGER NOT NULL)")
                conn.execute("INSERT INTO schema_meta VALUES (9)")
                conn.execute("CREATE TABLE items(id TEXT PRIMARY KEY)")
                conn.commit()
            os.chmod(path, 0o600)

            with self.assertRaisesRegex(
                DatabaseError, "open-inbox index prerequisites"
            ):
                Database(path, pepper).initialize()

            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(
                    conn.execute("SELECT version FROM schema_meta").fetchone()[0], 9
                )
                self.assertIsNone(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'index' "
                        "AND name = 'idx_items_open_inbox'"
                    ).fetchone()
                )


if __name__ == "__main__":
    unittest.main()
