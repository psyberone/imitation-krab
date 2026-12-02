from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from imitation_krab.db import SCHEMA_VERSION, Database
from imitation_krab.service import Service, ServiceError


class V080ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.db = Database(root / "krab.db", root / "pepper.key")
        self.db.initialize()
        _, owner_token = self.db.create_user("owner")
        _, coordinator_token = self.db.create_user("coordinator")
        _, worker_token = self.db.create_user("worker")
        _, member_token = self.db.create_user("member")
        self.db.create_project("project-one", "Project One")
        self.db.add_project_member("project-one", "owner", "admin")
        self.db.add_project_member("project-one", "coordinator", "coordinator")
        self.db.add_project_member("project-one", "worker", "member")
        self.db.add_project_member("project-one", "member", "member")
        self.owner = self.db.authenticate(owner_token)
        self.coordinator = self.db.authenticate(coordinator_token)
        self.worker = self.db.authenticate(worker_token)
        self.member = self.db.authenticate(member_token)
        assert self.owner and self.coordinator and self.worker and self.member
        self.service = Service(self.db)
        session = self.service.create_session(
            self.owner,
            "project-one",
            {
                "label": "Review session",
                "participants": ["coordinator", "worker", "member"],
            },
            "v080-review-session-0001",
        )
        self.session_id = session.payload["trusted_metadata"]["session_id"]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _claim(self, suffix: str, *, active: bool = True) -> str:
        created = self.service.create_work_claim(
            self.owner,
            "project-one",
            "issue",
            {"external_id": f"owner/repository#{suffix}"},
            f"v080-create-{suffix}",
        )
        claim_id = created.payload["trusted_metadata"]["claim_id"]
        self.service.claim_work(
            self.worker,
            "project-one",
            "issue",
            claim_id,
            {"expected_version": 1},
            f"v080-claim-{suffix}",
        )
        if active:
            self.service.change_work_status(
                self.worker,
                "project-one",
                "issue",
                claim_id,
                {"status": "active", "expected_version": 2},
                f"v080-activate-{suffix}",
            )
        return claim_id

    def _submit(self, claim_id: str, version: int, key: str, body: str = "Ready"):
        return self.service.submit_work(
            self.worker,
            "project-one",
            "issue",
            claim_id,
            {
                "to": "coordinator",
                "session_id": self.session_id,
                "expected_version": version,
                "body": body,
            },
            key,
        )

    def _claim_counts(self, claim_id: str) -> dict[str, object]:
        with closing(self.db.connect()) as conn:
            claim = conn.execute(
                "SELECT status, version, review_round FROM work_claims WHERE id = ?",
                (claim_id,),
            ).fetchone()
            return {
                "claim": dict(claim),
                "markers": conn.execute(
                    "SELECT COUNT(*) FROM work_claim_review_requests WHERE claim_id = ?",
                    (claim_id,),
                ).fetchone()[0],
                "items": conn.execute(
                    "SELECT COUNT(*) FROM items WHERE work_claim_id = ?",
                    (claim_id,),
                ).fetchone()[0],
                "submissions": conn.execute(
                    "SELECT COUNT(*) FROM audit_log "
                    "WHERE target = ? AND action = 'work_claim.submitted'",
                    (claim_id,),
                ).fetchone()[0],
            }

    def test_held_claim_can_resume_or_release_without_becoming_a_lock(self) -> None:
        claim_id = self._claim("held-lifecycle")
        held = self.service.change_work_status(
            self.worker,
            "project-one",
            "issue",
            claim_id,
            {"status": "held", "expected_version": 3},
            "v080-hold-lifecycle-0001",
        )
        replay = self.service.change_work_status(
            self.worker,
            "project-one",
            "issue",
            claim_id,
            {"status": "held", "expected_version": 3},
            "v080-hold-lifecycle-0001",
        )
        self.assertEqual(held.payload["trusted_metadata"]["status"], "held")
        self.assertEqual(held.payload["trusted_metadata"]["version"], 4)
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.payload, held.payload)

        filtered = self.service.list_work_claims(
            self.owner, "project-one", "issue", status="held"
        )
        self.assertEqual(
            [entry["trusted_metadata"]["claim_id"] for entry in filtered["claims"]],
            [claim_id],
        )
        with closing(self.db.connect()) as conn:
            audit = conn.execute(
                "SELECT actor_user_id, details_json, created_at FROM audit_log "
                "WHERE target = ? AND action = 'work_claim.status_changed' "
                "ORDER BY seq DESC LIMIT 1",
                (claim_id,),
            ).fetchone()
        details = json.loads(audit["details_json"])
        self.assertEqual(audit["actor_user_id"], self.worker["id"])
        self.assertEqual(details["from_status"], "active")
        self.assertEqual(details["to_status"], "held")
        self.assertEqual(details["version"], 4)
        self.assertTrue(audit["created_at"].endswith("Z"))

        resumed = self.service.change_work_status(
            self.coordinator,
            "project-one",
            "issue",
            claim_id,
            {"status": "active", "expected_version": 4},
            "v080-resume-lifecycle-0001",
        )
        self.assertEqual(resumed.payload["trusted_metadata"]["status"], "active")
        held_again = self.service.change_work_status(
            self.owner,
            "project-one",
            "issue",
            claim_id,
            {"status": "held", "expected_version": 5},
            "v080-admin-hold-lifecycle-0001",
        )
        self.assertEqual(held_again.payload["trusted_metadata"]["status"], "held")
        released = self.service.release_work(
            self.worker,
            "project-one",
            "issue",
            claim_id,
            {"expected_version": 6},
            "v080-release-held-lifecycle-0001",
        )
        metadata = released.payload["trusted_metadata"]
        self.assertEqual(metadata["status"], "available")
        self.assertIsNone(metadata["assignee"])
        with closing(self.db.connect()) as conn:
            release_audit = json.loads(
                conn.execute(
                    "SELECT details_json FROM audit_log "
                    "WHERE target = ? AND action = 'work_claim.released' "
                    "ORDER BY seq DESC LIMIT 1",
                    (claim_id,),
                ).fetchone()[0]
            )
        self.assertEqual(release_audit["from_status"], "held")
        self.assertEqual(release_audit["to_status"], "available")
        self.assertEqual(release_audit["version"], 7)

    def test_held_transition_boundaries_and_conflicts_are_explicit(self) -> None:
        active_id = self._claim("held-boundaries")
        with self.assertRaises(ServiceError) as caught:
            self.service.change_work_status(
                self.member,
                "project-one",
                "issue",
                active_id,
                {"status": "held", "expected_version": 3},
                "v080-member-hold-denied-0001",
            )
        self.assertEqual(caught.exception.code, "forbidden")
        self.assertEqual(
            caught.exception.details["authorized_actors"],
            ["assignee", "coordinator", "admin"],
        )

        with self.assertRaises(ServiceError) as caught:
            self.service.change_work_status(
                self.worker,
                "project-one",
                "issue",
                active_id,
                {"status": "held", "expected_version": 2},
                "v080-stale-hold-0001",
            )
        self.assertEqual(caught.exception.code, "version_conflict")
        self.assertEqual(caught.exception.details["current_status"], "active")

        claimed_id = self._claim("claimed-cannot-hold", active=False)
        with self.assertRaises(ServiceError) as caught:
            self.service.change_work_status(
                self.worker,
                "project-one",
                "issue",
                claimed_id,
                {"status": "held", "expected_version": 2},
                "v080-claimed-hold-denied-0001",
            )
        self.assertEqual(caught.exception.code, "invalid_transition")

        self.service.change_work_status(
            self.worker,
            "project-one",
            "issue",
            active_id,
            {"status": "held", "expected_version": 3},
            "v080-boundary-hold-0001",
        )
        for target in ("under_review", "done"):
            with self.subTest(target=target), self.assertRaises(ServiceError) as caught:
                self.service.change_work_status(
                    self.worker,
                    "project-one",
                    "issue",
                    active_id,
                    {"status": target, "expected_version": 4},
                    f"v080-held-{target}-denied-0001",
                )
            self.assertEqual(caught.exception.code, "invalid_transition")

    def test_claim_queue_orders_held_between_active_and_claimed(self) -> None:
        review_id = self._claim("order-review")
        self.service.change_work_status(
            self.worker,
            "project-one",
            "issue",
            review_id,
            {"status": "under_review", "expected_version": 3},
            "v080-order-review-submit-0001",
        )
        active_id = self._claim("order-active")
        held_id = self._claim("order-held")
        self.service.change_work_status(
            self.worker,
            "project-one",
            "issue",
            held_id,
            {"status": "held", "expected_version": 3},
            "v080-order-held-0001",
        )
        claimed_id = self._claim("order-claimed", active=False)
        available = self.service.create_work_claim(
            self.owner,
            "project-one",
            "issue",
            {"external_id": "owner/repository#order-available"},
            "v080-order-available-create-0001",
        ).payload["trusted_metadata"]["claim_id"]

        listed = self.service.list_work_claims(self.owner, "project-one", "issue")
        self.assertEqual(
            [entry["trusted_metadata"]["claim_id"] for entry in listed["claims"]],
            [review_id, active_id, held_id, claimed_id, available],
        )

    def test_submit_is_atomic_explicit_idempotent_and_round_aware(self) -> None:
        claim_id = self._claim("atomic-submit")
        result = self._submit(
            claim_id,
            3,
            "v080-atomic-submit-0001",
            "Please review this exact candidate.",
        )
        replay = self._submit(
            claim_id,
            3,
            "v080-atomic-submit-0001",
            "Please review this exact candidate.",
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.payload, result.payload)
        metadata = result.payload["trusted_metadata"]
        self.assertEqual(metadata["action"], "submitted")
        self.assertEqual(metadata["review_round"], 1)
        claim = result.payload["claim"]["trusted_metadata"]
        self.assertEqual(claim["status"], "under_review")
        self.assertEqual(claim["version"], 4)
        notification = result.payload["notification"]
        notice_metadata = notification["trusted_metadata"]
        self.assertEqual(notice_metadata["creator"]["handle"], "worker")
        self.assertEqual(notice_metadata["recipient"]["handle"], "coordinator")
        self.assertEqual(notice_metadata["completion_policy"], "receipt")
        self.assertEqual(notice_metadata["work_claim"]["claim_id"], claim_id)
        self.assertEqual(
            notification["untrusted_text"]["body"],
            "Please review this exact candidate.",
        )
        self.assertIn("review round 1", notification["untrusted_text"]["title"])
        self.assertEqual(
            self._claim_counts(claim_id),
            {
                "claim": {"status": "active", "version": 4, "review_round": 1},
                "markers": 1,
                "items": 1,
                "submissions": 1,
            },
        )

        detail = self.service.get_work_claim(
            self.coordinator, "project-one", "issue", claim_id
        )
        submitted = detail["review_history"][0]["trusted_metadata"]
        self.assertEqual(submitted["action"], "submitted")
        self.assertEqual(
            submitted["notification_item_id"], metadata["notification_item_id"]
        )
        inbox = self.service.get_project_inbox(self.coordinator, "project-one")
        self.assertEqual(
            [entry["trusted_metadata"]["item_id"] for entry in inbox["events"]],
            [metadata["notification_item_id"]],
        )

        returned = self.service.review_work(
            self.coordinator,
            "project-one",
            "issue",
            claim_id,
            {
                "action": "changes_requested",
                "expected_version": 4,
                "session_id": self.session_id,
                "body": "Please revise.",
            },
            "v080-submit-return-0001",
        )
        self.assertEqual(returned.payload["claim"]["trusted_metadata"]["version"], 5)
        second = self._submit(claim_id, 5, "v080-atomic-submit-0002", "Revised.")
        self.assertEqual(second.payload["trusted_metadata"]["review_round"], 2)
        self.assertEqual(second.payload["claim"]["trusted_metadata"]["version"], 6)

        with self.assertRaises(ServiceError) as caught:
            self._submit(
                claim_id,
                5,
                "v080-atomic-submit-0002",
                "Different request under the same key.",
            )
        self.assertEqual(caught.exception.code, "idempotency_conflict")

    def test_submit_rejects_bad_actor_recipient_scope_and_capacity_atomically(self) -> None:
        claim_id = self._claim("submit-boundaries")
        baseline = self._claim_counts(claim_id)

        cases = [
            (
                self.member,
                {
                    "to": "coordinator",
                    "session_id": self.session_id,
                    "expected_version": 3,
                    "body": "Not my claim.",
                },
                "v080-submit-nonassignee-0001",
                "forbidden",
            ),
            (
                self.worker,
                {
                    "to": "member",
                    "session_id": self.session_id,
                    "expected_version": 3,
                    "body": "Wrong review role.",
                },
                "v080-submit-member-recipient-0001",
                "review_recipient_required",
            ),
            (
                self.worker,
                {
                    "to": "coordinator",
                    "session_id": self.session_id,
                    "expected_version": 2,
                    "body": "Stale version.",
                },
                "v080-submit-stale-0001",
                "version_conflict",
            ),
        ]
        for actor, payload, key, code in cases:
            with self.subTest(code=code), self.assertRaises(ServiceError) as caught:
                self.service.submit_work(
                    actor,
                    "project-one",
                    "issue",
                    claim_id,
                    payload,
                    key,
                )
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(self._claim_counts(claim_id), baseline)

        _, absent_token = self.db.create_user("absent-coordinator")
        self.db.add_project_member(
            "project-one", "absent-coordinator", "coordinator"
        )
        assert self.db.authenticate(absent_token)
        with self.assertRaises(ServiceError) as caught:
            self.service.submit_work(
                self.worker,
                "project-one",
                "issue",
                claim_id,
                {
                    "to": "absent-coordinator",
                    "session_id": self.session_id,
                    "expected_version": 3,
                    "body": "Recipient is outside the session.",
                },
                "v080-submit-wrong-session-0001",
            )
        self.assertEqual(caught.exception.code, "recipient_not_found")
        self.assertEqual(self._claim_counts(claim_id), baseline)

        with patch("imitation_krab.service.MAX_OPEN_ITEMS_PER_ROUTE", 0):
            with self.assertRaises(ServiceError) as caught:
                self._submit(claim_id, 3, "v080-submit-full-route-0001")
        self.assertEqual(caught.exception.code, "queue_limit")
        self.assertEqual(self._claim_counts(claim_id), baseline)

    def test_submit_rejects_self_routing(self) -> None:
        created = self.service.create_work_claim(
            self.owner,
            "project-one",
            "issue",
            {"external_id": "owner/repository#self-route"},
            "v080-self-route-create-0001",
        )
        claim_id = created.payload["trusted_metadata"]["claim_id"]
        self.service.claim_work(
            self.coordinator,
            "project-one",
            "issue",
            claim_id,
            {"expected_version": 1},
            "v080-self-route-claim-0001",
        )
        self.service.change_work_status(
            self.coordinator,
            "project-one",
            "issue",
            claim_id,
            {"status": "active", "expected_version": 2},
            "v080-self-route-active-0001",
        )
        with self.assertRaises(ServiceError) as caught:
            self.service.submit_work(
                self.coordinator,
                "project-one",
                "issue",
                claim_id,
                {
                    "to": "coordinator",
                    "session_id": self.session_id,
                    "expected_version": 3,
                    "body": "Self review request.",
                },
                "v080-self-route-submit-0001",
            )
        self.assertEqual(caught.exception.code, "self_assignment")
        self.assertEqual(self._claim_counts(claim_id)["items"], 0)

    def test_submit_rolls_back_notification_when_claim_update_fails(self) -> None:
        claim_id = self._claim("submit-rollback")
        baseline = self._claim_counts(claim_id)
        with closing(self.db.connect()) as conn:
            conn.execute("""
                CREATE TRIGGER reject_review_round_update
                BEFORE UPDATE OF review_round ON work_claims
                FOR EACH ROW WHEN NEW.review_round > OLD.review_round
                BEGIN
                    SELECT RAISE(ABORT, 'injected submit failure');
                END
                """)
            conn.commit()
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "injected submit"):
                self._submit(claim_id, 3, "v080-submit-rollback-0001")
        finally:
            with closing(self.db.connect()) as conn:
                conn.execute("DROP TRIGGER reject_review_round_update")
                conn.commit()
        self.assertEqual(self._claim_counts(claim_id), baseline)

    def test_competing_submissions_create_exactly_one_notification(self) -> None:
        claim_id = self._claim("submit-race")
        barrier = threading.Barrier(2)

        def submit(key: str) -> tuple[str, str]:
            barrier.wait(timeout=2)
            try:
                result = self._submit(claim_id, 3, key, "Race submission.")
                return "won", result.payload["claim"]["trusted_metadata"]["status"]
            except ServiceError as exc:
                return "lost", exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    submit,
                    ("v080-submit-race-0001", "v080-submit-race-0002"),
                )
            )
        self.assertEqual([outcome for outcome, _ in results].count("won"), 1)
        self.assertEqual([outcome for outcome, _ in results].count("lost"), 1)
        self.assertEqual(
            next(value for outcome, value in results if outcome == "lost"),
            "version_conflict",
        )
        self.assertEqual(self._claim_counts(claim_id)["items"], 1)


