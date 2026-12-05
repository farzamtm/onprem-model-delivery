"""Tests of release.py; run with `python3 -m unittest discover -s .github/scripts`."""

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import release

COMPARE = "https://github.com/o/r/compare/inference-server-v{}...inference-server-v{}"
CHANGELOG = f"""# Changelog

## [0.4.0]({COMPARE.format("0.3.0", "0.4.0")}) (2026-12-02)


### Features

* **inference:** serve a language model ([#17](https://github.com/o/r/issues/17))

## [0.3.0]({COMPARE.format("0.2.0", "0.3.0")}) (2026-12-01)

* older
"""


def make_project(root: Path, project: str, component: str, version: str) -> None:
    folder = root / project
    (folder / "docs").mkdir(parents=True)
    (folder / "pyproject.toml").write_text(
        f'[project]\nname = "{component}"\nversion = "{version}"\n\n'
        '[tool.ruff]\ntarget-version = "py312"\n'
    )
    (folder / "uv.lock").write_text(
        f'[[package]]\nname = "anyio"\nversion = "{version}"\n\n'
        f'[[package]]\nname = "{component}"\nversion = "{version}"\nsource = {{ editable = "." }}\n'
    )
    (folder / "docs" / "openapi.json").write_text(
        json.dumps({"openapi": "3.1.0", "info": {"title": "x", "version": version}}, indent=2)
        + "\n"
    )
    (folder / "CHANGELOG.md").write_text(CHANGELOG)


class BumpTest(unittest.TestCase):
    def test_levels(self) -> None:
        self.assertEqual(release.bump("1.4.2", "major"), "2.0.0")
        self.assertEqual(release.bump("1.4.2", "minor"), "1.5.0")
        self.assertEqual(release.bump("1.4.2", "patch"), "1.4.3")
        self.assertEqual(release.bump("0.4.0", "major"), "1.0.0")

    def test_odd_version_is_refused(self) -> None:
        with self.assertRaisesRegex(release.ReleaseError, "not like 1.2.3"):
            release.bump("1.0", "patch")


BOTH = ["hub", "inference"]


class LabelTest(unittest.TestCase):
    def levels(self, labels: list[str], projects: list[str]) -> dict[str, str | None]:
        return release.release_levels(labels, projects)

    def test_general_label_covers_every_changed_project(self) -> None:
        self.assertEqual(
            self.levels(["minor", "documentation"], BOTH), {"hub": "minor", "inference": "minor"}
        )
        self.assertEqual(self.levels(["no release"], ["hub"]), {"hub": None})

    def test_project_labels_set_different_levels(self) -> None:
        labels = ["inference: minor", "hub: patch"]
        self.assertEqual(self.levels(labels, BOTH), {"hub": "patch", "inference": "minor"})

    def test_project_label_wins_over_the_general_label(self) -> None:
        self.assertEqual(
            self.levels(["minor", "hub: no release"], BOTH), {"hub": None, "inference": "minor"}
        )
        self.assertEqual(
            self.levels(["patch", "inference: major"], BOTH), {"hub": "patch", "inference": "major"}
        )

    def test_pr_without_project_needs_no_release(self) -> None:
        self.assertEqual(self.levels(["no release"], []), {})
        for labels in ([], ["minor"]):
            with (
                self.subTest(labels=labels),
                self.assertRaisesRegex(release.ReleaseError, "label it 'no release'"),
            ):
                self.levels(labels, [])

    def test_every_changed_project_needs_exactly_one_level(self) -> None:
        cases = [
            ([], ["hub"], "hub/ needs exactly one level"),
            (["documentation"], ["hub"], "hub/ needs exactly one level"),
            (["inference: minor"], BOTH, "hub/ needs exactly one level"),
            (["hub: minor", "hub: patch"], ["hub"], r"found: hub: minor, hub: patch"),
            (["minor", "patch"], ["hub"], "more than one general release label"),
        ]
        for labels, projects, message in cases:
            with self.subTest(labels=labels), self.assertRaisesRegex(release.ReleaseError, message):
                self.levels(labels, projects)

    def test_label_for_an_unchanged_project_is_refused(self) -> None:
        with self.assertRaisesRegex(
            release.ReleaseError, "'hub: minor' but the PR changes nothing in hub/"
        ):
            self.levels(["minor", "hub: minor"], ["inference"])


class PlanAndApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        make_project(self.root, "hub", "model-hub", "0.3.0")
        make_project(self.root, "inference", "inference-server", "0.4.0")

    def test_plan_releases_only_touched_projects(self) -> None:
        releases = release.plan(["minor"], ["inference/src/x.py", "docs/adr/1.md"], self.root)
        self.assertEqual(
            releases, [release.Release("inference", "inference-server", "minor", "0.4.0", "0.5.0")]
        )
        self.assertEqual(releases[0].tag, "inference-server-v0.5.0")

    def test_plan_releases_every_touched_project(self) -> None:
        releases = release.plan(["patch"], ["hub/README.md", "inference/a.py"], self.root)
        self.assertEqual(
            [(r.project, r.new) for r in releases], [("hub", "0.3.1"), ("inference", "0.4.1")]
        )

    def test_no_release_plans_nothing(self) -> None:
        self.assertEqual(release.plan(["no release"], ["hub/src/x.py"], self.root), [])

    def test_mixed_levels_in_one_plan(self) -> None:
        releases = release.plan(
            ["inference: minor", "hub: patch"], ["hub/a", "inference/b"], self.root
        )
        self.assertEqual(
            [(r.component, r.level, r.new) for r in releases],
            [("model-hub", "patch", "0.3.1"), ("inference-server", "minor", "0.5.0")],
        )

    def test_release_label_without_project_is_refused(self) -> None:
        with self.assertRaisesRegex(release.ReleaseError, "changes no project folder"):
            release.plan(["minor"], ["docs/adr/1.md", ".github/workflows/x.yml"], self.root)

    def test_write_versions_updates_every_version_file(self) -> None:
        releases = release.plan(["major"], ["inference/src/x.py"], self.root)
        release.write_versions(releases, 21, "feat(inference): stream answers", "o/r", self.root)

        folder = self.root / "inference"
        self.assertIn('version = "1.0.0"', (folder / "pyproject.toml").read_text())
        self.assertIn('target-version = "py312"', (folder / "pyproject.toml").read_text())
        lock = (folder / "uv.lock").read_text()
        self.assertIn('name = "inference-server"\nversion = "1.0.0"', lock)
        self.assertIn('name = "anyio"\nversion = "0.4.0"', lock)  # other packages untouched
        spec = json.loads((folder / "docs" / "openapi.json").read_text())
        self.assertEqual(spec["info"]["version"], "1.0.0")
        changelog = (folder / "CHANGELOG.md").read_text()
        self.assertTrue(
            changelog.startswith(
                "# Changelog\n\n## [1.0.0](https://github.com/o/r/compare/"
                "inference-server-v0.4.0...inference-server-v1.0.0) ("
            )
        )
        self.assertIn(
            "### Breaking changes\n\n* feat(inference): stream answers "
            "([#21](https://github.com/o/r/pull/21))\n\n## [0.4.0]",
            changelog,
        )
        self.assertIn('version = "0.3.0"', (self.root / "hub" / "pyproject.toml").read_text())

    def test_notes_are_the_changelog_section(self) -> None:
        self.assertEqual(
            release.notes("inference", "0.4.0", self.root),
            "### Features\n\n* **inference:** serve a language model "
            "([#17](https://github.com/o/r/issues/17))\n",
        )
        self.assertEqual(release.notes("inference", "0.3.0", self.root), "* older\n")
        with self.assertRaisesRegex(release.ReleaseError, "no CHANGELOG section for 9.9.9"):
            release.notes("inference", "9.9.9", self.root)

    def test_missing_version_line_is_refused(self) -> None:
        (self.root / "hub" / "pyproject.toml").write_text('[project]\nname = "model-hub"\n')
        with self.assertRaisesRegex(release.ReleaseError, "no version line"):
            release.plan(["patch"], ["hub/x"], self.root)


