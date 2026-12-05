#!/usr/bin/env python3
"""Release the projects a merged PR touched, at the level its label chooses (ADR 0008).

Labels choose the level of each project whose folder the PR changed:

    major  1.4.2 → 2.0.0  (0.4.0 → 1.0.0)
    minor  1.4.2 → 1.5.0
    patch  1.4.2 → 1.4.3
    no release

A general label (`minor`) applies to every changed project. A project label
(`hub: patch`, `inference: no release`) applies to that project only and wins over the
general label. Every changed project needs exactly one level; a PR that changes no
project needs `no release`.

Commands (used by .github/workflows/release-label.yml and release.yml):

    release.py plan --pr N --repo OWNER/NAME --labels L1,L2 [--files changed.txt]
        Check the labels; print the releases merging would make, as JSON. Exit 1 with
        a clear error if the labels are wrong or a release label has nothing to release.
    release.py prepare --pr N --repo … --labels … --title T [--files …]
        In a checkout of main: if the PR was already released (its release commit is
        in the history), print that release with "recorded": true and change nothing.
        Otherwise write the new versions into pyproject.toml, uv.lock,
        docs/openapi.json and CHANGELOG.md, commit, tag, and print the release.
    release.py notes --project P --version V
        Print the CHANGELOG section of that version (the GitHub release text).
    release.py component --project P
        Print the project's component name (image name and tag prefix).

Without --files, the PR's changed files come from the GitHub API (`gh`, GH_TOKEN).
Standard library only, so it runs on a bare runner without installing anything.
"""

import argparse
import datetime
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Project folder → component: the package name, image name and tag prefix.
PROJECTS = {"hub": "model-hub", "inference": "inference-server"}
# Release label → its CHANGELOG heading, from the biggest change to the smallest.
LEVELS = {"major": "Breaking changes", "minor": "Features", "patch": "Fixes"}
NO_RELEASE = "no release"
PLAN_TRAILER = "Release-Plan: "
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class ReleaseError(Exception):
    """The PR can't be released as labelled; the message says what to change."""


@dataclass(frozen=True)
class Release:
    """One project's release: from version `old` to `new` at `level`."""

    project: str
    component: str
    level: str
    old: str
    new: str

    @property
    def tag(self) -> str:
        return f"{self.component}-v{self.new}"


def bump(version: str, level: str) -> str:
    """The next version: the part named by `level` goes up, the smaller parts go to 0."""
    match = _VERSION.match(version)
    if not match:
        raise ReleaseError(f"version {version!r} is not like 1.2.3")
    parts = [int(part) for part in match.groups()]
    position = list(LEVELS).index(level)
    parts[position] += 1
    parts[position + 1 :] = [0] * (2 - position)
    return ".".join(str(part) for part in parts)


LEVEL_NAMES = (*LEVELS, NO_RELEASE)


def project_label(project: str, level: str) -> str:
    return f"{project}: {level}"


def release_levels(labels: list[str], projects: list[str]) -> dict[str, str | None]:
    """The level of each changed project (None = no release), from the PR's labels.

    A project label (`hub: patch`) wins over the general label (`patch`) for its
    project. Raises ReleaseError unless every changed project ends up with exactly one
    level, or if a project label names a project the PR doesn't change.
    """
    general = [label for label in labels if label in LEVEL_NAMES]
    if len(general) > 1:
        raise ReleaseError(f"more than one general release label: {', '.join(general)}")
    for label in labels:
        project, _, level = label.partition(": ")
        if project in PROJECTS and level in LEVEL_NAMES and project not in projects:
            raise ReleaseError(f"label '{label}' but the PR changes nothing in {project}/")
    if not projects:
        if general != [NO_RELEASE]:
            raise ReleaseError(
                f"the PR changes no project folder ({', '.join(PROJECTS)}/): "
                f"label it '{NO_RELEASE}'"
            )
        return {}
    levels: dict[str, str | None] = {}
    for project in projects:
        own = [level for level in LEVEL_NAMES if project_label(project, level) in labels]
        chosen = own or general
        if len(chosen) != 1:
            options = ", ".join(LEVEL_NAMES)
            raise ReleaseError(
                f"{project}/ needs exactly one level: add one of the labels {options} "
                f"(all changed projects) or '{project}: <level>' (found: "
                f"{', '.join(project_label(project, level) for level in own) or 'none'})"
            )
        levels[project] = None if chosen[0] == NO_RELEASE else chosen[0]
    return levels


def touched_projects(files: list[str]) -> list[str]:
    return [p for p in PROJECTS if any(f.startswith(f"{p}/") for f in files)]


def current_version(project: str, root: Path = ROOT) -> str:
    text = (root / project / "pyproject.toml").read_text()
    match = re.search(r'(?m)^version = "([^"]+)"$', text)
    if not match:
        raise ReleaseError(f"{project}/pyproject.toml has no version line")
    return match.group(1)


def plan(labels: list[str], files: list[str], root: Path = ROOT) -> list[Release]:
    releases = []
    for project, level in release_levels(labels, touched_projects(files)).items():
        if level is not None:
            old = current_version(project, root)
            releases.append(Release(project, PROJECTS[project], level, old, bump(old, level)))
    return releases


