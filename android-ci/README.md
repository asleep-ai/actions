# android-ci

Reusable workflows for Android app repositories. The calling repository keeps a short workflow file per workflow and a few Gradle tasks; the jobs, the runner choice and the re-run policy live here.

| workflow | description |
|----------|-------------|
| [`android-pr-check.yml`](../.github/workflows/android-pr-check.yml) | Pull request check: code style, a verification build and a release build, with a GitHub-hosted re-run after an infrastructure failure on self-hosted runners. |
| [`android-version-bump.yml`](../.github/workflows/android-version-bump.yml) | Release cut, started by hand: computes the next version from the tags and checks the commit. A dry run by default; with `dry_run` off and the planned version in `confirm`, it tags the commit `vX.Y.Z`, or `vX.Y.0-preview.N` for a preview of a new minor or major version. |
| [`android-release.yml`](../.github/workflows/android-release.yml) | Release of a tag `vX.Y.Z`: a check of the tagged commit, a signed build in which every task runs, a check of the APK, and a GitHub Release with the APK attached. A tag `vX.Y.0-preview.N` is built the same way and published as a pre-release. |
| [`android-qa.yml`](../.github/workflows/android-qa.yml) | QA build of every push to a branch that is released from: the same signed build with a QA version, published as the rolling pre-release of its line once the commit's checks passed. Its check is what a release requires of the commit's release variant. A manual run can make a label build: a named test build that installs over the last release. |
| [`android-sleepless.yml`](../.github/workflows/android-sleepless.yml) | Upload of the APK of a release, a preview or a rolling pre-release to Sleepless, the QA team's regression system, from a self-hosted runner in the office network, when its versionCode is above every upload of its package before. When to upload is the calling file's choice: the daily QA build, every preview and release, and the rest by hand. |

A version exists only as a git tag. No file in the calling repository states it, and no branch marks it:

```
pull request merged ──▶ pr-check.yml on the push ──▶ `pr-check / result` on the merge commit
        │               qa.yml on the push ──▶ build ──▶ `qa / built` on the merge commit
        │                                        └──▶ (pr-check passed) ──▶ pre-release qa-<line>
        ▼
version-bump.yml (by hand: pr, bump)    ──▶ plan                    a dry run, the default
version-bump.yml (dry_run off, confirm) ──▶ plan ──▶ tag vX.Y.Z     the release
                                                      │             (prerelease: tag vX.Y.0-preview.N)
                                                      ▼
release.yml (for the tag) ──▶ plan ──▶ build with -PciVersionName, -PciVersionCode ──▶ GitHub Release
```