class PrepareTest(unittest.TestCase):
    """prepare() in a real git repository: commit and tag once, recognise a re-run."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        make_project(self.root, "hub", "model-hub", "0.3.0")
        make_project(self.root, "inference", "inference-server", "0.4.0")
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")

    def git(self, *args: str) -> str:
        return subprocess.run(  # noqa: S603 - argument list, no shell
            ["git", *args],  # noqa: S607
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def prepare(self, pr: int, labels: list[str], files: list[str]):  # type: ignore[no-untyped-def]
        return release.prepare(pr, "o/r", labels, f"feat: change {pr}", files, self.root)

    def test_release_is_committed_and_tagged(self) -> None:
        recorded, releases = self.prepare(21, ["minor"], ["inference/src/x.py"])

        self.assertFalse(recorded)
        self.assertEqual([r.tag for r in releases], ["inference-server-v0.5.0"])
        self.assertEqual(self.git("tag").split(), ["inference-server-v0.5.0"])
        message = self.git("log", "-1", "--format=%B")
        self.assertTrue(message.startswith("chore(release): inference-server 0.5.0\n"))
        self.assertIn("Released by the label on #21.", message)
        self.assertEqual(self.git("status", "--porcelain"), "")  # everything committed

    def test_rerun_finds_the_release_instead_of_bumping_again(self) -> None:
        _, first = self.prepare(21, ["minor"], ["inference/src/x.py"])
        self.git("commit", "-q", "--allow-empty", "-m", "feat: merged later")

        recorded, again = self.prepare(21, ["minor"], ["inference/src/x.py"])

        self.assertTrue(recorded)
        self.assertEqual(again, first)
        self.assertIn('version = "0.5.0"', (self.root / "inference/pyproject.toml").read_text())
        self.assertEqual(self.git("tag").split(), ["inference-server-v0.5.0"])

    def test_pr_numbers_are_matched_exactly(self) -> None:
        self.prepare(21, ["patch"], ["hub/src/x.py"])
        recorded, releases = self.prepare(2, ["patch"], ["hub/src/x.py"])
        self.assertFalse(recorded)  # "#21." isn't "#2."
        self.assertEqual([r.new for r in releases], ["0.3.2"])

    def test_existing_tag_is_a_clear_error(self) -> None:
        self.git("tag", "inference-server-v0.5.0")
        with self.assertRaisesRegex(
            release.ReleaseError, "tag inference-server-v0.5.0 already exists"
        ):
            self.prepare(21, ["minor"], ["inference/src/x.py"])
        self.assertEqual(self.git("rev-list", "--count", "HEAD").strip(), "1")  # nothing written

    def test_no_release_commits_nothing(self) -> None:
        recorded, releases = self.prepare(5, ["no release"], ["hub/src/x.py"])
        self.assertEqual((recorded, releases), (False, []))
        self.assertEqual(self.git("rev-list", "--count", "HEAD").strip(), "1")


class CommandLineTest(unittest.TestCase):
    def test_wrong_labels_exit_1_with_an_annotation(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as files:
            files.write("hub/src/x.py\n")
            files.flush()
            args = ["plan", "--pr", "1", "--repo", "o/r", "--labels", "", "--files", files.name]
            # Captured: printed as-is, GitHub would show it as an error on this check.
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(release.main(args), 1)
        self.assertTrue(err.getvalue().startswith("::error::hub/ needs exactly one level"))

    def test_plan_prints_the_releases(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as files:
            files.write("docs/x.md\n")
            files.flush()
            out = io.StringIO()
            args = ["plan", "--pr", "1", "--repo", "o/r", "--labels", "no release"]
            with contextlib.redirect_stdout(out):
                self.assertEqual(release.main([*args, "--files", files.name]), 0)
        self.assertEqual(out.getvalue(), "[]\n")

    def test_component(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(release.main(["component", "--project", "inference"]), 0)
        self.assertEqual(out.getvalue(), "inference-server\n")


if __name__ == "__main__":
    unittest.main()
