from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ImportError:  # The runtime deliberately has no third-party dependencies.
    Draft202012Validator = None  # type: ignore[assignment]
    Registry = None  # type: ignore[assignment]
    Resource = None  # type: ignore[assignment]

from imitation_krab.db import Database
from imitation_krab.service import Service


class SchemaFileTests(unittest.TestCase):
    def test_held_claim_status_is_published(self) -> None:
        root = Path(__file__).resolve().parents[1] / "schemas" / "v1"
        resources = json.loads((root / "resources.schema.json").read_text())["$defs"]
        self.assertEqual(
            resources["claim"]["properties"]["trusted_metadata"]["properties"][
                "status"
            ]["enum"],
            ["available", "claimed", "active", "held", "under_review", "done"],
        )

    def test_item_policy_is_published_on_every_item_surface(self) -> None:
        root = Path(__file__).resolve().parents[1] / "schemas" / "v1"

        def unique_keys(pairs):
            result = {}
            for key, value in pairs:
                self.assertNotIn(key, result)
                result[key] = value
            return result

        resources = json.loads(
            (root / "resources.schema.json").read_text(), object_pairs_hook=unique_keys
        )["$defs"]
        self.assertIn("closed.handled", resources["item_status"]["enum"])
        for name in ("item", "event", "activity_event"):
            with self.subTest(resource=name):
                metadata = resources[name]["properties"]["trusted_metadata"]
                self.assertIn("completion_policy", metadata["required"])
                self.assertEqual(metadata["properties"]["completion_policy"],
                                 {"enum": ["workflow", "receipt"]})

    def test_reply_binding_is_published_only_on_private_item_surfaces(self) -> None:
        root = Path(__file__).resolve().parents[1] / "schemas" / "v1"
        resources = json.loads((root / "resources.schema.json").read_text())["$defs"]
        expected = {
            "oneOf": [
                {"type": "null"},
                {"type": "string", "pattern": "^itm_[0-9a-f]{32}$"},
            ]
        }
        for name in ("item", "event"):
            with self.subTest(resource=name):
                metadata = resources[name]["properties"]["trusted_metadata"]
                self.assertIn("in_reply_to_item_id", metadata["required"])
                self.assertEqual(
                    metadata["properties"]["in_reply_to_item_id"], expected
                )
        activity = resources["activity_event"]["properties"]["trusted_metadata"]
        self.assertNotIn("in_reply_to_item_id", activity["required"])
        self.assertNotIn("in_reply_to_item_id", activity["properties"])

    def test_schema_catalog_is_parseable_and_all_local_refs_exist(self) -> None:
        root = Path(__file__).resolve().parents[1] / "schemas" / "v1"
        expected = {
            "activity.schema.json",
            "admin-project-list.schema.json",
            "admin-project-members.schema.json",
            "admin-user-list.schema.json",
            "claim-detail.schema.json",
            "claim-import.schema.json",
            "claim-list.schema.json",
            "claim.schema.json",
            "error.schema.json",
            "health.schema.json",
            "inbox-ack.schema.json",
            "item.schema.json",
            "my-claims.schema.json",
            "open-inbox.schema.json",
            "project-list.schema.json",
            "queue.schema.json",
            "resources.schema.json",
            "review-result.schema.json",
            "session-list.schema.json",
            "session.schema.json",
            "submission-result.schema.json",
            "whoami.schema.json",
        }
        self.assertEqual({path.name for path in root.glob("*.json")}, expected)

        def refs(value: object):
            if isinstance(value, dict):
                if isinstance(value.get("$ref"), str):
                    yield value["$ref"]
                for nested in value.values():
                    yield from refs(nested)
            elif isinstance(value, list):
                for nested in value:
                    yield from refs(nested)

        for path in root.glob("*.json"):
            with self.subTest(schema=path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(
                    document["$schema"],
                    "https://json-schema.org/draft/2020-12/schema",
                )
                self.assertTrue(document["$id"].endswith("/" + path.name))
                for reference in refs(document):
                    file_part = reference.split("#", 1)[0]
                    if file_part and "://" not in file_part:
                        self.assertTrue((root / file_part).is_file(), reference)


@unittest.skipUnless(
    Draft202012Validator is not None,
    "install the optional jsonschema package to validate response examples",
)
class ResponseSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.db = Database(root / "krab.db", root / "pepper.key")
        self.db.initialize()
        _, alice_token = self.db.create_user("alice")
        _, bob_token = self.db.create_user("bob")
        self.db.create_project("project-one", "Project One")
        self.db.add_project_member("project-one", "alice", "admin")
        self.db.add_project_member("project-one", "bob", "member")
        self.alice = self.db.authenticate(alice_token)
        self.bob = self.db.authenticate(bob_token)
        assert self.alice and self.bob
        self.service = Service(self.db)

        schema_root = Path(__file__).resolve().parents[1] / "schemas" / "v1"
        self.schemas = {
            path.name: json.loads(path.read_text(encoding="utf-8"))
            for path in schema_root.glob("*.json")
        }
        resources = [
            (document["$id"], Resource.from_contents(document))
            for document in self.schemas.values()
        ]
        self.registry = Registry().with_resources(resources)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def validate(self, schema_name: str, instance: dict) -> None:
        schema = self.schemas[schema_name]
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema, registry=self.registry).validate(instance)

    def test_health_response_schema(self) -> None:
        for version in (None, "0.6.4", "0.7.0-beta+1", "a" * 64):
            with self.subTest(version=version):
                self.validate("health.schema.json", {
                    "status": "ok", "server_version": version,
                })
        invalid = [
            {}, {"status": "ok"}, {"server_version": None},
            {"status": "down", "server_version": None},
            {"status": "ok", "server_version": None, "extra": True},
        ]
        invalid.extend(
            {"status": "ok", "server_version": version}
            for version in ("", "a" * 65, "0.6.4\n", "evil\x1b[31m", 3)
        )
        validator = Draft202012Validator(self.schemas["health.schema.json"])
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertFalse(validator.is_valid(payload))

    def test_live_service_responses_match_the_catalog(self) -> None:
        self.validate("whoami.schema.json", self.service.whoami(self.alice))
        self.validate(
            "project-list.schema.json", self.service.list_projects(self.alice)
        )
        self.validate("admin-user-list.schema.json", self.db.list_users())
        self.validate(
            "admin-project-list.schema.json", self.db.list_projects_inventory()
        )
        self.validate(
            "admin-project-members.schema.json",
            self.db.list_project_members("project-one"),
        )

        session = self.service.create_session(
            self.alice,
            "project-one",
            {"label": "Review", "participants": ["bob"]},
            "schema-session-0001",
        ).payload
        session_id = session["trusted_metadata"]["session_id"]
        self.validate("session.schema.json", session)
        self.validate(
            "session-list.schema.json",
            self.service.list_sessions(self.bob, "project-one"),
        )

        claim = self.service.create_work_claim(
            self.alice,
            "project-one",
            "issue",
            {"external_id": "owner/repository#700"},
            "schema-claim-0001",
        ).payload
        claim_id = claim["trusted_metadata"]["claim_id"]
        self.validate("claim.schema.json", claim)
        imported = self.service.import_work_claims(
            self.alice,
            "project-one",
            "issue",
            {"external_ids": ["owner/repository#701", "owner/repository#702"]},
            "schema-claim-import-0001",
        ).payload
        self.validate("claim-import.schema.json", imported)
        self.validate(
            "claim-list.schema.json",
            self.service.list_work_claims(self.bob, "project-one", "issue"),
        )
        self.validate(
            "my-claims.schema.json",
            {
                "trusted_metadata": {
                    "project_key": "project-one",
                    "count": 0,
                    "assignee": {
                        "user_id": self.bob["id"],
                        "handle": self.bob["handle"],
                    },
                },
                "claims": [],
            },
        )

        item = self.service.create_item(
            self.alice,
            "project-one",
            session_id,
            {
                "to": "bob",
                "title": "Review",
                "body": "Please review.",
                "claim_id": claim_id,
            },
            "schema-item-0001",
        ).payload
        self.validate("item.schema.json", item)
        self.validate(
            "item.schema.json",
            self.service.get_item(
                self.bob, "project-one", session_id, item["trusted_metadata"]["item_id"]
            ),
        )
        self.validate(
            "queue.schema.json",
            self.service.get_queue(self.bob, "project-one", session_id),
        )
        self.validate(
            "queue.schema.json",
            self.service.get_queue(
                self.bob, "project-one", session_id, latest=True
            ),
        )
        self.validate(
            "queue.schema.json",
            self.service.get_project_inbox(self.bob, "project-one"),
        )
        self.validate(
            "open-inbox.schema.json",
            self.service.get_open_inbox(self.bob, "project-one"),
        )
        self.validate(
            "activity.schema.json",
            self.service.get_project_activity(self.bob, "project-one"),
        )

        self.service.claim_work(
            self.bob,
            "project-one",
            "issue",
            claim_id,
            {"expected_version": 1},
            "schema-claim-take-0001",
        )
        self.service.change_work_status(
            self.bob,
            "project-one",
            "issue",
            claim_id,
            {"status": "active", "expected_version": 2},
            "schema-claim-active-0001",
        )
        submission = self.service.submit_work(
            self.bob,
            "project-one",
            "issue",
            claim_id,
            {
                "to": "alice",
                "session_id": session_id,
                "expected_version": 3,
                "body": "Ready for review.",
            },
            "schema-claim-submit-0001",
        ).payload
        self.validate("submission-result.schema.json", submission)
        review = self.service.review_work(
            self.alice,
            "project-one",
            "issue",
            claim_id,
            {
                "action": "approved",
                "expected_version": 4,
                "session_id": session_id,
                "body": "Approved.",
            },
            "schema-review-0001",
        ).payload
        self.validate("review-result.schema.json", review)
        self.validate(
            "claim-detail.schema.json",
            self.service.get_work_claim(self.bob, "project-one", "issue", claim_id),
        )

        latest = self.service.get_project_inbox(self.bob, "project-one")[
            "trusted_metadata"
        ]["next_cursor"]
        acknowledgement = self.service.ack_project_inbox(
            self.bob,
            "project-one",
            {"through": latest},
            "schema-inbox-ack-0001",
        ).payload
        self.validate("inbox-ack.schema.json", acknowledgement)
        self.validate(
            "error.schema.json",
            {
                "error": {
                    "code": "version_conflict",
                    "message": "work-claim version has changed",
                    "details": {
                        "expected_version": 3,
                        "current_version": 4,
                        "current_status": "under_review",
                    },
                }
            },
        )
        self.validate(
            "error.schema.json",
            {
                "error": {
                    "code": "invalid_transition",
                    "message": "status transition is not permitted for this actor",
                    "details": {
                        "current_status": "open.pending",
                        "requested_status": "open.in_progress",
                        "authorized_actors": ["recipient"],
                    },
                }
            },
        )
        self.validate(
            "error.schema.json",
            {
                "error": {
                    "code": "already_terminal",
                    "message": "work item is already terminal",
                    "details": {
                        "expected_version": 1,
                        "current_version": 2,
                        "current_status": "closed.handled",
                        "requested_status": "closed.handled",
                    },
                }
            },
        )
        self.validate(
            "error.schema.json",
            {
                "error": {
                    "code": "transport_error",
                    "message": "server unavailable: connection refused",
                }
            },
        )


if __name__ == "__main__":
    unittest.main()
