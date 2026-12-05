---
status: accepted
---

# A label on each PR decides the release: major, minor, patch or no release

Labels on each PR choose the release level of every project whose folder the PR changes (`hub/`, `inference/`). A **general** label (`major`, `minor`, `patch` or `no release`) applies to all changed projects. A **project** label (`hub: patch`, `inference: minor`, `hub: no release`, …) applies to its project only and wins over the general label. Every changed project needs exactly one level; a PR that changes no project needs `no release`. A check (`Release label`) fails until that holds, and shows what merging will release. When the PR is merged, `.github/workflows/release.yml` releases each project at its level:
- it bumps the version in `pyproject.toml`, `uv.lock` and `docs/openapi.json`, and adds the PR title to `CHANGELOG.md`
- commits that to `main` and tags `<component>-v<version>`
- creates the GitHub release
- publishes the image

This replaces release-please, which derived the level from the Conventional Commit type in the PR title and collected releases in a release PR.

## Why

- **A person decides the level, explicitly.** The label is the one place to look, and it can be changed until the PR is merged. A Conventional Commit type mixes two questions, what kind of change this is and how big a release it needs, and `!` for a breaking change was easy to miss.
- **No surprises at merge time.** The check lists what merging will release (e.g. `inference-server 0.4.0 → 0.5.0`). With release-please, PR #17 (`feat(inference)`) also edited `hub/README.md` and released model-hub 0.3.0 with no hub code change. That was only visible in the release PR afterwards. `exclude-paths` couldn't prevent it, because it excludes only whole folders.
- **One step instead of two.** Merging the PR releases it. There's no release PR to review and merge, and none whose checks GitHub doesn't run (PRs created by the workflow token start no workflows).
- **Small and readable.** One standard-library Python script (`.github/scripts/release.py`, unit-tested in the check) and one workflow, with no third-party release action.

## Considered options

- **Keep release-please** with a check that the title's scope matches the changed folders: keeps batching and the established tool, but the level stays implicit in the title type.
- **release-drafter** (labels → draft release notes and next version): drafts notes, but bumping the versions inside the files and tagging per project in a monorepo would still need our own steps.
- **Versions from tags only** (hatch-vcs/setuptools-scm, no version commit): no bot commits on `main`. But the Docker build has no `.git` and would need the version passed in, and `uv.lock`/`openapi.json` would show no real version.
- **Only project labels** (`hub: minor`, no general labels): exact, but every single-project PR, which is most of them, would need the longer label. Instead the general labels cover the common case, and project labels are added only when the two projects need different levels. (Added after the first version of this ADR, which had only general labels.)

## Consequences

- **The workflow pushes to `main`.** That works because `main` has no branch protection (not available for private repositories on the free plan). If protection is turned on later, the workflow needs a bypass or a token allowed to push, or it has to open a PR as release-please did.
- **Every labelled merge is a release;** there's no batching. Several changes in one release need one PR, or a `no release` label on all but the last; that last PR's changelog line then describes only itself.
- **A PR that touches both projects releases both,** at the general label's level unless a project label says otherwise (e.g. `hub: no release` for a README edit next to an inference feature). The check shows the result per project before merging. A project label for a project the PR doesn't change is an error, so a typo can't go unnoticed.
- **Only PRs from branches of this repository can release:** a fork's token can't push. That's fine for a private repository.
- **Releases don't wait in one queue.** GitHub keeps only one waiting run per concurrency group and cancels the others, so a shared queue could drop releases when PRs are merged quickly. Instead, each push attempt starts from the latest `main` and recomputes the versions. If another release landed meanwhile, the atomic push of commit and tags is rejected and the next attempt starts over (up to five).
- **Re-running is safe.** The release commit carries `Released by the label on #N` and the release as JSON (`Release-Plan:`). A re-run finds it, doesn't bump again, and only makes what's missing: the GitHub release, or the image (`publish-image.yml` with `skip_published`).
- **A missing or wrong label doesn't block the merge,** because `main` isn't protected, so the check is only a warning. A PR merged without a release label fails the Release workflow visibly. After fixing the label, run the workflow by hand (`workflow_dispatch`) with the PR number. It reads the PR's current label and releases it.
