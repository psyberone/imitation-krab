from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path


class CIPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(__file__).resolve().parents[1]

    def test_required_workflow_runs_tests_coverage_build_and_wheel_smoke(self) -> None:
        workflow = (self.root / ".github/workflows/check.yml").read_text(
            encoding="utf-8"
        )
        for expected in (
            'python-version: ["3.11", "3.14"]',
            "python -m pip install -e '.[test]'",
            "python -m coverage run --branch -m unittest discover -s tests -v",
            "python -m coverage report",
            "python -m build",
            "pip install --no-deps",
            "persist-credentials: false",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, workflow)

        actions = re.findall(r"^\s*uses:\s*(\S+)", workflow, re.MULTILINE)
        self.assertGreaterEqual(len(actions), 2)
        for action in actions:
            with self.subTest(action=action):
                self.assertRegex(
                    action,
                    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                )

    def test_complete_test_dependencies_are_explicit_and_runtime_stays_empty(
        self,
    ) -> None:
        configuration = tomllib.loads(
            (self.root / "pyproject.toml").read_text(encoding="utf-8")
        )
        project = configuration["project"]
        self.assertEqual(project["dependencies"], [])
        test_dependencies = project["optional-dependencies"]["test"]
        for name in ("build", "coverage", "jsonschema", "referencing"):
            with self.subTest(name=name):
                self.assertTrue(
                    any(dependency.startswith(name) for dependency in test_dependencies)
                )

    def test_tag_release_publishes_only_verified_wheel_and_checksum(self) -> None:
        workflow = (self.root / ".github/workflows/release.yml").read_text(
            encoding="utf-8"
        )
        for expected in (
            'tags: ["v*"]',
            "contents: write",
            "persist-credentials: false",
            "python -m build --wheel",
            'test "$GITHUB_REF_NAME" = "v$version"',
            "pip install --no-deps",
            "schemas/v1",
            'cmp "$schema" "$installed/$(basename "$schema")"',
            "sha256sum",
            "sha256sum --check SHA256SUMS",
            "gh release create",
            "gh release upload",
            "SHA256SUMS",
            "--clobber",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, workflow)

        actions = re.findall(r"^\s*uses:\s*(\S+)", workflow, re.MULTILINE)
        self.assertEqual(len(actions), 2)
        for action in actions:
            with self.subTest(action=action):
                self.assertRegex(
                    action,
                    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                )

        lowered = workflow.lower()
        self.assertNotIn("pypi", lowered)
        self.assertNotIn("twine", lowered)
        self.assertNotIn("workflow_dispatch", lowered)
        self.assertNotIn("dist/*", workflow)


if __name__ == "__main__":
    unittest.main()