def write_versions(
    releases: list[Release], pr: int, title: str, repo: str, root: Path = ROOT
) -> None:
    """Write each new version into pyproject.toml, uv.lock, openapi.json and CHANGELOG.md."""
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    url = f"https://github.com/{repo}"
    for r in releases:
        folder = root / r.project
        _replace_once(folder / "pyproject.toml", f'version = "{r.old}"', f'version = "{r.new}"')
        _replace_once(
            folder / "uv.lock",
            f'name = "{r.component}"\nversion = "{r.old}"',
            f'name = "{r.component}"\nversion = "{r.new}"',
        )
        openapi = folder / "docs" / "openapi.json"
        spec = json.loads(openapi.read_text())
        spec["info"]["version"] = r.new
        openapi.write_text(json.dumps(spec, indent=2) + "\n")
        entry = (
            f"## [{r.new}]({url}/compare/{r.component}-v{r.old}...{r.tag}) ({today})\n\n"
            f"### {LEVELS[r.level]}\n\n"
            f"* {title} ([#{pr}]({url}/pull/{pr}))\n\n"
        )
        changelog = folder / "CHANGELOG.md"
        text = changelog.read_text()
        head = "# Changelog\n\n"
        if not text.startswith(head):
            raise ReleaseError(f"{changelog} doesn't start with '# Changelog'")
        changelog.write_text(head + entry + text[len(head) :])


def commit_message(releases: list[Release], pr: int) -> str:
    """The release commit's message; the trailer lets a re-run find this release again."""
    names = ", ".join(f"{r.component} {r.new}" for r in releases)
    plan_json = json.dumps([asdict(r) for r in releases])
    return f"chore(release): {names}\n\n{_marker(pr)}\n\n{PLAN_TRAILER}{plan_json}\n"


def recorded_release(pr: int, root: Path = ROOT) -> list[Release] | None:
    """The releases made for PR `pr`, if its release commit is in the checked-out history."""
    log = _git(root, "log", "--format=%B%x1e", "-n", "500")
    for message in log.split("\x1e"):
        lines = message.strip().splitlines()
        if _marker(pr) in lines:
            plan_line = next(line for line in lines if line.startswith(PLAN_TRAILER))
            return [Release(**r) for r in json.loads(plan_line.removeprefix(PLAN_TRAILER))]
    return None


def prepare(
    pr: int, repo: str, labels: list[str], title: str, files: list[str], root: Path = ROOT
) -> tuple[bool, list[Release]]:
    """(already released?, releases). Commits and tags the new versions if not released yet."""
    recorded = recorded_release(pr, root)
    if recorded is not None:
        return True, recorded
    releases = plan(labels, files, root)
    existing = set(_git(root, "tag", "--list").split())
    for r in releases:
        if r.tag in existing:
            raise ReleaseError(
                f"tag {r.tag} already exists, but {r.project}/pyproject.toml says {r.old}: "
                "check the tag and the versions in the files by hand"
            )
    if releases:
        write_versions(releases, pr, title, repo, root)
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", commit_message(releases, pr))
        for r in releases:
            _git(root, "tag", r.tag)
    return False, releases


def notes(project: str, version: str, root: Path = ROOT) -> str:
    """The CHANGELOG section of one version, without its heading."""
    text = (root / project / "CHANGELOG.md").read_text()
    match = re.search(rf"(?ms)^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text)
    if not match:
        raise ReleaseError(f"no CHANGELOG section for {version} in {project}/CHANGELOG.md")
    return match.group(1).strip() + "\n"


def changed_files(pr: int, repo: str) -> list[str]:
    """The files PR `pr` changes, from the GitHub API."""
    # No shell: an argument list; pr is an int, repo is GITHUB_REPOSITORY.
    out = subprocess.run(  # noqa: S603
        ["gh", "api", "--paginate", f"repos/{repo}/pulls/{pr}/files", "--jq", ".[].filename"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def _marker(pr: int) -> str:
    return f"Released by the label on #{pr}."


def _replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    if text.count(old) != 1:
        raise ReleaseError(f"expected {old!r} exactly once in {path}")
    path.write_text(text.replace(old, new))


def _git(root: Path, *args: str) -> str:
    # No shell: an argument list built by this script; git is on PATH.
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "prepare"):
        command = commands.add_parser(name)
        command.add_argument("--pr", required=True, type=int)
        command.add_argument("--repo", required=True)
        command.add_argument("--labels", required=True, help="comma-separated PR labels")
        command.add_argument("--files", type=Path, help="changed files, one per line")
    commands.choices["prepare"].add_argument("--title", required=True)
    for name in ("notes", "component"):
        command = commands.add_parser(name)
        command.add_argument("--project", required=True, choices=sorted(PROJECTS))
    commands.choices["notes"].add_argument("--version", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "component":
            print(PROJECTS[args.project])
        elif args.command == "notes":
            print(notes(args.project, args.version), end="")
        else:
            labels = [label.strip() for label in args.labels.split(",") if label.strip()]
            if args.files is not None:
                files = [f for f in args.files.read_text().splitlines() if f.strip()]
            else:
                files = changed_files(args.pr, args.repo)
            if args.command == "plan":
                print(json.dumps([asdict(r) for r in plan(labels, files)]))
            else:
                recorded, releases = prepare(args.pr, args.repo, labels, args.title, files)
                print(json.dumps({"recorded": recorded, "releases": [asdict(r) for r in releases]}))
    except ReleaseError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