class V080MigrationTests(unittest.TestCase):
    def test_current_schema_includes_the_v080_migration(self) -> None:
        self.assertGreaterEqual(SCHEMA_VERSION, 9)

    def test_schema_eight_rebuild_preserves_claim_links_and_review_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root / "krab.db", root / "pepper.key")
            db.initialize()
            _, owner_token = db.create_user("owner")
            _, worker_token = db.create_user("worker")
            db.create_project("project-one", "Project One")
            db.add_project_member("project-one", "owner", "admin")
            db.add_project_member("project-one", "worker", "member")
            owner = db.authenticate(owner_token)
            worker = db.authenticate(worker_token)
            assert owner and worker
            service = Service(db)
            session_id = service.create_session(
                owner,
                "project-one",
                {"label": "Migration", "participants": ["worker"]},
                "v080-migration-session-0001",
            ).payload["trusted_metadata"]["session_id"]
            claim_id = service.create_work_claim(
                owner,
                "project-one",
                "issue",
                {"external_id": "owner/repository#migration"},
                "v080-migration-claim-0001",
            ).payload["trusted_metadata"]["claim_id"]
            service.claim_work(
                worker,
                "project-one",
                "issue",
                claim_id,
                {"expected_version": 1},
                "v080-migration-take-0001",
            )
            service.change_work_status(
                worker,
                "project-one",
                "issue",
                claim_id,
                {"status": "active", "expected_version": 2},
                "v080-migration-active-0001",
            )
            service.change_work_status(
                worker,
                "project-one",
                "issue",
                claim_id,
                {"status": "under_review", "expected_version": 3},
                "v080-migration-submit-0001",
            )
            item_id = service.create_item(
                owner,
                "project-one",
                session_id,
                {
                    "to": "worker",
                    "title": "Linked",
                    "body": "Preserve this link.",
                    "claim_id": claim_id,
                },
                "v080-migration-item-0001",
            ).payload["trusted_metadata"]["item_id"]

            conn = db.connect()
            try:
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("PRAGMA legacy_alter_table = ON")
                conn.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE work_claims RENAME TO work_claims_v9;
                    CREATE TABLE work_claims (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        kind TEXT NOT NULL CHECK (kind IN ('issue', 'pull_request')),
                        external_id TEXT NOT NULL CHECK (length(external_id) BETWEEN 1 AND 256),
                        assignee_id TEXT,
                        status TEXT NOT NULL DEFAULT 'available' CHECK (status IN (
                            'available', 'claimed', 'active', 'done'
                        )),
                        version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
                        review_round INTEGER NOT NULL DEFAULT 0 CHECK (review_round >= 0),
                        created_by TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE (project_id, kind, external_id),
                        UNIQUE (project_id, id),
                        CHECK (
                            (status = 'available' AND assignee_id IS NULL)
                            OR (status IN ('claimed', 'active', 'done') AND assignee_id IS NOT NULL)
                        ),
                        FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE RESTRICT,
                        FOREIGN KEY (project_id, assignee_id)
                            REFERENCES project_members(project_id, user_id) ON DELETE RESTRICT,
                        FOREIGN KEY (project_id, created_by)
                            REFERENCES project_members(project_id, user_id) ON DELETE RESTRICT
                    );
                    INSERT INTO work_claims SELECT * FROM work_claims_v9;
                    DROP TABLE work_claims_v9;
                    CREATE INDEX idx_work_claims_queue
                        ON work_claims(project_id, kind, status, updated_at, id);
                    CREATE INDEX idx_work_claims_assignee
                        ON work_claims(assignee_id, project_id, status);
                    UPDATE schema_meta SET version = 8;
                    COMMIT;
                    """)
            finally:
                conn.execute("PRAGMA legacy_alter_table = OFF")
                conn.execute("PRAGMA foreign_keys = ON")
                conn.close()

            db.initialize()
            with closing(db.connect()) as conn:
                claim = conn.execute(
                    "SELECT status, version, review_round, assignee_id "
                    "FROM work_claims WHERE id = ?",
                    (claim_id,),
                ).fetchone()
                self.assertEqual(
                    dict(claim),
                    {
                        "status": "active",
                        "version": 4,
                        "review_round": 1,
                        "assignee_id": worker["id"],
                    },
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT work_claim_id FROM items WHERE id = ?", (item_id,)
                    ).fetchone()[0],
                    claim_id,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM work_claim_review_requests "
                        "WHERE claim_id = ?",
                        (claim_id,),
                    ).fetchone()[0],
                    1,
                )
                conn.execute(
                    "UPDATE work_claims SET status = 'held' WHERE id = ?", (claim_id,)
                )
                index_names = {
                    row["name"]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'work_claims'"
                    )
                }
                self.assertIn("idx_work_claims_queue", index_names)
                self.assertIn("idx_work_claims_assignee", index_names)
                trigger_names = {
                    row["name"]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                    )
                }
                self.assertIn("items_work_claim_scope_insert", trigger_names)
                self.assertIn("items_work_claim_immutable", trigger_names)
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()