No step waits for a person. The second run tags as soon as its plan passes, and the release is built and published from the tag ([Dry run and confirmation](#dry-run-and-confirmation), [Who can release](#who-can-release)). Both plans require the two checks of the merge commit: the pull request check of the push, and the QA build of the push, which builds the release variant in its place.

Four kinds of build come out of this, all signed with the same key and numbered so that it is known which installs over which ([Version and versionCode](#version-and-versioncode)):

| build | version name | made by | published as | kept |
|-------|--------------|---------|--------------|------|
| QA build | `X.Y.Z-qa.N` | every push to a release branch, or a manual run on one | the rolling pre-release `qa-<line>` | the newest one of each line |
| label build | `X.Y.Z-<label>.k` | a manual QA run with `label` | the rolling pre-release `qa-<line>-<label>` | the newest one of each label |
| preview | `X.Y.0-preview.N` | the version bump with `prerelease: preview` | the pre-release `vX.Y.0-preview.N` | every one |
| release | `X.Y.Z` | the version bump | the release `vX.Y.Z` | every one |

Within a minor version: QA build < preview < release < label build made after that release < the next patch release. With [build numbers](#build-numbers), a choice of the calling files, every build installs over every earlier build of its major instead, a QA build after a release included.

How the workflows fit together is in [Branches, tags and releases](#branches-tags-and-releases).

## android-pr-check.yml

### Usage

```yaml
name: PR Check

on:
  pull_request:
    branches: [main, develop, 'release/**']
  push:
    branches: [main, develop, 'release/**']
  workflow_dispatch:

permissions:
  contents: read
  packages: read

jobs:
  pr-check:
    uses: asleep-ai/actions/.github/workflows/android-pr-check.yml@android-ci/v1
    with:
      runner-labels: '["self-hosted","Linux","X64"]'
    secrets:
      RUNNER_READ_TOKEN: ${{ secrets.RUNNER_READ_TOKEN }}
      GIT_TOKEN: ${{ secrets.GIT_TOKEN }}
```

[`pr-check.yml.example`](./pr-check.yml.example) is a complete file.

- `permissions` must grant at least the two scopes above. A called workflow cannot be given more than its caller has, and GitHub refuses to start the run when one is missing.
- Pass the two secrets by name. `secrets: inherit` works too, but it hands every secret of the calling repository to this workflow, signing keys included, when two are needed.
- Triggers and `concurrency` belong to the calling file. Call the workflow on `pull_request`, `push` and manual or scheduled events; `pull_request_target` is refused (see [Events](#events)).
- Include every branch that is released from in the `push` branches: `android-version-bump.yml` and `android-release.yml` release a commit only when this check succeeded on it, and a merge commit gets the check from the `push` run. `release/**` covers maintenance branches ([Release lines](#release-lines)); a repository without them loses nothing by listing it.
- On a push to those branches the release build is left to [`android-qa.yml`](#android-qayml), which the repository then has to call on the same pushes ([Skipped builds](#skipped-builds)). A repository without it sets `release-build-on-push: true`.
- Do not let a newer push cancel the `push` run of those branches. With `cancel-in-progress: true` for every event, the second of two merges in a row cancels the check of the first, and the first can then not be released. The example cancels only pull request runs (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`). GitHub still keeps only one waiting run per group: of several merges made while one run is in progress, the ones in between get no check, and a release of one of them is refused until its run is started again.

### Jobs and checks

```
pick-runner ─▶ primary ─────────▶ fallback ─────────▶ result
               ├ code-style       ├ code-style
               ├ verify           ├ verify
               └ release-build    └ release-build
```

| job | runs on | what it does |
|-----|---------|--------------|
| `pick-runner` | GitHub-hosted | [`pick-runner`](../pick-runner/): the self-hosted labels when a matching runner is online, else `fallback-runs-on`. Skipped when `runner-labels` is empty and for pull requests from forks. |
| `primary / code-style` | picked runner | [`pre-commit-changed`](../pre-commit-changed/) with the caller's `.pre-commit-config.yaml`, on the files the pull request or push changed. |
| `primary / verify` | picked runner | `./gradlew ciVerify --continue` |
| `primary / release-build` | picked runner | `./gradlew ciReleaseBuild`, signed with a throwaway key. Not built on a push to a branch that is released from, and not even started on a push to the source branch ([Skipped builds](#skipped-builds)). |
| `fallback / …` | `fallback-runs-on` | The same three jobs again, only after an infrastructure failure of a self-hosted primary run. |
| `result` | GitHub-hosted | Combines both runs into one outcome. |

**The check to require is `<calling job> / result`**, `pr-check / result` in the example above. It is the only check that always reports and always means the outcome:

- A primary job that failed for an infrastructure reason stays red after the fallback passes.
- The fallback jobs are skipped on most runs, and a skipped check counts as passing.
- `result` runs with `always()`, so a cancelled run ends in a failed check instead of a skipped one.

### What the calling repository provides

| what | contract |
|------|----------|
| `ciVerify` | Gradle task in the root project: the build, unit tests, lint and repository-specific checks of a pull request. It runs with `--continue`, so one run reports build, test and lint failures together. |
| `ciReleaseBuild` | Gradle task in the root project that assembles the release variant, so R8, resource shrinking and keep-rule breakage surface on the pull request. |
| Signing | The release variant's `signingConfig` reads `KEYSTORE_FILE`, `KEYSTORE_PASSWORD`, `KEY_ALIAS` and `KEY_PASSWORD` from `local.properties` in the repository root. The workflow writes these four keys for a key it generates in the job's temp directory. |
| Other `local.properties` values | Whatever else the build reads at configuration time goes into the `local-properties` input as placeholders. |
| No uploads | `ciReleaseBuild` uploads nothing. That includes uploads that need no credentials: a crash-reporting plugin can upload the mapping file of every minified build with nothing but the configuration file in the repository. The build has to switch such tasks off itself; the absence of a token does not. |
| Code style | `.pre-commit-config.yaml`, and a mise configuration that provides `pre-commit` and every tool the hooks call. |
| Private packages | Gradle reads the environment variables `GITHUB_ACTOR` and `GITHUB_TOKEN` as GitHub Packages credentials. |
| Runners | bash, git, `python3` 3.9 or newer, and an Android SDK that Gradle finds through `ANDROID_HOME`. GitHub-hosted Ubuntu runners have all four. |

`ciVerify` and `ciReleaseBuild` are names, not definitions: which variants, flavors and extra checks they cover is decided in the calling repository's build, where it can be run locally with the same command. The names themselves are fixed; they are not inputs.

### Inputs

| name | default | description |
|------|---------|-------------|
| `runner-labels` | `''` | Self-hosted `runs-on` labels as a JSON array of strings. Empty runs everything on `fallback-runs-on`, with no runner check and no re-run. Pull requests from forks always run on `fallback-runs-on` (see [Self-hosted runners](#self-hosted-runners)). |
| `fallback-runs-on` | `ubuntu-latest` | GitHub-hosted `runs-on`. Exactly one of two forms: a bare label (`ubuntu-latest`, no quotes) or a JSON array of labels. A label written with quotes would be queued with the quotes in its name and wait for a runner that does not exist. |
| `java-version` | `17` | JDK version for the Gradle jobs. |
| `java-distribution` | `temurin` | JDK distribution for `actions/setup-java`. |
| `mise-version` | `2026.9.2` | Version of mise in the `code-style` job. |
| `full-scan-paths` | the list of [`pre-commit-changed`](../pre-commit-changed/) | Glob patterns, one per line. A change to a matching path makes `code-style` run pre-commit on every file. Empty: a changed path never switches the job to every file. pre-commit-changed still checks every file on a push whose previous commit it cannot find (a new branch, a force push). |
| `verify-args` | `''` | Extra Gradle arguments for the `verify` job. |
| `verify-signing-key` | `true` | Whether `verify` gets the throwaway signing key. See [local.properties](#localproperties). |
| `release-build-args` | `''` | Extra Gradle arguments for the `release-build` job. |
| `release-build-on-push` | `false` | Whether a push to the source branch or to a maintenance branch `release/<major>.x` runs the release build too. `false`, the default: it is skipped there, because [`android-qa.yml`](#the-check-a-release-requires) builds the release variant of every such push and a release requires its check next to `result`. Set `true` in a repository that does not call `android-qa.yml`, and take `qa / built` out of the `required-checks` of the version bump and of the release. See [Skipped builds](#skipped-builds). |
| `source-branch` | `''` | The branch releases are cut from. Empty means the repository's default branch. Read only to tell which pushes `android-qa.yml` builds, for `release-build-on-push`. |
| `checkout-submodules` | `false` | `submodules` of `actions/checkout` in the Gradle jobs: `false`, `true` or `recursive`. Anything but `false` checks out with `GIT_TOKEN`. |
| `checkout-lfs` | `false` | Download Git LFS objects in the Gradle build checkouts. Opt in for bundled model or other LFS assets; metadata-only and code-style jobs keep their regular checkout. The existing checkout token and permissions are unchanged. |
| `local-properties` | `''` | Lines of `NAME=value` appended to `local.properties` in the Gradle jobs. See [local.properties](#localproperties). |
| `paths-ignore` | see below | Glob patterns, one per line. See [Skipped builds](#skipped-builds). |
| `code-style-timeout-minutes` | `10` | Timeout of the `code-style` job. |
| `verify-timeout-minutes` | `60` | Timeout of the `verify` job. See [Timeouts](#timeouts). |
| `release-build-timeout-minutes` | `45` | Timeout of the `release-build` job. See [Timeouts](#timeouts). |
| `self-hosted-max-workers` | `32` | Gradle `--max-workers` on a self-hosted runner. Empty leaves Gradle's default. |
| `self-hosted-gradle-jvmargs` | `-Xmx16g -XX:MaxMetaspaceSize=1g -Dfile.encoding=UTF-8` | `org.gradle.jvmargs` on a self-hosted runner. Empty keeps the caller's `gradle.properties` value. |
| `self-hosted-kotlin-daemon-jvmargs` | `-Xmx6g` | `kotlin.daemon.jvmargs` on a self-hosted runner. Empty keeps the caller's value. |

The two `-args` inputs are split on whitespace into separate Gradle arguments, without glob expansion. An argument that itself contains a space cannot be passed this way; put such a setting in the build or in `gradle.properties`.

### Secrets

Both are optional, and the workflow runs without either.

| name | used for |
|------|----------|
| `RUNNER_READ_TOKEN` | `pick-runner`'s token: the organization permission **Self-hosted runners: Read**. Without it the self-hosted labels are used unchecked, with a warning. |
| `GIT_TOKEN` | Checkout when `checkout-submodules` is not `false`, so private submodules can be read, and `GITHUB_TOKEN` for the Gradle step, so private GitHub Packages of other repositories resolve. Without it both use the job token, which reads only the calling repository. |

- `RUNNER_READ_TOKEN` goes to the `pick-runner` job only, on a GitHub-hosted runner.
- `GIT_TOKEN` is handed on to the build jobs by name and used in two steps: `actions/checkout` and the step that runs Gradle. The checkout leaves no token in the clone, on any event, so the code that is built finds none there. The `code-style` job gets no secret.
- The Gradle step prints which token it was given (`GITHUB_TOKEN from GIT_TOKEN` or `from the job token`), which is the first thing to read when a private package does not resolve.
- No signing secret is used.

Pull requests from forks and from Dependabot receive no secrets. The build itself is the same for them, but a repository that needs `GIT_TOKEN` (a private submodule, private packages) fails without it, and on self-hosted runners it fails twice: a failed checkout and an unauthorized package request both read as infrastructure failures, so the fallback runs and fails the same way. Giving Dependabot its own `GIT_TOKEN` secret avoids both failures.

### Events

| event | what the Gradle jobs build |
|-------|----------------------------|
| `pull_request` | The merge commit of the pull request, when a file outside `paths-ignore` changed. |
| `push` | The pushed commit, always, whatever the push changed: `verify` on every branch, and `release-build` on every branch but the ones that are released from, where the QA build of the same push builds the release variant. See [Skipped builds](#skipped-builds). |
| anything else (`workflow_dispatch`, `schedule`, …) | The event's commit, always. A manual run is a request for the full check. |
| `pull_request_target` | Nothing: `result` fails with an error. The jobs would check out the base branch and pass without building the pull request, and the event would give a fork's pull request the repository's secrets. |

### How a run is decided

Each job reports a verdict:

| verdict | meaning |
|---------|---------|
| `pass` | The job's check passed, or its build was skipped on purpose. |
| `code` | The failure belongs to the change: a hook finding, a compile error, a failing test, a lint finding. |
| `infra` | The job did not reach a verdict for a reason outside the change. |

The Gradle jobs take theirs from [`gradle-log-verdict`](../gradle-log-verdict/), which reads the step outcomes and the Gradle log; its README lists the rules. In `code-style`, a failed checkout or tool installation is `infra` and a failed pre-commit run is `code`, whatever made it fail: a hook that could not start is not told apart from a hook that found something, and is not re-run. A job that never reported, because its runner went away, has an empty verdict.

The `fallback` run starts when all of these hold:

- `pick-runner` ran, and it picked the self-hosted labels or failed (in which case the jobs went there unchecked).
- The primary run's result is `failure` or `cancelled`. `cancelled` while the workflow run itself is not cancelled means a job hit its timeout.
- No primary job reported `code`. One code failure is final for the whole run: the other jobs are not re-run to find out more.
- The workflow run was not cancelled, by a person or by a newer push in the caller's `concurrency` group.

`result` then passes when the primary run passed, or else when the fallback run passed. A run passed when its result is `success` and all three verdicts are `pass`: the verdict speaks for the build step and the result for the whole job, and neither is trusted alone. `result` writes the two runs' results and verdicts to the job summary, and adds a warning annotation when the check passed only on the re-run or ran on GitHub-hosted runners because no self-hosted runner was online. Both mean the host needs attention; counting those annotations is the way to see how often it happens.

### Code style

`code-style` checks out the pull request head with full history, installs the caller's mise tools and runs [`pre-commit-changed`](../pre-commit-changed/), whose README describes which files each event checks.

When a changed path matches `full-scan-paths` (lint configuration, tool versions, hook scripts, workflow files), pre-commit runs on every file instead, so a configuration change cannot leave findings in files the change did not touch. That requires a repository whose files all pass its hooks, with baselines for the legacy ones. A repository that is still adopting its hooks file by file sets `full-scan-paths: ''` until then; otherwise every pull request that touches a workflow file or a lint setting fails on files it did not change.

### Self-hosted runners

Which runs use them:

- Only runs of the repository's own code. When the event carries a pull request whose head is in another repository, `pick-runner` is skipped and all jobs run on `fallback-runs-on`: a fork's mise configuration, hooks and build scripts are code its author chose, and a self-hosted runner keeps its disk between jobs.
- Pull requests from Dependabot and from branches of the repository itself do run there.

Steps that differ on a self-hosted runner (`runner.environment == 'self-hosted'`):

- **Memory.** Gradle starts one worker per core by default, and a `gradle.properties` heap is sized for a small machine. On a host with many cores, that combination runs out of heap. The Gradle jobs therefore pass `--max-workers`, `org.gradle.jvmargs` and `kotlin.daemon.jvmargs` from the three `self-hosted-*` inputs. Size them for the number of runners that share one host: each concurrent build takes the Gradle heap plus the Kotlin daemon heap plus its test workers.
- **Daemon.** `--no-daemon`. Runners on one host share a Gradle user home, so a build could attach to another job's idle daemon, which that job's runner kills when the job ends.
- **Work folder.** The runner keeps its work folder between jobs, and a job cancelled while git is writing leaves a lock file behind, in the repository or in a submodule. Every later checkout in that folder would fail on it (`index.lock: File exists`). Each job therefore deletes the `*.lock` files under the work folder's `.git` before checkout; a runner runs one job at a time, so a lock found there has no owner. `actions/checkout` itself clears only the repository's own `index.lock` and `shallow.lock`.
- **Caches.** `setup-gradle` and `mise-action` skip the Actions cache: the runner keeps its Gradle user home and installed tools between jobs, so restoring and saving them only costs time. On GitHub-hosted runners both caches are read and written.

`pick-runner` and `result` always run on `ubuntu-latest`, so the choice and the outcome are reported even when the self-hosted host is down.

What a self-hosted host carries from one job to the next is outside this workflow, and matters beyond it:

- Runners on one host share the Gradle user home: `init.d` scripts, the dependency cache and the local build cache. A pull request's build writes there, and the next build on that host reads it. The work folder's `.git/config` and hooks persist the same way.
- For this workflow the consequence is limited to the check's own trustworthiness: its outputs are discarded and it holds no signing key. **A job that signs or publishes must not share a Gradle user home or a work folder with these jobs.** Keep such jobs on GitHub-hosted runners or on runners with their own home. The builds of `android-release.yml` and `android-qa.yml` empty their work folder and use Gradle homes of their own ([The warm Gradle homes](#the-warm-gradle-homes)).
- The shared local build cache is also why one build can fail on an entry another build removed (`Failed to load cache entry`). `gradle-log-verdict` reads that as `infra`, so each occurrence costs a GitHub-hosted re-run. If the warning annotations show it is frequent, give each runner its own `GRADLE_USER_HOME` or build cache directory.

### Timeouts

The same timeout applies on both kinds of runner, and the two differ widely: a self-hosted runner with a warm Gradle user home, and a GitHub-hosted runner that starts without one. The fallback run is close to a cold build, because the self-hosted runs save nothing to the Actions cache.

- A job that hits its timeout on a self-hosted runner is re-run on the GitHub-hosted one.
- A job that hits its timeout on the GitHub-hosted runner fails `result`. Size the two build timeouts for that run: at least one and a half times what a build without any cache takes there.
- The cost of a generous timeout is that a hung self-hosted job is noticed that much later.

Measured cold builds on the GitHub-hosted runner (runs with `runner-labels` left out, November 2026): one calling repository took 40 minutes for `verify` and 28 for `release-build`, the other 16 and 21 (dependencies refreshed and the build cache off). The defaults are 60 minutes for `verify` and 45 for `release-build`. Measure again with your own repository before relying on them.

### Skipped builds

`paths-ignore` lists files that need no build. When every file a pull request changed matches one of the patterns, `verify` and `release-build` skip Gradle and report `pass`, so `result` still reports on a documentation-only pull request. A workflow-level `paths-ignore` would skip the run instead and leave a required check pending.

**No push is skipped for what it changed. A `push` run always builds**, on every branch and with every `paths-ignore`:

- `result` of the push run is a check that [`android-version-bump.yml`](#what-is-released) and [`android-release.yml`](#the-tag-1) require of the commit they release. It has to mean "this commit was built and tested".
- A skip decides from what the push changed, not from the state of the commit before it. When the previous commit's run failed, was cancelled or was replaced while it waited, a documentation-only merge on top of it would be green without any build, and a release of it would ship code that never passed. A merge that changes no file at all, such as a merge of an already identical branch, would be skipped the same way.
- This holds without anything in the calling file: there is no input that turns it off. The cost is one build for each documentation-only merge.

**One build of a push is left to another workflow: the release build of a push to a branch that is released from**, the source branch and `release/<major>.x`.

- [`android-qa.yml`](#android-qayml) builds the release variant of that very commit: `ciQa`, from an empty work folder, with the release key, the version and the signature of every APK checked. A second release build of the same commit in this workflow, with a throwaway key, would add nothing but time on the runners.
- So `result` of such a push is decided by `code-style` and `verify`. `verify` builds and tests every push, as above.
- **On a push to the source branch the `release-build` job is not started**: it is skipped by a condition on the job, takes no runner, and shows as skipped in the run. It used to wait for a self-hosted runner only to decide that it had nothing to build, and `result` waited with it. The verdict `result` reads for it is `pass`, as before, and the name and the meaning of `pr-check / result` are unchanged.
- On a push to `release/<major>.x` the job still starts, decides in its first steps that the QA build has this commit, and reports `pass` without building. A condition on a job can compare the name of the source branch; it cannot match `release/<major>.x`, and a looser match (starts with `release/`, ends in `.x`) would also skip the build on a branch like `release/1.2.x`, which `android-qa.yml` does not build.
- **`result` of a push to those branches therefore no longer says that the release variant builds. The check of the QA build says it**, and a release requires both: `pr-check / result` and `qa / built` are the default `required-checks` of the version bump and of the release ([The check a release requires](#the-check-a-release-requires)). The two defaults change together, so a calling repository that takes them cannot tag a commit whose release variant no job built: without a QA build of the push, the release is refused.
- A pull request builds the release variant as before, so R8 and keep-rule breakage still surface before the merge, and so does a push to any other branch.
- A repository that does not call `android-qa.yml` sets `release-build-on-push: true` here and `required-checks: pr-check / result` in the version bump and the release. Change both or neither: with `qa / built` taken out of `required-checks` while `release-build-on-push` is still `false`, a release would be cut from a commit whose release variant no job built.
- **The same holds for the time between this version of the workflows and the calling repository's own `qa.yml`** ([Changes within `android-ci/v1`](#changes-within-android-civ1)). Until `qa.yml` is merged, no commit has `qa / built`, and every release is refused. A release that cannot wait takes both settings together, `release-build-on-push: true` and `required-checks: pr-check / result`, and **only a commit that was pushed after `release-build-on-push: true` reached the branch**: the pushes before it did not build the release variant, whatever their `pr-check / result` says. `required-checks` alone would release such a commit.

The default:

```
*.md
docs/**
.gitignore
LICENSE
.github/ISSUE_TEMPLATE/**
.github/PULL_REQUEST_TEMPLATE.md
```

- The syntax is that of `full-scan-paths`: a pattern matches a whole path from the repository root, `*` and `?` stay within one path segment, `**/` spans zero or more directories and any other `**` matches anything. `*.md` is Markdown in the repository root only; Markdown elsewhere may be packaged into the app. Use `**/*.md` to ignore it everywhere.
- Setting the input replaces the default list. An empty value builds on every change.
- The changed files come from git in the job's own checkout, with no API call: the merge commit of the pull request against its first parent. A deleted or renamed file counts with its old path.
- Whenever the change cannot be listed (a git error), the jobs build.
- `code-style` always runs: pre-commit decides by itself which hooks apply to the changed files.

### local.properties

In the Gradle jobs the workflow generates a signing key with `keytool` in the job's temp directory and writes `local.properties` in the repository root:

```properties
KEYSTORE_FILE=<temp directory>/android-pr-check.jks
KEYSTORE_PASSWORD=…
KEY_ALIAS=…
KEY_PASSWORD=…
<the lines of the local-properties input>
```

- The APK built with this key is never uploaded. It only proves that the release variant compiles, shrinks, packages and signs.
- `release-build` always gets the key. `verify` gets it unless `verify-signing-key` is `false`. Leave it on when a debug build reads the four keys. Turn it off when none does and the build derives anything from the keystore (a certificate digest in `BuildConfig`, for instance): the key is new in every job, so such a value changes every run and the tasks that consume it never come from the build cache.
- `local-properties` takes `NAME=value` lines; blank lines and `#` comments are skipped. A line of any other form, or one that sets a signing key, fails the job without printing the line.
- The values are placeholders for a pull request build, written in the calling workflow file. No secret or variable is read, so the build is the same for every author.
- An existing `local.properties` is overwritten. When there is nothing to write (no key and no lines), the file is left alone.

### Reports

When the Gradle step of `verify` or `release-build` fails, the job uploads `**/build/reports/tests/**`, `**/build/reports/lint-results-*` and `**/build/reports/configuration-cache/**` as an artifact named `android-pr-check-<job>-reports-<primary|fallback>`, kept for 14 days. A build that fails before any report exists uploads nothing, and a failed upload does not change the job's outcome.

## android-version-bump.yml

### Usage

```yaml
name: Version Bump

on:
  workflow_dispatch:
    inputs:
      pr:
        description: 'Number of the merged pull request to release (its merge commit is tagged)'
        type: string
      sha:
        description: 'Exception: the commit to release, instead of a pull request'
        type: string
      bump:
        type: choice
        options: [patch, minor, major]
        default: patch
      version:
        description: 'Exception: the exact version X.Y.Z to release (bump is then ignored)'
        type: string
      prerelease:
        description: 'none: the release vX.Y.Z. preview: a preview of a new minor or major version, vX.Y.0-preview.N (not with bump patch)'
        type: choice
        options: [none, preview]
        default: none
      dry_run:
        description: 'Dry run: plan and check only. Untick to release, and fill in confirm'
        type: boolean
        default: true
      confirm:
        description: 'To release (dry run off): the version the dry run planned, e.g. v1.13.1 or v2.0.0-preview.1'
        type: string

concurrency:
  group: ${{ inputs.dry_run && format('version-bump-dry-{0}', github.run_id) || 'version-bump' }}
  cancel-in-progress: false

permissions:
  contents: write
  actions: write
  checks: read
  pull-requests: read

jobs:
  version-bump:
    uses: asleep-ai/actions/.github/workflows/android-version-bump.yml@android-ci/v1
    with:
      pr: ${{ inputs.pr }}
      sha: ${{ inputs.sha }}
      bump: ${{ inputs.bump }}
      version: ${{ inputs.version }}
      prerelease: ${{ inputs.prerelease != 'none' && inputs.prerelease || '' }}
      dry_run: ${{ inputs.dry_run }}
      confirm: ${{ inputs.confirm }}
```

[`version-bump.yml.example`](./version-bump.yml.example) is a complete file.

- `permissions` must grant the four scopes above: the tag (`contents: write`), starting the release workflow (`actions: write`), reading the commit's checks and the pull request.
- No secret is needed. See [Secrets](#secrets-1) for the one optional token.
- `prerelease` is a list in the form, so that another kind of prerelease is one more entry. Its first entry stands for the release; the workflow takes an empty value for that ([Previews](#previews)).
- Keep `dry_run` on by default in the calling file, as above, and pass `confirm`. The two are what stands between a mistaken run and a published release: nothing in the workflow waits for a person ([Dry run and confirmation](#dry-run-and-confirmation)).
- Give the calling file one `concurrency` group without cancellation, so two releases never run at once. GitHub keeps one waiting run per group: a third run started while one runs and one waits replaces the waiting one. The group above leaves dry runs out of it: a dry run writes nothing, so it starts at once and never replaces a release that waits.

### Jobs

| job | runs on | what it does |
|-----|---------|--------------|
| `plan` | GitHub-hosted | Read-only. Computes the next version with [`release-version`](../release-version/), checks the commit, writes the plan to the job summary and, when the run is not a dry run, checks `confirm` against the planned version. |
| `tag` | GitHub-hosted | Follows `plan` at once: tags the commit and starts `release-workflow`. Skipped on a dry run, and when `plan` refused. Runs in `environment` when the caller names one. |

### What is released

- **The commit** is the merge commit of the pull request named by `pr`: the commit the merge left on its base branch. `sha` names a commit directly and is the exception, for a commit that no pull request produced.
- **The version** is the last release raised by `bump`. The last release is the highest `vX.Y.Z` among the tags the commit contains, compared as numbers. Tags with a suffix (`v1.2.3-preview.1`, `v1.2.3-rc.1`) or of another form (`qa-develop`) are not releases: previews and QA builds never change which version comes next. A repository without a release tag counts from `0.0.0`, so `minor` gives `v0.1.0`.
- **An exact version** can be given instead, with `version` (`2.0.0` or `v2.0.0`). `bump` is then not read, and the log and the summary say so. It is for what a bump cannot reach: a first release that does not start at `0.x`, or a version that skips some. The version has to be higher than the last release the commit contains, must not be tagged yet, and is held to every rule below like a version that was computed.
- **The branch** the commit has to be on is `source-branch`, by default the repository's default branch, or the maintenance branch of the version's major ([Release lines](#release-lines)). "On the branch" means in its first-parent history: a commit the branch itself pointed at.
- **The summary** shows `vA → vB`, the commit, its release line and versionCode, and the pull requests the release adds (number and title), read from the first-parent history between the two versions. A commit that names no pull request is listed by its id.

The plan refuses the release, with an error that says which rule it was, when:

- the pull request is not merged, or the commit is not in the repository;
- the commit is not on the branch of its release line: a commit of an open pull request, of a branch that was never merged, or of another line's branch. The head commit of a pull request that was merged with a merge commit is refused as well: it is in the branch's history, and its green check is the pull request's, which built the merge with the base branch and not that commit. Release the merge commit;
- the commit is the commit of the last release (nothing new);
- the last release of the version's major is not the one the commit contains: the commit contains no release tag at all while the repository has some, or the line went on elsewhere;
- the branch has released a higher version after the commit, which matters when `major` opens a line that has no release yet;
- `version` is not `X.Y.Z`, is tagged already, or is not higher than the last release the commit contains;
- the commit does not hold `release-workflow` as a workflow that calls `android-release.yml` and can be started by hand ([Starting the release](#starting-the-release)): a commit from before the repository adopted these workflows;
- a check named in `required-checks` has not succeeded on the commit. The newest run of each check counts, and a check that never ran on the commit is a refusal;
- the version has no versionCode under [the formula](#version-and-versioncode); with `version-code-scheme: build-number`, its major is above 20 or the release would meet [the safety rule](#the-safety-rule);
- with `prerelease`: the value is not `preview`, the version is a patch release, or the commit is the commit of the last preview of the version or does not contain it ([Previews](#previews));
- the run is not a dry run and `confirm` is not the planned version ([Dry run and confirmation](#dry-run-and-confirmation)).

These refusals happen in `plan`, and all but the last are the same on a dry run, so a dry run shows whether the release can happen. The `tag` job can still fail on what only shows while writing: the version was taken by another release meanwhile ([Running again](#running-again)), or the repository's rules refuse the push.

`required-checks` defaults to two checks of the commit:

| check | from | what it says |
|-------|------|--------------|
| `pr-check / result` | [`android-pr-check.yml`](#android-pr-checkyml), called by a job named `pr-check`, on the `push` run | The commit passed code style, the verification build, the tests and lint. That run always builds ([Skipped builds](#skipped-builds)). |
| `qa / built` | [`android-qa.yml`](#the-check-a-release-requires), called by a job named `qa`, on the `push` run | The release variant of the commit was built from an empty work folder and signed, and its APKs were checked. The pull request check leaves that build to this workflow on a push. |

- The merge commit gets both from the runs its push started, so the calling repository has to run both workflows on pushes to the branches that are released from, without a path filter and without cancelling a run for a later push.
- A run that was cancelled leaves its check `cancelled`, and a commit that was pushed together with later ones has neither check. Run the failed or cancelled jobs of that commit's runs again, or release a later commit.
- A commit from before the repository called `android-qa.yml` has no `qa / built`, and is refused. The first commit that can be released is the merge commit of the pull request that brought the calling `qa.yml` in.
- A release whose commit does not contain the last preview of its version is allowed, with a warning in the summary: the release installs over that preview, and would do so with code that lacks what the preview had.

### Release lines

A major version is a release line. A repository can keep an older major alive on a maintenance branch named `release/<major>.x` while its source branch moves on:

```
develop      ── v1.13.0 ──────── v2.0.0 ── v2.0.1 ── …      the 2.x line
release/1.x     └── v1.13.1 ── v1.13.2 ── v1.14.0 ── …      the 1.x line
```

- Each line continues from the last release its commit contains. A hotfix merged into `release/1.x` after `v2.0.1` exists is planned as `v1.13.2`, not from `v2.0.1`.
- A major that has a `release/<major>.x` branch is released from that branch only, and that branch releases its own major only. `major` on `release/1.x` is refused, and so is `patch` or `minor` on the source branch while it still contains only 1.x releases and `release/1.x` exists: the source branch then has to raise the major.
- A version is never repeated and never falls behind its line. When the last release of the computed major is tagged on another branch, the plan refuses and names it.
- Every versionCode of a line is below every versionCode of the next major ([Version and versionCode](#version-and-versioncode)), so a 1.x release made after `v2.0.0` never installs over a 2.x build.

Nothing has to be configured for this: a repository without `release/<major>.x` branches has one line, and the rules above reduce to "the commit is on the source branch and contains the last release".

To start a maintenance line, create `release/<major>.x` at the last release of that major (or at a later commit that belongs to it) before the source branch releases the next major. Add `release/**` to the pull request check's branches and `release/*.x` to the QA build's, and, in a repository that has created the `release` environment, `release/*` to its allowed branches when a job that signs runs on those branches.

### Previews

A preview is a build of a version that is not released yet, for people outside the team who use it for a while: a demo site, a guest room. It behaves like the release and is not one. With `prerelease: preview` the run plans **the same version** as without it, holds the commit to every rule above, and tags it `vX.Y.0-preview.N` instead of `vX.Y.0`:

```bash
gh workflow run version-bump.yml -f pr=412 -f version=2.0.0 -f prerelease=preview
gh workflow run version-bump.yml -f pr=412 -f version=2.0.0 -f prerelease=preview -f dry_run=false -f confirm=v2.0.0-preview.1
```

- **Only a new minor or major version has previews**: `bump: minor`, `bump: major`, or a `version` whose patch is 0. With `bump: patch` the plan is refused and says to choose `minor` or `major`. The previews of a minor version are numbered below all of its releases, so a preview of `2.0.1` could not install over the `2.0.0` that is out. A fix that has to be tried on a device before the patch is released is a [label build](#label-builds), which installs over the release.
- **`N` counts the previews of that version**: one above the highest `vX.Y.0-preview.N` tag of the repository, starting at 1 and at most 999. A fix found at the demo site is merged and previewed again, as `preview.2`.
- **A preview builds on the one before it.** The commit has to contain the last preview of the same version and add something to it; a commit from before it would carry a higher versionCode and older code. The summary lists what the preview adds to the one before it, or, for the first, to the last release.
- **`confirm` is the whole name**, `v2.0.0-preview.1` or `2.0.0-preview.1`. The version alone does not confirm a preview, and the name of a preview does not confirm a release. A preview someone else cut in between changes the number, and the run then fails before it tags.
- **The release workflow builds it like a release**: the same checks of the commit, the same key, `ciRelease` with `-PciVersionName=X.Y.0-preview.N` and `-PciBuildKind=preview`, and a GitHub **pre-release** that is never the latest release, with notes ([android-release.yml](#the-tag-1)). Every preview keeps its tag and its pre-release.
- **Its versionCode is between the QA builds and the release** of its minor version ([Version and versionCode](#version-and-versioncode)): a preview installs over a QA build, a later preview over an earlier one, and the release over all of them. So a site that runs `2.0.0-preview.3` takes `2.0.0` as an update.
- **The release is not affected.** `vX.Y.0` is later cut with the same inputs and without `prerelease`; it is planned as if the previews did not exist, from any commit that passes the rules, and its notes cover everything since the release before it. One thing is said: when that commit does not contain the last preview of the version, the summary carries a warning, because the release installs over the preview with code that lacks what the preview had.
- `main-branch`, when a caller uses it, is not moved by a preview.
- `preview` is the only value. Another kind, such as a release candidate, would be a second entry of the same list with a range of versionCodes of its own ([`release-version`](../release-version/)).

### The tag

- The tag is an annotated tag on the commit itself. No commit is created: the version is in no file.
- Nothing else is written. No branch is moved: the tag and the GitHub Release that `android-release.yml` publishes for it are the whole record of a release ([Branches, tags and releases](#branches-tags-and-releases)).
- The tag is pushed as soon as the plan of a run that is not a dry run has passed. Nothing waits in between ([Dry run and confirmation](#dry-run-and-confirmation)).
- The push uses the job token. A repository whose rules restrict who may create `v*` tags provides `RELEASE_PUSH_TOKEN` ([Who can release](#who-can-release)).

`main-branch` is an option for a repository that wants a branch to follow its releases; it is empty by default. When it is set, a release from the source branch moves that branch to the tagged commit as a fast-forward, in one atomic push with the tag: when the branch cannot move, no tag is left behind. The plan refuses a release when the branch holds a commit the release lacks, a release from a maintenance branch does not move it, and the source branch itself is never the branch that is moved. The branch cannot be named `release`: git cannot keep a branch `release` next to the maintenance branches `release/<major>.x`.

### Starting the release

GitHub starts no workflow for a push made with the job token, so the new tag alone would not start the release. The `tag` job therefore starts `release-workflow` for the tag itself, as a manual run: starting a workflow by hand is one of the two events the job token may cause.

- GitHub runs the workflow file of the tagged commit, not the one of the branch the version bump was started from. The plan therefore reads `.github/workflows/<release-workflow>` at the commit that is released and refuses the release when the file is missing, does not call `android-release.yml`, or has no `workflow_dispatch` trigger.
- That refusal matters right after a repository adopts these workflows. A commit from before the adoption can pass every other rule: it is on the branch, contains the last release and has a green check. Its release workflow is the earlier one, which would build the new tag its own way, with the version its own files state and without the checks of `android-release.yml`. The first commit that can be released is the merge commit of the pull request that brought the calling `release.yml` in.
- The release runs as a run of its own, on the tag. It can be run again without another version bump, and the rules of its environment, when it has one, see the tag as the ref.
- With `RELEASE_PUSH_TOKEN`, the tag push itself starts every workflow that triggers on tags. Set `release-workflow: ''` then, or the release runs twice. The plan then checks no release workflow: which commits may be tagged is for the calling repository to watch.

### Dry run and confirmation

**No person approves a release, and no job waits.** A run that is not a dry run tags the commit as soon as its plan passes, and the tag is built, signed and published as a GitHub Release without another question. Two inputs take the place of an approval:

- **`dry_run` is on by default**, here and in the calling file. A run started without thinking, from the form or with `gh workflow run version-bump.yml -f pr=…`, plans and checks and writes nothing. Its summary shows `vA → vB`, the commit, the pull requests the release adds and the result of every check, and ends with the value to pass as `confirm`.
- **`confirm` has to name the planned version** (`v1.13.1` or `1.13.1`; for a preview its whole name, `v2.0.0-preview.1`) when `dry_run` is off. The plan compares it with the version it computed and refuses the run, before anything is tagged, when it is empty or another version; the error names the version that was computed. A wrong `bump` or a mistyped `version` therefore ends in a failed run and not in a release, as long as the person passes the version they mean to release and not one copied from the failed run. A wrong `pr` is not caught: every pull request merged after the last release plans the same version, so check the commit in the dry run's summary and pass the same `pr` again. On a dry run `confirm` is not read.

So a release is two runs: a dry run, read by the person who releases, and the same inputs again with `dry_run` off and `confirm`:

```bash
gh workflow run version-bump.yml -f pr=857 -f bump=patch
gh workflow run version-bump.yml -f pr=857 -f bump=patch -f dry_run=false -f confirm=v1.13.1
```

What this is and is not:

- It guards against mistakes: a run started by accident (`confirm` empty), a bump that gives another version than intended, a mistyped `version`, a release someone else cut in between (the planned version is then another one). It does not catch a wrong pull request number when that pull request was merged after the last release.
- It is not a second person. The one who starts the run can read the plan and confirm it alone. Who that can be is in [Who can release](#who-can-release).
- A `vX.Y.Z` tag that a person pushes by hand passes neither input; `android-release.yml` checks its branch and its checks and builds it.

**`environment` is empty by default**, and the `tag` job then runs in no environment. GitHub's required reviewers on an environment would be an approval before the tag, but they exist only for public repositories and on the Enterprise plan: a private repository on the Team plan cannot set them (nor a wait timer). An environment without reviewers stops nothing, and one that a workflow names without it existing is created by GitHub without any rule, so naming one "for approval" there only records a deployment for each release. That an empty `environment` runs the job without one is GitHub's documented behaviour, not yet seen in a run; were a run to fail on it, the job fails before its first step and nothing is tagged, and the calling file can pass any name as `environment` (GitHub creates it without rules; it only records a deployment). A repository that does have required reviewers creates an environment with them, allows the branch the version bump is started from, and passes its name as `environment`; the `tag` job then waits for a reviewer with the plan in the summary. Keep that environment apart from the one of the signing key ([Environment](#environment)): reviewers on the key's environment would be asked again for the build and for every other job that signs.

### Running again

- The `tag` job plans the version again from the repository as it is when the job runs, and stops when the result differs from the plan: another release happened meanwhile. That covers a job that waited, for a runner or for an environment's reviewers, and a re-run of a failed job, which keeps the earlier plan.
- A run whose `tag` job failed can be run again with **Re-run failed jobs**: the plan is kept, and the job finds out by itself how far it got. When the tag is on the commit already, it does only what is left: starting the release. With [build numbers](#build-numbers), when the release of the tag exists by then, nothing is left, and the release is not started again: a new release run of a released tag is refused.
- **Re-run all jobs**, or a new run with the same inputs, plans again. After the tag was pushed that plan fails, because the commit is now the last release and has nothing new. What is left can then be done by hand: start the release workflow for the tag.
- A re-run keeps the inputs of the run, `dry_run` and `confirm` included: re-running a release that failed before it tagged is that release again, with no dry run in between.

### Inputs

| name | default | description |
|------|---------|-------------|
| `pr` | `''` | Number of the merged pull request to release. Exactly one of `pr` and `sha` is given. |
| `sha` | `''` | The exception to `pr`: id of the commit to release, 7 or more hex digits. A branch name is refused. |
| `bump` | `patch` | Which part of the last version to raise: `patch`, `minor` or `major`. Not read when `version` is given. |
| `version` | `''` | Optional. The exact version to release, `X.Y.Z`, instead of a bump. Higher than the last release the commit contains, and not tagged yet. |
| `prerelease` | `''` | Optional. Empty plans the release `vX.Y.Z`. `preview` plans a preview of that version instead, `vX.Y.0-preview.N`, and only of a new minor or major version: with a patch release the plan is refused ([Previews](#previews)). Any other value is refused. |
| `dry_run` | `true` | Plan and check only: nothing is tagged, pushed or started. On by default; a release turns it off and gives `confirm`. |
| `confirm` | `''` | The version the plan is expected to compute, `X.Y.Z` or `vX.Y.Z`; for a preview the whole name, `vX.Y.0-preview.N`. Required when `dry_run` is `false`: the run is refused before the tag when the plan computes another version. Not read on a dry run. |
| `source-branch` | `''` | The branch releases are cut from. Empty means the repository's default branch. The commit has to be in its first-parent history, or in that of `release/<major>.x` for a major that has that branch. |
| `required-checks` | `pr-check / result`<br>`qa / built` | Names of the checks that must have succeeded on the commit, one per line, as the commit's list of checks shows them. The default is the pull request check and the QA build of the push ([What is released](#what-is-released)). Empty requires none. |
| `main-branch` | `''` | Optional. A branch that is moved to the commit of a release from the source branch. Empty, the default, moves no branch. |
| `release-workflow` | `release.yml` | File name, in `.github/workflows`, of the calling repository's workflow that is started for the new tag. The commit that is released has to hold it, calling `android-release.yml`. Empty starts nothing and checks nothing. |
| `environment` | `''` | Optional. An environment for the `tag` job. Empty, the default: no environment, and the job follows the plan at once. Only where required reviewers exist does naming one add an approval. Not the environment of the signing key. |
| `version-code-scheme` | `minor-blocks` | The versionCode scheme the release is built with, as the calling `release.yml` passes it: `minor-blocks` (the formula; empty is the same) or `build-number`. With `build-number` the plan shows the build number the release would get now, reserves none, and refuses what the release would refuse ([Build numbers](#build-numbers)). |
| `version-code-floor` | `''` | Optional, with `build-number`: the `version-code-floor` the release is built with. |

### Secrets

| name | used for |
|------|----------|
| `RELEASE_PUSH_TOKEN` | Optional. Pushes the tag instead of the job token, for a repository whose rules restrict who may create `v*` tags. Needs write access to the repository's contents and a place on the bypass list of that rule. |

## android-release.yml

### Usage

```yaml
name: Release

on:
  push:
    tags:
      - 'v[0-9]+.[0-9]+.[0-9]+'
      - 'v[0-9]+.[0-9]+.[0-9]+-preview.[0-9]+'
  workflow_dispatch:
    inputs:
      cold:
        description: 'Cold build: an empty Gradle user home for this run, instead of the release Gradle home that is kept on the runner host'
        required: false
        type: boolean
        default: false

concurrency:
  group: release-${{ github.ref }}
  cancel-in-progress: false

permissions:
  contents: write
  packages: read
  checks: read
  pull-requests: read

jobs:
  release:
    uses: asleep-ai/actions/.github/workflows/android-release.yml@android-ci/v1
    with:
      runner-labels: '["self-hosted","Linux","X64"]'
      gradle-home: ${{ inputs.cold && 'cold' || 'warm' }}
      local-properties-secrets: |
        EXAMPLE_API_KEY
        EXAMPLE_BASE_URL
      required-secrets: SENTRY_AUTH_TOKEN
    secrets: inherit
```

[`release.yml.example`](./release.yml.example) is a complete file.

- `workflow_dispatch` is how [`android-version-bump.yml`](#starting-the-release) starts the release. The tag trigger covers a tag pushed by a person; such a tag is built only when it passes the same checks of branch and commit ([The tag](#the-tag-1)), and without the dry run and the `confirm` of the version bump ([Who can release](#who-can-release)). Leave the trigger out to build a tag only when someone starts the workflow for it.
- `gradle-home` and the `cold` input are optional. Without them the build is warm, which is the default: on a self-hosted runner it uses the [release Gradle home](#the-warm-gradle-homes) of the repository. The input is there for the one run that should not: **a release that failed for what may be that home is started once more for its tag with `cold`** ([The build](#the-build)). The version bump starts the workflow without inputs and a tag push has none, so `inputs.cold` is false or empty in the releases they start, and those are warm.
- The two tag patterns are the release tags and the preview tags ([Previews](#previews)). A pattern that matched every tag starting with `v` would do no harm, since the workflow refuses a tag of any other form, and neither pattern matches the rolling tags of the QA builds (`qa-…`).
- `permissions` must grant the four scopes above: the GitHub Release, private packages, the checks of the tagged commit, and pull request descriptions for the release notes.
- `secrets: inherit` is required here, unlike in the pull request check. See [Secrets and variables](#secrets-and-variables).

### Jobs

```
plan ─▶ primary / build ─▶ fallback / build ─▶ publish
```

| job | runs on | what it does |
|-----|---------|--------------|
| `plan` | GitHub-hosted | Checks the tag, the branch and the checks of its commit, computes the versionCode, and picks the runner with [`pick-runner`](../pick-runner/). |
| `primary / build` | picked runner, in `environment` | Builds the tag with `./gradlew ciRelease`, checks the APKs and uploads them as an artifact. On a self-hosted runner in the [release Gradle home](#the-warm-gradle-homes), unless the calling file says `gradle-home: cold`. |
| `fallback / build` | `fallback-runs-on`, in `environment` | The same build again, cold, only after an infrastructure failure of a self-hosted primary build. |
| `publish` | GitHub-hosted | Creates the GitHub Release with the APKs of the build that passed, or adds them to an existing release. |

### What the calling repository provides

| what | contract |
|------|----------|
| `ciRelease` | Gradle task in the root project that builds the release APKs, signed, and runs the uploads that belong to a release, such as mapping files. One APK, or one per flavor: which variants those are is decided in the calling repository's build, and `gradle-args` can pass it a property. A preview tag is built by the same task. |
| APK location | After `ciRelease`, the APKs of the release, and no other `.apk` file, are below `apk-directory`, by default `app/build/outputs/apk`, where the Android Gradle plugin puts the APKs of the `app` module (`release/` without flavors, `<flavor>/release/` with them). Every `.apk` file found there is checked, verified and attached. Their file names differ, because they become assets of one release, and hold letters, digits and `. _ -` only: GitHub changes other characters in the name of an asset. |
| Version | The build takes `versionName` from `-PciVersionName` and `versionCode` from `-PciVersionCode`, for every APK. The workflow reads both back from each APK and fails when one differs. |
| Kind | The build also gets `-PciBuildKind`: `release` or `preview` here, `qa` or `label` from the QA workflow. It is for a build that names its APK after the kind, such as `<App>_<kind>_<versionName>_<versionCode>.apk`; a build that does not read it is not affected. |
| Signing | The release variant's `signingConfig` reads `KEYSTORE_FILE`, `KEYSTORE_PASSWORD`, `KEY_ALIAS` and `KEY_PASSWORD` from `local.properties` in the repository root, as for the pull request check. |
| Other `local.properties` values | Named in `local-properties-secrets`. Each is a secret or a variable, written under its own name. |
| `SENTRY_AUTH_TOKEN` | Read by the build from the environment. Only the Gradle step has it. |
| Runners | bash, git, `python3` 3.9 or newer, and an Android SDK with a build-tools package (`apksigner`, `aapt2`) that is found through `ANDROID_HOME`. GitHub-hosted Ubuntu runners have all of it. |

### Inputs

| name | default | description |
|------|---------|-------------|
| `tag` | `''` | The tag to build: `vX.Y.Z`, or `vX.Y.0-preview.N` for a preview. Empty means the ref the run started for: the tag on a tag push, and on a manual run started for a tag. |
| `runner-labels` | `''` | Self-hosted `runs-on` labels as a JSON array of strings. Empty builds on `fallback-runs-on`, with no runner check and no re-run. |
| `fallback-runs-on` | `ubuntu-latest` | GitHub-hosted `runs-on`: a bare label or a JSON array of labels, as for the pull request check. |
| `environment` | `release` | The environment of the build job. See [Environment](#environment). The QA workflow's default is none; the difference is meant. |
| `java-version` | `17` | JDK version for the build. |
| `java-distribution` | `temurin` | JDK distribution for `actions/setup-java`. |
| `checkout-submodules` | `false` | `submodules` of `actions/checkout` in the build: `false`, `true` or `recursive`. Anything but `false` checks out with `GIT_TOKEN`. |
| `checkout-lfs` | `false` | Download Git LFS objects in the Gradle build checkouts. Opt in for bundled model or other LFS assets; metadata-only and code-style jobs keep their regular checkout. The existing checkout token and permissions are unchanged. |
| `local-properties-secrets` | `''` | Names of secrets and variables, separated by whitespace or commas, written to `local.properties` under their own names. |
| `required-secrets` | `''` | Names of secrets and variables that must not be empty and are not written to `local.properties`, such as `SENTRY_AUTH_TOKEN`. |
| `gradle-args` | `''` | Extra Gradle arguments for `./gradlew ciRelease`, split on whitespace without glob expansion. The build already gets `-PciVersionName`, `-PciVersionCode` and `-PciBuildKind`. |
| `apk-directory` | `app/build/outputs/apk` | The directory `ciRelease` leaves the release APKs in, relative to the repository root. Every `.apk` file below it is released. |
| `asset-pattern` | `''` | Optional, for a repository that builds several apps (applicationIds) into one GitHub Release, one app per run: the file name pattern of the APKs this run builds (`*`, `?`, `[…]`, compared case by case), such as `SweetSleep_*.apk`. Every APK of the build has to match it, or nothing is published. With `build-number` it says whether the release holds this app already ([Several apps in one release](#several-apps-in-one-release)). Empty: the release is one build, as before. |
| `version-code-from` | `''` | Optional, with `asset-pattern` and `build-number`: the file name pattern of another app's APKs in the tag's release, such as `SleepHub_*.apk`. When the release holds such APKs, the APKs of `asset-pattern` get the versionCode those were built with, read from them, instead of the next build number, and nothing is reserved; when the tag has no release yet, or its release no such APK, the next number ([An app added later with the same versionCode](#an-app-added-later-with-the-same-versioncode)). Any other combination is refused in `plan`. Empty: a number of its own, as before. |
| `expected-cert-sha256` | `''` | Optional SHA-256 digest of the signing certificate every APK must carry, as [`android-signing`](../android-signing/#comparing-the-certificate) takes it. Empty checks only that the signatures are valid. |
| `build-tools-version` | `''` | Optional build-tools version whose `apksigner` and `aapt2` check the APKs. Empty uses the highest installed version. |
| `source-branch` | `''` | The branch releases are cut from. Empty means the repository's default branch. The tagged commit has to be in its first-parent history, or in that of `release/<major>.x`, the maintenance branch of the tag's major. |
| `required-checks` | `pr-check / result`<br>`qa / built` | Names of the checks that must have succeeded on the tagged commit, one per line: by default the pull request check and the QA build of the push. Checked for every tag, whoever pushed it. Empty requires none. |
| `release-notes-prompt` | `''` | System prompt for [`release-notes`](../release-notes/), replacing its built-in one. |
| `version-code-scheme` | `minor-blocks` | How the build gets its versionCode. `minor-blocks`, the default (empty is the same): [the formula](#version-and-versioncode), from the tag. `build-number`: the next build number of the tag's major, reserved by `plan` ([Build numbers](#build-numbers)). Pass the same value to the QA build and the version bump. |
| `version-code-floor` | `''` | Optional, with `build-number`: the highest versionCode of the app that is out where the repository's releases do not show it. Every build of its major is numbered above it. A build of a lower major is refused while that major has no build, and passed over with a notice once it has ([Where a major starts](#where-a-major-starts)). With `minor-blocks` it is not read, and a warning says so. |
| `build-timeout-minutes` | `60` | Timeout of the build job, on either kind of runner. Size it for a cold build, in the release Gradle home as well: the first build on a host, a build that finds the home in use or discarded and the build on the GitHub-hosted runner are cold. |
| `gradle-home` | `warm` | The Gradle user home of the build on a self-hosted runner. `warm`: the [release Gradle home](#the-warm-gradle-homes) of the repository, which only its releases and previews use, one at a time, and which is kept between them. `cold`: a home of the job, empty at its start and gone at its end. `reset`: the release Gradle home, emptied first. Empty means `warm`, so a calling file can pass an input of its manual run; any other value fails in `plan`. The build on a GitHub-hosted runner and the build after a failed one are always cold. |
| `self-hosted-max-workers` | `32` | Gradle `--max-workers` on a self-hosted runner. Empty leaves Gradle's default. |
| `self-hosted-gradle-jvmargs` | `-Xmx16g -XX:MaxMetaspaceSize=1g -Dfile.encoding=UTF-8` | `org.gradle.jvmargs` on a self-hosted runner. Empty keeps the caller's `gradle.properties` value. |
| `self-hosted-kotlin-daemon-jvmargs` | `-Xmx6g` | `kotlin.daemon.jvmargs` on a self-hosted runner. Empty keeps the caller's value. |

### Secrets and variables

The calling job passes `secrets: inherit`. The names in `local-properties-secrets` and `required-secrets` are known only to the calling repository, so the workflow cannot declare them, and a secret that is not declared can only be handed over with `inherit`. Variables need nothing: a called workflow reads the caller's.

The workflow reads these by name:

| name | required | used for |
|------|----------|----------|
| `KEYSTORE_BASE64` | yes | The signing keystore, base64-encoded (`base64 -i release.jks`). |
| `KEYSTORE_PASSWORD`, `KEY_ALIAS`, `KEY_PASSWORD` | yes | Written to `local.properties` with the path of the decoded keystore. |
| `RUNNER_READ_TOKEN` | no | `pick-runner`'s token. Without it the self-hosted labels are used unchecked, with a warning. |
| `GIT_TOKEN` | no | Checkout when `checkout-submodules` is not `false`, and `GITHUB_TOKEN` of the Gradle step, so private GitHub Packages of other repositories resolve. Without it both use the job token. |
| `SENTRY_AUTH_TOKEN` | no | An environment variable of the Gradle step, and of no other step. Name it in `required-secrets` when a release must not be built without it. |
| `OPENAI_API_KEY` | no | `release-notes`. Without it the notes are a list of commits. |

How the values are read:

- Before anything is checked out, the build job checks the four signing values and every name in `local-properties-secrets` and `required-secrets`. All empty names are printed in one error. A value is never printed.
- A name is looked up among the secrets, then among the variables. For each, GitHub gives the job the closest value: the environment's, then the repository's, then the organization's. Where a value is kept is therefore the calling repository's choice, the signing secrets included ([Environment](#environment)).
- That step is the only one that is handed every secret. It runs after the work folder was emptied, and its script imports nothing from the work folder. It writes the values for `local.properties` to a file in the job's temp directory, readable by the runner's user only, and a later step moves the file into place with the keystore path as `KEYSTORE_FILE`.
- Values are written with the escapes of `java.util.Properties`, so a backslash, a leading space, a line break or a character outside ASCII in a secret reaches the build unchanged.
- The keystore, `local.properties` and the prepared file are deleted at the end of the job, whatever happened before.

### Environment

The build job runs in `environment`, by default `release`. What that means depends on whether the calling repository has created an environment of that name, and both are supported:

**Not created (the signing secrets are repository or organization secrets).**

- GitHub creates the environment, without any rule and without secrets, the first time a job names it. The job reads the four signing secrets from the repository or the organization, like every other value.
- Nothing limits who reads the key. Every workflow of the repository, on every branch, can read a repository secret, so anyone who can push a branch with a workflow file can sign with the release key. Pull requests from forks and from Dependabot get no secrets.
- The only trace of the environment is a deployment record named `release` for each build.
- Which refs the calling repository's other signing jobs accept (a QA build, a prerelease) is then a policy of those workflows, stated and checked in their own files. It is not a protection of the key: a branch that changes the workflow file changes the check.

**Created, with the signing secrets in it and a rule for deployment branches and tags.**

- Secrets of an environment are read only by jobs that name it, and only in runs on a ref that the rule allows. With the signing secrets there, and deleted from the repository's secrets, pull request runs and runs on any other branch cannot read the key.
- Set the rule to selected branches and tags: the release tags (`v*`) for this workflow, whatever line they belong to, and the branches of the calling repository's other jobs that sign, such as a QA build of the default branch (and `release/*` for one on maintenance branches). A run on any other ref cannot start a job in the environment. Deployment branch rules and environment secrets are available to private repositories on the Team plan; required reviewers are not.
- **No required reviewers here**, where they exist. They would make every job that names the environment wait: the build, the `fallback` build again, and those other jobs on every push.
- The rule goes by ref names. What it does not do is in [Who can release](#who-can-release).

Either way:

- `plan` and `publish` name no environment and read no signing secret.
- `android-version-bump.yml` does not use this environment, so the branch it is started from does not have to be allowed here.
- The default differs from `android-qa.yml`, whose build job names no environment unless the caller passes one, and the difference is meant. A release or a preview is rare, and its deployment record under `release` is a list of what was released. A QA build is made on every push, and the same default there would add a deployment to that list for each one. A repository that keeps its signing key in an environment passes its name to both workflows; one that wants no environment for releases either passes `environment: ''`.

### The tag

`plan` stops the release before any build, and before any job reads the signing key, when:

- the tag is not of the form `vX.Y.Z` or `vX.Y.0-preview.N`, or does not exist. A branch, a tag with any other suffix, or the rolling tag of a QA build is never built, and neither is a preview tag of a patch release (`v2.0.1-preview.1`), which the version bump does not create;
- the tag is below the highest release tag of its major and has no GitHub Release yet. A new release with a lower version would carry a lower versionCode than the devices of that line already have. Building an older tag again for its existing release is allowed, and so is a new release of a lower major while a higher one exists ([Release lines](#release-lines));
- the tag is a preview without a GitHub Release yet, and its version is not above the highest release tag of its major (a preview comes before the release of its version), or a higher preview of the same version exists;
- the tagged commit is in the first-parent history of neither `source-branch` nor `release/<major>.x`, the maintenance branch of the tag's major: a commit of an open pull request, of a branch that was never merged or of another line, or the head commit of a pull request that was merged with a merge commit;
- a check named in `required-checks` has not succeeded on the tagged commit. The newest run of each check counts, and a check that never ran on the commit is a refusal. The default is `pr-check / result` and `qa / built`, which the commit gets from the two runs its push started: the pull request check, which always builds and tests ([Skipped builds](#skipped-builds)), and the QA build, which builds the release variant ([The check a release requires](#the-check-a-release-requires)).

The last two are the rules of [`android-version-bump.yml`](#what-is-released), applied again to the tag. They hold for every run of this workflow: a tag the version bump created passes them a second time, and a tag that a person pushed, or a run that a person started for a tag, is held to them all the same. What such a tag does skip is the version bump's plan: the computed version, the summary, the dry run and `confirm` ([Who can release](#who-can-release)).

A tag from before the calling repository had these two workflows on its pushes has no such checks on its commit, and is refused.

A preview tag is held to the same rules, with the branch of its version's line as its branch. What differs is the version the build gets, `X.Y.0-preview.N` with the versionCode of a preview and `-PciBuildKind=preview`, and how it is published ([The GitHub Release](#the-github-release)).

### The build

The build takes nothing from the jobs of a pull request, and from an earlier release only what Gradle downloaded:

- **Work folder.** On a self-hosted runner the folder is emptied in the job's first step, `.git` included, before any secret is read and before the checkout, which is then a fresh clone: files, git hooks and git configuration of earlier jobs are gone. It is emptied again at the end, because the build outputs hold the values of `local.properties`.
- **Gradle user home.** Never the home the pull request builds share. On a self-hosted runner it is the [release Gradle home](#the-warm-gradle-homes) of the repository: a directory that only its releases and previews use, one at a time, and that is kept between them with nothing in it but caches, so the Gradle distribution and the dependencies are not downloaded for every release. The build is **cold** instead with `gradle-home: cold`, on a GitHub-hosted runner, after a failed build, and whenever that home cannot be used: `GRADLE_USER_HOME` is then a new directory in the job's temp directory, which the runner empties before and after every job. Either way the build starts without the init scripts, the `gradle.properties`, the build cache and the daemons of any other home.
- **No task output from a cache.** `setup-gradle` runs with the Actions cache off, and Gradle with `--no-daemon --no-build-cache`, in the release Gradle home as out of it. Every task runs in every build. What the home saves is the downloads and what Gradle derives from them; a cold build downloads all of it, and is about as slow on a self-hosted runner as on a GitHub-hosted one.
- **The commit.** The checkout is the tag, and the job fails when the tag no longer names the commit the release was planned for.

**When a release fails for what may be its Gradle home, run it once more cold.** Start the release workflow again for the tag, by hand, with `gradle-home: cold` (the `cold` input of the calling file: `gh workflow run release.yml --ref vX.Y.Z -f cold=true`). That build uses no kept home at all, so it says whether the home was to blame, and it publishes the release. The home the failed Gradle run used is discarded by then, and the release after it fills a new one ([The warm Gradle homes](#the-warm-gradle-homes)).

A QA build is built the same way, in a home of its own: the QA Gradle home, which QA builds keep between them and which no release is given. What the builds of every push leave there does not reach a release, and a release does not wait for a QA build that has that home.

What a self-hosted host still shares with this job: the JDK and other tools in the runner's tool cache, the Android SDK, and everything else the runner's user can write, its home directory included (`~/.gitconfig`, which the checkout reads, the configuration files of tools the build calls, and the release Gradle home itself, which is a directory there). A pull request build on the same host can change those. The workflow's own Python steps do not read the user's site-packages or `PYTHON*` variables. A repository that cannot accept the rest leaves `runner-labels` empty, and the release is built on a GitHub-hosted runner.

On a self-hosted runner the Gradle step passes `--max-workers`, `org.gradle.jvmargs` and `kotlin.daemon.jvmargs` from the three `self-hosted-*` inputs, as the pull request check does.

### The APKs

After the build, every `.apk` file below `apk-directory` is an APK of the release. The work folder was empty before the checkout, so each was built by this job.

- At least one APK has to be there, no two may share a file name, and each name holds letters, digits and `. _ -` only. The names become the names of the release's assets, and GitHub would change other characters.
- `aapt2 dump badging` reads each APK's `versionName` and `versionCode`, and both have to be the planned ones. A build that ignores `-PciVersionName` or `-PciVersionCode`, for one flavor or for all, fails here instead of being released under another version.
- [`android-signing`](../android-signing/) verifies the signature of each APK and, with `expected-cert-sha256`, its signing certificate.
- The APKs are uploaded together as the artifact `android-release-apk-<primary|fallback>`, kept for 90 days.

### The GitHub Release

- A new release gets the tag as its title, notes from [`release-notes`](../release-notes/) and every APK of the build.
- The notes cover what the release adds to the previous release of its own line: the highest lower release tag the tagged commit contains that has a published release. `v1.13.2`, cut from `release/1.x` after `v2.0.0` exists, starts at `v1.13.1`; `v2.0.0` starts at the 1.x release the source branch grew from. A lower tag that was never published, because its build failed and the fix got the next version, is not a start, so its changes are in these notes. When there is no such release, as for the first one, the notes cover the whole history; a tag with a suffix (`vX.Y.Z-label.N`) is never a start.
- Only the highest version of the repository is created as the latest release (`--latest=true`). A release of a lower major is created with `--latest=false`, whenever it is made.
- A preview is created as a pre-release (`--prerelease --latest=false`), with its tag as the title. Its notes start at the published preview of the same version before it, so they say what changed since the build the site has, and the first preview of a version starts where the release would. A release never starts at a preview.
- When the release of the tag exists already, its title, notes and latest mark are kept, because they may have been edited, and the APKs are uploaded again. An asset of the same name is replaced; an APK with another name is added next to it. Replacing means that `gh` deletes the asset and uploads the new one: for the length of that upload, and after one that failed, the release lacks that APK. Unlike the QA pre-release, which is replaced on every push and is protected against that gap, this happens only when a person builds a published tag again.
- Running the release of a tag again is therefore safe. An APK the first run did not build, such as another flavor selected with a `gradle-args` property, is a second run for the same tag.
- With build numbers, that second run is refused unless the APKs it adds are of another app and the calling file says which: [Several apps in one release](#several-apps-in-one-release).

### Several apps in one release

A repository can build apps with applicationIds of their own from one tag, one app per run, and release them together in the tag's GitHub Release. sleephub-android builds SleepHub and SweetSleep (`ai.asleep.sweetsleep`): a release run builds one of them (for a tag push, the line's default: SleepHub on `develop`, SweetSleep on `release/1.x`) and publishes the release, and a second run for the same tag (`gh workflow run release.yml --ref vX.Y.Z -f brand=sweetsleep`, or `brand=sleephub`) builds the other and adds its APK, with the versionCode of the first one's ([below](#an-app-added-later-with-the-same-versioncode)). A `gradle-args` property chooses the app, and the calling file passes the file name pattern of that app's APKs as `asset-pattern`, and the other app's as `version-code-from`:

```yaml
      gradle-args: -PciBrand=${{ inputs.brand || 'sleephub' }}
      asset-pattern: ${{ inputs.brand == 'sweetsleep' && 'SweetSleep_*.apk' || 'SleepHub_*.apk' }}
      version-code-from: ${{ inputs.brand == 'sweetsleep' && 'SleepHub_*.apk' || 'SweetSleep_*.apk' }}
```

- **The pattern names what the run builds.** `*`, `?` and `[…]`, compared case by case, as the `asset` of [`android-sleepless.yml`](#which-builds-are-uploaded), and stripped of the whitespace around it. Before anything is published, `publish` checks every APK of the build against it, and fails without publishing when one does not match (`An APK does not match asset-pattern`): the plan decided on the pattern, so a pattern that is not the app the run built would have made that decision wrong.
- **With `build-number`, the release holds an app when one of its assets matches the pattern.** A release that holds none is new to this app: the run takes the next build number of the major, as a new release would, or with `version-code-from` the number of the other app ([below](#an-app-added-later-with-the-same-versioncode)), and adds the APK to the release. The other apps' versionCodes keep no order with this one's, so its number is not held below theirs. The run that built the app's APK, run again, keeps its number; a new run for a release that holds the app is refused, as a released tag is without the pattern ([Build numbers](#build-numbers)).
- **And it is refused, before it reserves, when a later version of the major holds the app** (when it takes a new number; a number reused with `version-code-from` is not held back, [below](#an-app-added-later-with-the-same-versioncode)): a release of a higher version, or a preview above this tag's version, whose GitHub Release or pre-release has an asset that matches. The new number would be above that build, and a device that took the new build would refuse the later version. A preview `X.Y.0-preview.N` counts as below `X.Y.0`, so `v2.0.0` is not refused for a preview of `2.0.0`; a preview of `2.1.0` that holds the app refuses an app's first build for `v2.0.1`. Add an app to a release before the next version of the major has it.
- **The rules of [the tag](#the-tag-1) are the release's, not an app's.** A tag below the highest release tag of its major is built for another app only when its release exists. The release keeps its title, notes and latest mark, as for any run of a tag whose release exists.
- **With the formula**, a tag has one versionCode in every run, and a run for another app was allowed before. Only the check of the APK names is new.
- The QA builds of the apps share the rolling pre-release of their line the same way, with the same input of `android-qa.yml` ([Several apps in one pre-release](#several-apps-in-one-pre-release)).
- Without `asset-pattern`, nothing changes: heysleep-android-v2 releases one app, and its runs are what they were.

#### An app added later with the same versionCode

With `version-code-from` next to `asset-pattern`, the run that adds an app to a release does not take a number of its own: its APKs get the versionCode of the APKs of the release that `version-code-from` matches, the other app's. A release of SleepHub alone at `200000030` that gets SweetSleep a week later has both at `200000030`, as one build of both would have, and so does a release of SweetSleep alone that gets SleepHub later.

When the tag has no GitHub Release yet, or its release has no APK that `version-code-from` matches, there is nothing to reuse, and the run takes the next build number, as without the input; a run that reused a number, run again, is the exception (below). So the calling file can pass the other app's pattern in every run of one app: whichever app goes out first numbers the release, and the second gets its number. The output `version-code-reused` of `release-version` says which it was, and `plan`'s log says why. Once an APK of `version-code-from` is found, the run gets its number or is refused, never a number of its own, unless an earlier attempt of this run reserved a number of its own (below).

- **The number is read from the APKs of the release.** Their names need not hold the versionCode (sleephub-android's do not), and no other record says which run built an asset: the reservation of a build names its commit and its run, and the QA build of the same commit reserved one as well. `plan` downloads each APK of the release that `version-code-from` matches and reads its versionCode with `aapt2`, as the build job did before it published the APK. Two matching APKs with two codes are refused, and so is a code that `refs/build-numbers/<major>/<n>` does not hold for the tagged commit: a code of the formula, of another major or of a deleted ref.
- **Nothing is reserved, and the counter is not touched.** The ref of that number exists, so every later build is above it. `plan` records the reuse as `refs/reused-numbers/<major>/<n>/app-<key>/<k>`, naming the tag object a reservation of the run would name: the run, run again (**Re-run failed jobs** or **Re-run all jobs**), finds it and builds the same number again, also once its APK is out. A new run for a release that holds the app's APK is refused, as without `version-code-from`, before any APK is downloaded.
- **A run that reused a number builds with it again or not at all.** The record is looked at first, before what the release holds, whatever the release holds by then. The number is checked against the APKs of `version-code-from` in the release and against the app's APKs that are out; with none of the other app's left (the other app published again and lost its APK: `gh release upload --clobber` deletes the file before it uploads), the run's own APKs out with the number are enough, and the run builds with it again. With neither, or with another code in either, the run is refused and reserves nothing: a number of its own would give the release two versionCodes once the other app's APK is back, and an APK of the app out with another code (a new run built it while the other app's APK was gone) would be replaced with a lower one. Put the other app's APK back by running again the run that built it, then run this run again. **While the other app's APK is gone, run again the run that built it before any new run of this app**: a new run finds no number to reuse and takes one of its own. When the other app's APK is out with another number by then (a new run of the other app built it), start a new run of this app instead, which reuses that number; when this app's APK is out with another number, run again the run that built it, not this one.
- **A run that is run again keeps what its first attempt took.** An attempt that reserved a number of its own (`refs/build-numbers/<major>/<n>` names the run's tag object) keeps it: the run whose APKs lent their number, run again after the other app was added, and a run that reserved and published nothing while the other app was released with a number of its own.
- **Two cases give a release two versionCodes.** One is that last run: it does not change its number. To have one versionCode, start a new run of the app instead of running that one again: a new run reuses the other app's number. The other is a new run of the app started while the other app's APK is gone from the release: with nothing to reuse it takes a number of its own, and the other app's APK comes back with the old one. Run again the run that built the other app's APK first, then add the app.
- **Later builds of the app do not hold the number back.** A build of the app above the number came after the release: a QA build of the next version (`2.1.1-qa.N` after `v2.1.0`), or a later release or preview. The order is release `2.1.0` < QA `2.1.1-qa.N` < release `2.1.1`, and a device that has a later build is not meant to take the older release. So the number is reused, by the run and by the run run again, whatever went out since: no rolling tag, other release or `version-code-floor` is compared. Only APKs of the tag's release are downloaded: those of `version-code-from`, and, for a run that reused a number, run again, the app's own that are out.
- **`plan` needs an Android SDK with `aapt2`**, which the GitHub-hosted runner it runs on has, and up to 30 minutes instead of 10 with `version-code-from`, for the downloads.
- Any other combination is refused in `plan`, before anything is asked: `version-code-from` without `asset-pattern`, with the same pattern, or with `minor-blocks`.

### How a run is decided

The build job reports a verdict like the Gradle jobs of the pull request check: `pass`, `code` or `infra`, from [`gradle-log-verdict`](../gradle-log-verdict/).

- A missing secret or variable is `code`: no other runner has it either.
- A plan that arrives incomplete is `code` too. The runner drops a job output that contains the value of a secret, so a version or a commit id can arrive empty; the build job checks what it was handed in its second step and says so. The plans pass no word a secret is likely to equal: numbers, a commit id, a tag, and `true` or `false` for whether a tag is a preview.
- APKs that cannot be released are `code` as well: none under `apk-directory`, two with one file name, a name with other characters than letters, digits and `. _ -`, or one whose version is not the planned one. The build left them, and a second cold build on another runner would leave the same.
- Any other failed step after a successful Gradle run (an SDK without `aapt2`, the signatures, the upload) is `infra`, as the verdict of every doubtful case is.

The `fallback` build starts when the primary build ran on a self-hosted runner, its result is `failure` or `cancelled` (a timeout), its verdict is not `code`, and the run was not cancelled. `publish` runs when either build passed and takes that build's APKs. It adds a warning annotation when they came from the fallback build.

After a failed primary build the run stays red even when the fallback build passed and the release was published. The summary of `publish` states the outcome.

## android-qa.yml

### Usage

```yaml
name: QA Build

on:
  push:
    branches: [develop, 'release/*.x']
  workflow_dispatch:
    inputs:
      label:
        description: 'Optional: a label (ble-test) for a named test build made after the last release'
        type: string
      version:
        description: 'Optional: the next minor or major version X.Y.Z, for one QA build of it'
        type: string

permissions:
  contents: write
  packages: read
  checks: read
  actions: write

jobs:
  qa:
    uses: asleep-ai/actions/.github/workflows/android-qa.yml@android-ci/v1
    with:
      runner-labels: '["self-hosted","Linux","X64"]'
      label: ${{ inputs.label }}
      version: ${{ inputs.version }}
      local-properties-secrets: |
        EXAMPLE_API_KEY
        EXAMPLE_BASE_URL
    secrets: inherit
```

[`qa.yml.example`](./qa.yml.example) is a complete file.

- **Name the calling job `qa`.** The check a release requires by default is `qa / built` ([The check a release requires](#the-check-a-release-requires)); with another job name, name that check in the `required-checks` of the version bump and of the release.
- Call it on `push` to the branches that are released from, the default branch and `release/*.x`, and on `workflow_dispatch`. Whatever starts the run, only those branches are built ([Which commits are built](#which-commits-are-built)). `release/*.x` and not `release/**`: a push to `release/1.x/fix` would start a run that the plan refuses.
- **Every push to those branches has to start a run.** A release of a commit requires the check of its QA build, so no `paths` or `paths-ignore` filter on the `push` trigger: a push that changed documentation only is built like any other, and without its run the commit could not be released.
- **No `concurrency` in the calling file.** The workflow cancels the runs of earlier commits itself, and only those ([When pushes follow one another](#when-pushes-follow-one-another)). A group with `cancel-in-progress` would also cancel a run that is publishing, half way, and would let a run of an earlier commit that is started again cancel the build of the newest one. A group that cancels nothing would make the newest commit wait behind the one before it, the wait for that one's checks included.
- `permissions` must grant the four scopes above: the pre-release and its tag (`contents: write`), private packages, the checks of the commit, and `actions: write` to cancel the runs of earlier commits and to delete a build's artifact.
- `secrets: inherit` is required, as for the release: the names in `local-properties-secrets` are known only to the calling repository.
- `gradle-home` is optional. `warm`, the default, keeps the Gradle user home of the QA builds on the self-hosted host between them: the QA Gradle home ([The warm Gradle homes](#the-warm-gradle-homes)). `cold` gives every build an empty home of its own; the example file has that line commented out. `qa-gradle-home`, the name the input had before, is deprecated and still taken ([Inputs](#inputs-3)).

### Jobs

```
plan ─▶ primary / build ─▶ fallback / build ─┬▶ built
                                             └▶ checks ─▶ publish
```

| job | runs on | what it does |
|-----|---------|--------------|
| `plan` | GitHub-hosted | Refuses a ref that is not built, computes the version name and versionCode with [`release-version`](../release-version/), cancels the runs of earlier commits of the branch that are still building, and picks the runner. In a manual run its name says which builds the run belongs to: `plan (<label>)`, `plan (<version>)` or `plan (manual run)`. With `asset-pattern` the name holds the pattern as well: `plan (SleepHub_*.apk)` on a push, `plan (manual run, SweetSleep_*.apk)` by hand. |
| `primary / build` | picked runner | Builds the commit with `./gradlew ciQa`, checks the APKs and uploads them as an artifact. On a self-hosted runner in the [QA Gradle home](#the-warm-gradle-homes), unless the calling file says `gradle-home: cold`. |
| `fallback / build` | `fallback-runs-on` | The same build again, cold, only after an infrastructure failure of a self-hosted primary build. |
| `built` | GitHub-hosted | States whether the commit was built: the check a release requires. |
| `checks` | GitHub-hosted | Waits for the commit's checks, each commit on its own. |
| `publish` | GitHub-hosted | Replaces the APKs of the rolling pre-release and deletes the artifact, one build at a time per pre-release. |

The build job is the one of the release ([The build](#the-build)): the work folder emptied before and after, no build cache and no daemon, the version read back from every APK and every signature verified. A QA build is signed with the release key.

**After a failed primary build the run stays red, even when the fallback build passed and the APK was published.** GitHub decides the colour of a run from its jobs, and a job that calls another workflow cannot be marked as allowed to fail. What says whether the commit was built is the check `qa / built`, which is green in that run, and a release reads that check, not the run. The red run and the warning `Self-hosted runner problem` on `publish` are the sign that the self-hosted host needs a look.

Its Gradle user home is not the release's. A QA build on a self-hosted runner keeps its home between builds, in a directory that only QA builds use, one at a time: the QA Gradle home ([The warm Gradle homes](#the-warm-gradle-homes)), so the Gradle distribution and the dependencies are not downloaded for every push. Its first build on a host, a build that finds that home in use or discarded and the build on the GitHub-hosted runner are still cold; size `build-timeout-minutes` for those. With `gradle-home: cold` in the calling file every build is.

### What the calling repository provides

| what | contract |
|------|----------|
| `ciQa` | Gradle task in the root project that builds the QA APKs, signed with the same `signingConfig` as the release. One APK, or one per flavor, as for `ciRelease`; `gradle-args` can pass it a property. What a QA build differs in (a variant, a flag, an upload it leaves out) is decided in this task, not in the workflow. The name is fixed. It builds the release variant: its check stands for the release build that the pull request check leaves out on a push. |
| APK location, version, signing, `local.properties` | As for the release ([What the calling repository provides](#what-the-calling-repository-provides-1)): every `.apk` below `apk-directory` is checked and published, the build takes `-PciVersionName` and `-PciVersionCode` as they are, and the four signing keys are written to `local.properties`. `-PciBuildKind` is `qa`, or `label` for a label build. |
| The pull request check on pushes | The APK is published only when `required-checks` succeeded on the commit, and the commit gets `pr-check / result` from the `push` run of the pull request check on its branch. |

### Which commits are built

- **The head of the source branch or of a maintenance branch `release/<major>.x`, and nothing else.** A push run builds the pushed commit; a manual run builds the head of the branch it was started on.
- **A manual run on any other ref fails in `plan`**, before a job reads the signing key, and the error says which ref it was and where a QA build is built from. A branch that is not merged yet is not built: a QA build is signed with the release key and handed to people, so it is built from merged code. Merge the change, or test it as a local build.
- The commit has to be one the branch itself pointed at. A run that waited while the branch moved on still builds its commit; a run for a commit the branch no longer has (a force push) fails.
- **A commit the pre-release is already past is built too**, when its run is started again. Its build is what its check stands for; the pre-release is then left as it is ([The rolling pre-release](#the-rolling-pre-release)).
- This is a rule of the workflow, checked from the run's own ref. It is not a protection of the signing key ([Who can release](#who-can-release)).

### When pushes follow one another

**Only the newest commit of a branch is built to the end.** The run of a push cancels the runs that earlier pushes to the same branch started and that are not done, so two merges in a row cost one build, not two, and the APK that is published is the newest one.

| the run of the earlier commit is | what happens to it | its commit |
|---|---|---|
| planning or building | cancelled; the build stops and gives up its runner | **has no successful `qa / built` and cannot be released** |
| built, and waiting for its checks | cancelled; its artifact is deleted | has `qa / built`: it was built, and can be released once `pr-check / result` is there too |
| publishing | left to finish; the newer build is published after it | has `qa / built`, and its APK is the pre-release until the newer one replaces it |
| done | nothing | as its run left it |

- **A commit in the middle of several merges usually cannot be released, and that is intended.** Its build was stopped for the next one. Release the newest commit; or, to release that one, start its run again (**Re-run all jobs** on its QA run) and wait for `qa / built`. The run of an earlier commit that is started again cancels nothing newer, and is itself cancelled by the next push while it builds.
- The cancelled run shows `qa / built` as failed, with what cancelled it and what to do. `built` runs for a cancelled run too, so that the commit carries the answer and not a missing check.
- **What is cancelled**: runs of the calling workflow, on the same branch, of a commit that is in the history of the pushed one. Never a run of the same or of a later commit, never a run on another branch, and never a run whose `publish` job has started: stopping that job between its calls would leave the tag of the pre-release moved and its APKs half replaced. It is the whole run that is cancelled, so a calling file with other jobs next to `qa` loses those as well.
- **A manual run is cancelled only by a manual run of the same kind.** A label build cancels the earlier runs of the same label on the same branch, a build with `version` those of the same version, a manual run with neither those with neither. A push cancels no manual run, and a manual run cancels no run of a push: under another name, a manual build must not take the check of the build of a push away ([The check a release requires](#the-check-a-release-requires)). Which builds a manual run belongs to is in the name of its `plan` job, because the inputs of a run cannot be read from another one.
- **With `asset-pattern`, a run is cancelled only by a run of the same app**, the same pattern written the same way ([Several apps in one pre-release](#several-apps-in-one-pre-release)). The pattern is in the name of the `plan` job too: a push of `SleepHub_*.apk` (`plan (SleepHub_*.apk)`) cancels the earlier pushes of that pattern and leaves every other push run alone, a run of a calling file from before it named its APKs (`plan`) included; a manual run of `SweetSleep_*.apk` cancels the manual runs of the same label or version and the same pattern. A push without `asset-pattern` cancels the earlier pushes of its branch as before, whatever their `plan` is named.
- The `plan` job cancels, after it has planned its own run, so a run that the plan refuses replaces nothing. It does it through the API with the job token (`actions: write`). When GitHub cannot be asked, or refuses, the earlier run goes on with a warning in the newer one: it is built, and `publish` does not put an older build over a newer one.
- The pull request check behaves alike for its own reason: GitHub keeps one waiting `push` run per branch, so the commits in between get no `pr-check / result` either ([Usage](#usage)).
- A build that is cancelled while Gradle runs costs the QA Gradle home: it is discarded, and the build of the newer commit starts with an empty one or is cold ([The warm Gradle homes](#the-warm-gradle-homes)). Merges in a row are where the home saves least.

### The check a release requires

`built` succeeds when the build of the commit passed, on the picked runner or on the re-run, and fails otherwise: a plan that refused the run, a build that failed, a run that was cancelled before its build had passed. It does not wait for `publish` and is not changed by it, nor by a run that is cancelled after the build.

- **A commit whose build was cancelled for a later push cannot be released.** That is the commit in the middle of several merges in a row ([When pushes follow one another](#when-pushes-follow-one-another)): its run was stopped while it built, `qa / built` failed, and the version bump and the release refuse the commit (`'qa / built' is failure`). Nothing is wrong with the commit; it was not built. Release the newest commit, or start that commit's QA run again and release it when the check is green.

- **Its name is `<calling job> / built`, `qa / built` in the example, and only for a run that a push started.** That is the name in the default `required-checks` of [`android-version-bump.yml`](#what-is-released) and [`android-release.yml`](#the-tag-1), next to `pr-check / result`.
- **It stands for the release build of the pushed commit.** [`android-pr-check.yml`](#skipped-builds) does not build the release variant on a push to a branch that is released from, because this workflow builds it there: from an empty work folder, with the release key, the version and signature of every APK checked. The two checks together say what `pr-check / result` alone said before: the commit was built, tested, and built for release.
- **A manual run reports `<calling job> / built (manual run)` instead.** It builds what its inputs say (a label, a version, another flavor through `gradle-args`). A release reads the newest check run of a name, so under one name a manual build could stand in for the build of the push, or a failed one could hide it.
- A commit whose push run failed for a reason outside the code is built again with **Re-run failed jobs** on that run; the check then succeeds, even when the pre-release has moved on.
- A commit that no push run built has no such check at all and cannot be released: a commit that was pushed together with later ones, or one from before the repository called this workflow. Release a later commit.
- A run in which the first build failed for a reason outside the code and the second one passed is red as a whole, and `qa / built` in it is green ([Jobs](#jobs-2)). The check is what counts.
- **Do not make `qa / built` a required status check of a branch ruleset.** No pull request run reports it, so a pull request would wait for it for good. It is required of a release, by the workflows.
- **Look at the name once.** The name of the job is an expression, and how GitHub prints it on a commit is seen only there. After the first push that this workflow builds, and before the first release:

  ```bash
  gh api repos/<owner>/<repo>/commits/<sha>/check-runs --jq '.check_runs[].name'
  ```

  The list has to contain `qa / built`. With another name there, every release is refused (`'qa / built' did not run on the commit`) until that name is in the `required-checks` of the version bump and of the release.

### The version of a QA build

A QA build is named after the version it leads up to, the next release of its line:

```
<version>-qa.<N>                2.0.0-qa.57      1.13.2-qa.58
```

The name is the same on every branch. The version tells the lines apart: a maintenance branch builds its own major.

**`<version>`** is computed from the release tags the commit contains ([What is released](#what-is-released)):

| branch | version |
|--------|---------|
| the source branch | The last release raised by patch: `1.13.1` after `v1.13.0`. |
| the source branch, once `release/<major>.x` exists for the major of its last release | The next major, `2.0.0`: by the rule of [release lines](#release-lines), that is the only version the branch can release. |
| `release/<major>.x` | The last release of that major raised by patch, or `<major>.0.0` when the branch has none yet. |
| no release tag at all | `0.0.1`. |

Two inputs change it:

- **`next-version`**, in the calling file, names the version the branch is heading for when that is not the patch after its last release: `2.0.0` before a first release, or the next minor or major while it is developed. It is used while it is higher than the last release the commit contains, no higher than the next major version after it, belongs to the branch's line and is not released. After that release it is ignored, and the builds go on from the tags: a calling file that still says `2.0.0` after `v2.0.0` builds `2.0.1-qa.N`. The log says when it is not used and why.
- **`version`**, for one manual run, names the version of that one build ([A build of the next minor or major version](#a-build-of-the-next-minor-or-major-version)).

**`<N>`** is the run number of the calling workflow plus `sequence-offset`. A later run is a higher number, on whichever branch; a run that is started again keeps its number. A new calling file counts from 1, so a repository whose installed QA builds have higher numbers sets `sequence-offset` to at least the last number that was used. With `version-code-scheme: build-number`, `N` counts the QA builds of the version instead, from 1 (`1.14.0-qa.1`, `1.14.0-qa.2`, …), and the run number and `sequence-offset` are not read ([The number of a QA build](#the-number-of-a-qa-build)).

**The versionCode** is `N` in the block of the version's minor version, below its previews and releases ([Version and versionCode](#version-and-versioncode)):

- A QA build installs over an earlier QA build of the same minor version, and a preview or a release of that minor version installs over it.
- A QA build does not install over a release of its own minor version. `1.13.1-qa.57` is `101300057`, below `1.13.0` at `101350000`. What goes onto a device that runs the release is a [label build](#label-builds), or a QA build of the next minor version.
- `N` has to stay below 49000, where the previews start. A build that would reach it fails in `plan`. `sequence-offset` may be negative.
- With `version-code-scheme: build-number` the versionCode is the next [build number](#build-numbers) of the major instead, which `plan` reserves, and `N` is only part of the name, counted per version.

### Label builds

A label build is a named test build: a fix to be confirmed on the device that showed the bug, a build for one question (`ble-test`). A manual run with `label` makes one.

```
<next patch>-<label>.<k>        1.13.1-ble-test.2        101350002
```

- **It is numbered right after the last release of its line**, the last release the commit contains of the major the branch builds. Its versionCode is that release's plus `k`: `1.13.0` (`101350000`) < `1.13.1-ble-test.2` (`101350002`) < `1.13.1` (`101350100`). So it **installs over the release** a device runs, and **the next patch release installs over it**. Its name is the patch it leads up to.
- **`k` counts the label builds published after that release**, whatever their label and branch: one above the highest, 1 for the first. A later label build therefore installs over an earlier one. The count is read from the rolling tags ([The rolling pre-release](#the-rolling-pre-release)): each names the build it holds, or with `asset-pattern` the build of each app ([Several apps in one pre-release](#several-apps-in-one-pre-release)). A build that was planned and never published took no number.
- **A number is taken when its build is published, not when it is planned.** Two label runs whose builds overlap (the second is started before the first is published, which is the whole of a cold build and the wait for the checks) are planned with the same `k`.
  - **Two runs of the same label**, the second for a later commit (a fix, run again before the first build is done): the second cancels the first ([When pushes follow one another](#when-pushes-follow-one-another)), and its build is published under the number both had.
  - **Two runs of different labels, or a first run that was already publishing**: `publish` reads the tags again right before it moves its own. When a pre-release holds a build of the same versionCode by then, another label's or its own for another commit, the job fails with `The versionCode is taken` and publishes nothing. Start the workflow again with the same inputs; the new run takes the next number.
  - What is left is two `publish` jobs of different labels that read the tags within the same seconds.
- **At most 99 after one release.** The hundredth is refused: the code after it is the next patch release's. Release the patch; the count starts at 1 again above it.
- **A line without a release has no label builds.** There is nothing for the build to sit above, and the run is refused with that reason. Before a first release, test with the QA builds or with a preview. The same holds for the source branch after `release/<major>.x` took over its last major, until the next major is released.
- **It is published as a pre-release of its own**, `qa-<line>-<label>`. The line's rolling pre-release is not touched, and a later build with the same label replaces the labelled one. It stays until someone deletes it (`gh release delete qa-develop-ble-test --cleanup-tag`).
- A label is lowercase letters, digits and single hyphens, at most 40 characters, and not the name of the line or of another kind of build (`qa`, `preview`, `release`). It cannot be combined with `version`.
- Everything else is the build of a QA build: the same branches only, the same checks of the commit before the APK is published. `-PciBuildKind` is `label`.
- With `version-code-scheme: build-number` its versionCode is a [build number](#build-numbers), above every build of the major before it, the release included, and below the next patch release, which is built after it. `k` is then counted from the version names the rolling tags hold (`<next patch>-<label>.<k>`, whatever the label), and has no limit of 99; a versionCode is never taken twice, so `The versionCode is taken` does not happen.

A label is a name for a build, not a switch in the app. Behaviour that only one customer or one site gets belongs in the source branch behind a flag or a flavor; a label build of a branch that carries such a change is still that branch's code for everyone.

### A build of the next minor or major version

`version` gives one manual run the version of its build: the next minor or the next major version after the last release, whose QA builds are numbered above every build of the current minor version. `1.14.0-qa.59` is `101400059`: it installs over `1.13.x`, releases included, and `1.14.0` installs over it.

- **It names one of two versions and nothing else**: after `v1.13.0`, `1.14.0` or `2.0.0`. A value typed into a form is signed with the release key and installed; a device that takes `11.3.1-qa.60` refuses every build of 1.x and 2.x afterwards.
- **It is later than the version the builds of the branch lead up to without it.** That version itself is refused (`1.13.1` after `v1.13.0`, or `1.14.0` in a repository whose `next-version` is `1.14.0`): the build would have the name and the versionCode of the rolling build and sit in a second pre-release. A lower one is refused too. The error says to run without `version`.
- **Before a first release no `version` is accepted.** The branch has one version to build then, the one it is heading for (`next-version`), and its builds are of it already.
- It is refused when it is released already, or when the branch cannot release it: a maintenance branch builds its own major, and the source branch no major that has a maintenance branch. On the source branch, once `release/<major>.x` exists for its last major, that leaves nothing to name: the builds are of the next major already.
- **The build is published apart**, as `qa-<line>-<version>` (`qa-develop-1.14.0`). The rolling pre-release of the branch stays a build that every device with an earlier one can take: a device that installed `1.14.0-qa.59` does not take `1.13.1-qa.60` afterwards.
- For a branch, as opposed to one build, use `next-version` in the calling file.

### The checks of the commit

An APK is handed out only for a commit that passed `required-checks`, by default `pr-check / result`, decided by the script a release is decided with ([What is released](#what-is-released)). The job `checks` decides it, and `publish` starts only when it passed.

- The push that starts the QA build starts the pull request check too, so the check is usually still running when the build is done. `checks` waits for it, asking every 30 seconds, for at most `checks-timeout-minutes`.
- **Each commit waits on its own.** `checks` is in no concurrency group, so a commit that waits does not hold up the build of the commit after it.
- **A run that waits is cancelled by the run of the next push** ([When pushes follow one another](#when-pushes-follow-one-another)). This is how the commit in the middle of several merges in a row ends, whose pull request check was replaced while it waited and never appears: it does not wait for the whole of `checks-timeout-minutes`, and its artifact is deleted by the run that cancelled it. The job itself asks about nothing but the checks of its commit, and `publish` starts on one condition, that this job succeeded.
- A check that failed, was cancelled or was skipped ends the wait at once. Nothing is published, the job fails with the check's state, and the build's artifact is deleted: the APK of a commit that did not pass is kept nowhere.
- A check that is still missing or running when the time is up fails the job the same way. That takes a check that never appears on the newest commit of the branch: a pull request check that does not run on pushes to the branch, or one whose own run was cancelled. It costs that one job its wait and holds up nothing else.
- A request that fails while the job waits (a server error, a rate limit, a timeout) is made again until the time is up. Checks that could not be read at all fail the job without being a refusal: the artifact stays, and **Re-run failed jobs** publishes the build once the API answers.
- `checks-timeout-minutes` is a whole number of at most 100; the plan refuses more, because `checks` ends after 120 minutes.
- The wait is the only time this workflow spends on a GitHub-hosted runner without working. It starts after the build, so it is the difference between the two, not the length of the check.
- A run whose checks refused the commit is started again as a whole (**Re-run all jobs**) once the check has passed: the artifact is gone.
- `required-checks: ''` publishes without any check.

### The rolling pre-release

Each line has one GitHub Release, a pre-release that is never the latest release, named by a tag that is not a release tag:

| build | tag and release |
|-------|-----------------|
| the source branch `develop` | `qa-develop` |
| `release/1.x` | `qa-release-1.x` |
| a label build of `develop` with `label: ble-test` | `qa-develop-ble-test` |
| a build of `develop` with `version: 1.14.0` | `qa-develop-1.14.0` |

- **Every build replaces the APK**, in an order that never leaves the pre-release without an APK:
  1. The tag is moved to the commit that was built. When the repository refuses that, nothing has changed, and the job fails with what to do.
  2. Every new APK is uploaded next to the old ones. An APK whose name the release already holds (a build that names every APK alike, or the same run again) goes up under another name, `<name>.run-<run id>-<attempt>.apk`: `gh release upload --clobber` would delete first, and the pre-release would have no APK for as long as the upload takes, or for good when it fails. **When an upload fails, the step undoes itself**: what it uploaded is removed, the tag is put back, and the pre-release is the build before.
  3. The switch. An APK that went up under another name replaces the old one: the old one is deleted, then the new one takes its name. Title and notes are rewritten, and the APKs of the build before are deleted.
  What that order does and does not promise:
  - **There is always an APK to download**, of the build before or of this one. For a moment in step 3 there are both, and under a name that is replaced there is, between the two calls, only the APK under its upload name. A download by the release page finds a file at every moment; a link to one file name does not, across a build.
  - **From step 3 on nothing is undone**, because the new build is in the release and the tag has to name the build the release holds. A call that fails there does not stop the rest, and the job ends with the error `Published, but not completely`, which names what is left: an APK that kept its upload name, a title that is still the old one, an old APK that is still there. **Re-run failed jobs** puts it right, and so does the next build that is published.
  The release holds the newest build only, however many pushes there were.
- **The tag is an annotated tag that moves**, and its message names the build the pre-release holds: `1.13.1-qa.57 (101300057)`. A pre-release with a build per app names each app's in a line of its own below that ([Several apps in one pre-release](#several-apps-in-one-pre-release)). The label builds after a release are counted from these messages. It never starts with `v`, so neither the version bump nor the release workflow reads it as a version, and a release trigger on `v…` tags does not start for it. Do not base anything on it.
- **The job token moves the tag** unless the repository's rules say otherwise: a tag ruleset, or immutable releases. Then give the workflow a token that may, as the secret `RELEASE_PUSH_TOKEN`, the one the version bump takes for release tags; it is used for the tag and nothing else.
- **The notes** state the version name, the versionCode, the commit and the run, and list what the commit adds to the build before it: the pull requests between the commit the tag named and this one, as the version bump lists them. The first build of a line lists what it adds to the last release, and nothing when there is no release yet.
- **One `publish` job at a time per pre-release, and none is cancelled half way**: not by GitHub, whose group for this job cancels nothing, and not by the run of a later push, which leaves a run alone once its `publish` job has started ([When pushes follow one another](#when-pushes-follow-one-another)). A turn is short: the job waits for nothing but its own uploads, because the wait for the checks is over before it starts ([The checks of the commit](#the-checks-of-the-commit)).
  - So at most two runs of a line are alive at a time, one that publishes and the newest, and the newest publishes after it.
  - **An older build does not replace a newer one.** When the pre-release is already at a later commit, the build is not published and the run still succeeds: the commit was built, and that is all its check claims. That is the run of an earlier commit that was started again, or one that could not be cancelled.
  - GitHub keeps one waiting job per group, the one that arrived last. Only a job that is going to publish is in the group of its pre-release; a `publish` job that is skipped, because the checks refused its commit, is in a group of its own run and replaces nobody.
  - The case that needs a hand: a manual run without `label` and `version` builds for the same pre-release as the pushes and is not cancelled by them, and neither is the run of another app ([Several apps in one pre-release](#several-apps-in-one-pre-release)). When its `publish` job and that of a push wait behind a third, the one that arrived first is cancelled. If that was the newer commit, or the other app's build, run its `publish` job again (**Re-run failed jobs**); its artifact is kept for a day.
- **A re-run of an old run** builds its commit again and reports its check. It does not move the pre-release back.
- **Why a release and not an artifact.** Artifacts count against the organization's Actions storage for as long as they are kept, and a QA APK of every push fills it; assets of a GitHub Release do not count against it. The artifact that carries the APKs from the build job to `publish` is kept for one day, the shortest GitHub allows, and whoever knows that it is of no more use deletes it: `publish` once the APK is published, `checks` when the checks refused the commit, and the `plan` of a later commit's run for the run it cancels. After any other failure it stays for that day, so the job can be run again.
- The download link of a line is its release page, `…/releases/tag/qa-develop`. The file name of the APK is the build's. A build that puts the version name into it gives every build its own name; nothing in the workflow depends on that.

### Several apps in one pre-release

A repository can build apps with applicationIds of their own from one branch, one app per run, into the one rolling pre-release of the line. A repository that builds SleepHub on every push and SweetSleep by hand can, with `asset-pattern`, keep `SleepHub_qa_1.13.1-qa.57_….apk` and `SweetSleep_qa_1.13.1-qa.60_….apk` side by side in `qa-release-1.x`, each an ordinary QA build (`<next>-qa.N`, `-PciBuildKind=qa`). (sleephub-android itself passes no `asset-pattern` to its QA builds: each run replaces every APK of the pre-release, with SleepHub's or with both apps'.) A `gradle-args` property chooses the app, and the calling file passes the pattern of that app's APKs, as for [a release](#several-apps-in-one-release):

```yaml
      gradle-args: -PciBrand=${{ inputs.brand || 'sleephub' }}
      asset-pattern: ${{ (inputs.brand || 'sleephub') == 'sweetsleep' && 'SweetSleep_*.apk' || 'SleepHub_*.apk' }}
```

- **A run replaces its own app's APKs and keeps the others.** `publish` checks every APK of the build against the pattern first, with the release's check, and publishes nothing when one does not match (`An APK does not match asset-pattern`). It deletes only the APKs of the pre-release that the pattern matches and that the pattern of no other app's build in the tag matches; a copy that went up under another name (`<name>.run-<id>-<attempt>.apk`) counts by the name it takes. An APK of the build that another app's pattern matches as well is refused before anything changes (`asset-pattern overlaps`): that app's next build would delete it. Give the apps patterns that do not match each other's APKs.
- **The tag names every app's build.** Its first line is the build published last, `<version name> (<versionCode>)`, as without the pattern; below it, a line per app, sorted: `<pattern> <version name> (<versionCode>) <commit>`. Each run writes its own line and copies the others from the tag as it was.

  ```
  1.13.1-qa.60 (100000126)

  SleepHub_*.apk 1.13.1-qa.57 (100000123) 9c1d2e3f…
  SweetSleep_*.apk 1.13.1-qa.60 (100000126) 3ff9b1a3…
  ```

- **The tag points at the commit of the build published last**, as it does without the pattern: GitHub shows the pre-release at that commit, and the check that the tag was not moved meanwhile works as before. Every reader that needs an app's commit takes it from that app's line, so two apps built from different commits need nothing more.
- **With [build numbers](#build-numbers) each app counts its own `N`**: SleepHub's builds of `1.13.1` are `1.13.1-qa.1`, `1.13.1-qa.2`, …, and SweetSleep's first is `1.13.1-qa.1` all the same ([The number of a QA build](#the-number-of-a-qa-build)). Their versionCodes still come from the one counter of the major.
- **A build is compared with its own app's build before, and with nothing else.** `A newer build is published` reads the commit of this app's line, `A higher versionCode is published` its versionCode, and the notes list what the commit adds to that commit. The apps share the counter of [build numbers](#build-numbers), but their versionCodes are never compared with each other. A versionCode that any line of any rolling tag holds is still `taken` ([Label builds](#label-builds)), and every line counts as published for the build numbers and for the count of label builds.
- **The first build of an app** in the pre-release lists what it adds to the last release, as the first build of a line does.
- **Title and notes.** The title is `QA <line>`, without a version: the apps' builds have names of their own. The notes have a row per app (pattern, version, versionCode, commit), say which build was published last and when, and list the changes of that build.
- **`label` and `version` combine with `asset-pattern`.** The pattern then divides `qa-<line>-<label>` or `qa-<line>-<version>` the same way, and `k` of a label build counts the label builds of every app after the release. So SweetSleep's label build is `asset-pattern: SweetSleep_*.apk` with the label, and does not touch SleepHub's build of the same label.
- **Runs of different apps do not cancel each other** ([When pushes follow one another](#when-pushes-follow-one-another)), and a manual run of an app still reports `qa / built (manual run)`: only the build of a push is `qa / built` ([The check a release requires](#the-check-a-release-requires)).
- **One `publish` at a time per pre-release, whichever app.** Every app's run rewrites the one tag message, so the apps share the group of the pre-release; GitHub keeps one waiting job per group, and the case that needs a hand ([The rolling pre-release](#the-rolling-pre-release)) can now be the other app's run.
- **A tag written before the calling file passed the pattern** names one build of no app. The first run with the pattern writes its own line and lists its changes since the last release; the APKs it does not match stay until their app's next build writes its line, and [`android-sleepless.yml`](#which-builds-are-uploaded) takes the tag's commit for them meanwhile. The push of the commit that adds the pattern to `qa.yml` is usually that first run.
- **Sleepless.** `asset` of [`android-sleepless.yml`](#which-builds-are-uploaded) chooses the app's APK, as for a release with an APK per brand; its versionCode and commit are those of the app's line.
- Without `asset-pattern`, nothing changes: heysleep-android-v2 builds one app, and its pre-releases, tags and runs are what they were.

### Sentry

`sentry-upload` decides whether the Gradle step gets `SENTRY_AUTH_TOKEN`, whose presence is what turns the mapping upload on in the calling repository's build. It is off by default: no step of a QA build then has the token, and the build uploads nothing to Sentry. With `sentry-upload: true` the Gradle step, and no other step, gets the secret; name it in `required-secrets` when a QA build must not be made without it. An upload that needs no token is for `ciQa` to leave out.

### Inputs

| name | default | description |
|------|---------|-------------|
| `runner-labels` | `''` | Self-hosted `runs-on` labels as a JSON array of strings. Empty builds on `fallback-runs-on`, with no runner check and no re-run. |
| `fallback-runs-on` | `ubuntu-latest` | GitHub-hosted `runs-on`: a bare label or a JSON array of labels, as for the pull request check. |
| `environment` | `''` | Optional. An environment for the build job. Empty, the default: none, and the job reads the signing secrets from the repository or the organization. A repository that keeps its signing key in an environment names it here and allows the release branches in its rule ([Environment](#environment)). |
| `java-version` | `17` | JDK version for the build. |
| `java-distribution` | `temurin` | JDK distribution for `actions/setup-java`. |
| `checkout-submodules` | `false` | `submodules` of `actions/checkout` in the build: `false`, `true` or `recursive`. Anything but `false` checks out with `GIT_TOKEN`. |
| `checkout-lfs` | `false` | Download Git LFS objects in the Gradle build checkouts. Opt in for bundled model or other LFS assets; metadata-only and code-style jobs keep their regular checkout. The existing checkout token and permissions are unchanged. |
| `local-properties-secrets` | `''` | Names of secrets and variables, separated by whitespace or commas, written to `local.properties` under their own names. |
| `required-secrets` | `''` | Names of secrets and variables that must not be empty and are not written to `local.properties`. |
| `gradle-args` | `''` | Extra Gradle arguments for `./gradlew ciQa`, split on whitespace without glob expansion. The build already gets `-PciVersionName`, `-PciVersionCode` and `-PciBuildKind`. |
| `apk-directory` | `app/build/outputs/apk` | The directory `ciQa` leaves the APKs in, relative to the repository root. Every `.apk` file below it is published. |
| `asset-pattern` | `''` | Optional, for a repository that builds several apps (applicationIds) into one rolling pre-release, one app per run: the file name pattern of the APKs this run builds (`*`, `?`, `[…]`, compared case by case), such as `SweetSleep_*.apk`, as `android-release.yml` takes it. Every APK of the build has to match it, or nothing is published. The run replaces the APKs of the pre-release that the pattern matches and keeps the other apps', and the tag names each app's build ([Several apps in one pre-release](#several-apps-in-one-pre-release)). Letters, digits, `. _ -` and the wildcards `* ? [ ] !`, nothing else; `plan` refuses whitespace. With `label` or `version` as well. Empty: the pre-release is one build, as before. |
| `expected-cert-sha256` | `''` | Optional SHA-256 digest of the signing certificate every APK must carry. Empty checks only that the signatures are valid. |
| `build-tools-version` | `''` | Optional build-tools version whose `apksigner` and `aapt2` check the APKs. Empty uses the highest installed version. |
| `sentry-upload` | `false` | Whether the Gradle step gets `SENTRY_AUTH_TOKEN` ([Sentry](#sentry)). |
| `source-branch` | `''` | The branch releases are cut from. Empty means the repository's default branch. A QA build is built from it or from `release/<major>.x`. |
| `version` | `''` | Optional, for one run: the next minor or the next major version `X.Y.Z`, later than the version the branch builds without it, for one QA build of it that is published apart ([A build of the next minor or major version](#a-build-of-the-next-minor-or-major-version)). Not with `label`. |
| `next-version` | `''` | Optional, for every run of the calling file: the version the branch is heading for. Used while it is higher than the last release, no higher than the next major version after it, and not released. |
| `label` | `''` | Optional, for one run: makes the build a label build, a named test build numbered right after the last release of its line ([Label builds](#label-builds)). |
| `sequence-offset` | `0` | A whole number added to the run number of the calling workflow to give the `N` of a QA build. With the formula only: with `build-number`, `N` counts the QA builds of the version, this is not read, and `plan` warns when it is not 0. |
| `version-code-scheme` | `minor-blocks` | How a build gets its versionCode. `minor-blocks`, the default (empty is the same): [the formula](#version-and-versioncode), from the version and `N`. `build-number`: the next build number of the build's major, reserved by `plan`; `N` stays in the name, and counts the QA builds of the version from 1 ([Build numbers](#build-numbers)). Pass the same value to the release and the version bump. |
| `version-code-floor` | `''` | Optional, with `build-number`: the highest versionCode of the app that is out where the repository's releases do not show it. Every build of its major is numbered above it. A build of a lower major is refused while that major has no build, and passed over with a notice once it has ([Where a major starts](#where-a-major-starts)). With `minor-blocks` it is not read, and a warning says so. |
| `required-checks` | `pr-check / result` | Names of the checks that must have succeeded on the commit before its APK is published, one per line. Empty requires none. |
| `checks-timeout-minutes` | `60` | How long `checks` waits, after the build, for a required check that has not finished. A whole number, at most 100. |
| `build-timeout-minutes` | `60` | Timeout of the build job, on either kind of runner. Size it for a cold build, in the QA Gradle home as well: the first build on a host, a build that finds the home in use or discarded and the build on the GitHub-hosted runner are cold. |
| `gradle-home` | `warm` | The Gradle user home of the build on a self-hosted runner. `warm`: the [QA Gradle home](#the-warm-gradle-homes) of the repository, which only QA builds of the default branch and of `release/<major>.x` use, one at a time, and which is kept between them. `cold`: a home of the job, empty at its start and gone at its end. `reset`: the QA Gradle home, emptied first. Empty means `warm`, so a calling file can pass an input of its manual run; any other value fails in `plan`. The build on a GitHub-hosted runner and the build after a failed one are always cold. |
| `qa-gradle-home` | `''` | **Deprecated.** The name `gradle-home` had before `android-ci/v1.3.0`, with the same three values. It is still taken, so a calling file that passes it builds as it did: while it is not empty it is the value that counts, and `gradle-home` is not read. Empty, the default: not given. Pass `gradle-home` instead and take this one out. |
| `self-hosted-max-workers` | `32` | Gradle `--max-workers` on a self-hosted runner. Empty leaves Gradle's default. |
| `self-hosted-gradle-jvmargs` | `-Xmx16g -XX:MaxMetaspaceSize=1g -Dfile.encoding=UTF-8` | `org.gradle.jvmargs` on a self-hosted runner. Empty keeps the caller's `gradle.properties` value. |
| `self-hosted-kotlin-daemon-jvmargs` | `-Xmx6g` | `kotlin.daemon.jvmargs` on a self-hosted runner. Empty keeps the caller's value. |

### Outputs

`version-name` and `version-code`: what the APK was built with.

### Secrets and variables

As for the release ([Secrets and variables](#secrets-and-variables)): the calling job passes `secrets: inherit`, and the build job checks the four signing values and every name in `local-properties-secrets` and `required-secrets` before anything is checked out.

| name | required | used for |
|------|----------|----------|
| `KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, `KEY_PASSWORD` | yes | The signing key, the release's. |
| `RUNNER_READ_TOKEN` | no | `pick-runner`'s token. |
| `GIT_TOKEN` | no | Checkout of submodules, and `GITHUB_TOKEN` of the Gradle step. |
| `SENTRY_AUTH_TOKEN` | no | An environment variable of the Gradle step, only with `sentry-upload: true`. |
| `RELEASE_PUSH_TOKEN` | no | Moves the tag of the rolling pre-release instead of the job token, where the repository's rules keep the job token from moving it. Read by that one step. |

The runner drops a job output that contains the value of a secret, without failing the job that set it. The plan therefore passes on numbers, a commit id and a release tag only, and the other jobs put the names of a build together themselves: a key alias such as `release` does not empty the name of a maintenance line (`release/1.x`, `qa-release-1.x`). A job that still receives an empty value says so before it does anything else.

## android-sleepless.yml

Uploads an APK of the calling repository's GitHub Releases to Sleepless (GADS), the QA team's regression system: the rolling pre-release of a QA build (`qa-develop`), of a label build or of a version, a preview or a release, named by its tag. Sleepless installs the build on its devices, runs the regression and reports the result. The workflow ends with the upload, which [`sleepless-upload`](../sleepless-upload/) makes.

### Usage

```yaml
name: Sleepless

on:
  # 19:00 KST.
  schedule:
    - cron: '0 10 * * *'
  # The name: of the calling file of android-release.yml, exactly as it is
  # written there (Release Build in sleephub-android and heysleep-android-v2).
  # A preview is released by the same workflow.
  workflow_run:
    workflows: [Release Build]
    types: [completed]
  workflow_dispatch:
    inputs:
      tag:
        description: 'The release whose APK is uploaded: qa-develop-ble-test, qa-develop-2.1.0, v2.0.0, ...'
        required: true
        type: string
      asset:
        description: 'Optional: which APK of it, as a file name pattern (HeySleep_brand_*.apk). Empty: its only APK'
        required: false
        type: string

permissions:
  contents: write       # read the releases, and record each upload as a ref

jobs:
  sleepless:
    # A release run that did not succeed may have published nothing.
    if: ${{ github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success' }}
    uses: asleep-ai/actions/.github/workflows/android-sleepless.yml@android-ci/v1
    with:
      # The schedule uploads the rolling QA build, the end of a release run its
      # tag, and a manual run the tag it is given.
      tag: ${{ github.event_name == 'schedule' && 'qa-develop' || github.event_name == 'workflow_run' && github.event.workflow_run.head_branch || inputs.tag }}
      app: HeySleep
      # A release with one APK per brand, or a pre-release with a build per
      # app (asset-pattern of qa.yml), names the one to upload by default:
      # asset: ${{ inputs.asset || 'HeySleep_main_*.apk' }}
      asset: ${{ inputs.asset }}
    # By name: the workflow needs these two, and no other secret.
    secrets:
      GADS_CLIENT_SECRET: ${{ secrets.GADS_CLIENT_SECRET }}
      RUNNER_READ_TOKEN: ${{ secrets.RUNNER_READ_TOKEN }}
```

[`sleepless.yml.example`](./sleepless.yml.example) is a complete file.

**When a build goes up is the calling file's choice.** The example makes three, after [what Sleepless does](#sleepless) with what it gets:

| trigger | tag | what goes up |
|---------|-----|--------------|
| `schedule`, `0 10 * * *` (19:00 KST) | `qa-develop` | The rolling QA build of the source branch, once a day, and only when it is newer than the last upload. A day without a new build uploads nothing. |
| `workflow_run` of `Release Build`, when it succeeded | the tag of the release run | Every preview and every release, once it is published. |
| `workflow_dispatch` | `tag`, with `asset` | By hand: a label build (`qa-develop-ble-test`), a build of a version (`qa-develop-2.1.0`), the APK of another brand, or a build the other two did not upload. |

- **A label build, a build of a version and another brand's APK go up by hand only.** Each upload of a higher build stops the regression that runs, so what goes up by itself is what the QA team tests every day: the QA build of the day, and a preview or a release when there is one. A rolling pre-release that holds a build per app is no exception: the schedule's `asset` names the app that goes up by itself, and the other app goes up by hand.
- The schedule's tag is the rolling pre-release of the source branch, `qa-<source branch>`. The QA builds of a maintenance line (`qa-release-1.x`) take a job of their own with that tag, or a manual run. GitHub may start a scheduled run some minutes late.
- `workflows: [Release Build]` is the `name` of the calling file of `android-release.yml` in sleephub-android and heysleep-android-v2. **Write the `name:` of the calling repository's release workflow there exactly**: `workflow_run` matches workflows by that name, not by file name, and a name that matches none starts nothing, without an error. GitHub starts a `workflow_run` with the calling file of the default branch, and `github.event.workflow_run.head_branch` is the tag the release run was for. A release run that did not succeed is not followed. That includes a release whose build failed on the self-hosted runner and that the GitHub-hosted build then published: that run is red ([How a run is decided](#how-a-run-is-decided-1)). Upload such a release by hand.
- **`permissions` must grant `contents: write`**: the plan reads the release, its tag and the records of the uploads, and the upload job writes a record. GitHub refuses to start the run when the calling file grants less.
- **Pass the two secrets by name**, not with `secrets: inherit`. The workflow needs `GADS_CLIENT_SECRET` and `RUNNER_READ_TOKEN` and no other. With `inherit` every secret of the calling repository would reach it, and the runner drops a job output that contains the value of a secret it has: a key alias such as `release` would empty the name of `HeySleep_release_2.0.0.apk` between the two jobs.
- **The variables are not passed**: `GADS_URL`, `GADS_CLIENT_ID` and `GADS_TENANT` are organization variables, and a called workflow reads the variables of its caller. The calling repository has to be one the organization shares them with, and the secret `GADS_CLIENT_SECRET` as well.
- **No `concurrency` group.** Two runs that upload builds of one package at the same moment both upload, and Sleepless keeps the higher one; the second record of the same versionCode is a notice. A group would keep one waiting run and cancel the one before it, which could be a release.
- **The checks of a run are on the commit it started for**, the head of the default branch for a schedule and a `workflow_run`: `sleepless / plan` and `sleepless / upload` in the example. No check of a build or a release is among them, and nothing requires them, so an upload that fails changes no `pr-check / result`, no `qa / built` and no release. Do not make them required checks.

### Jobs

```
plan ─▶ upload
```

| job | runs on | what it does |
|-----|---------|--------------|
| `plan` | GitHub-hosted | Checks the inputs and that the settings are there, finds the APK of the release, downloads it, reads its package, versionName and versionCode with `aapt2`, compares the versionCode with the uploads of the package, and asks [`pick-runner`](../pick-runner/) whether a runner with `runner-labels` is online. |
| `upload` | `runner-labels`, and nothing else | Only when the plan says so. Downloads the APK again and checks that it has the bytes the plan read, compares again, uploads it with [`sleepless-upload`](../sleepless-upload/) and records the upload. |

- **The APK is read, not its name.** The package and the versionCode are what Sleepless reads from the file, so the plan reads them from the file too, with the highest `aapt2` of the runner's Android SDK, and they decide. The description in the dashboard is `<app> <versionName> (<versionCode>) · <tag> <commit>`, as the medical apps' is: `HeySleep 2.0.1-qa.57 (200000123) · qa-develop 3ff9b1a`.
- The plan downloads the APK on a GitHub-hosted runner, where that is fast and costs the office network nothing, so a day without a new build ends there and takes no self-hosted runner.
- The upload job checks nothing out and runs no code of the calling repository. The secret is in the environment of its upload step and of no other step; the job token, with `contents: write`, reaches the steps that download, compare and record. It deletes the APK at its end, however it ends. The job shares its host with the builds that run there ([Self-hosted runners](#self-hosted-runners)).
- The job token is not sent where GitHub redirects the download of an asset.

### Which builds are uploaded

**An APK goes up when its versionCode is above every versionCode uploaded before for its package**, the applicationId of the APK.

- Each upload is recorded as the ref `refs/sleepless/<package>/<versionCode>`, created through the API once Sleepless answered the upload with 2xx. It names a tag object on the tagged commit whose message says what was uploaded, from which release and by which run. GitHub creates a ref only when it does not exist, as for [the build numbers](#reserving-a-number).
- **An APK whose versionCode is recorded is not uploaded again** (`Uploaded already`), **and one below the highest record is not uploaded either** (`Not newer than the last upload`): Sleepless switches neither to the build it has nor to a lower one. Both are notices, and the run is green.
- The plan compares, and the upload job compares again right before the upload, for a run that uploaded in between.
- **The records are per package.** Another brand with an applicationId of its own is another app in Sleepless, and its uploads are counted apart. Two brands that share one applicationId are one app there, and here.
- **With the formula, the QA builds after a release are below it** ([Version and versionCode](#version-and-versioncode)): after `2.0.0` (`200050000`), `2.0.1-qa.N` is `200000000 + N`, and none of them goes up until the next minor version. With [build numbers](#build-numbers) every build is above the one before it. Switch the calling files to them before the first upload.
- An upload is recorded only when it succeeded, so the next run tries a failed one again. When the upload succeeded and the record could not be written, the job fails, and the next run uploads the build once more, which Sleepless takes for the build it has.
- `git ls-remote origin 'refs/sleepless/*'` lists the records. To upload a recorded build again, because Sleepless does not have it after all (it took the upload before the product was registered there, say), delete its ref: `git push origin --delete refs/sleepless/<package>/<versionCode>`. A record of a higher versionCode still holds back every lower one.
- Branch and tag rulesets do not cover `refs/sleepless/*`; a push ruleset that does refuses the record, and the job says so.

**Which APK** of the release:

- `asset` empty: the release has to hold exactly one APK. With several (one per brand), the plan fails and lists them.
- `asset` set: a file name pattern (`*`, `?`, `[…]`, compared case by case) that exactly one APK of the release matches.
- A rolling pre-release with a build per app (`asset-pattern` of `android-qa.yml`, [Several apps in one pre-release](#several-apps-in-one-pre-release)) holds one APK of each app, so `asset` names the app, as for a release with an APK per brand. The versionCode and the commit of the APK are those of the line of the tag whose pattern matches its name, not those of the build published last. An APK that no line names (one from before the calling file passed the pattern) is uploaded with the tag's commit and no versionCode to compare.
- An APK that the publish job of `android-qa.yml` uploaded next to the one of the same name, `<name>.run-<run id>-<attempt>.apk`, is not chosen: it is the next build, for the moment before it takes the name ([The rolling pre-release](#the-rolling-pre-release)). Neither is an APK that is still going up.
- Its name holds letters, digits and `. _ -` only, as the names of the workflows' APKs do.

**A rolling pre-release can be replaced while a run reads it.** The publish job of `android-qa.yml` moves the tag to the new build first, uploads the new APK next to the old one, and deletes the old one last, so for a while the release holds both. Its tag names the new build all along, `<version name> (<versionCode>)`, and so:

- **Of several APKs, the one whose name holds the version the tag names is the one**: its versionCode or its version name as a part between `_` and `-`, as in `<App>_<kind>_<versionName>_<versionCode>.apk`. The others are of the build before and are not looked at; nothing is downloaded to tell them apart. This holds with `asset` as without it.
- **When the names do not tell** (a build that names every APK alike, or names without the version), the release is read again every 15 seconds while it is in between: while an APK is still going up, while a copy waits to take the name of the old one, or while there are several. After two minutes, longer than a replacing takes, the choice is made as for any release, and several APKs are the error they always are.
- **Several APKs of the one build are an error at once**, as are several APKs of a release or a preview tag, whose tag names no build: no replacing ends that.
- The versionCode of the APK that was read has to be the one the tag names; otherwise the warning `The pre-release is being replaced`. An APK that was deleted before it was downloaded gives the warning `The APK is gone`. Neither uploads anything, and the run is green: start it again once the new build is published.

### Sleepless

What the QA team said of Sleepless (2026-11-18):

- It looks for new builds every 30 seconds.
- When a higher version or build of the same app arrives while a regression runs, it stops that regression and starts again with the new build. The report of the build that was stopped is not sent.
- An Android regression takes about 3 hours 40 minutes.
- It does not switch to the same version and build, nor to a lower one.

**Uploads have to be about four hours apart for a result report.** So the rolling QA build goes up once a day, at 19:00 KST, and its regression is done before the next working day. A preview or a release goes up when it is published, and stops the regression of the day's QA build when it comes within those hours, because it is the build that matters then. Builds by hand are for when the team means to replace what runs.

- The product (SleepHub, HeySleep) has to be registered in Sleepless by the QA team.
- Sleepless's size limit for a file is not known yet; HeySleep's QA APK is about 360 MB. An upload refused for its size fails with HTTP 413, and says so.

### The runner of the upload

- **`GADS_URL` is in the office network**, which no GitHub-hosted runner reaches. The upload job runs on `runner-labels`, by default `["self-hosted","threadripper"]`, and the plan refuses labels without `self-hosted`. **There is no GitHub-hosted fallback.**
- The plan asks [`pick-runner`](../pick-runner/), on a GitHub-hosted runner, whether a runner with those labels is online, before the job is queued. **When none is, the upload is skipped with the warning `Sleepless upload skipped`, and the run does not fail.** The next run uploads the build, or the run is started again once a runner is back. pick-runner's own warning says the run uses its fallback; nothing does.
- Without `RUNNER_READ_TOKEN`, or when GitHub cannot be asked, pick-runner keeps the labels with a warning, as it does everywhere. The job then waits for one of those runners, and GitHub cancels a job that has waited 24 hours.
- The job takes the runner for some minutes: the download from GitHub, the upload and the record. Its timeout is 60 minutes, which two attempts of the longest `upload-max-time` fit in.

### When an upload fails

**An upload that fails fails the run.** The upload job is red, with the error of [`sleepless-upload`](../sleepless-upload/#what-fails-the-step), nothing is recorded, and the next run tries again.

- Why a failure and not a warning: an upload that did not happen is a regression that does not run, which the medical apps decided not to let pass quietly (asleep-ai/medical-apps#58). GitHub tells whoever last changed the schedule of a calling file that its scheduled run failed; a warning on a green run is seen by nobody.
- It is a failure of this run only. The run is no part of any check of a build or a release, as above.
- What is not a failure: no runner online and an APK that was replaced are warnings, an APK that is not newer a notice. Nothing is uploaded, and the run is green.
- The plan fails before anything is uploaded when an input cannot be (a tag that is no tag name, an `app` of several lines, labels without `self-hosted`, an `upload-max-time` outside 60 to 1500), a setting is empty, the tag, its release or its APK is not there, the release holds several APKs and `asset` names none, or `aapt2` cannot read the APK.
- An upload attempt has `upload-max-time` seconds, 900 by default. The medical apps' 300 seconds are enough for a 360 MB APK only from about 10 Mbit/s up; 900 seconds hold down to about 3 Mbit/s ([Time and attempts](../sleepless-upload/#time-and-attempts)).

### Inputs

| name | default | description |
|------|---------|-------------|
| `tag` | required | The tag of the GitHub Release whose APK is uploaded: `qa-develop`, `qa-develop-ble-test`, `qa-develop-2.1.0`, `v2.1.0-preview.1`, `v2.0.0`. |
| `app` | required | The name of the app in the dashboard's description, one line of at most 60 characters. |
| `asset` | `''` | Which APK of the release, as a file name pattern that exactly one APK matches (`HeySleep_brand_*.apk`). Empty: the release has to hold one APK. |
| `runner-labels` | `["self-hosted","threadripper"]` | The `runs-on` labels of the upload job, as a JSON array that holds `self-hosted`: runners in the office network. |
| `upload-max-time` | `900` | Seconds one upload attempt may take, from 60 to 1500. |

### Outputs

`uploaded` (`true` when this run uploaded the APK, else `false`) and `version-code`, the versionCode read from the APK.

### Secrets and variables

| name | kind | used for |
|------|------|----------|
| `GADS_URL` | organization variable | The address of Sleepless, in the office network. |
| `GADS_CLIENT_ID` | organization variable | Sleepless's CI client. |
| `GADS_TENANT` | organization variable | The tenant of the token request. |
| `GADS_CLIENT_SECRET` | organization secret, passed by name | The secret of the CI client. Given to the upload step alone. |
| `RUNNER_READ_TOKEN` | secret, passed by name, optional | `pick-runner`'s token. Without it the labels are used unchecked. |

The plan checks that the four `GADS_*` values are set, without reading them, and fails before it downloads anything when one is not, naming every one that is empty.

## The warm Gradle homes

On a self-hosted runner, a build of `android-release.yml` or of `android-qa.yml` keeps its Gradle user home between builds, in a directory of the runner's user. Each calling repository has two such homes, and the kind of the build says which one it gets:

| home | directory on the host | used by | the workflow |
|------|-----------------------|---------|--------------|
| the QA Gradle home | `~/android-qa-gradle/<owner>/<repo>/home` | QA builds and label builds | [`android-qa.yml`](#android-qayml) |
| the release Gradle home | `~/android-release-gradle/<owner>/<repo>/home` | releases and previews | [`android-release.yml`](#android-releaseyml) |

- **Both are on by default**: `gradle-home: warm`, in both workflows. `gradle-home: cold` in a calling file gives each build an empty home of its own instead, in the job's temp directory, on a self-hosted runner as on any other. Nothing has to be created on the host.
- **They are two directories and share nothing.** A release is never given the QA Gradle home, and a QA build never the release Gradle home: what the QA builds of every push leave in theirs is not what a release is built with, and neither kind waits for the other.
- **The rules are the same for both.** The build job has one step that chooses the home and one that tidies it, and the kind of the build only says which directory they mean. What follows holds for each home on its own, and says so where the two differ.

[What to look at in the first runs](#what-to-look-at-in-the-first-runs) lists what the tests cannot see.

**What it saves, and what it does not.**

- Kept between builds: what Gradle downloads (the Gradle distribution, the dependencies), what it derives from the downloads (transformed and dexed dependencies, the plugins' class path), and the compiled build scripts.
- Not kept, in either home: the work folder is emptied before and after the build, Gradle runs with `--no-daemon --no-build-cache`, and `setup-gradle` with the Actions cache off. **Every task of the project runs in every build**, and no task output is read from a cache or written to one.
- So a build in a filled home is faster than a cold build by the downloads and by the work on the dependencies. It stays slower than the release build of the pull request check, which keeps its work folder and a build cache.
- Measured in one calling repository in November 2026: `Run Gradle` took 851 seconds in the cold build of a preview, and 180 to 220 seconds in QA builds in a filled QA Gradle home. **A release in a filled release Gradle home has not been measured.**

**Who uses it.** The build job decides, from the run alone. All of these have to hold, and every other build is cold whatever it asks for:

| | the QA Gradle home | the release Gradle home |
|---|---|---|
| the calling file | `gradle-home` is `warm`, the default, or `reset` for one run. | The same. |
| the kind of build | A QA or label build. | A release or a preview. |
| the runner | Self-hosted. A GitHub-hosted runner keeps nothing between jobs. | The same. |
| the event | `push` or `workflow_dispatch`, as the run names it (`github.event_name`). Never a pull request. | The same: a tag that was pushed, or a run that was started for a tag, which is how the version bump starts a release. |
| the ref | The default branch of the calling repository or `release/<major>.x`: the ref of the run (`github.ref`) against the default branch the run names (`github.event.repository.default_branch`). | A tag `vX.Y.Z` or `vX.Y.0-preview.N`: the ref of the run. |
| the home | Free: one build at a time has it. | The same. |

- **No input says which branch or tag counts.** `source-branch` and `tag` are written in the calling file: a branch that named itself there, or a run on any branch that named a tag, would get a home that the builds of merged code read. The build job is handed neither.
- **So the source branch has to be the default branch** for its QA builds to use the QA Gradle home. A repository whose `source-branch` is another branch gets cold QA builds of that branch; its `release/<major>.x` builds use the home.
- **And a release has to be the run of its tag.** The run the version bump starts is one, a tag push is one, and so is `gh workflow run release.yml --ref vX.Y.Z`. A run that was started on a branch and names the tag in the `tag` input is built cold.
- A build that was meant for a home and is refused it for its event or its ref carries the warning `QA Gradle home not used` or `Release Gradle home not used`, with the reason.
- The build after a failed one ([How a run is decided](#how-a-run-is-decided-1)) is cold, on whatever runner `fallback-runs-on` names.
- The pull request check uses neither directory. Its jobs use the Gradle user home of the runner's user (`~/.gradle`), and no workflow file but the build job's names these two.

**One build at a time.**

- The file `in-use` next to a home names the build that has it. A build that starts while another build of its kind has the home is built cold and carries the notice `QA Gradle home in use` or `Release Gradle home in use`. A QA build and a release do not keep each other out: each home has a file of its own.
- So no build reads what another is writing, and nothing is deleted or discarded under a build that runs. The price: of two builds of one kind that overlap on one host, the second saves nothing.
- A build gives the home back in its last steps. **A job that died, or that its runner stopped, does not**: none of its steps run any more, the ones that run "always" included. (Seen on 2026-11-14: a Gradle step ended with `The operation was canceled` after 46 seconds and every step after it was skipped.) So the file also names the run, the attempt and the runner of its build, and **a QA build that finds the home taken asks GitHub whether that job is over**: the jobs of that run attempt, and whether every one of them that ran on that runner is completed. If so, it takes the home over at once. That the run itself goes on, with its build on the GitHub-hosted runner, does not keep the home taken.
- The question needs `actions: read`, which `android-qa.yml` gives its first build and its example file grants. **A release cannot ask.** The files that call `android-release.yml` grant no `actions`, and the workflow asks for none: a called workflow that asks for more than its caller grants does not start, and that would be the release of every tag whose commit holds a `release.yml` of today. A release that finds the release Gradle home taken logs `GitHub did not say whether the job is over`, which is expected there, and goes by the time in the file.
- Without an answer that says the job is over (a job that still runs, a request that failed, a token that may not ask), the home stays taken until the time written in the file: `build-timeout-minutes` and ten minutes after the build took it. The notice names the run that has the home and that time. For the release Gradle home that is the whole rule: after a release job that died, a release that starts within that time is cold, and a later one takes the home over.
- **After a Gradle run that was cancelled, the home stays taken until the job is over.** The run of a later commit cancels a QA build ([When pushes follow one another](#when-pushes-follow-one-another)), a person cancels a build, or the job hits its timeout: the runner stops the Gradle step, and ends the processes Gradle started only when the job ends. A build that got the home in between would share it with them. So that job discards the home and keeps the file, with two minutes left in it instead of the rest of its timeout; the next build takes the home over when GitHub says that the job is over, or after the two minutes.
- One home of each kind for each repository. Repositories differ in who can merge, and the builds of one do not write what the signed builds of another read. `<owner>` and `<repo>` are two directories, so no two names meet.
- One home of each kind for all lines of a repository. The default branch and `release/<major>.x` have the same reviewers, the same key and mostly the same dependencies, and a maintenance branch is built too rarely to keep a home of its own filled. A release of `1.x` and a preview of `2.0.0` use the same release Gradle home.
- One home of each kind for every runner of a host that runs as the same user, at the same path for each of them.

**Who can write to it: builds of merged code.** This is why a build that signs may read it.

- A build that signs does not read the Gradle user home the pull request builds share: what one of those builds leaves there, a dependency cache entry or an init script, would end up in a signed APK. That rule stands. The two homes are other directories, and through these workflows only the builds of the table write to them:
  - to the QA Gradle home, the builds of the head of the default branch and of `release/<major>.x`, **which are signed with the release key anyway**. Code reaches those branches by a merge;
  - to the release Gradle home, the builds of release and preview tags. `android-release.yml` builds a tag only when its commit is on one of those branches and passed its checks ([The tag](#the-tag-1)), so what its builds leave there comes from merged code that was released.
- What is in a home is therefore what such builds put there: the dependencies their build files name, and whatever their build scripts and plugins did while they ran.
- "Merged" is as strong as the rules of those branches, and "released" as the rules for `v*` tags ([Who can release](#who-can-release)). Someone who can push to the default branch without a review, or create `release/9.x`, gets a QA build signed in any case; with the home, that build can also leave something for the QA builds after it. Someone who can push a tag `v9.9.9` on a commit with a changed calling file gets the same for the releases after it: the run of a tag of that form may be given the release Gradle home, whatever its calling file passes.
- **Neither home is an isolation from the host.** The directories belong to the runner's user, and every job on the host runs as that user. A pull request build that sets out to write into one can, just as it can change the JDK in the tool cache, the Android SDK or `~/.gitconfig`, which every build on the host reads ([The build](#the-build)). That held for a release while it was built cold; the homes add two more places of that kind, and no new kind. What they rule out is that a pull request build reaches a signed build through what Gradle does with its own home. A repository that cannot accept the rest gives the builds that sign runners of their own (another user or another host, with labels of their own), or leaves `runner-labels` empty.
- **What a build leaves in the caches stays until the home is discarded**: a dependency that was published again under the same version, a jar a plugin wrote there. A cold build would have met it once. A snapshot or a dynamic version (`1.+`) is looked up again only when Gradle's own time for it is up, a day by default, so a build in a home may carry an older one than a cold build would.
- **A release is no longer the cold build of its commit.** Before `android-ci/v1.3.0` every release downloaded everything, which also showed that every dependency could still be downloaded. A release in a filled home is built with what the releases before it left there, and `qa / built` says that the commit builds with what the QA Gradle home holds. The builds that download everything are the cold ones (`gradle-home: cold`, a GitHub-hosted runner), the first one on a host, and the one after a home was discarded.
- **Neither home feeds the other.** What QA builds leave in theirs does not reach a release, and a release fills its own home: the first release on a host is as slow as a cold build, whatever the QA Gradle home holds.
- Private packages that were downloaded with `GIT_TOKEN` stay in the homes, where every job on the host can read them. The pull request builds leave the same packages in `~/.gradle`.

**What is in it: caches, and nothing else.**

- Kept: `caches`, `wrapper` and `jdks`. Deleted, before every build and after it:
  - everything else at the top of the home: `init.gradle`, `init.d/`, `gradle.properties`, `daemon/` with its logs and heap dumps, the data and keys of build scan plugins, a file a plugin left;
  - the local build cache, `caches/build-cache-*`, which no build that signs reads or writes;
  - what a Gradle distribution reads as configuration: `init.d/` and `gradle.properties` in each directory under `wrapper/dists`.
- **Whatever the home held, a build starts with no init script and no `gradle.properties` in it.** The deleting does not depend on what is found and spares no file name. `setup-gradle` writes its own init scripts in the step after it, for each build, and no code of the repository runs between that step and Gradle.
- Finding anything to delete before a build is the warning `QA Gradle home held more than its caches` or `Release Gradle home held more than its caches`, with the names: the build before left nothing there.
- A symbolic link is how another Gradle user home would get back in, and one is not followed: in place of the home, up to two levels inside it (`caches`, `wrapper/dists`, `jdks/<name>`), up to two levels below `caches` (`caches/modules-2/files-2.1`, the downloads) and up to three below `wrapper/dists` (`wrapper/dists/<name>/<hash>/<gradle>`, a distribution). That is every directory the deleting above walks through, so it never deletes in another home, and the places where a whole cache or a distribution would be linked. The build then starts with an empty home and a warning. A link further down, to a single jar, is not looked for.
- **This guards against accidents. It is no defence against a build that means harm.** The jars in `caches` (plugins, dependencies and what Gradle made of them) and the distributions in `wrapper` are code that the next build runs with the keystore at hand, and nothing checks them. The control is who can write to the home, above.

**No secret is kept in it.**

- The keystore and the prepared values are in the job's temp directory, and `local.properties` is in the work folder. All three are deleted at the end of the job, and the work folder is emptied.
- The steps of the workflow write nothing of the run into the home: the memory settings go to Gradle on the command line, not into a `gradle.properties`.
- No task output is cached, so no compiled class or resource that holds a value of `local.properties` gets there. A configuration cache, where the build uses one, is in the work folder.
- The logs of the build's daemon hold the output of the build as Gradle printed it, and the runner masks secrets in its own log only; a heap dump holds whatever the build had in memory. Both are outside the caches and go with everything else there.
- What this does not see: a build whose own code writes a secret into a file under `caches`, `wrapper` or `jdks`. In a cold home such a file went with the job; in these homes it would stay for the builds after it. The Gradle step of a release has `SENTRY_AUTH_TOKEN` in its environment, which a QA build has only with `sentry-upload: true`, so the release Gradle home is where to look for that once ([What to look at in the first runs](#what-to-look-at-in-the-first-runs)).

**When a build fails, and when the home is damaged.**

- **The verdict is the same in a home as out of it.** A failure of the code is `code` and is not built again. An infrastructure failure is built again on the GitHub-hosted runner, cold ([How a run is decided](#how-a-run-is-decided-1)).
- **A home that a failed Gradle run used is not used again.** At the end of that job it is moved away and deleted, with the notice `QA Gradle home discarded` or `Release Gradle home discarded`, and the next build of that kind on the host starts with an empty one, as slow as a cold build, and fills it. The same after a Gradle run that was cancelled or hit the timeout, where the home also stays taken until the job is over (above). A failure of another step (the APK check, the signatures, the upload) leaves the home alone, and so does a run that is cancelled before Gradle starts.
- **So every QA build that a later push cancels while Gradle runs costs the QA Gradle home once.** Whether a home that a cancelled Gradle run used could be kept has not been tried: a run that is stopped can leave an entry half written, and nothing here can tell. No push cancels a release; one that a person cancels while Gradle runs costs the release Gradle home the same way.
- The job cannot tell a failure of the code from a failure of the home, so a failure of the code costs the home as well: one slow build after it. A manual run that fails on its own inputs (a `gradle-args` that Gradle does not take) costs the same.
- **A damaged home can fail one build in a way that reads like an error in the code.** That run ends red, with nothing built on the GitHub-hosted runner. Its home is gone, so **Re-run failed jobs** builds from an empty one: a failure that comes back is the code's.
- **A release that fails for what may be its home is run once more with `gradle-home: cold`**: started again for its tag, by hand, with the `cold` input of the calling file ([The build](#the-build)). A cold build uses neither home, so what it ends with is the code's and the runner's doing alone, and the release is published from it. A QA build needs no such rule: the next push builds again.
- **A home that no build finished in is discarded.** The file `intact` next to the home says that the last build in it finished and left it tidy; a build takes the file away before it uses the home and puts it back at its end. A job that died or was stopped leaves a home without it, and the build that takes the home over starts with an empty one, with the warning `QA Gradle home discarded` or `Release Gradle home discarded`.
- A home that cannot be tidied is discarded as well. One that cannot even be moved away stays taken, so that no build uses it as it is; the warning names the directory to delete on the host.
- **By hand**: `gradle-home: reset` empties the home before one build. It is a value for one run, not for the calling file, where every build would start with an empty home. A calling file can pass it from an input of its manual run:

  ```yaml
  on:
    workflow_dispatch:
      inputs:
        gradle-home:
          description: 'warm, cold (an empty Gradle user home for this build) or reset (the Gradle home that is kept on the host, emptied first)'
          type: choice
          options: [warm, cold, reset]
          default: warm

  jobs:
    qa:
      with:
        # Empty on a push.
        gradle-home: ${{ inputs.gradle-home || 'warm' }}
  ```

  A calling file that needs warm and cold only takes a boolean input instead, as [`release.yml.example`](./release.yml.example) does. `reset` empties the home on the host the job lands on (with several hosts, each has its own), and not while another build has it: the notice then says so. On the host itself, delete `~/android-qa-gradle/<owner>/<repo>` or `~/android-release-gradle/<owner>/<repo>` while no build of that kind runs.

Gradle itself removes from a home what no build has used for some time, by default 30 days for what it downloaded. Releases can be further apart than that. Gradle cleans up at the end of a build, after the build has used what it needs, so a release a month after the one before it is expected to find its dependencies there; that has not been seen. How large the two homes of a calling repository get has not been measured either.

### What to look at in the first runs

The tests run the shell of the two steps against a stand-in for the home directory of the runner's user and for GitHub's list of jobs, for both homes. **No test runs Gradle.** What is assumed, not seen:

- the time a filled release Gradle home saves. For the QA Gradle home, which calling repositories could turn on since `android-ci/v1.2.1`, there are the figures above;
- that Gradle runs from a distribution whose `init.d/` was deleted, and that `setup-gradle` writes its init scripts with the Actions cache off;
- that the last steps of a job run after a timeout or a cancelled run;
- that the token of the first QA build may read the jobs of a run (`actions: read`, which the build workflow takes from the job that calls it), and that GitHub lists the job of a build under the name the runner has on the host (`runner_name` against `RUNNER_NAME`);
- that the run the version bump starts for a tag has that tag as its ref (`github.ref` is `refs/tags/vX.Y.Z`) and `workflow_dispatch` as its event, which is what gives a release its home;
- that a release, whose token may not read the runs, gets an error for its question and takes it for no answer, as the tests have it;
- what the plugins of a release build leave under `caches`: the upload to Sentry runs with `SENTRY_AUTH_TOKEN` in the environment, in a home that is kept now.

**The move of the tag `android-ci/v1` turns both homes on**, in every calling repository whose calling files do not say `gradle-home: cold` ([Changes within `android-ci/v1`](#changes-within-android-civ1)). To look at one repository first, pin its `qa.yml` and `release.yml` to the commit of this version before the tag moves, and leave the others on `android-ci/v1` until it has been looked at. Passing `gradle-home: cold` is no way to hold the others back: the version before this one has no such input, so a calling file that passes it before the tag moves does not start, and after the move the homes are already on. For QA alone, `qa-gradle-home: cold` works in both versions.

| run | what to look at |
|-----|-----------------|
| the first release or preview | The step `Choose the Gradle user home` says `The release home is new`, without a warning, and `Run Gradle` takes as long as it did before. **A warning `Release Gradle home not used` names the reason**: a ref that is not the tag, most likely, in a run that was not started for the tag. |
| the release or preview after it | `The release home exists`, without a warning. **Compare the time of `Run Gradle`** with the first: that difference is what the home is for. The job summary of `setup-gradle` is there in both, and the build uploaded to Sentry what it did before. |
| a release started by hand with `cold` | `Gradle user home: … (cold: gradle-home is cold)`, and on the host `~/android-release-gradle/<owner>/<repo>` is as the release before left it. |
| two QA builds, one after the other | The step `Choose the Gradle user home` says `The QA home is new` in the first and `The QA home exists` in the second, without a warning, and the second is the faster one. |
| two merges in a row | The run of the second cancels the run of the first ([When pushes follow one another](#when-pushes-follow-one-another)). The cancelled build job carries the notice `QA Gradle home discarded`, with "stays this build's until the job is over". The second build either says `Taking the QA home over from the build of run …` after a line `GitHub says the job is over`, and `The QA home is new`; or it started before the first job had ended, carries the notice `QA Gradle home in use` and is built cold. **In a QA build, a line `GitHub did not say whether the job is over … HTTP 403` means the token may not ask**: look at the permissions of the job in its `Set up job` step. |
| two QA builds that overlap without a push between them (a manual run during the build of a push) | The second carries the notice `QA Gradle home in use`, with the run that has the home and until when, and is built cold. Both pass. |
| one QA build that fails in Gradle (a manual run with a `gradle-args` that names no task) | The run ends with the verdict `code` and without a build on the GitHub-hosted runner. The build job carries the notice `QA Gradle home discarded`, and the QA build after it says `The QA home is new`. |
| on the host, after a build of each kind | `ls -la ~/android-qa-gradle/<owner>/<repo>` and `ls -la ~/android-release-gradle/<owner>/<repo>` show `home` and `intact`, and `home` holds `caches` and `wrapper` (and `jdks`, when Gradle downloaded a toolchain), nothing else. After the first release, search its home for the first characters of the Sentry token (`grep -rIl 'sntrys_' ~/android-release-gradle/<owner>/<repo>/home` for a token of the current organization format): no file is found. |

- A home that is `new` in every build means that the home directory of the runner's user does not outlive the job (a runner in a container): nothing is saved, and nothing says so but this line.
- When the second build is not clearly faster, pass `gradle-home: cold`. What a home costs (a directory on the host that outlives the builds, and the rules above) is only worth a build that is shorter.

## Branches, tags and releases

The workflows share one picture of the calling repository:

| ref | role |
|-----|------|
| the default branch (`source-branch`) | The line of the current major version. Pull requests are merged here, and its releases are cut here. |
| `release/<major>.x` | The line of an older major that is still maintained ([Release lines](#release-lines)). |
| tags `vX.Y.Z` | The releases. A tag is created by the version bump and never moved. |
| tags `vX.Y.0-preview.N` | The previews of a new minor or major version that is not released yet ([Previews](#previews)). Created by the version bump and never moved. |
| tags `qa-<line>`, `qa-<line>-<label>`, `qa-<line>-<version>` | The newest QA build of a line, the newest label build of a label, and the newest QA build of a version that was given ([The rolling pre-release](#the-rolling-pre-release)). Annotated tags that name the build they hold, moved by every build. |
| GitHub Releases | The published APKs and notes of each tag: releases, and pre-releases for previews, QA builds and label builds. |

- **A release is its tag and its GitHub Release, and nothing else records it.** The newest release is the one GitHub marks **Latest**, the highest `vX.Y.Z` tag that has a release; the last release of an older line is the highest such tag of that major. Previews, QA builds and label builds are pre-releases, which GitHub never marks as the latest.
- **Code moves one way: source branch → QA build → preview → release.** Every push to a release branch is a QA build for the team. A commit that should be seen outside the team before a new minor or major version is released is tagged as a preview. The release is cut when the version is done. All three are signed with the same key and numbered so that each installs over the one before it ([Version and versionCode](#version-and-versioncode)).
- **A label build is the side step**: a named test build of a release branch, numbered right after the last release, for the device that runs that release. The next patch release installs over it. It is a name for a build, not a variant of the app: what only one customer gets is a flag or a flavor in the source branch.
- **No branch follows the releases.** The workflows write no branch. A `main` branch that an earlier flow moved or merged into with every release is frozen: nothing here reads it or writes it. Block pushes to it with a ruleset, so that it cannot drift into a second, unchecked history. That is a setting of the repository, which a person makes; the workflows cannot. Take the branch out of the pull request check's triggers as well.
- **A hotfix starts from a tag or from a maintenance branch.** For the current major, branch from the released tag (`git switch -c fix/crash v2.0.1`) and merge the fix into the default branch through a pull request; the release of that pull request contains everything the default branch had before it. For an older major, branch from `release/<major>.x` and merge the pull request there.
- **No branch is named `release`.** Git cannot keep a branch `release` next to the maintenance branches `release/<major>.x`: a ref cannot be both a name and the directory of other names.
- A repository whose earlier releases were merge commits on `main` that the default branch never received merges `main` into the default branch once, with a merge commit and not a squash. Until then the default branch does not contain the last release tag, and the version bump refuses. That merge commit is itself not released when it was made before the calling `release.yml` was merged: the plan refuses a commit whose release workflow is still the earlier one ([Starting the release](#starting-the-release)).

### Who can release

**Everyone with write access to the repository can release, alone.** That is the whole answer for a repository without the rulesets below, and it is how GitHub works, not an option of these workflows:

- **Starting the version bump.** Write access is what `workflow_dispatch` asks for. One person starts the dry run, reads the plan and starts the release with `confirm`; no second person is involved ([Dry run and confirmation](#dry-run-and-confirmation)). Required reviewers on an environment would add one, and a private repository on the Team plan cannot have them.
- **Pushing a tag by hand.** Everyone with write access can push a tag `vX.Y.Z` or `vX.Y.0-preview.N`, or start the release workflow for one, without the version bump.
- **Starting a QA build or a label build.** Every push to a release branch makes a QA build, and everyone with write access can start one by hand on those branches, with a label or with the next minor or major version. The workflow builds no other ref and no other version, which is a rule of its own file like the checks below: a branch that changes its calling file is not held by it.
- **Writing what later builds read.** A build on a self-hosted runner keeps its Gradle user home for the builds of its kind after it ([The warm Gradle homes](#the-warm-gradle-homes)). Through the workflows, only builds of the default branch and of `release/<major>.x` write to the QA Gradle home, and only builds of release and preview tags to the release Gradle home; which run is one of those is read from the run, not from the calling file. Whoever can get code onto those branches without a review, or push a tag `vX.Y.Z` on a commit of their choice, can leave something there: the jars a home keeps are code the next build of that kind runs, and nothing checks them. So can any job on the same host that sets out to, a pull request build included: the homes are directories of the runner's user, not a boundary. A build with `gradle-home: cold` reads neither.
- **Reading the signing key.** With the signing secrets among the repository's or the organization's secrets, every workflow on every branch can read them. With a `release` environment that holds them, the rule for branches and tags keeps the key from pull request runs and from every other branch, but it goes by ref names: someone with write access can change a workflow on a branch, tag that commit `v0.0.1-x` or push it as `release/x`, and the run of that ref may name the environment and read the key.

What the workflows do enforce, for the version bump and for a hand-pushed tag alike, is **what** is released, not who releases it:

- the commit is in the first-parent history of the source branch or of its maintenance branch, so it went through whatever the repository requires of a merge there (a reviewed pull request, when the branch is protected so);
- `required-checks` succeeded on that very commit: by default the pull request check and the QA build of its push;
- the version is the next one of its line, and the APKs carry it.

The version bump adds the dry-run default and `confirm`. They catch a mistake; they do not stop a person who means to release.

Rulesets narrow the "who", and without them write access to the repository is the right to release and to use the signing key:

- Require pull requests, with a review, on the default branch and on `release/**` branches, so that code and workflow files change only through review. The rules above lean on this one.
- Restrict who may create, update and delete tags matching `v*`.
- Restrict who may create `release/**` branches.
- A rule on `v*` tags also refuses the version bump's own tag push, unless the actor behind its token is let through. Give the workflow a token of an actor on the rule's bypass list, such as a GitHub App, as `RELEASE_PUSH_TOKEN`, and set `release-workflow: ''`, because a tag pushed with that token starts the release through its tag trigger.

These are settings of the calling repository. The workflows can neither make them nor see whether they are made.

## Version and versionCode

Four kinds of build, and how each is named:

| build | version name | made by |
|-------|--------------|---------|
| QA build | `X.Y.Z-qa.N` | every push to a release branch, or a manual run |
| label build | `X.Y.Z-<label>.k` | a manual QA run with `label` |
| preview | `X.Y.0-preview.N` | the version bump with `prerelease: preview`, for a new minor or major version |
| release | `X.Y.Z` | the version bump |

The version of a release or a preview is its tag, and the version of a QA or label build is computed for the commit ([The version of a QA build](#the-version-of-a-qa-build), [Label builds](#label-builds)). The workflows pass it to Gradle as `-PciVersionName` and `-PciVersionCode`, with the kind as `-PciBuildKind` (`qa`, `label`, `preview` or `release`), and the calling repository's build uses the first two as they are. The kind is there for a build that names its APK after it; a build that does not read the property is not affected. A build without the properties is a local build, and what version it shows is the calling repository's choice.

The versionCode is computed in one place, [`release-version/version_code.py`](../release-version/version_code.py). A code is `X × 100000000 + Y × 100000 + R`, and `R` says where in the minor version `X.Y` the build stands:

| build | `R` | range | example |
|-------|-----|-------|---------|
| QA build `N` leading up to `X.Y.Z` | `N` | 1 to 48999 | `1.13.1-qa.57` is `101300057` |
| preview `N` of `X.Y.0` | `49000 + N` | `N` 1 to 999 | `2.0.0-preview.3` is `200049003` |
| release `X.Y.Z` | `50000 + Z × 100` | `Z` 0 to 499 | `1.13.0` is `101350000`, `1.13.1` is `101350100`, `2.0.0` is `200050000` |
| label build `k` after the release `X.Y.Z` | `50000 + Z × 100 + k` | `k` 1 to 99 | `1.13.1-ble-test.2`, made after `1.13.0`, is `101350002` |

- Each minor version has a block of 100000 codes: QA builds at the bottom, the previews of `X.Y.0` above them, and the releases in the upper half, one hundred codes apart. The ninety-nine codes after a release are the label builds made after it.
- Within a minor version the order is **QA build < preview < release `X.Y.Z` < label build after `X.Y.Z` < release `X.Y.(Z+1)`**. Android installs an APK over an installed one only when its versionCode is not lower, so:
  - a preview installs over every QA build, and a release over every preview and QA build, never the other way round;
  - a label build installs over the release it was made after, and the next patch release installs over the label build;
  - a QA build does not install over a preview or a release of its minor version. That includes the release it was built after: `1.13.1-qa.57` does not go onto a device that runs `1.13.0`.
- Within each kind, a later build is higher: QA builds in the order they are built, previews of a version in the order of their number, releases in the order of their patch number, label builds after a release in the order they are published.
- **A patch release has no preview.** The previews are numbered below every release of the minor version, so a preview of `2.0.1` could not install over `2.0.0`. The version bump refuses it and names the choices: a preview of the next minor or major version, or, to try a fix on a device before the patch is released, a label build.
- Each major version, a [release line](#release-lines), has a block of 100000000 codes. A release is higher than the earlier releases of its own line, and every code of a line, QA builds, previews and label builds included, is below every code of the next major. A 1.x release made after `2.0.0` therefore has a lower code than `2.0.0`, as it should.
- `X` goes up to 20 and `Y` up to 999, with the ranges of the table. A value outside these is refused when the build is planned: no kind takes a code of another.

A change of the formula has to keep every new code above the codes that devices already have; the tests next to the formula state the order it has to keep and the codes the calling apps have shipped. A release that shipped under an earlier formula keeps the code it has: a calling repository whose `1.13.0` is `101300000` finds the QA builds of 1.13 above that one release, and from `1.13.1` on the order above holds.

### Build numbers

The formula puts a QA build made after a release below that release: after `2.0.0` (`200050000`), `2.0.1-qa.N` is `200000000 + N`. A device, or a system that takes a build only when its versionCode is higher (Sleepless), does not take the QA builds that follow a release. `version-code-scheme: build-number` in the calling files gives every build the next build number of its major instead:

```
versionCode = X × 100000000 + n        n: the build number, 1 to 99999999, of the major version X
```

- **One counter per major, for every kind of build.** QA builds, label builds, previews and releases of major `X` take the next `n` in the order their plans run. Every build installs over every build of its major made before it, of any kind, and none over a later one. After `2.0.0` at `200050000`, the next QA build is `200050001`.
- **The version names keep their form**: `X.Y.Z`, `X.Y.0-preview.N`, `<next release>-qa.N` and `<next patch>-<label>.<k>`, computed as before but for one number: the `N` of a QA build is only a name, and counts the QA builds of its version from 1 instead of being the run number ([The number of a QA build](#the-number-of-a-qa-build)). Without a versionCode to fit, `N` has no ceiling, a preview number neither, and the label builds after a release are counted from the names of the rolling tags, without the limit of 99.
- **A run keeps its number; a new run gets a new one.** A run that is run again, its failed jobs or all of them, builds with the number it reserved first. The same commit built by another run (a manual run of the branch head) is another build with a higher number.
- **A release that is out is built again only by its own run.** A new run of a tag whose GitHub Release exists would take a number above every build since, later releases included, and a device that took it would refuse those. `plan` of the release refuses it, and the version bump does not start the release again for a tag an earlier attempt pushed and released. Run the release's own run again (**Re-run failed jobs** or **Re-run all jobs**), which keeps its number. A release whose first run failed before it published has no GitHub Release yet, and a new run builds it. With the formula a tag had one code in every run, and a new run is allowed as before. With `asset-pattern` this holds per app: the release is out for the run's app when one of its assets matches the pattern, and a release without such an asset gets the app's APK from a new run, with the next number, unless a later release or preview of the major holds the app ([Several apps in one release](#several-apps-in-one-release)).
- **A major is still a release line**, below every code of the next major, and `X` goes from 0 to 20.
- **Within a major the order is the order of building, not of versions.** That is what makes a QA build after a release install over it. It also means that two branches of one major (two maintenance branches of 1.x, which this repository's [release lines](#release-lines) do not have) would interleave. A release of an older major after a later major exists stays below that major, as with the formula.

#### Reserving a number

- The `plan` job of [`android-qa.yml`](#android-qayml) and of [`android-release.yml`](#android-releaseyml) reserves the number through the GitHub API, with the job token: it creates the ref `refs/build-numbers/<X>/<n>`. GitHub creates a ref only when it does not exist, so of two builds that try one number at once, one gets it and the other takes the next. The refs are the counter.
- Reserved once the plan has passed every rule: a run that is refused (a ref that is not built, a tag that is not on its branch, a check that failed) takes no number. A number whose build is cancelled or fails is not used again; a gap between versionCodes costs nothing.
- The ref names a tag object made of the commit, the run's id and the time of the commit. A run that is run again makes the same object, finds the ref that names it and keeps the number, even when its first plan reserved the number and then failed.
- **Call `android-qa.yml` and `android-release.yml` once per run of the calling workflow.** Two calls in one run (a job per flavor) make the same object for the same commit: the second finds the first one's number and keeps it when the two run one after the other, and takes another when they run at once.
- [`android-version-bump.yml`](#android-version-bumpyml) reserves nothing. Its plan shows the number the release would get if it were built now, and refuses what the release would refuse; builds in between move the release's number up.
- **Permissions**: the two `plan` jobs ask for `contents: write`. The calling files grant it already, for the rolling pre-release and for the GitHub Release; with the formula nothing is written. Branch and tag rulesets do not cover `refs/build-numbers/*`; a push ruleset that does refuses the ref, and the plan says so.
- A request that GitHub answers with a server error, or does not answer, is made again up to three times before the plan fails. The pages of a long answer are followed where GitHub links them, `…/repositories/<id>/…`, on the API the token is for and nowhere else.
- The refs are not cloned or fetched (a clone takes branches and tags) and GitHub shows them nowhere. `git ls-remote origin 'refs/build-numbers/*'` lists them.
- **The refs grow by one per build**, and every plan reads those of its major. When that gets long, delete the lower ones and keep the highest few of each major (`git push origin --delete refs/build-numbers/2/1 …`): the highest is the counter. A run whose ref was deleted no longer finds its number when it is run again, and takes a new one. Keep the ref of a release that may still get another app with `version-code-from`: its number is reused only while its ref exists.

#### The number of a QA build

With build numbers the versionCode does not need the `N` of `<version>-qa.<N>`, and the run number made a poor name: it goes on across versions, so the first QA build of `1.14.0` was `1.14.0-qa.12`. The plan of a QA build counts `N` per version instead:

- **The first QA build of a version is `<version>-qa.1`**, and the next ones of the same version `2`, `3`, …: the rolling builds of the branch and the builds of a `version` given for one run alike, which share the count of their version. After a release the builds are of the next version and start at 1 again. Label builds are counted as before ([Label builds](#label-builds)).
- **With `asset-pattern` each app counts apart**: SleepHub `1.13.1-qa.3` and SweetSleep `1.13.1-qa.1` in the same pre-release ([Several apps in one pre-release](#several-apps-in-one-pre-release)).
- **Reserved like the build number**, right after it: `plan` creates `refs/qa-numbers/<version>/<N>`, or `refs/qa-numbers/<version>/app-<key>/<N>` with `asset-pattern`, naming the same object as the build number. Two pushes in a row plan before either run is cancelled, and each build takes minutes, so two plans can count at the same moment; the ref, created once, gives them two numbers. A run that is run again keeps its name. `<key>` is the pattern with every character but letters, digits and `_` written as `-` and two hex digits (`SleepHub_*.apk` is `app-SleepHub_-2a-2eapk`): a ref cannot hold `*`, `?` or `[`, and no two patterns share a key.
- **Where a version starts**: one above the QA builds of that version (of that app) that the rolling tags name, `<version>-qa.<k>`, and above its refs. The first build after the switch therefore goes on above the names the run number gave (`1.14.0-qa.13` after `1.14.0-qa.12`), and no name is given twice. A tag written before the calling file passed `asset-pattern` names one build of no app, and counts for every app.
- **The names can have gaps**: a run that the next push cancels, or whose build fails, used its number. Two plans at the same moment can also take their names in another order than their versionCodes. What is published over what is decided by the versionCode, never by the name.
- `qa-sequence` (the run number) and `sequence-offset` are not read; `plan` warns about a `sequence-offset` that is not 0. With the formula `N` is part of the versionCode, and is the run number plus `sequence-offset` as before.
- The refs grow by one per QA build, and a plan reads those of its version only: the refs of a released version can be deleted (`git ls-remote origin 'refs/qa-numbers/*'` lists them).

#### Where a major starts

- A major with reserved numbers goes on one above the highest.
- A major without any starts one above the highest versionCode of that major that is out:
  - the versionCodes in the file names of the APKs and app bundles attached to the repository's GitHub Releases and pre-releases (drafts do not count). A versionCode is a part of the name of digits only between `_`, `-` and the ends of the name: `App_qa_2.0.0-qa.6_200000006.apk` holds `200000006`. A name without such a part is not counted, and a part of digits that is no versionCode (`64` of `x86_64`) is read as one, which matters only in major 0;
  - the versionCodes the rolling tags `qa-*` name, `<version name> (<versionCode>)`.
- Without either, the first build of major `X` is `X × 100000000 + 1`.
- **`version-code-floor`** is the highest versionCode of the app that is out where neither shows it: the app in Google Play built from another repository, a build that was never attached to a release, a pre-release that was deleted. Every build of its major is numbered above it, also once numbers are reserved. A floor below the major does nothing. One above every code of a major that has no build yet refuses the build: no build of it would install over the app (a new repository that takes over an app, below). The floor is the calling file's, for every branch it builds, so a floor for 2.x is above every code of the maintenance line `release/1.x` too: for a major that has builds already (a number reserved, a code out) it is taken for a later line's floor, not used, and a notice says so.
- With `version-code-scheme: minor-blocks` the floor is not read, and a warning says so: a calling file that sets a floor and not the scheme has missed half the switch.
- The calling apps' codes on 2026-11-18 give these first builds: sleephub 2.x `200000007` (above `200000006` of `qa-develop`), 1.x `101300003` (above `101300002` of `qa-release-1.x`), heysleep 2.x `200049002` (above `2.0.0-preview.1`).

#### The safety rule

The plan refuses a build, with the reason and before it reserves anything, when:

- its versionCode would not be above every code of its major that is out, as found above. That is the case when the reserved numbers are behind what was published: a build made with the formula after the switch, or one made by hand. The message names the code and where it is; pass that code as `version-code-floor` to go on above it;
- its major is above 20, or `version-code-floor` is above every code of its major and that major has no build yet;
- it is a new run of a tag whose GitHub Release exists ([above](#build-numbers)); with `asset-pattern`, of a tag whose release holds an APK of the run's app, or the app's first build for a release while a later release or preview of the major holds the app ([Several apps in one release](#several-apps-in-one-release));
- with `version-code-from`, the number of the other app's APKs is not a number reserved for the tagged commit, or the run, run again after it reused a number, finds neither APK in the release with that number, or either with another ([An app added later with the same versionCode](#an-app-added-later-with-the-same-versioncode));
- the calling file asks for `build-number` and the `release-version` the workflow runs does not know it: one from before build numbers, which ignores the input and computes the formula (`release-version is from before build numbers`). That is a `release-version@android-ci/v1` from before the tag moved, or a branch of these workflows tried from a calling repository: point its `uses:` lines at the branch as well.

**With the formula**, the plan reads the build numbers of its major once, and refuses the build when there are any: that major is numbered with `build-number` elsewhere, and formula codes keep no order with build numbers (`2.0.1` would be `200050100`, above every build number of 2.x so far). That is a branch that did not get the switch, or a tag on a commit from before it. A repository that never switched has none, and builds as it always did; when GitHub cannot be asked, the plan goes on with a warning.

And the `publish` job of a QA build does not put a build over one with a higher versionCode. Which scheme it holds the build to is the one `plan` read, handed on as one of the two words, and not the calling file's value as it was written: `' build-number '` is `build-number` for both jobs, and an output that arrives as anything else stops `publish` with `The plan is incomplete`. Runs of two pushes in a row reserve in the order their plans get there, which need not be the order of their commits; the run of the later commit then has the lower number. It cancels the earlier run ([When pushes follow one another](#when-pushes-follow-one-another)), and when that did not happen, its `publish` fails with `A higher versionCode is published`: a new run of the branch reserves a new number. A run of the same commit with a higher number, published already, leaves the pre-release as it is. The comparison is with the build of the same pre-release only: between pre-releases (`qa-develop` and `qa-develop-<label>`), the order of publishing can differ from the order of the codes.

#### Switching a calling repository

1. Move the tag `android-ci/v1` to a version with build numbers first. A calling file that asks for `build-number` from an older `release-version` is refused ([The safety rule](#the-safety-rule)).
2. Pass `version-code-scheme: build-number` in `qa.yml`, `release.yml` and `version-bump.yml`, and the same `version-code-floor` in all three if one is needed. The version bump does not build, but its plan reads the scheme to show and check the right versionCode.
3. **Make the same change on every branch that is built**: the source branch and every `release/<major>.x`. A run takes the calling file of its own commit: the QA build the one of the pushed branch, the release the one of the tagged commit.
4. **Do not release a commit from before the switch.** Its `release.yml` builds with the formula. The formula's plan refuses a major that has build numbers, so such a release fails in its plan rather than going out with a formula code; release a commit after the switch.
5. Before the first build, look at what is out: the asset names of the releases and pre-releases, and the app in Google Play. A code that does not show there goes into `version-code-floor`.
6. The first build's plan says where its number comes from: `Build number 7 of major 2, reserved as refs/build-numbers/2/7: one above 200000006, the build 2.0.0-qa.6 that qa-develop holds`. Install it over what the devices have before releasing with it. **A versionCode that went out cannot be taken back**: Android refuses to install a lower one.
7. **There is no switching back.** Once a major has build numbers, the formula is refused for it; and its codes are below most build numbers (a QA build of 2.0 would be `200000000 + N` again).

#### A new repository

A repository that starts with `build-number` has no code out yet, so its first build is `X × 100000000 + 1`.

- The major is the one of the version name. Without a release tag the builds are of `0.0.1`, major 0, and their versionCodes `1`, `2`, `3`, …. With `next-version: 1.0.0` the first QA build is `100000001`. A repository that goes from `0.x` to `1.0.0` starts major 1 at `100000001`, above every code major 0 can have.
- **A repository that takes over an app** (the same applicationId, released from another repository before): that app's versionCodes are in none of this repository's releases, and nothing here sees them. Before the first build, pass the highest versionCode in Google Play as `version-code-floor`, or start at a higher major (`next-version`). Without either, the builds would not install over the app.
- Majors 0 to 20, as everywhere.
- The `plan` jobs need `contents: write`, which the example files grant.
- Uploading builds to Sleepless needs the product registered there (QA team) and a calling file of [`android-sleepless.yml`](#android-sleeplessyml).

## Versioning

The workflows are released together under `android-ci/vX.Y.Z`, with `android-ci/v1` as the floating major tag.

Inside the workflows:

- Actions of this repository are referenced by full path at the workflows' own major tag (`asleep-ai/actions/<name>@android-ci/v1`), so an `android-ci` release carries the actions it was tested with. `pick-runner` and `release-notes`, released before the workflows, are referenced at `pick-runner/v1` and `release-notes/v1`. A `./` action path would be looked up in the calling repository's checkout.
- `android-pr-check.yml` calls `android-pr-check-jobs.yml`, and `android-release.yml` and `android-qa.yml` call `android-release-build.yml`, as `./.github/workflows/…`, which GitHub resolves in this repository at the same commit as the calling workflow file. The files therefore always match.
- Third-party actions are pinned to a commit. GitHub's own (`actions/*`) follow their major tags.

Pinning a workflow to a full version or a commit SHA fixes its workflow files, not everything they run: the actions of this repository are referenced at the floating `android-ci/v1`, `pick-runner/v1` and `release-notes/v1`, so a rule change in `gradle-log-verdict`, for instance, reaches a caller pinned to an older `android-ci` version with the next release.

`android-pr-check-jobs.yml` and `android-release-build.yml` are internal: their inputs change without notice, so call `android-pr-check.yml`, `android-release.yml` and `android-qa.yml`.

### Changes within `android-ci/v1`

`android-ci/v1.2.0`, the release that adds `android-qa.yml`, changes three things a caller of `android-ci/v1` already relies on. They change together because they are one decision: the release variant of a pushed commit is built once, by the QA build ([Skipped builds](#skipped-builds)).

| what | before | from `v1.2.0` | a caller that does nothing |
|------|--------|---------------|----------------------------|
| input `release-build-skip-push-branches` of `android-pr-check.yml` | a list of branches whose pushes skip the release build | **removed**; `release-build-on-push` (boolean) and `source-branch` take its place | A caller that still passes it does not start: GitHub refuses the run with "invalid input". Remove the input. |
| the release build of a push, in `android-pr-check.yml` | built on every push | **skipped by default** on a push to the source branch and to `release/<major>.x` (`release-build-on-push: false`); pull requests and other pushes build it as before | `pr-check / result` of such a push no longer says that the release variant builds. |
| default `required-checks` of `android-version-bump.yml` and `android-release.yml` | `pr-check / result` | `pr-check / result` **and `qa / built`** | Every release is refused (`'qa / built' did not run on the commit`) until the repository calls `android-qa.yml` from a job named `qa`, or sets the two inputs of the last line of [Skipped builds](#skipped-builds). |

Moving the tag `android-ci/v1` to this release:

- **Search for the callers first**: every repository that calls `android-pr-check.yml@android-ci/v1` (`org:<org> "android-pr-check.yml@android-ci/v1"` in GitHub's code search). One that passes `release-build-skip-push-branches` breaks at the move, and each one stops releasing until it has its `qa.yml` or the two inputs.
- **Move it in one sitting with the calling repositories' changes**, and merge those right after. Between the two, a calling repository cannot release, and its pushes to the release branches do not build the release variant.
- **Not while a version bump or a release is running.** A run reads the workflow file when it starts and each action of this repository when the job that uses it starts. A move in between gives one run the plan of one version and the versionCode formula of another.
- A calling repository whose earlier workflow made builds by another formula stops making them before the move: their versionCodes and the new ones are counted apart, and may collide or leapfrog a release.

`android-ci/v1.2.1` adds the [QA Gradle home](#the-warm-gradle-homes), and changes nothing for a caller that changes nothing. (`v1.3.0`, below, makes that home the default and renames the input.)

| what | a caller that does nothing | a caller that sets `qa-gradle-home: warm` |
|------|----------------------------|-------------------------------------------|
| the Gradle user home of a QA or label build on a self-hosted runner | as before: a home of the job, empty at its start, and every build downloads the Gradle distribution and every dependency | the QA Gradle home of the repository, `~/android-qa-gradle/<owner>/<repo>/home` on the host, kept between QA builds of the default branch and of `release/<major>.x` and used by one build at a time |
| a failed Gradle run of such a build | as before | the same verdict and the same re-run rule; its home is discarded, and the next QA build on the host is cold |
| a release, a preview, the pull request check | as before | as before: a release and a preview were still built cold, until `v1.3.0`, and no pull request build uses the QA Gradle home |

- Moving the tag `android-ci/v1` to that release turned nothing on. Each calling repository turned the home on in its own calling file.
- With the home, `qa / built` still says that the release variant of the commit was built from an empty work folder, with every task run, signed and verified. It no longer says that every dependency was downloaded for that build.
- The host then needs room for one Gradle user home per calling repository under the home directory of the runner's user. Nothing is to be created there.

`android-ci/v1.2.2` changes what happens when pushes follow one another, and how the QA Gradle home is taken back. A calling file needs no change, as long as it grants `actions: write` (the example always did) and names no `concurrency` group for its QA runs.

| what | before | from `v1.2.2` |
|------|--------|---------------|
| QA runs of several pushes in a row | every pushed commit was built; the build of an earlier commit was published or passed over | **the run of a push cancels the runs of earlier commits of its branch that are not publishing yet** ([When pushes follow one another](#when-pushes-follow-one-another)) |
| `qa / built` of a commit in the middle of several merges | success, some minutes later | **failure when its build was cancelled**: the commit cannot be released until its run is started again |
| manual runs with the same `label` or `version` | both built, the second published over the first or refused for its versionCode | the run of the later commit cancels the earlier one |
| the job `checks` | stopped waiting when the pre-release was past its commit (`A newer build is published`) | only waits for the checks; the run is cancelled by the next push instead |
| the name of the job `plan` in a manual run | `plan` | `plan (<label>)`, `plan (<version>)` or `plan (manual run)` |
| a QA Gradle home whose build died or was stopped | taken until `build-timeout-minutes` and ten minutes after the build took it | **taken over by the next build as soon as GitHub says that the job is over** ([The warm Gradle homes](#the-warm-gradle-homes)) |
| the QA Gradle home after a cancelled Gradle run | discarded and given back at once | discarded, and taken until the job is over (two minutes at most without GitHub's answer) |
| `release-build` of the pull request check on a push to the source branch | started, decided to build nothing, reported `pass` | not started ([Skipped builds](#skipped-builds)); `pr-check / result` as before |
| a label build whose own pre-release holds its versionCode for another commit | published | refused: `The versionCode is taken` |

- **Releases are cut from the newest commit of a branch, or from one whose QA run was started again.** Before, any pushed commit could be released once its checks were green.
- The build workflow no longer declares its permissions: the build job has those of the job that calls it. For a release that is what it was. The first build of `android-qa.yml` gets `actions: read` on top, to ask GitHub about the job that has the QA Gradle home.
- A QA run that was started under the version before and is still running when the tag moves is not known to the new runs by the name of its `plan` job (manual runs) and reads the file next to the QA Gradle home in the old way. Both end with a build too many or a cold build, nothing else. As before, do not move the tag while a version bump or a release is running.

`android-ci/v1.3.0` builds releases and previews in a Gradle home that is kept on the self-hosted host, as QA builds could be since `v1.2.1`, in a home of their own, and makes the kept home the default for both ([The warm Gradle homes](#the-warm-gradle-homes)). **It changes two defaults: a caller that does nothing builds differently once the tag `android-ci/v1` has moved.**

| what | before | from `v1.3.0` | a caller that does nothing |
|------|--------|---------------|----------------------------|
| the Gradle user home of a release or a preview on a self-hosted runner | a home of the job, empty at its start: every release downloaded the Gradle distribution and every dependency | **the release Gradle home of the repository**, `~/android-release-gradle/<owner>/<repo>/home` on the host, kept between releases and previews and used by one at a time | Its releases and previews are built in that home. The first one after the move fills it and is as slow as before; the ones after it are not. `gradle-home: cold` is the build of before. |
| the Gradle user home of a QA or label build on a self-hosted runner | a home of the job, unless the calling file passed `qa-gradle-home: warm` | **the QA Gradle home of the repository by default** | **Its QA builds change from cold to warm** with the first push after the move. A caller that passes `qa-gradle-home` builds as it did: `warm` stays warm, `cold` stays cold. |
| input `gradle-home` of `android-release.yml` and `android-qa.yml` | not there | `warm` (the default), `cold` or `reset`; any other word fails in `plan` | Warm, as the two lines above say. |
| input `qa-gradle-home` of `android-qa.yml` | `cold` (the default), `warm` or `reset`; empty meant `cold` | **deprecated**, and empty by default: still taken, and while it is not empty it is the value that counts and `gradle-home` is not read | Nothing breaks. One case changes: a calling file that passes an **empty** `qa-gradle-home` (an input of its manual run, which a push leaves empty, without `\|\| 'cold'`) got cold builds and now gets what `gradle-home` says, warm by default. |
| the build after a failed one, a build on a GitHub-hosted runner, a caller without `runner-labels` | cold | cold | as before |
| the pull request check | the Gradle user home of the runner's user | the same; it uses neither home | as before |

- **A release is no longer the build that downloads everything.** In a filled home it is built with what the releases before it left there. The work folder is still emptied, every task still runs, and no build cache is read: what is kept is downloads. `gradle-home: cold` builds as before, and is the build to run once when a release failed for what may be its home ([The build](#the-build)).
- **The two homes are apart.** A release is not built with what QA builds left in the QA Gradle home, and the first release on a host is as slow as a cold build even where QA builds have been warm for weeks.
- **No calling file has to change, and none has to grant more.** The release asks for no new permission. It could use `actions: read` to take its home back from a job that died, as a QA build does; a release whose calling file does not grant it would not start, so it does without, and such a home is taken back when the time in its file is up.
- **What a calling repository may want to change, after the first warm releases have been looked at**: a `cold` input for a manual run of its `release.yml`, as in [`release.yml.example`](./release.yml.example), so that the cold build is one click away; and `gradle-home` in place of `qa-gradle-home` in its `qa.yml`. A release that the version bump starts passes no input and is warm either way.
- **Once a calling file passes `gradle-home`, the tag `android-ci/v1` cannot go back to a version before this one**: the earlier versions do not know the input, so every release of a tag whose commit has that calling file, re-runs included, would not start. Fix forward instead. Until then, moving the tag back is the way out.
- The host needs room for two Gradle user homes per calling repository under the home directory of the runner's user. Nothing is to be created there, and the QA Gradle home of a repository that had one is used as it is.
- Moving the tag: not while a version bump, a release or a QA build is running, as before. A QA build of the version before that still has the QA Gradle home when the tag moves is known to the new builds by its file, which has not changed.
- What only the first runs show is in [What to look at in the first runs](#what-to-look-at-in-the-first-runs).

`android-ci/v1.4.0` adds [build numbers](#build-numbers): the inputs `version-code-scheme` and `version-code-floor` of the three workflows. **A caller that passes neither builds as before**, with the formula, and nothing is reserved or written.

| what | before | from `v1.4.0` | a caller that does nothing |
|------|--------|---------------|----------------------------|
| inputs `version-code-scheme`, `version-code-floor` of `android-qa.yml`, `android-release.yml`, `android-version-bump.yml` | not there | `minor-blocks` (the formula) and empty by default; `build-number` gives every build the next build number of its major | as before |
| the plans with the formula | read nothing from the API | read the build numbers of their major once, and refuse the formula for a major that has some | Nothing changes: a repository that never switched has none. When GitHub does not answer, the plan goes on with a warning. |
| permissions of the `plan` jobs of `android-qa.yml` and `android-release.yml` | `contents: read` | `contents: write`, to reserve a build number; with the formula nothing is written | Nothing changes: the calling files grant `contents: write` already, for the pre-release and the GitHub Release. A calling file that grants only `contents: read` would not start, and could not publish before either. |
| outputs of `release-version` | | `build-number`, written with `build-number` only; `version-code-scheme` of `next`, `code` and `qa`, the scheme as the step read it; `since-code` of `changes`, written whenever `version-code` is given | `version-code-scheme` and `since-code` reach the `publish` job of `android-qa.yml`, which compares the code with `build-number` only |

- The scheme is chosen per calling repository, in its three calling files at once ([Switching a calling repository](#switching-a-calling-repository)). Turning it on is not undone.
- The formula stays the default within `android-ci/v1`. Making build numbers the default, and removing the formula with `sequence-offset` and its limits, is for `android-ci/v2`, after the calling apps have switched.

`android-ci/v1.5.0` adds [`android-sleepless.yml`](#android-sleeplessyml) and the action it uploads with, [`sleepless-upload`](../sleepless-upload/). **A caller that does nothing builds and releases as before**: no other workflow changed, and nothing is uploaded until the calling repository adds a calling file of the new workflow ([`sleepless.yml.example`](./sleepless.yml.example)).

- The upload compares versionCodes, so a calling repository switches to [build numbers](#build-numbers) first: with the formula, the QA builds after a release are below it and do not go up.
- The upload job runs on the self-hosted labels it is given, in the office network. The first run that uploads is the one to look at: whether `pick-runner` finds the runner, whether the runner reaches `GADS_URL`, how long the upload of the APK takes, and whether GitHub lets the job token create `refs/sleepless/*`.

`android-ci/v1.6.0` adds the input `asset-pattern` of `android-release.yml` and of `android-qa.yml`, for a repository that builds several apps into one GitHub Release, or into one rolling pre-release, one app per run ([Several apps in one release](#several-apps-in-one-release), [Several apps in one pre-release](#several-apps-in-one-pre-release)). **A caller that does not pass it releases and builds as before.**

| what | before | from `v1.6.0` | a caller that does nothing |
|------|--------|---------------|----------------------------|
| input `asset-pattern` of `android-release.yml` | not there | the file name pattern of the APKs the run builds; empty by default | as before |
| a new run of a tag whose GitHub Release exists, with `build-number` | refused | with `asset-pattern`: refused when the release holds an APK of the run's app, or when a later release or preview of the major holds the app; otherwise the app's first build for the tag, with the next number | as before: refused |
| `publish` of `android-release.yml` | publishes every APK of the build | with `asset-pattern`: checks every APK against it first, and publishes nothing when one does not match | as before |
| input `asset-pattern` of `android-qa.yml` | not there | the file name pattern of the APKs the run builds; empty by default; `plan` refuses one a tag message cannot hold | as before |
| `publish` of `android-qa.yml` | replaces every APK of the pre-release, and compares the build with the build the tag names | with `asset-pattern`: checks every APK against it, replaces only the APKs it matches, and compares the build with its own app's build before | as before |
| the message of a rolling tag | `<version name> (<versionCode>)` | with `asset-pattern`: that line for the build published last, then a line per app, `<pattern> <version name> (<versionCode>) <commit>` | as before |
| the name of the job `plan` of `android-qa.yml` | `plan`, or `plan (<label, version or manual run>)` | with `asset-pattern`: `plan (<pattern>)` on a push, `plan (<label, version or manual run>, <pattern>)` by hand; a run cancels the runs of its own app only | as before |
| `android-sleepless.yml` | the versionCode and the commit of the build the rolling tag names | of a tag with a line per app: those of the line whose pattern matches the APK | as before |
| input `asset-pattern` of `release-version` | not there | read by `code` with `build-number` and `release-exists: true`, which then lists the releases with the job token; checked by `qa`; read by `changes`, which then reads the build before from the app's line and writes `kept-builds` | as before |

- sleephub-android adds the line of [Several apps in one release](#several-apps-in-one-release) to its `release.yml`, next to the `gradle-args` that chooses the app. Its second run for a tag, the one of SweetSleep, is then planned with a number of its own instead of being refused.
- It adds the same line to its `qa.yml`: a push builds SleepHub with `SleepHub_*.apk`, and a manual run with `brand: sweetsleep` and no `label` builds SweetSleep with `SweetSleep_*.apk` into the same `qa-<line>`, as a QA build. The label it used for SweetSleep before, and its pre-release `qa-<line>-sweetsleep`, are no longer needed; that pre-release stays until someone deletes it. Its `sleepless.yml` names the app of the schedule in `asset` ([Which builds are uploaded](#which-builds-are-uploaded)).
- Every line of every rolling tag counts from this release on: as published for the build numbers, and in the count of label builds. Nothing changes for a tag with one line.
- **Move the tag `android-ci/v1` before a calling file passes the input.** GitHub refuses to start a run that passes an input the called workflow does not declare, so a calling file with `asset-pattern` does not release or build with an `android-ci/v1` from before this release, and once one has it, the tag cannot go back to an earlier version.

`android-ci/v1.7.0` changes the `N` of a QA build `<version>-qa.<N>` under [build numbers](#build-numbers): it counts the QA builds of the version from 1, of each app apart, instead of being the run number ([The number of a QA build](#the-number-of-a-qa-build)). **No calling file changes, and none can opt out: the change comes with the move of the tag `android-ci/v1`**, because `android-qa.yml` plans with `release-version@android-ci/v1`. A caller with `version-code-scheme: build-number` gets the new names from its first QA run after the move; a caller with the formula builds as before.

| what | before | from `v1.7.0` | a caller that does nothing |
|------|--------|---------------|----------------------------|
| `N` of a QA build, with `build-number` | the run number plus `sequence-offset` | the QA builds of its version counted from 1, of each app apart with `asset-pattern`, reserved by `plan` as `refs/qa-numbers/…`; the first after the move goes on above the QA builds of its version that the rolling tags name | **with `build-number`, its QA builds are named differently** from the first run after the move: `1.13.1-qa.58` after a published `1.13.1-qa.57`, and `1.14.0-qa.1` for the first build of the next version. The versionCodes are what they were. With the formula: as before |
| `N` of a QA build, with the formula | the run number plus `sequence-offset` | the same | as before |
| `sequence-offset` with `build-number` | added to `N` | not read; `plan` warns when it is not 0 | a calling file that sets it gets the warning; take the input out |
| output `number` of `release-version` (`qa`) | `qa-sequence` plus `qa-sequence-offset` | with `build-number`, the reserved number | the version name of the APK, the release title and the tag's message follow it |
| refs the `plan` job of `android-qa.yml` creates, with `build-number` | `refs/build-numbers/<major>/<n>` | that, and `refs/qa-numbers/<version>/<N>` (`…/app-<key>/<N>` with `asset-pattern`), with the same token and permission | nothing to do, unless a push ruleset covers `refs/qa-numbers/*`: then the plan fails and says so |

- **Names are no longer ordered across versions**, as the run number was; within a version they go up. What installs over what was already the versionCode's to say, and nothing that decides reads the name: `publish` compares versionCodes, the count of label builds reads `<next patch>-<label>.<k>` only, and [`android-sleepless.yml`](#android-sleeplessyml) finds the APK by the versionCode or the whole version name its tag names. A list or a dashboard that sorts QA builds by their names across versions sorts them differently.
- **Before moving the tag**, look for the calling files with `version-code-scheme: build-number` (`org:<org> "version-code-scheme: build-number"` in GitHub's code search) and tell their testers that the next QA build of each line is named after the last one of its version, and that a new version starts at 1.
- A run planned before the move keeps its run-number name. The plans after it count above that name once it is published, so no name is given twice. As before, do not move the tag while a version bump or a release is running.

`android-ci/v1.8.0` adds the input `version-code-from` of `android-release.yml`: an app added to a release later gets the versionCode of another app's APKs in that release instead of a number of its own ([An app added later with the same versionCode](#an-app-added-later-with-the-same-versioncode)). **A caller that does not pass it releases as before.**

| what | before | from `v1.8.0` | a caller that does nothing |
|------|--------|---------------|----------------------------|
| input `version-code-from` of `android-release.yml` | not there | the file name pattern of another app's APKs in the release; empty by default | as before |
| a new run of a tag whose GitHub Release exists, with `build-number` and `asset-pattern`, for an app the release lacks | the next number of the major | with `version-code-from`: the number of the matching APKs, read from them, nothing reserved, whatever later builds of the app are out. The next number when the release has no matching APK | as before: the next number |
| a run of a tag without a GitHub Release, with `version-code-from` | — | the next number, as without it | as before |
| a run that reused a number, run again | — | the same number, checked against the APKs of `version-code-from` and the app's own that are out; refused with neither or another code in either, never a number of its own | as before |
| timeout of `plan` of `android-release.yml` | 10 minutes | 30 with `version-code-from`, 10 without | as before |
| input `version-code-from` of `release-version` | not there | read by `code` only; downloads the release's matching APKs (and, for a run that reused a number, run again, the app's own that are out), and no others, and reads them with `aapt2`; writes `refs/reused-numbers/<major>/<n>/app-<key>/<k>` and the outputs `version-code-from` and `version-code-reused` | as before: nothing downloaded or written |

- sleephub-android passes it from its `release.yml` in every run of one brand (the line's default brand, which a tag push builds too: SleepHub on `develop`, SweetSleep on `release/1.x`; and the other brand when a run names it), with the other brand's pattern. **Move the tag `android-ci/v1` before a calling file passes the input**: GitHub refuses to start a run that passes an input the called workflow does not declare, so a `release.yml` with the input does not start at all, for a tag push either, with an `android-ci/v1` from before this release.
- A push ruleset that covers `refs/reused-numbers/*` refuses the record, and `plan` says so, as for `refs/build-numbers/*`.

## Development

```bash
uv run --with pytest --with pyyaml python -m pytest android-ci -q
```

The tests read the workflow files. They run the shell of each `run` step against throwaway git repositories and stand-ins for `gradlew`, `keytool`, `gh`, `aapt2` and the GitHub API, check every combination of results and verdicts that `result` has to decide, and fail when the copies that have to match drift apart: the `verify` and `release-build` jobs, the `primary` and `fallback` calls of the build workflows, and the script that reads a commit's checks in the version bump, the release and the QA build. The step that chooses the Gradle user home and the one that tidies it are run for every kind of build, event and ref, against a stand-in for the home directory of the runner's user: which builds get the QA Gradle home and which the release Gradle home, that neither kind gets or touches the home of the other, that `gradle-home: cold` and a GitHub-hosted runner give a home of the job, that of several builds that start together one gets a home, what is deleted from it before and after a build, what becomes of a home whose build failed, was cancelled, died or was stopped, when a home is taken over from the job that has it, and that a link to another home is not followed. The plans are run with every value of `gradle-home` and of `qa-gradle-home`, alone and together. The step that cancels the runs of earlier commits is run against a stand-in for GitHub's lists of runs, jobs and artifacts and a git history of several pushes: which runs it cancels, that it never cancels a run that publishes, a run of a later commit or a manual run of another label, and that nothing it cannot ask fails the plan.

The build numbers are tested in [`release-version`](../release-version/), against a stand-in for the API that creates a ref only once; here, what the plans pass to it and how the summary and `publish` read what it returns. Whether GitHub lets the job token create a ref under `refs/build-numbers/`, lists it through `matching-refs`, and makes the same tag object of the same content in a run that is run again, is seen only on GitHub.

Several apps in one pre-release are tested by publishing the builds of two apps in turn with the stand-in for `gh`, each from what `release-version`'s `changes` reads from the tag message the build before wrote; whether GitHub keeps a tag message of several lines as it was given is seen only there.

The upload to Sleepless is tested in `test_sleepless.py`, against a stand-in for the GitHub API (tags, releases, assets that are redirected elsewhere, refs that are created once) that also stands in for Sleepless, and a stand-in for `aapt2`: which APK of a release is chosen, also while a QA build replaces it (by name, or after reading the release again, and for how long), that the token does not follow the redirect of a download, that a build that was uploaded, or is below the last upload, is not uploaded again, that a rolling pre-release being replaced and an APK that is gone upload nothing, that no online runner is a warning and no upload, how an upload is recorded and what a refused record says, and the upload job end to end with the script of `sleepless-upload`. Whether `pick-runner` finds the office runners, whether they reach `GADS_URL`, what Sleepless answers, how long a 360 MB upload takes, whether a `workflow_run` of a release run on a tag has the tag as `head_branch`, and whether the job token may create and list `refs/sleepless/*`, are seen only there.

They cannot evaluate GitHub's expressions or its behaviour: job conditions, job names and the expressions that put a version name together are pinned as text, and how secrets of an environment reach a called workflow, whether a push or the move of a tag is accepted under the repository's rules, under which name the check of a job appears on a commit and a job in the list of a run's jobs, whether GitHub accepts the cancelling of a run by the job token and runs `built` for the run that was cancelled, which permissions the build job of a called workflow has, whether a started workflow runs, and how GitHub shows a pre-release whose tag was moved are verified only by running the workflows from a calling repository. The same holds for the two Gradle homes: no test runs Gradle, so how much time a filled home saves, what Gradle, its plugins and `setup-gradle` write into it, whether Gradle is content with a home that was tidied, and whether the run of a release has the ref and the event that give it its home are seen only on the runners ([What to look at in the first runs](#what-to-look-at-in-the-first-runs)). Which of `gradle-home` and `qa-gradle-home` reaches the build is an expression as well: the tests read `a || b || 'warm'` the way GitHub does, and do not run it. The stand-in for `gh` in the QA tests keeps the assets of a release and records them after every change, so the tests do see whether a release was ever without its APK; they do not see what the real API answers.
