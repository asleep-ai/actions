"""Tests of android-release.yml and android-release-build.yml.

As in test_pr_check.py, the run steps are executed as the shell GitHub would
run, here against stand-ins for gh, gradlew and aapt2, and the wiring tests pin
what cannot be executed: job conditions, the order of the steps that handle
secrets, and the two calls of the build workflow.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from test_pr_check import OWN_ACTION, ROOT, WORKFLOWS, executable, load, run_script, step, trigger

ENTRY = "android-release.yml"
BUILD = "android-release-build.yml"
EXAMPLE = ROOT / "android-ci" / "release.yml.example"
README = ROOT / "android-ci" / "README.md"
SIGNING = {
    "KEYSTORE_BASE64": "a2V5c3RvcmU=",
    "KEYSTORE_PASSWORD": "store-pass",
    "KEY_ALIAS": "upload-key",
    "KEY_PASSWORD": "key-pass",
}


@pytest.fixture(scope="module")
def entry() -> dict:
    return load(ENTRY)


@pytest.fixture(scope="module")
def build() -> dict:
    return load(BUILD)["jobs"]["build"]


def step_by_id(job: dict, identifier: str) -> dict:
    (found,) = [item for item in job["steps"] if item.get("id") == identifier]
    return found


# --- plan: the tag ---------------------------------------------------------------

GH_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_DIR/calls"
case "$*" in
  "api --paginate repos/acme/app/git/matching-refs/tags/v --jq .[].ref | ltrimstr(\\"refs/tags/\\")")
    cat "$GH_DIR/tags" ;;
  "api --paginate repos/acme/app/releases --jq .[] | select(.draft | not) | .tag_name")
    if [ -f "$GH_DIR/release-error" ]; then cat "$GH_DIR/release-error" >&2; exit 1; fi
    cat "$GH_DIR/released" ;;
  "api repos/acme/app/commits/refs/tags/"*)
    cat "$GH_DIR/sha" ;;
  "api repos/acme/app/releases/tags/"*)
    if [ -f "$GH_DIR/release-error" ]; then cat "$GH_DIR/release-error" >&2; exit 1; fi
    if [ ! -f "$GH_DIR/release" ]; then echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi
    cat "$GH_DIR/release" ;;
  "release upload "*|"release create "*|"workflow run "*)
    exit "${GH_EXIT:-0}" ;;
  *)
    echo "unexpected gh call: $*" >&2; exit 97 ;;
esac
"""
SHA = "1f" * 20


def gh_directory(tmp_path: Path, tags: list[str], released=(), release_exists=False) -> Path:
    """A stand-in for gh: the tags, the tags with a published release, and whether the release asked for
    by tag exists."""
    directory = tmp_path / "gh"
    directory.mkdir(parents=True)
    executable(directory / "gh", GH_STUB)
    (directory / "tags").write_text("".join(f"{tag}\n" for tag in tags))
    (directory / "sha").write_text(SHA + "\n")
    (directory / "calls").write_text("")
    (directory / "released").write_text("".join(f"{tag}\n" for tag in released))
    if release_exists:
        (directory / "release").write_text("v0\n")
    return directory


def check_tag(entry, tmp_path, tag: str, directory: Path):
    output = tmp_path / "output"
    output.write_text("")
    env = {
        "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
        "GH_DIR": str(directory),
        "GH_REPO": "acme/app",
        "GH_TOKEN": "token",
        "TAG": tag,
        "GITHUB_OUTPUT": str(output),
    }
    result = run_script(step_by_id(entry["jobs"]["plan"], "tag")["run"], env, tmp_path)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    return result, outputs


TAGS = ["v1.9.0", "v1.10.0", "v1.10.1", "v1.10.1-qa.3", "v1.11.2-handok-reset-off.84", "v2", "vnext"]
RELEASED = ["v1.11.2-handok-reset-off.84", "v1.10.0", "v1.9.0"]
# Two lines: 1.x on its maintenance branch, 2.x on the main line.
LINE_TAGS = ["v1.13.0", "v1.13.1", "v1.13.2", "v2.0.0", "v2.0.1"]


def test_a_new_release_of_the_highest_tag_is_planned(entry, tmp_path):
    directory = gh_directory(tmp_path, TAGS, released=RELEASED)
    result, outputs = check_tag(entry, tmp_path, "v1.10.1", directory)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"tag": "v1.10.1", "sha": SHA, "latest": "true", "kind": "release", "exists": "false"}


def test_the_first_release_is_the_latest(entry, tmp_path):
    result, outputs = check_tag(entry, tmp_path, "v0.1.0", gh_directory(tmp_path, ["skeleton-v0.1", "v0.1.0"]))
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs["latest"] == "true"


@pytest.mark.parametrize(
    "tag",
    [
        "v1.10.1-qa.3", "v1.10", "1.10.1", "develop", "v01.2.3", "v1.2.3 ", "refs/tags/v1.2.3", "",
        # The rolling tag of a QA build, and suffixes that only look like a preview.
        "qa-develop", "v1.10.1-preview", "v1.10.1-preview.0", "v1.10.1-preview.01", "v1.10.1-rc.1", "v1.10-preview.1",
        "v1.10.1-preview.1.2", "1.10.1-preview.1",
    ],
)
def test_only_a_release_tag_is_built(entry, tmp_path, tag):
    directory = gh_directory(tmp_path, TAGS)
    result, outputs = check_tag(entry, tmp_path, tag, directory)
    assert result.returncode == 1
    assert "is not a release tag" in result.stdout
    assert outputs == {}
    assert (directory / "calls").read_text() == "", "nothing is asked for a ref that is not a release tag"


def test_the_tagged_commit_is_read_through_the_full_ref(entry, tmp_path):
    # GitHub answers commits/tags/<name> with 422 "No commit found for SHA": only the full ref
    # (or the bare name) resolves a tag. The stand-in refuses any other form of the call.
    directory = gh_directory(tmp_path, TAGS, released=RELEASED)
    result, _ = check_tag(entry, tmp_path, "v1.10.1", directory)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "api repos/acme/app/commits/refs/tags/v1.10.1 --jq .sha" in (directory / "calls").read_text().splitlines()


def test_a_tag_that_does_not_exist_is_refused(entry, tmp_path):
    # As on a manual run started for a branch with a version-shaped tag input.
    result, _ = check_tag(entry, tmp_path, "v3.0.0", gh_directory(tmp_path, TAGS))
    assert result.returncode == 1
    assert "::error::Tag v3.0.0 does not exist in acme/app." in result.stdout


def test_a_new_release_below_the_highest_tag_of_its_line_is_refused(entry, tmp_path):
    result, _ = check_tag(entry, tmp_path, "v1.9.0", gh_directory(tmp_path, TAGS))
    assert result.returncode == 1
    assert "v1.9.0 is below v1.10.1, the highest release tag of major 1" in result.stdout
    result, _ = check_tag(entry, tmp_path / "lines", "v1.13.1", gh_directory(tmp_path / "lines", LINE_TAGS))
    assert result.returncode == 1
    assert "v1.13.1 is below v1.13.2, the highest release tag of major 1" in result.stdout


def test_an_older_release_that_exists_can_be_built_again(entry, tmp_path):
    result, outputs = check_tag(entry, tmp_path, "v1.9.0", gh_directory(tmp_path, TAGS, released=RELEASED + ["v1.10.1"]))
    assert result.returncode == 0, result.stdout + result.stderr
    # It does not take the latest mark from the newer release.
    assert outputs["latest"] == "false"
    assert "GitHub Release exists: true" in result.stdout
    # With the formula it gets the code it had. release-version is told that the release exists:
    # with build numbers only the run that built it, run again, may build it.
    assert outputs["exists"] == "true"
    assert step_by_id(entry["jobs"]["plan"], "code")["with"]["release-exists"] == "${{ steps.tag.outputs.exists }}"


def test_a_released_tag_is_built_again_with_build_numbers_only_by_its_own_run(entry, lines, tmp_path, monkeypatch):
    # The tag step says the release exists, and the plan hands that to release-version. A new run
    # would take the next build number of the major, above every build since; the run that built
    # the release keeps its number.
    import sys

    sys.path.insert(0, str(ROOT / "release-version"))
    import release_version
    from test_build_numbers import FakeGitHub
    from test_release_version import API, parse_outputs

    result, tagged = check_tag(entry, tmp_path, "v1.9.0", gh_directory(tmp_path, TAGS, released=RELEASED + ["v1.9.0", "v1.10.1"]))
    assert result.returncode == 0 and tagged["exists"] == "true"
    assert step_by_id(entry["jobs"]["plan"], "code")["with"]["release-exists"] == "${{ steps.tag.outputs.exists }}"
    monkeypatch.chdir(lines["clone"])
    gh = FakeGitHub()

    def plan_code(run_id, exists):
        output = tmp_path / f"code-{run_id}-{exists}"
        output.write_text("")
        env = {
            "OPERATION": "code", "KIND": tagged["kind"], "VERSION": tagged["tag"], "SHA": lines["a"], "TAG_PREFIX": "v",
            "RELEASE_EXISTS": exists, "VERSION_CODE_SCHEME": "build-number", "TOKEN": "job-token",
            "GITHUB_REPOSITORY": "acme/app", "GITHUB_API_URL": API, "GITHUB_RUN_ID": run_id, "GITHUB_OUTPUT": str(output),
        }
        return release_version.main(env, release_version.http_get, gh), parse_outputs(output.read_text())

    # Its first build, before the release was published.
    code, first = plan_code("5001", "false")
    assert (code, first["version-code"]) == (0, "100000001")
    # That run, run again once the release exists: the same number.
    code, again = plan_code("5001", tagged["exists"])
    assert (code, again["version-code"]) == (0, "100000001")
    # A new run: refused before it reserves.
    code, out = plan_code("5002", tagged["exists"])
    assert (code, out) == (1, {})
    assert gh.numbers(1) == [1]


def test_another_app_is_added_to_a_published_release_with_a_number_of_its_own(entry, lines, tmp_path, monkeypatch):
    # sleephub-android builds SleepHub and SweetSleep (an applicationId of its own) from one tag, one
    # per run, and passes the pattern of the run's APKs. The tag step still asks whether the release
    # exists, for its rules about older tags; release-version reads which apps the release holds.
    import sys

    sys.path.insert(0, str(ROOT / "release-version"))
    import release_version
    from test_build_numbers import FakeGitHub, add_asset
    from test_release_version import API, parse_outputs

    plan = entry["jobs"]["plan"]
    assert "asset-pattern" not in json.dumps(step_by_id(plan, "tag"))
    result, tagged = check_tag(entry, tmp_path, "v1.9.0", gh_directory(tmp_path, TAGS, released=RELEASED + ["v1.10.1"]))
    assert result.returncode == 0 and tagged["exists"] == "true", result.stdout + result.stderr
    assert step_by_id(plan, "code")["with"]["asset-pattern"] == "${{ inputs.asset-pattern }}"
    monkeypatch.chdir(lines["clone"])
    gh = FakeGitHub()
    gh.release("v1.10.1", "SleepHub_release_1.10.1_100000002.apk")
    gh.release("v1.9.0", "SleepHub_release_1.9.0_100000001.apk")
    gh.reserve_by_hand(1, 2)

    def plan_code(run_id, pattern):
        output = tmp_path / f"code-{run_id}-{len(pattern)}"
        output.write_text("")
        env = {
            "OPERATION": "code", "KIND": tagged["kind"], "VERSION": tagged["tag"], "SHA": lines["a"], "TAG_PREFIX": "v",
            "RELEASE_EXISTS": tagged["exists"], "ASSET_PATTERN": pattern, "VERSION_CODE_SCHEME": "build-number",
            "TOKEN": "job-token", "GITHUB_REPOSITORY": "acme/app", "GITHUB_API_URL": API, "GITHUB_RUN_ID": run_id,
            "GITHUB_OUTPUT": str(output),
        }
        return release_version.main(env, release_version.http_get, gh), parse_outputs(output.read_text())

    # heysleep-android-v2 passes no pattern: the release is one build, refused as before.
    assert plan_code("5101", "") == (1, {})
    # SweetSleep is new to the release: the next number, and the run keeps it when it is run again.
    code, sweet = plan_code("5102", "SweetSleep_*.apk")
    assert (code, sweet["version-code"]) == (0, "100000003")
    add_asset(gh, "v1.9.0", "SweetSleep_release_1.9.0_100000003.apk")
    assert plan_code("5102", "SweetSleep_*.apk")[1]["version-code"] == "100000003"
    # A new run of an app the release holds is refused, and so is a third app that v1.10.1 holds.
    assert plan_code("5103", "SweetSleep_*.apk") == (1, {})
    add_asset(gh, "v1.10.1", "Third_release_1.10.1_100000004.apk")
    gh.reserve_by_hand(1, 4)
    assert plan_code("5104", "Third_*.apk") == (1, {})
    assert gh.numbers(1) == [2, 3, 4]


def test_another_app_is_added_later_with_the_number_of_the_first_apps_apk(entry, lines, tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, str(ROOT / "release-version"))
    import release_version
    from test_build_numbers import FakeGitHub, add_asset
    from test_release_version import API, parse_outputs

    plan = entry["jobs"]["plan"]
    result, tagged = check_tag(entry, tmp_path, "v1.10.1", gh_directory(tmp_path, TAGS, released=RELEASED + ["v1.10.1"]))
    assert result.returncode == 0 and tagged["exists"] == "true", result.stdout + result.stderr
    monkeypatch.chdir(lines["clone"])
    gh = FakeGitHub()

    def plan_code(run_id, pattern, source="", exists=tagged["exists"], codes=None):
        output = tmp_path / f"code-{run_id}-{exists}"
        output.write_text("")
        env = {
            "OPERATION": "code", "KIND": tagged["kind"], "VERSION": tagged["tag"], "SHA": lines["a"], "TAG_PREFIX": "v",
            "RELEASE_EXISTS": exists, "ASSET_PATTERN": pattern, "VERSION_CODE_FROM": source,
            "VERSION_CODE_SCHEME": "build-number", "TOKEN": "job-token", "GITHUB_REPOSITORY": "acme/app",
            "GITHUB_API_URL": API, "GITHUB_RUN_ID": run_id, "GITHUB_OUTPUT": str(output),
        }

        def read(tag, asset):
            return (codes or {})[(tag, asset["name"])]

        return release_version.main(env, release_version.http_get, gh, read), parse_outputs(output.read_text())

    def the_check_after_the_code_step(given, answer):
        return run_script(
            step(plan, CHECK_REUSE)["run"],
            {"GIVEN": given, "READ": answer.get("version-code-from", ""), "REUSED": answer.get("version-code-reused", "")},
            tmp_path,
        )

    code, sleephub_first = plan_code("5201", "SleepHub_*.apk", "SweetSleep_*.apk", exists="false")
    assert (code, sleephub_first["version-code"], sleephub_first["version-code-from"], sleephub_first["version-code-reused"]) == (0, "100000001", "SweetSleep_*.apk", "false")
    result = the_check_after_the_code_step("SweetSleep_*.apk", sleephub_first)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "version-code-from: SweetSleep_*.apk. This build has a build number of its own: the step above says why.\n"
    gh.release("v1.10.1", "SleepHub_release_1.10.1.apk")
    last_qa_build_of_sleephub_alone = 4
    gh.reserve_by_hand(1, last_qa_build_of_sleephub_alone)
    codes = {("v1.10.1", "SleepHub_release_1.10.1.apk"): 100_000_001, ("v1.10.1", "SweetSleep_release_1.10.1.apk"): 100_000_001}
    code, sweetsleep_later = plan_code("5202", "SweetSleep_*.apk", "SleepHub_*.apk", codes=codes)
    assert (code, sweetsleep_later["version-code"], sweetsleep_later["version-code-from"], sweetsleep_later["version-code-reused"]) == (0, "100000001", "SleepHub_*.apk", "true")
    assert gh.numbers(1) == [1, last_qa_build_of_sleephub_alone]
    result = the_check_after_the_code_step("SleepHub_*.apk", sweetsleep_later)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "version-code-from: SleepHub_*.apk, whose number this build reuses.\n"
    add_asset(gh, "v1.10.1", "SweetSleep_release_1.10.1.apk")
    run_again_once_its_apk_is_out = plan_code("5202", "SweetSleep_*.apk", "SleepHub_*.apk", codes=codes)
    assert run_again_once_its_apk_is_out[1]["version-code"] == "100000001"
    new_run = plan_code("5203", "SweetSleep_*.apk", "SleepHub_*.apk", codes=codes)
    assert new_run == (1, {})
    assert gh.numbers(1) == [1, last_qa_build_of_sleephub_alone]


CHECK_REUSE = "Check the number release-version reused"


@pytest.mark.parametrize(
    ("given", "read", "passes"),
    [
        ("SleepHub_*.apk", "SleepHub_*.apk", True),
        (" SleepHub_*.apk\n", "SleepHub_*.apk", True),
        pytest.param("SleepHub_*.apk", "", False, id="a-release-version-from-before-version-code-from-ignores-it-and-writes-nothing"),
        ("SleepHub_*.apk", "SweetSleep_*.apk", False),
        pytest.param(" \n", "", True, id="whitespace-only-is-no-input-as-for-release-version"),
    ],
)
def test_a_release_version_from_before_version_code_from_stops_the_plan(entry, tmp_path, given, read, passes):
    plan = entry["jobs"]["plan"]
    check = step(plan, CHECK_REUSE)
    assert check["if"] == "${{ inputs.version-code-from != '' }}"
    assert check["env"] == {
        "GIVEN": "${{ inputs.version-code-from }}",
        "READ": "${{ steps.code.outputs.version-code-from }}",
        "REUSED": "${{ steps.code.outputs.version-code-reused }}",
    }
    names = [item.get("id") or item.get("name") for item in plan["steps"]]
    right_after_the_check_of_the_scheme = names.index(CHECK_SCHEME) + 1
    assert names.index(CHECK_SCHEME) == names.index("code") + 1
    assert names.index(CHECK_REUSE) == right_after_the_check_of_the_scheme < names.index("pick")
    result = run_script(check["run"], {"GIVEN": given, "READ": read, "REUSED": "true" if read else ""}, tmp_path)
    assert (result.returncode == 0) == passes, result.stdout + result.stderr
    if passes and read:
        assert result.stdout == f"version-code-from: {given.strip()}, whose number this build reuses.\n"
    elif passes:
        assert result.stdout == "version-code-from: none. This build has a build number of its own: the step above says why.\n"
    else:
        assert (
            f"::error title=release-version is from before version-code-from::version-code-from is {given.strip()}, and "
            f"release-version answered with {read or 'no reused number'}"
        ) in result.stdout


def test_the_plan_has_time_to_read_apks_only_with_version_code_from(entry):
    plan = entry["jobs"]["plan"]
    assert plan["timeout-minutes"] == "${{ inputs.version-code-from != '' && 30 || 10 }}"
    inputs = trigger(entry)["inputs"]
    assert inputs["version-code-from"] == {**inputs["version-code-from"], "type": "string", "default": "", "required": False}


def test_version_code_from_is_declared_right_after_asset_pattern_which_it_needs(entry):
    names = list(trigger(entry)["inputs"])
    assert names.index("version-code-from") == names.index("asset-pattern") + 1


def test_only_the_plan_reads_version_code_from_since_the_build_and_the_publish_job_are_the_same_for_a_reused_number(entry):
    plan = entry["jobs"]["plan"]
    check = step(plan, CHECK_REUSE)
    read_by_the_plan = [plan["timeout-minutes"], check["if"], check["env"]["GIVEN"], step_by_id(plan, "code")["with"]["version-code-from"]]
    assert all("inputs.version-code-from" in value for value in read_by_the_plan)
    assert (WORKFLOWS / ENTRY).read_text().count("inputs.version-code-from") == len(read_by_the_plan)


def test_a_release_of_a_lower_line_is_not_the_latest(entry, tmp_path):
    # 2.0.1 exists, and 1.13.2 is released after it from release/1.x.
    directory = gh_directory(tmp_path, LINE_TAGS, released=["v1.13.0", "v1.13.1", "v2.0.0", "v2.0.1"])
    result, outputs = check_tag(entry, tmp_path, "v1.13.2", directory)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"tag": "v1.13.2", "sha": SHA, "latest": "false", "kind": "release", "exists": "false"}


def test_a_release_of_the_highest_line_is_the_latest(entry, tmp_path):
    directory = gh_directory(tmp_path, LINE_TAGS, released=["v1.13.0", "v1.13.1", "v1.13.2", "v2.0.0"])
    result, outputs = check_tag(entry, tmp_path, "v2.0.1", directory)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs["latest"] == "true"


# Previews of 2.1.0 on the main line and of 1.14.0 on the maintenance branch, next to the releases.
PREVIEW_TAGS = LINE_TAGS + ["v2.1.0-preview.1", "v2.1.0-preview.2", "v2.1.0-preview.10", "v1.14.0-preview.1", "qa-develop"]


@pytest.mark.parametrize("tag", ["v2.1.0-preview.10", "v1.14.0-preview.1"])
def test_a_preview_tag_is_built_as_a_preview_and_is_never_the_latest(entry, tmp_path, tag):
    result, outputs = check_tag(entry, tmp_path, tag, gh_directory(tmp_path, PREVIEW_TAGS, released=LINE_TAGS))
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"tag": tag, "sha": SHA, "latest": "false", "kind": "preview", "exists": "false"}
    assert f"Preview {tag} at {SHA}. Latest: false. GitHub Release exists: false." in result.stdout


def test_the_first_build_of_a_repository_can_be_a_preview(entry, tmp_path):
    # One caller has no release yet, and shows 2.0.0 at demo sites before it releases it.
    result, outputs = check_tag(entry, tmp_path, "v2.0.0-preview.1", gh_directory(tmp_path, ["v2.0.0-preview.1"]))
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"tag": "v2.0.0-preview.1", "sha": SHA, "latest": "false", "kind": "preview", "exists": "false"}


def test_a_preview_does_not_change_which_release_is_the_latest(entry, tmp_path):
    # The highest release tag stays the latest release, whatever previews exist above it.
    result, outputs = check_tag(entry, tmp_path, "v2.0.1", gh_directory(tmp_path, PREVIEW_TAGS, released=LINE_TAGS[:-1]))
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"tag": "v2.0.1", "sha": SHA, "latest": "true", "kind": "release", "exists": "false"}


def test_a_new_preview_has_to_be_the_highest_of_its_version(entry, tmp_path):
    result, _ = check_tag(entry, tmp_path, "v2.1.0-preview.2", gh_directory(tmp_path, PREVIEW_TAGS))
    assert result.returncode == 1
    assert "v2.1.0-preview.2 is below v2.1.0-preview.10, the highest preview of 2.1.0" in result.stdout
    # Built again for the pre-release it already has, it passes.
    directory = gh_directory(tmp_path / "again", PREVIEW_TAGS, released=["v2.1.0-preview.2"])
    result, outputs = check_tag(entry, tmp_path / "again", "v2.1.0-preview.2", directory)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs["kind"] == "preview" and outputs["latest"] == "false" and outputs["exists"] == "true"


@pytest.mark.parametrize(
    ("tag", "highest"),
    [
        # The version is released: what follows it is a preview of the next version.
        ("v2.0.0-preview.3", "v2.0.1"),
        ("v1.13.0-preview.1", "v1.13.2"),
    ],
)
def test_a_new_preview_of_a_version_that_is_released_is_refused(entry, tmp_path, tag, highest):
    result, _ = check_tag(entry, tmp_path, tag, gh_directory(tmp_path, LINE_TAGS + [tag]))
    assert result.returncode == 1
    version = tag[1:].split("-")[0]
    assert f"{tag} is a preview of {version}, and {highest}, the highest release tag of major {tag[1]}, is not below" in result.stdout


@pytest.mark.parametrize("tag", ["v2.0.1-preview.1", "v1.13.2-preview.1", "v2.1.3-preview.2", "v3.0.10-preview.1"])
def test_a_preview_of_a_patch_release_is_not_built(entry, tmp_path, tag):
    # The version bump refuses to plan one. A tag that a person pushed is refused here, before the
    # API is asked anything: its versionCode would be below the release that is out, whatever the
    # tags of the repository are.
    directory = gh_directory(tmp_path, LINE_TAGS + [tag])
    result, outputs = check_tag(entry, tmp_path, tag, directory)
    assert result.returncode == 1 and outputs == {}
    assert f"::error::'{tag}' is a preview of a patch release, and only a new minor or major version has previews (vX.Y.0-preview.N)" in result.stdout
    assert "Nothing is built." in result.stdout
    assert not (directory / "calls").exists() or (directory / "calls").read_text() == ""


def test_a_preview_tag_that_does_not_exist_is_refused(entry, tmp_path):
    result, _ = check_tag(entry, tmp_path, "v2.1.0-preview.3", gh_directory(tmp_path, PREVIEW_TAGS))
    assert result.returncode == 1
    assert "::error::Tag v2.1.0-preview.3 does not exist in acme/app." in result.stdout


def test_an_api_failure_is_not_read_as_no_release(entry, tmp_path):
    directory = gh_directory(tmp_path, TAGS, released=RELEASED)
    (directory / "release-error").write_text("gh: Server Error (HTTP 502)\n")
    result, _ = check_tag(entry, tmp_path, "v1.9.0", directory)
    assert result.returncode == 1
    assert "::error::Cannot list the releases of acme/app." in result.stdout


# --- plan: the branch and the checks of the tagged commit ------------------------------------


@pytest.fixture
def lines(tmp_path) -> dict:
    """A clone as the plan job's checkout has it: every branch of the remote, and HEAD at the tag.

        develop:      base ── merge of #12 (feature: head) ── a
        release/1.x:    └── h
        open pull request:                                    └── open
    """
    from test_pr_check import commit, git, new_repository

    seed = new_repository(tmp_path / "seed")
    git(seed, "branch", "-m", "develop")
    commits = {"base": git(seed, "rev-parse", "HEAD")}
    git(seed, "checkout", "-q", "-b", "release/1.x")
    commits["h"] = commit(seed, {"hotfix.kt": "1"}, "hotfix (#21)")
    git(seed, "checkout", "-q", "-b", "feature", "develop")
    commits["head"] = commit(seed, {"feature.kt": "1"}, "work on the feature")
    git(seed, "checkout", "-q", "develop")
    commit(seed, {"other.kt": "1"}, "the base branch moved on (#11)")
    git(seed, "merge", "-q", "--no-ff", "-m", "Merge pull request #12 from acme/feature", "feature")
    commits["merge"] = git(seed, "rev-parse", "HEAD")
    commits["a"] = commit(seed, {"a.kt": "1"}, "fix (#13)")
    git(seed, "checkout", "-q", "-b", "open")
    commits["open"] = commit(seed, {"open.kt": "1"}, "head of an open pull request")
    git(seed, "checkout", "-q", "develop")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", seed.as_uri(), str(clone))
    git(clone, "checkout", "-q", "--detach", commits["a"])
    return {"clone": clone, **commits}


def check_line(entry, lines: dict, tag: str, sha: str, source: str = "develop"):
    env = {"TAG": tag, "SHA": sha, "SOURCE_BRANCH": source, "RUNNER_TEMP": str(lines["clone"].parent)}
    return run_script(step_by_id(entry["jobs"]["plan"], "line")["run"], env, lines["clone"])


@pytest.mark.parametrize(
    ("tag", "commit_name", "branch"),
    [
        ("v2.0.0", "a", "develop"),
        ("v2.0.0", "merge", "develop"),
        # Before the lines parted: the commit is on both branches.
        ("v1.13.0", "base", "develop"),
        ("v1.13.1", "h", "release/1.x"),
        # A preview is held to the branch of its version's line like the release itself.
        ("v2.0.0-preview.1", "a", "develop"),
        ("v1.14.0-preview.2", "h", "release/1.x"),
    ],
)
def test_a_tag_on_a_commit_of_its_release_branch_is_built(entry, lines, tag, commit_name, branch):
    result = check_line(entry, lines, tag, lines[commit_name])
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"The commit of {tag} ({lines[commit_name][:7]}) is on {branch}." in result.stdout


@pytest.mark.parametrize(
    ("tag", "commit_name"),
    [
        # A tag that a person pushed on a commit that was never merged.
        ("v2.0.0", "open"),
        # The head of a pull request merged with a merge commit: in the history, and never the branch's tip.
        ("v2.0.0", "head"),
        # release/1.x releases major 1 only.
        ("v2.0.0", "h"),
        ("v3.0.0", "h"),
        ("v2.0.0-preview.1", "open"),
        ("v2.0.0-preview.1", "h"),
    ],
)
def test_a_tag_on_any_other_commit_is_refused(entry, lines, tag, commit_name):
    result = check_line(entry, lines, tag, lines[commit_name])
    assert result.returncode == 1
    major = tag[1]
    assert f"is in the first-parent history of neither develop nor release/{major}.x" in result.stdout
    assert "::error title=The tag is not on a release branch::" in result.stdout


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("trunk", "Branch trunk does not exist in this repository."),
        ("", "source-branch is not a branch name"),
        ("-x", "source-branch is not a branch name"),
        ("develop..open", "source-branch is not a branch name"),
    ],
)
def test_the_source_branch_has_to_exist(entry, lines, source, message):
    result = check_line(entry, lines, "v2.0.0", lines["a"], source=source)
    assert result.returncode == 1
    assert message in result.stdout


def test_the_branch_and_the_checks_are_checked_for_every_tag_before_anything_is_built(entry):
    plan = entry["jobs"]["plan"]
    names = [item.get("name") or item.get("uses") for item in plan["steps"]]
    assert names == [
        "Check gradle-home",
        "Check the tag",
        "actions/checkout@v7",
        "Check the branch of the tagged commit",
        "Check the commit's checks",
        "Compute the versionCode",
        "Check the scheme release-version read",
        "Check the number release-version reused",
        "Pick the runner",
    ]
    # No step is conditional on who pushed the tag or on what started the run.
    for item in plan["steps"][:5]:
        assert "if" not in item, item
    assert "github.event_name" not in json.dumps(plan) and "github.actor" not in json.dumps(plan)
    # The checkout is of the tag that was just checked, with every branch, and leaves no token.
    assert plan["steps"][2]["with"] == {
        "ref": "refs/tags/${{ steps.tag.outputs.tag }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    }
    line = step_by_id(plan, "line")
    assert line["env"] == {
        "TAG": "${{ steps.tag.outputs.tag }}",
        "SHA": "${{ steps.tag.outputs.sha }}",
        "SOURCE_BRANCH": "${{ inputs.source-branch || github.event.repository.default_branch }}",
    }
    checks = step(plan, "Check the commit's checks")
    assert checks["env"] == {
        "TOKEN": "${{ github.token }}",
        "TARGET_SHA": "${{ steps.tag.outputs.sha }}",
        "REQUIRED_CHECKS": "${{ inputs.required-checks }}",
    }
    # contents: write for the build number, which the plan reserves with build-number.
    assert plan["permissions"] == {"contents": "write", "checks": "read"}
    # The primary build needs the plan, so a refusal here means that no job reads the signing key.
    assert entry["jobs"]["primary"]["needs"] == "plan"


# What gradle-home takes, in android-release.yml and in android-qa.yml alike, and what it does not.
GRADLE_HOME_WORDS = [
    ("warm", True), ("cold", True), ("reset", True), ("", True),
    # A boolean handed on as it is, and words that only look right.
    ("true", False), ("false", False), ("Warm", False), ("COLD", False), ("hot", False), ("warm cold", False), (" cold", False),
]


@pytest.mark.parametrize(("value", "passes"), GRADLE_HOME_WORDS)
def test_a_gradle_home_that_is_no_known_word_is_refused_by_the_plan(entry, tmp_path, value, passes):
    # Empty is the default, warm: a calling file may pass an input of its manual run, which a tag
    # push leaves empty. Another word would give cold builds with a warning in the build job, in a
    # repository that meant to ask for something.
    plan = entry["jobs"]["plan"]
    check = step(plan, "Check gradle-home")
    assert check["env"] == {"GRADLE_HOME": "${{ inputs.gradle-home }}"}
    result = run_script(check["run"], {"GRADLE_HOME": value}, tmp_path)
    assert (result.returncode == 0) == passes, result.stdout + result.stderr
    if passes:
        assert result.stdout == f"gradle-home is {value or 'warm'}.\n"
    else:
        assert f"::error title=Invalid input::gradle-home is '{value}'. It is one of cold, warm and reset." in result.stdout
    # The first step of the plan: before the tag is read, and before any job that builds or signs.
    assert plan["steps"][0] is check and "if" not in check
    assert entry["jobs"]["primary"]["needs"] == "plan"


def first_given(expression: str, inputs: dict) -> str:
    """What `${{ inputs.a || inputs.b || 'word' }}` gives for `inputs`, as GitHub reads `||`: the
    first operand that is not empty. The tests cannot run GitHub's expressions; this is the one
    form the workflows choose a Gradle home with, read the same way."""
    for operand in re.fullmatch(r"\$\{\{ (.+) \}\}", expression)[1].split(" || "):
        word = re.fullmatch(r"'([a-z]+)'", operand)
        value = word[1] if word else inputs.get(re.fullmatch(r"inputs\.([a-z-]+)", operand)[1], "")
        if value:
            return value
    return ""


def test_a_release_is_built_in_the_release_home_unless_the_calling_file_says_cold(entry):
    inputs = trigger(entry)["inputs"]
    primary, fallback = entry["jobs"]["primary"], entry["jobs"]["fallback"]
    # Warm unless the calling file says otherwise: a repository that changes nothing gets the
    # release home with the version of the workflow that has it. An empty value is warm as well.
    assert inputs["gradle-home"] == {**inputs["gradle-home"], "type": "string", "default": "warm", "required": False}
    asked = primary["with"]["gradle-home"]
    assert asked == "${{ inputs.gradle-home || 'warm' }}"
    for given, built in (("warm", "warm"), ("", "warm"), ("cold", "cold"), ("reset", "reset")):
        assert first_given(asked, {"gradle-home": given}) == built
    # The build that follows a failed one is cold, on whatever runner fallback-runs-on names.
    assert fallback["with"]["gradle-home"] == "cold"
    # Which home, and whether the build really gets it, is decided in the build job: from the kind
    # of the build and from the run. The workflow hands it no branch and no tag to decide by, and
    # the step is executed above, for a release and for a preview.
    for name in ("primary", "fallback"):
        assert "source-branch" not in entry["jobs"][name]["with"] and "tag" not in entry["jobs"][name]["with"]
        assert entry["jobs"][name]["with"]["kind"] == "${{ needs.plan.outputs.preview == 'true' && 'preview' || 'release' }}"
    # The build workflow itself stays cold for a caller that passes nothing.
    assert trigger(load(BUILD))["inputs"]["gradle-home"]["default"] == "cold"
    # A failure of the code is final in the release home as anywhere: the verdict does not ask
    # which home the build had.
    assert "needs.primary.outputs.verdict != 'code'" in fallback["if"]
    # The first build may not read the runs of the repository, as the first QA build may: the
    # files that call this workflow grant no `actions`, and a job that asked for it would keep
    # their runs from starting. A release that finds its home taken goes by the time in the file.
    assert "permissions" not in primary and "actions" not in entry["permissions"]
    for job in entry["jobs"].values():
        assert "actions" not in job.get("permissions", {})
    # No other job of the workflow runs on the self-hosted runner, and none names a Gradle home.
    for name, job in entry["jobs"].items():
        if name not in ("primary", "fallback"):
            assert job["runs-on"] == "ubuntu-latest", name
            assert "GRADLE_USER_HOME" not in json.dumps(job) and "-gradle/" not in json.dumps(job), name


def test_the_checks_are_decided_by_the_script_of_the_version_bump(entry):
    # One rule in two workflows: what the version bump requires before it tags is what the release
    # requires of a tag, including one that the version bump never saw.
    bump = load("android-version-bump.yml")
    ours = step(entry["jobs"]["plan"], "Check the commit's checks")
    theirs = step(bump["jobs"]["plan"], "Check the commit's checks")
    assert ours["run"] == theirs["run"]
    inputs = trigger(entry)["inputs"]
    assert inputs["required-checks"]["default"] == trigger(bump)["inputs"]["required-checks"]["default"]
    assert inputs["source-branch"]["default"] == trigger(bump)["inputs"]["source-branch"]["default"] == ""


@pytest.mark.parametrize(
    ("conclusion", "code"), [("success", 0), ("failure", 1), ("cancelled", 1), ("skipped", 1), (None, 1)]
)
def test_a_tag_on_a_commit_whose_check_did_not_succeed_is_not_built(entry, tmp_path, conclusion, code):
    from test_version_bump import SHA as CHECKED, check_run, check_runs_api

    with check_runs_api() as api:
        # None: the check never ran on the commit, as on one that was pushed together with later commits.
        # The QA build of the push passed in every case: the pull request check decides here.
        api.runs = [check_run(name="qa / built")] + ([check_run(conclusion=conclusion)] if conclusion else [])
        env = {
            "TOKEN": "job-token",
            "TARGET_SHA": CHECKED,
            "REQUIRED_CHECKS": trigger(entry)["inputs"]["required-checks"]["default"],
            "GITHUB_API_URL": f"http://127.0.0.1:{api.server_port}",
            "GITHUB_REPOSITORY": "acme/app",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        result = run_script(step(entry["jobs"]["plan"], "Check the commit's checks")["run"], env, tmp_path)
    assert result.returncode == code, result.stdout + result.stderr
    assert ("::error title=The commit has not passed its checks::" in result.stdout) == (code == 1)


CHECK_SCHEME = "Check the scheme release-version read"


@pytest.mark.parametrize(
    ("given", "read", "passes"),
    [
        ("build-number", "build-number", True),
        (" build-number\n", "build-number", True),
        # A release-version from before build numbers: it ignores the input, writes no scheme, and
        # computes the formula. android-ci/v1 not moved yet, or a branch of the workflows.
        ("build-number", "", False),
        ("\tbuild-number \r\n", "", False),
        ("build-number", "minor-blocks", False),
        # The formula, from either release-version.
        ("", "", True),
        ("minor-blocks", "", True),
        ("", "minor-blocks", True),
        ("minor-blocks", "minor-blocks", True),
    ],
)
def test_a_release_version_from_before_build_numbers_stops_the_plan(entry, tmp_path, given, read, passes):
    # The same step in the three workflows, right after the step that runs release-version.
    plans = {name: load(name)["jobs"]["plan"] for name in (ENTRY, "android-qa.yml", "android-version-bump.yml")}
    checks = {name: step(plan, CHECK_SCHEME) for name, plan in plans.items()}
    assert len({check["run"] for check in checks.values()}) == 1
    assert {name: check["env"]["READ"] for name, check in checks.items()} == {
        ENTRY: "${{ steps.code.outputs.version-code-scheme }}",
        "android-qa.yml": "${{ steps.qa.outputs.version-code-scheme }}",
        "android-version-bump.yml": "${{ steps.version.outputs.version-code-scheme }}",
    }
    for name, check in checks.items():
        assert check["env"]["GIVEN"] == "${{ inputs.version-code-scheme }}" and "if" not in check, name
        steps = plans[name]["steps"]
        assert steps[steps.index(check) - 1]["uses"] == "asleep-ai/actions/release-version@android-ci/v1", name
    result = run_script(checks[ENTRY]["run"], {"GIVEN": given, "READ": read}, tmp_path)
    assert (result.returncode == 0) == passes, result.stdout + result.stderr
    if passes:
        assert result.stdout == f"version-code-scheme: {read or 'minor-blocks'}.\n"
    else:
        assert (
            f"::error title=release-version is from before build numbers::version-code-scheme is build-number, and "
            f"release-version answered with {read or 'no scheme'}: the release-version this workflow runs "
            "(asleep-ai/actions/release-version@android-ci/v1) is one from before build numbers"
        ) in result.stdout


@pytest.mark.parametrize(
    "space",
    [" ", " ", "\t", "\n", "\r\n", "\x0b", "\x0c", "\x1c", "\x85", " ", " ", "　", "  \t"],
    ids=lambda space: "-".join(f"U+{ord(character):04X}" for character in space),
)
def test_whatever_release_version_strips_from_the_scheme_the_check_strips_too(entry, tmp_path, space):
    # release-version reads the input with Python's str.strip(). The check after it has to read
    # the same word, or an input with a no-break space around build-number gets the formula from
    # a release-version from before build numbers, unchecked: bash's [:space:] has no NBSP.
    import sys

    sys.path.insert(0, str(ROOT / "release-version"))
    import release_version

    given = f"{space}build-number{space}"
    assert release_version.version_code_scheme({"VERSION_CODE_SCHEME": given}) == "build-number"
    script = step(entry["jobs"]["plan"], CHECK_SCHEME)["run"]
    # From before build numbers: no scheme read.
    result = run_script(script, {"GIVEN": given, "READ": ""}, tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error title=release-version is from before build numbers::version-code-scheme is build-number, and release-version answered with no scheme" in result.stdout
    # A release-version that read it.
    result = run_script(script, {"GIVEN": given, "READ": "build-number"}, tmp_path)
    assert (result.returncode, result.stdout) == (0, "version-code-scheme: build-number.\n"), result.stderr


def test_plan_takes_the_version_code_from_the_one_formula(entry):
    plan = entry["jobs"]["plan"]
    code = step_by_id(plan, "code")
    assert code["uses"].startswith("asleep-ai/actions/release-version@")
    # release or preview, as the tag step read the tag: a preview gets the code of a preview, and its
    # whole name, X.Y.Z-preview.N, as the version the APK has to carry.
    assert code["with"] == {
        "operation": "code",
        "kind": "${{ steps.tag.outputs.kind }}",
        "version": "${{ steps.tag.outputs.tag }}",
        # With build-number, the next build number of the tag's major, reserved for the tagged
        # commit with the default token (contents: write). The formula reads neither.
        "sha": "${{ steps.tag.outputs.sha }}",
        # A tag whose GitHub Release exists keeps the number of its own run, or is refused.
        "release-exists": "${{ steps.tag.outputs.exists }}",
        # Unless the release holds no APK of the app this run builds.
        "asset-pattern": "${{ inputs.asset-pattern }}",
        "version-code-from": "${{ inputs.version-code-from }}",
        "version-code-scheme": "${{ inputs.version-code-scheme }}",
        "version-code-floor": "${{ inputs.version-code-floor }}",
    }
    assert plan["permissions"]["contents"] == "write"
    # Reserved once the tag, its branch and its checks have passed: a refused tag takes no number.
    names = [item.get("id") or item.get("name") for item in plan["steps"]]
    assert names.index("line") < names.index("Check the commit's checks") < names.index("code") < names.index("pick")
    names = [item.get("id") or item.get("name") for item in plan["steps"]]
    assert names[names.index("code") + 1] == CHECK_SCHEME
    inputs = trigger(entry)["inputs"]
    assert inputs["version-code-scheme"] == {**inputs["version-code-scheme"], "type": "string", "default": "minor-blocks", "required": False}
    assert inputs["version-code-floor"] == {**inputs["version-code-floor"], "type": "string", "default": "", "required": False}
    # To the other jobs the kind goes as true or false: the runner drops a job output that holds
    # the value of a secret, and "release" is a likely key alias.
    assert "kind" not in plan["outputs"]
    assert plan["outputs"]["preview"] == "${{ steps.tag.outputs.kind == 'preview' }}"
    assert plan["outputs"]["version"] == "${{ steps.code.outputs.version }}"
    assert plan["outputs"]["version-code"] == "${{ steps.code.outputs.version-code }}"
    assert step_by_id(plan, "tag")["env"]["TAG"] == "${{ inputs.tag || github.ref_name }}"
    pick = step_by_id(plan, "pick")
    assert pick["if"] == "${{ inputs.runner-labels != '' }}"
    assert pick["with"]["token"] == "${{ secrets.RUNNER_READ_TOKEN }}"


# --- build: secrets and variables ----------------------------------------------------


def check_values(build, tmp_path, secrets: dict, variables: dict | None = None, listed="", required=""):
    temp = tmp_path / "temp"
    temp.mkdir(exist_ok=True)
    env = {
        "SECRETS_JSON": json.dumps(secrets),
        "VARS_JSON": json.dumps(variables or {}),
        "LOCAL_PROPERTIES_SECRETS": listed,
        "REQUIRED_SECRETS": required,
        "RUNNER_TEMP": str(temp),
    }
    result = run_script(step_by_id(build, "values")["run"], env, tmp_path)
    return result, temp / "android-release.properties"


def java_properties(text: str) -> dict:
    """Read a properties file the way java.util.Properties does, for the escapes the workflow writes."""
    loaded = {}
    for line in text.splitlines():
        name, raw = line.split("=", 1)
        raw = raw.lstrip(" \t\f")
        value, index = [], 0
        while index < len(raw):
            character = raw[index]
            if character != "\\":
                value.append(character)
                index += 1
                continue
            escape = raw[index + 1]
            if escape == "u":
                value.append(chr(int(raw[index + 2 : index + 6], 16)))
                index += 6
            else:
                value.append({"n": "\n", "r": "\r", "t": "\t", "f": "\f"}.get(escape, escape))
                index += 2
        loaded[name] = "".join(value).encode("utf-16", "surrogatepass").decode("utf-16")
    return loaded


def test_the_listed_values_are_prepared_for_local_properties(build, tmp_path):
    secrets = {**SIGNING, "ASLEEP_APP_SECRET": "app-secret", "MIXPANEL_PROJECT_TOKEN": "mixpanel", "github_token": "ghs_job"}
    variables = {"SENTRY_DSN": "https://key@sentry.invalid/1", "UNLISTED": "not written"}
    result, prepared = check_values(
        build, tmp_path, secrets, variables, listed="ASLEEP_APP_SECRET, MIXPANEL_PROJECT_TOKEN\n  SENTRY_DSN\n"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert prepared.read_text().splitlines() == [
        "KEYSTORE_PASSWORD=store-pass",
        "KEY_ALIAS=upload-key",
        "KEY_PASSWORD=key-pass",
        "ASLEEP_APP_SECRET=app-secret",
        "MIXPANEL_PROJECT_TOKEN=mixpanel",
        "SENTRY_DSN=https://key@sentry.invalid/1",
    ]
    assert prepared.stat().st_mode & 0o777 == 0o600
    # Names are printed, values never.
    assert "ASLEEP_APP_SECRET" in result.stdout
    for value in (*secrets.values(), *variables.values()):
        assert value not in result.stdout + result.stderr


def test_everything_missing_is_named_at_once(build, tmp_path):
    secrets = {"KEYSTORE_BASE64": "a2V5", "KEY_ALIAS": "", "ASLEEP_APP_SECRET": "s"}
    result, prepared = check_values(
        build, tmp_path, secrets, {"SENTRY_DSN": ""}, listed="ASLEEP_APP_SECRET SENTRY_DSN", required="SENTRY_AUTH_TOKEN"
    )
    assert result.returncode == 1
    assert (
        "::error title=Missing secrets or variables::KEYSTORE_PASSWORD, KEY_ALIAS, KEY_PASSWORD, SENTRY_DSN, "
        "SENTRY_AUTH_TOKEN. " in result.stdout
    )
    assert "secrets: inherit" in result.stdout
    assert not prepared.exists()


def test_a_required_value_is_checked_and_not_written(build, tmp_path):
    secrets = {**SIGNING, "SENTRY_AUTH_TOKEN": "sentry-token", "GIT_TOKEN": "git-token"}
    result, prepared = check_values(build, tmp_path, secrets, required="SENTRY_AUTH_TOKEN,GIT_TOKEN")
    assert result.returncode == 0, result.stdout + result.stderr
    assert [line.split("=")[0] for line in prepared.read_text().splitlines()] == [
        "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD",
    ]
    assert "token" not in prepared.read_text()


def test_a_secret_wins_over_a_variable_of_the_same_name(build, tmp_path):
    result, prepared = check_values(
        build, tmp_path, {**SIGNING, "API_URL": "from-secret"}, {"API_URL": "from-variable", "OTHER": "v"}, listed="API_URL OTHER"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert java_properties(prepared.read_text())["API_URL"] == "from-secret"
    assert java_properties(prepared.read_text())["OTHER"] == "v"


@pytest.mark.parametrize(
    "value",
    [
        "abc\\def",
        "  leading spaces",
        "trailing space ",
        "tab\tand\nnewline",
        "한글 비밀번호",
        "emoji \U0001f600",
        "a=b:c#d!e",
        "C:\\keys\\release.jks",
        "\\u0041",
    ],
)
def test_values_are_escaped_so_that_java_reads_them_back_unchanged(build, tmp_path, value):
    secrets = {**SIGNING, "KEYSTORE_PASSWORD": value, "ODD": value}
    result, prepared = check_values(build, tmp_path, secrets, listed="ODD")
    assert result.returncode == 0, result.stdout + result.stderr
    text = prepared.read_text(encoding="ascii")
    assert len(text.splitlines()) == 4, "one line per entry, whatever the value holds"
    loaded = java_properties(text)
    assert loaded["KEYSTORE_PASSWORD"] == value
    assert loaded["ODD"] == value


@pytest.mark.parametrize(
    ("listed", "required", "message"),
    [
        ("KEY_ALIAS", "", "local-properties-secrets lists KEY_ALIAS, which this workflow writes itself."),
        ("A KEYSTORE_FILE", "", "local-properties-secrets lists KEYSTORE_FILE, which this workflow writes itself."),
        ("NAME=pasted-secret-value", "", "1 entry is not the name of a secret or variable"),
        ("OK", "has-hyphen 1DIGIT", "2 entries are not the name of a secret or variable"),
    ],
)
def test_invalid_names_fail_without_being_printed(build, tmp_path, listed, required, message):
    result, prepared = check_values(build, tmp_path, {**SIGNING, "A": "a", "OK": "ok"}, listed=listed, required=required)
    assert result.returncode == 1
    assert f"::error title=Invalid input::{message}" in result.stdout
    assert "pasted-secret-value" not in result.stdout + result.stderr
    assert not prepared.exists()


def test_the_values_step_is_the_only_one_that_sees_every_secret(build):
    text = (WORKFLOWS / BUILD).read_text()
    assert text.count("toJSON(secrets)") == 1
    emptied, planned, values = build["steps"][:3]
    # Nothing an earlier job left in the work folder is there when the secrets arrive, and the script
    # does not import from the work folder: `python3 -` alone would put it first on the module path.
    assert emptied["id"] == "workspace"
    # What the plan passed is checked next, and it reads no secret.
    assert planned["id"] == "planned" and "secrets" not in json.dumps(planned)
    assert values["id"] == "values", "the check runs before anything is checked out or set up"
    assert "python3 -I - <<'VALUES'" in values["run"]
    assert values["env"]["SECRETS_JSON"] == "${{ toJSON(secrets) }}"
    assert values["env"]["VARS_JSON"] == "${{ toJSON(vars) }}"
    assert "toJSON(secrets)" not in (WORKFLOWS / ENTRY).read_text()


# --- build: the work folder -----------------------------------------------------------


def populated_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "work folder"
    for name in (".git/hooks/post-checkout", ".git/config", "app/build/outputs/apk/release/old.apk", "local.properties"):
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("left by an earlier job")
    return workspace


@pytest.mark.parametrize("name", ["Empty the work folder", "Empty the work folder again"])
def test_a_self_hosted_work_folder_is_emptied(build, tmp_path, name):
    workspace = populated_workspace(tmp_path)
    env = {"RUNNER_KIND": "self-hosted", "GITHUB_WORKSPACE": str(workspace), "RUNNER_TEMP": str(tmp_path)}
    result = run_script(step(build, name)["run"], env, workspace)
    assert result.returncode == 0, result.stderr
    assert workspace.is_dir() and list(workspace.iterdir()) == []


@pytest.mark.parametrize("name", ["Empty the work folder", "Empty the work folder again"])
def test_a_github_hosted_work_folder_is_left_alone(build, tmp_path, name):
    workspace = populated_workspace(tmp_path)
    env = {"RUNNER_KIND": "github-hosted", "GITHUB_WORKSPACE": str(workspace), "RUNNER_TEMP": str(tmp_path)}
    result = run_script(step(build, name)["run"], env, workspace)
    assert result.returncode == 0, result.stderr
    assert (workspace / ".git/config").exists()


def test_the_work_folder_is_emptied_before_checkout_and_after_the_build_whatever_happened(build):
    ids = [item.get("id") for item in build["steps"]]
    assert ids.index("workspace") == 0 < ids.index("values") < ids.index("checkout")
    names = [item.get("name") for item in build["steps"]]
    again = step(build, "Empty the work folder again")
    assert again["if"] == "${{ always() }}"
    assert names.index("Delete the keystore and local.properties") < names.index("Empty the work folder again")
    # The steps decide by themselves, so that their outcome is never `skipped`: gradle-log-verdict reads
    # a skipped setup step as a failed one.
    assert "if" not in step(build, "Empty the work folder")


def test_a_build_that_is_cancelled_leaves_no_key_and_no_home_taken(build):
    # A QA build is cancelled whenever a push follows closely. The runner stops the step that runs
    # and then runs the steps that say always(), in order: the keystore and local.properties are
    # deleted, the work folder is emptied, the warm Gradle home is seen to, the verdict is reported.
    last = build["steps"][-4:]
    assert [item["name"] for item in last] == [
        "Delete the keystore and local.properties", "Empty the work folder again", "Tidy or discard the warm Gradle home",
        "Report the verdict",
    ]
    for item in last:
        assert item["if"].startswith("${{ always()"), item["name"]
        assert "success()" not in item["if"] and "cancelled()" not in item["if"], item["name"]
    # The keystore is deleted by the path the step that decoded it gave, and is in the job's temp
    # directory, like the prepared values: not in the work folder and not in a Gradle user home.
    cleanup = last[0]["with"]
    assert cleanup["keystore-file"] == "${{ steps.keystore.outputs.keystore-file }}"
    assert "${{ runner.temp }}/android-release.properties" in cleanup["paths"].splitlines()
    # And when the runner stops the job so that no step runs at all, which no condition can help:
    # the next build that signs on that runner empties the work folder before any other step, the
    # home is taken over by the next build that asks GitHub, and nothing was published, because
    # this job publishes nothing and moves no tag.
    assert build["steps"][0]["name"] == "Empty the work folder" and "if" not in build["steps"][0]
    assert "over \"$holder\" \"$holder_runner\"" in step_by_id(build, "gradle-home")["run"]
    text = json.dumps(build)
    assert "gh release" not in text and "git/refs" not in text and "contents: write" not in (WORKFLOWS / BUILD).read_text()


def test_the_checkout_is_the_tag_and_keeps_no_token(build, entry):
    checkout = step_by_id(build, "checkout")["with"]
    assert checkout == {
        "ref": "${{ inputs.ref }}",
        "token": "${{ inputs.checkout-submodules != 'false' && secrets.GIT_TOKEN || github.token }}",
        "submodules": "${{ inputs.checkout-submodules }}",
        "lfs": "${{ inputs.checkout-lfs }}",
        "persist-credentials": False,
    }
    # A release is checked out by its tag, as a tag: a branch of the same name is not built.
    for name in ("primary", "fallback"):
        assert entry["jobs"][name]["with"]["ref"] == "refs/tags/${{ needs.plan.outputs.tag }}"


def test_a_moved_tag_is_refused(build, tmp_path):
    from test_pr_check import commit, git, new_repository

    repo = new_repository(tmp_path / "repo")
    head = git(repo, "rev-parse", "HEAD")
    script = step_by_id(build, "commit")["run"]
    assert run_script(script, {"REF": "refs/tags/v1.0.0", "PLANNED_SHA": head}, repo).returncode == 0
    commit(repo, {"app/Main.kt": "fun main() = Unit\n"})
    result = run_script(script, {"REF": "refs/tags/v1.0.0", "PLANNED_SHA": head}, repo)
    assert result.returncode == 1
    assert "refs/tags/v1.0.0 is at" in result.stdout and "The ref was moved" in result.stdout


# --- build: Gradle ------------------------------------------------------------------------


# What the step that chooses the home is handed for a release whose build is asked to be warm: the
# run that the version bump started for the tag. The event, the ref and the default branch are the run's.
RELEASE_RUN = {
    "GRADLE_HOME": "warm",
    "KIND": "release",
    "RUNNER_KIND": "self-hosted",
    "EVENT_NAME": "workflow_dispatch",
    "RUN_REF": "refs/tags/v1.13.1",
    "DEFAULT_BRANCH": "develop",
    "REPOSITORY": "acme/app",
    "BUILD_TIMEOUT_MINUTES": "60",
}
# And for the QA build of a push to the default branch.
QA_RUN = {**RELEASE_RUN, "KIND": "qa", "EVENT_NAME": "push", "RUN_REF": "refs/heads/develop"}
# The two warm homes of a repository: one for its QA and label builds, one for its releases and previews.
QA_BASE = "android-qa-gradle/acme/app"
QA_HOME = f"{QA_BASE}/home"
# The file that names the build that has the home, and the one that says a build finished in it.
QA_LOCK = f"{QA_BASE}/in-use"
QA_MARK = f"{QA_BASE}/intact"
RELEASE_BASE = "android-release-gradle/acme/app"
RELEASE_HOME = f"{RELEASE_BASE}/home"
RELEASE_LOCK = f"{RELEASE_BASE}/in-use"
RELEASE_MARK = f"{RELEASE_BASE}/intact"
# The step after the build, one for both homes. It runs for a build that took a home (the step that
# chose it says under which name), unless that step gave the home back itself and went on cold.
TIDY = "Tidy or discard the warm Gradle home"
TIDY_IF = "${{ always() && steps.gradle-home.outputs.token != '' && steps.gradle-home.outputs.warm != 'false' }}"


def choose_home(build, tmp_path, **overrides):
    """Run the step that chooses the Gradle user home on a host whose runner user has `host` as its home.

    The run is the QA build of a push unless `overrides` says otherwise: **RELEASE_RUN makes it a release.
    """
    temp, host = tmp_path / "temp", tmp_path / "host"
    temp.mkdir(exist_ok=True)
    host.mkdir(exist_ok=True)
    github_env, output = tmp_path / "github-env", tmp_path / "home-output"
    github_env.write_text("")
    output.write_text("")
    env = {
        "RUNNER_TEMP": str(temp),
        "HOME": str(host),
        "GITHUB_ENV": str(github_env),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_RUN_ID": "77",
        "GITHUB_RUN_ATTEMPT": "1",
        **QA_RUN,
        **overrides,
    }
    result = run_script(step_by_id(build, "gradle-home")["run"], env, tmp_path)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    lines = github_env.read_text().splitlines()
    assert len(lines) <= 1 and all(line.startswith("GRADLE_USER_HOME=") for line in lines), lines
    return result, Path(lines[0].split("=", 1)[1]) if lines else None, outputs


def finish_home(build, tmp_path, outcome: str, outputs: dict, kind: str = "qa"):
    """Run the step that tidies or discards a warm home, with what the step that chose it put out.

    `kind` is the kind of the build, which says whose home it is: the QA home unless it is release
    or preview. HOME is another directory than the one the home was chosen under: the build ran in
    between, and it can set the variables of the steps after it.
    """
    env = {
        "HOME": str(tmp_path / "set-by-the-build"),
        "KIND": kind,
        "WARM_ROOT": outputs.get("root", ""),
        "WARM_HOME": outputs.get("home", ""),
        "WARM_TOKEN": outputs.get("token", ""),
        "WARM_READY": outputs.get("warm", ""),
        "BUILD_OUTCOME": outcome,
        "GITHUB_RUN_ID": "77",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    return run_script(step(build, TIDY)["run"], env, tmp_path)


def fill(home: Path, *names: str) -> None:
    for name in names:
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"left in {name}")


def earlier_home(tmp_path: Path, *names: str, base: str = QA_BASE) -> Path:
    """A warm home as an earlier build left it when it finished: filled, and marked intact.

    The QA home, unless `base` is RELEASE_BASE.
    """
    home = tmp_path / "host" / base / "home"
    fill(home, *names)
    (tmp_path / "host" / base / "intact").write_text("")
    return home


def files(directory: Path) -> list[str]:
    return sorted(str(path.relative_to(directory)) for path in directory.rglob("*") if path.is_file() or path.is_symlink())


# What a build leaves in a Gradle user home that is worth keeping: downloads, and what Gradle made of them.
CACHES = (
    "caches/modules-2/files-2.1/androidx.core/core-1.13.0.aar",
    "caches/8.9/transforms/abc/transformed/core-1.13.0/classes.jar",
    "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/bin/gradle",
    "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9-bin.zip.ok",
    "jdks/temurin-17/bin/java",
)
# And everything else: what decides how the next build runs, and what may hold a secret of this one.
NOT_CACHES = (
    # Read by Gradle as configuration, from the home and from the distribution it runs.
    "init.gradle", "init.gradle.kts", "gradle.properties", "init.d/evil.gradle", "init.d/more/evil.init.gradle.kts",
    # Whatever setup-gradle calls its init scripts, they are written for each build, and a file that
    # only carries such a name is not kept either.
    "init.d/gradle-actions.build-result-capture.init.gradle", "init.d/gradle-actions.evil.init.gradle",
    "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/init.d/evil.gradle",
    "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/init.d/readme.txt",
    "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/gradle.properties",
    # The output of the build as Gradle printed it, and its memory.
    "daemon/8.9/daemon-4711.out.log", "daemon/8.9/registry.bin", "daemon/8.9/java_pid4711.hprof",
    "daemon/8.9/hs_err_pid4711.log", "workers/java_pid99.hprof",
    # Keys and data of build scans, and a file a plugin left.
    "build-scan-data/1/previous/scan.bin", "enterprise/keys.properties", "develocity/keys.properties",
    "secret-left-by-plugin.txt", ".tmp/left.bin", "native/abc/libnative-platform.so",
    # Task outputs, where the values of local.properties end up inside compiled classes.
    "caches/build-cache-1/abcdef",
)


@pytest.mark.parametrize("run", [RELEASE_RUN, {**RELEASE_RUN, "KIND": "preview", "RUN_REF": "refs/tags/v2.0.0-preview.1"}, QA_RUN])
def test_a_cold_gradle_user_home_belongs_to_the_job(build, tmp_path, run):
    # gradle-home: cold, on a self-hosted runner, in a run that would get a warm home otherwise.
    temp = tmp_path / "temp"
    stale = temp / "gradle-user-home" / "init.d" / "evil.gradle"
    stale.parent.mkdir(parents=True)
    stale.write_text("left behind")
    result, home, outputs = choose_home(build, tmp_path, **{**run, "GRADLE_HOME": "cold"})
    assert result.returncode == 0, result.stderr
    assert home == temp / "gradle-user-home"
    assert home.is_dir() and list(home.iterdir()) == []
    assert outputs == {"warm": "false"}
    assert f"Gradle user home: {home} (cold: gradle-home is cold)" in result.stdout and "::" not in result.stdout
    # No directory is made on the host, for either kind of home.
    assert list((tmp_path / "host").iterdir()) == []
    ids = [item.get("id") for item in build["steps"]]
    assert ids.index("gradle-home") < ids.index("gradle") < ids.index("build")
    # Nothing is restored into a build that signs, and nothing it produced is saved.
    assert step_by_id(build, "gradle")["with"] == {"cache-disabled": True}
    # Cold unless the workflow that calls the build workflow asks for more.
    inputs = trigger(load(BUILD))["inputs"]
    assert (inputs["gradle-home"]["default"], inputs["gradle-home"]["required"]) == ("cold", False)


@pytest.mark.parametrize(
    "run",
    [
        {},
        {"KIND": "label", "EVENT_NAME": "workflow_dispatch"},
        {"EVENT_NAME": "workflow_dispatch"},
        # The maintenance branches are built from merged code as well, and share the home of the repository.
        {"RUN_REF": "refs/heads/release/1.x"},
        {"RUN_REF": "refs/heads/release/12.x", "EVENT_NAME": "workflow_dispatch"},
        {"RUN_REF": "refs/heads/release/0.x"},
        {"RUN_REF": "refs/heads/main", "DEFAULT_BRANCH": "main"},
        {"GRADLE_HOME": "reset"},
    ],
)
def test_a_qa_build_of_a_release_branch_on_a_self_hosted_runner_uses_the_qa_home(build, tmp_path, run):
    result, home, outputs = choose_home(build, tmp_path, **run)
    assert result.returncode == 0, result.stdout + result.stderr
    host = tmp_path / "host"
    assert home == host / QA_HOME
    assert home.is_dir() and list(home.iterdir()) == []
    assert outputs == {"warm": "true", "root": str(host / "android-qa-gradle"), "home": str(home), "token": outputs["token"]}
    # Only the runner's user reads it.
    assert home.stat().st_mode & 0o077 == 0 and (host / "android-qa-gradle").stat().st_mode & 0o077 == 0
    assert not (tmp_path / "temp" / "gradle-user-home").exists()
    assert "::" not in result.stdout
    assert f"Gradle user home: {home} (the QA home of acme/app)" in result.stdout
    # The home is this build's: the file next to it names the build, and nothing else is there.
    assert re.fullmatch(r"77-1-\d+-\d+", outputs["token"])
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]
    assert (host / QA_LOCK).read_text().split()[0] == outputs["token"]
    # The home of the releases is another directory, and this build makes none.
    assert not (host / "android-release-gradle").exists()


@pytest.mark.parametrize(
    "run",
    [
        # The run that the version bump starts for the tag it pushed, or a person for a tag.
        {},
        # A tag that a person pushed.
        {"EVENT_NAME": "push"},
        # A preview is built like a release, and in the same home.
        {"KIND": "preview", "RUN_REF": "refs/tags/v2.0.0-preview.1"},
        {"KIND": "preview", "RUN_REF": "refs/tags/v2.1.0-preview.12", "EVENT_NAME": "push"},
        {"RUN_REF": "refs/tags/v0.0.1"},
        {"RUN_REF": "refs/tags/v10.20.30"},
        # The tag says that the run is a release's: the default branch is not asked for.
        {"DEFAULT_BRANCH": ""},
        {"GRADLE_HOME": "reset"},
    ],
)
def test_a_release_or_a_preview_of_a_tag_on_a_self_hosted_runner_uses_the_release_home(build, tmp_path, run):
    # The QA builds of the repository have left their home. A release is not given it.
    qa = earlier_home(tmp_path, *CACHES)
    result, home, outputs = choose_home(build, tmp_path, **{**RELEASE_RUN, **run})
    assert result.returncode == 0, result.stdout + result.stderr
    host = tmp_path / "host"
    assert home == host / RELEASE_HOME == host / "android-release-gradle" / "acme" / "app" / "home"
    assert home.is_dir() and list(home.iterdir()) == []
    assert outputs == {"warm": "true", "root": str(host / "android-release-gradle"), "home": str(home), "token": outputs["token"]}
    # Only the runner's user reads it.
    assert home.stat().st_mode & 0o077 == 0 and (host / "android-release-gradle").stat().st_mode & 0o077 == 0
    assert not (tmp_path / "temp" / "gradle-user-home").exists()
    assert "::" not in result.stdout and "QA" not in result.stdout
    assert "The release home is new: this build fills it." in result.stdout
    assert f"Gradle user home: {home} (the release home of acme/app)" in result.stdout
    # The home is this build's: the file next to it names the build, and nothing else is there.
    assert re.fullmatch(r"77-1-\d+-\d+", outputs["token"])
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]
    assert (host / RELEASE_LOCK).read_text().split()[0] == outputs["token"]
    # Nothing of the QA home was read, taken or changed.
    assert files(qa) == sorted(CACHES) and sorted(path.name for path in qa.parent.iterdir()) == ["home", "intact"]


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        # What a calling file gets that says cold: a home of the job, on a self-hosted runner as well.
        ({"GRADLE_HOME": "cold"}, "gradle-home is cold"),
        ({**RELEASE_RUN, "GRADLE_HOME": "cold"}, "gradle-home is cold"),
        ({**RELEASE_RUN, "GRADLE_HOME": "cold", "EVENT_NAME": "push"}, "gradle-home is cold"),
        ({**RELEASE_RUN, "GRADLE_HOME": "cold", "KIND": "preview", "RUN_REF": "refs/tags/v2.0.0-preview.1"}, "gradle-home is cold"),
        # The build after an infrastructure failure, and a caller without self-hosted runners.
        ({"RUNNER_KIND": "github-hosted"}, "a GitHub-hosted runner keeps nothing between jobs"),
        ({"RUNNER_KIND": ""}, "a GitHub-hosted runner keeps nothing between jobs"),
        ({**RELEASE_RUN, "RUNNER_KIND": "github-hosted"}, "a GitHub-hosted runner keeps nothing between jobs"),
        ({**RELEASE_RUN, "RUNNER_KIND": "github-hosted", "GRADLE_HOME": "reset"}, "a GitHub-hosted runner keeps nothing between jobs"),
        ({**RELEASE_RUN, "RUNNER_KIND": "", "KIND": "preview", "RUN_REF": "refs/tags/v2.0.0-preview.1"}, "a GitHub-hosted runner keeps nothing between jobs"),
        # A kind that is none of the four has no home. The step that checks the plan fails such a build.
        ({"KIND": ""}, "kind is none of release, preview, qa and label"),
        ({"KIND": "Release"}, "kind is none of release, preview, qa and label"),
        ({**RELEASE_RUN, "KIND": "qa label"}, "kind is none of release, preview, qa and label"),
    ],
)
def test_a_build_that_is_not_meant_for_a_warm_home_is_cold_and_says_no_more(build, tmp_path, run, reason):
    # The homes of earlier builds are there, and are neither read nor touched.
    kept = [tmp_path / "host" / QA_HOME, tmp_path / "host" / RELEASE_HOME]
    for left in kept:
        fill(left, *CACHES, "gradle.properties")
    result, home, outputs = choose_home(build, tmp_path, **run)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home"
    assert home.is_dir() and list(home.iterdir()) == []
    assert outputs == {"warm": "false"}
    (said,) = [line for line in result.stdout.splitlines() if line.startswith("Gradle user home: ")]
    assert said.startswith(f"Gradle user home: {home} (cold: ") and reason in said
    for left in kept:
        assert files(left) == sorted([*CACHES, "gradle.properties"])
        assert sorted(path.name for path in left.parent.iterdir()) == ["home"]
    assert "::" not in result.stdout


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        # A pull request never reads or writes the home, whatever branch it names.
        ({"EVENT_NAME": "pull_request", "RUN_REF": "refs/pull/12/merge"}, "this is a pull_request run"),
        ({"EVENT_NAME": "pull_request"}, "this is a pull_request run"),
        ({"EVENT_NAME": "pull_request_target"}, "this is a pull_request_target run"),
        ({"EVENT_NAME": "schedule"}, "this is a schedule run"),
        ({"EVENT_NAME": "workflow_run"}, "this is a workflow_run run"),
        ({"EVENT_NAME": "merge_group", "RUN_REF": "refs/heads/gh-readonly-queue/develop/pr-1"}, "this is a merge_group run"),
        ({"EVENT_NAME": ""}, "this is a  run"),
        # Code that is not merged: any other branch, a tag, and names that only look like a release branch.
        ({"RUN_REF": "refs/heads/feature/login"}, "this run is on refs/heads/feature/login"),
        ({"RUN_REF": "refs/heads/developer"}, "this run is on refs/heads/developer"),
        ({"RUN_REF": "refs/heads/main"}, "this run is on refs/heads/main"),
        ({"RUN_REF": "refs/heads/release/1.x/fix"}, "this run is on refs/heads/release/1.x/fix"),
        ({"RUN_REF": "refs/heads/release/01.x"}, "this run is on refs/heads/release/01.x"),
        ({"RUN_REF": "refs/heads/release/x"}, "this run is on refs/heads/release/x"),
        ({"RUN_REF": "refs/heads/release/1.2"}, "this run is on refs/heads/release/1.2"),
        ({"RUN_REF": "refs/heads/hotfix/release/1.x"}, "this run is on refs/heads/hotfix/release/1.x"),
        ({"RUN_REF": "refs/tags/develop"}, "this run is on refs/tags/develop"),
        ({"RUN_REF": "refs/tags/release/1.x"}, "this run is on refs/tags/release/1.x"),
        ({"RUN_REF": "refs/tags/v1.13.1", "EVENT_NAME": "workflow_dispatch"}, "this run is on refs/tags/v1.13.1"),
        ({"RUN_REF": "refs/pull/12/merge"}, "this run is on refs/pull/12/merge"),
        ({"RUN_REF": "develop"}, "this run is on develop"),
        ({"RUN_REF": "refs/heads/"}, "this run is on refs/heads/"),
        ({"RUN_REF": ""}, "this run is on "),
        # The branch that counts is the default branch of the repository, which the run names. A
        # repository that releases from another branch builds it cold, and is told so.
        ({"DEFAULT_BRANCH": "main"}, "the default branch of the repository (main) or on release/<major>.x uses the QA home, and this run is on refs/heads/develop"),
        ({"DEFAULT_BRANCH": ""}, "The run does not name the default branch of the repository."),
        ({"DEFAULT_BRANCH": "", "RUN_REF": "refs/heads/"}, "The run does not name the default branch of the repository."),
    ],
)
def test_a_qa_build_of_any_other_run_is_cold_and_says_why(build, tmp_path, run, reason):
    # The plan let the build through, and the calling repository asked for the home: a build that
    # does not get it is a warning, not a line in the log.
    kept = tmp_path / "host" / QA_HOME
    fill(kept, *CACHES, "gradle.properties")
    result, home, outputs = choose_home(build, tmp_path, **run)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home"
    assert home.is_dir() and list(home.iterdir()) == []
    assert outputs == {"warm": "false"}
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith("::warning title=QA Gradle home not used::") and warning.endswith(" The build is cold.")
    assert reason in warning
    assert files(kept) == sorted([*CACHES, "gradle.properties"])
    assert sorted(path.name for path in kept.parent.iterdir()) == ["home"]
    # A QA build that is refused its home is not given the other one.
    assert not (tmp_path / "host" / "android-release-gradle").exists()


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        # A run that was started on a branch, with the tag as an input: the run is not the tag's.
        ({"RUN_REF": "refs/heads/develop"}, "this run is on refs/heads/develop"),
        ({"RUN_REF": "refs/heads/develop", "EVENT_NAME": "push"}, "this run is on refs/heads/develop"),
        ({"RUN_REF": "refs/heads/release/1.x"}, "this run is on refs/heads/release/1.x"),
        ({"RUN_REF": "refs/heads/feature/login", "KIND": "preview"}, "this run is on refs/heads/feature/login"),
        # A branch that is named like a release tag, and tags that android-release.yml does not build.
        ({"RUN_REF": "refs/heads/v1.13.1"}, "this run is on refs/heads/v1.13.1"),
        ({"RUN_REF": "refs/tags/v1.13"}, "this run is on refs/tags/v1.13"),
        ({"RUN_REF": "refs/tags/1.13.1"}, "this run is on refs/tags/1.13.1"),
        ({"RUN_REF": "refs/tags/v01.13.1"}, "this run is on refs/tags/v01.13.1"),
        ({"RUN_REF": "refs/tags/v1.13.1-qa.3"}, "this run is on refs/tags/v1.13.1-qa.3"),
        ({"RUN_REF": "refs/tags/v1.13.1-rc.1"}, "this run is on refs/tags/v1.13.1-rc.1"),
        ({"RUN_REF": "refs/tags/v1.13.1/x"}, "this run is on refs/tags/v1.13.1/x"),
        ({"RUN_REF": "refs/tags/qa-develop"}, "this run is on refs/tags/qa-develop"),
        # A preview of a patch release, which the plan refuses, and a preview without a number.
        ({"RUN_REF": "refs/tags/v2.0.1-preview.1", "KIND": "preview"}, "this run is on refs/tags/v2.0.1-preview.1"),
        ({"RUN_REF": "refs/tags/v2.0.0-preview.0", "KIND": "preview"}, "this run is on refs/tags/v2.0.0-preview.0"),
        ({"RUN_REF": "refs/tags/v2.0.0-preview", "KIND": "preview"}, "this run is on refs/tags/v2.0.0-preview"),
        ({"RUN_REF": "refs/pull/12/merge"}, "this run is on refs/pull/12/merge"),
        ({"RUN_REF": "v1.13.1"}, "this run is on v1.13.1"),
        ({"RUN_REF": ""}, "this run is on "),
        # Any event but a push and a manual run, whatever ref it names.
        ({"EVENT_NAME": "pull_request"}, "this is a pull_request run"),
        ({"EVENT_NAME": "pull_request_target"}, "this is a pull_request_target run"),
        ({"EVENT_NAME": "schedule"}, "this is a schedule run"),
        ({"EVENT_NAME": "workflow_run"}, "this is a workflow_run run"),
        ({"EVENT_NAME": "release"}, "this is a release run"),
        ({"EVENT_NAME": ""}, "this is a  run"),
    ],
)
def test_a_release_of_any_other_run_is_cold_and_says_why(build, tmp_path, run, reason):
    # The plan let the build through, and the build was meant to be warm: a build that is not gets
    # a warning with the reason, as a QA build does, under the name of its own home.
    kept = tmp_path / "host" / RELEASE_HOME
    fill(kept, *CACHES, "gradle.properties")
    result, home, outputs = choose_home(build, tmp_path, **{**RELEASE_RUN, **run})
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home"
    assert home.is_dir() and list(home.iterdir()) == []
    assert outputs == {"warm": "false"}
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith("::warning title=Release Gradle home not used::") and warning.endswith(" The build is cold.")
    assert reason in warning and "QA" not in result.stdout
    assert "(cold: the release home cannot be used)" in result.stdout
    assert files(kept) == sorted([*CACHES, "gradle.properties"])
    assert sorted(path.name for path in kept.parent.iterdir()) == ["home"]
    # A release that is refused its home is not given the home of the QA builds, on a branch they
    # are built from or anywhere.
    assert not (tmp_path / "host" / "android-qa-gradle").exists()


def test_no_caller_says_which_run_may_use_the_qa_home(build, tmp_path):
    chosen = step_by_id(build, "gradle-home")
    assert chosen["env"] == {
        "GRADLE_HOME": "${{ inputs.gradle-home }}",
        "KIND": "${{ inputs.kind }}",
        "RUNNER_KIND": "${{ runner.environment }}",
        # The event, the ref and the default branch of the run, never an input: a caller cannot say
        # that its run is a push to a release branch, or that its branch is one.
        "EVENT_NAME": "${{ github.event_name }}",
        "RUN_REF": "${{ github.ref }}",
        "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
        "REPOSITORY": "${{ github.repository }}",
        "BUILD_TIMEOUT_MINUTES": "${{ inputs.build-timeout-minutes }}",
        # To ask GitHub whether the job that has the home is over, which can only free the home.
        "TOKEN": "${{ github.token }}",
    }
    assert "if" not in chosen
    # The inputs it reads can only make a build cold, or say how long the job may run.
    assert "source-branch" not in trigger(load(BUILD))["inputs"]
    assert "source-branch" not in (WORKFLOWS / BUILD).read_text()
    # A branch that calls itself the source branch: the step is not even told.
    result, home, outputs = choose_home(build, tmp_path, RUN_REF="refs/heads/feature/x", SOURCE_BRANCH="feature/x")
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert not (tmp_path / "host" / "android-qa-gradle").exists()


@pytest.mark.parametrize("value", ["", "Warm", "hot", "warm ", "true"])
def test_a_gradle_home_that_is_no_known_word_is_cold_and_says_so(build, tmp_path, value):
    result, home, outputs = choose_home(build, tmp_path, GRADLE_HOME=value)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert "::warning title=QA Gradle home not used::gradle-home is none of cold, warm and reset. The build is cold." in result.stdout
    assert not (tmp_path / "host" / "android-qa-gradle").exists()


def test_the_qa_home_is_kept_between_builds_with_nothing_in_it_but_its_caches(build, tmp_path):
    result, home, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "The QA home is new: this build fills it." in result.stdout
    # The build ran, and left what a build can leave.
    fill(home, *CACHES, *NOT_CACHES)
    (home / "gradle.properties").write_text("KEY_PASSWORD=key-pass\n")
    result = finish_home(build, tmp_path, "success", outputs)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Kept the QA home for the next QA build, with nothing in it but its caches: {home}" in result.stdout
    assert "::" not in result.stdout
    assert files(home) == sorted(CACHES)
    # The distribution keeps everything but what it reads as configuration.
    assert not (home / "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/init.d").exists()
    # And the home is given back, marked as one a build finished in.
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "intact"]

    # The next build: on a maintenance branch, started by hand, with a label. One home for the repository.
    result, again, outputs = choose_home(
        build, tmp_path, KIND="label", EVENT_NAME="workflow_dispatch", RUN_REF="refs/heads/release/1.x", GITHUB_RUN_ID="78"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true" and outputs["token"].startswith("78-1-")
    assert "The QA home exists: earlier QA builds of acme/app left it." in result.stdout
    assert "::" not in result.stdout
    for name in CACHES:
        assert (home / name).read_text() == f"left in {name}"
    assert finish_home(build, tmp_path, "success", outputs).returncode == 0


def test_whatever_the_qa_home_held_the_build_starts_without_configuration(build, tmp_path):
    # Not left by the build before, which deletes all of it: written by something else since, or
    # by a build before this rule. The build that finds it does not start with it in any case.
    home = earlier_home(tmp_path, *CACHES, *NOT_CACHES)
    (home / "gradle.properties").write_text("KEY_PASSWORD=key-pass\n")
    result, again, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true"
    assert files(home) == sorted(CACHES)
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith(
        "::warning title=QA Gradle home held more than its caches::Deleted from the QA home before the build: "
        ".tmp build-scan-data caches/build-cache-1 daemon develocity enterprise gradle.properties init.d init.gradle "
        "init.gradle.kts native secret-left-by-plugin.txt workers "
        "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/gradle.properties wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/init.d. "
    )
    # Names are printed, a value never.
    assert "key-pass" not in result.stdout + result.stderr
    # The deleting comes before the step that writes setup-gradle's init scripts, and no step
    # between that one and Gradle runs code of the repository.
    between = build["steps"][[item.get("id") for item in build["steps"]].index("gradle-home") + 1 :]
    between = between[: [item.get("id") for item in between].index("build")]
    assert [item.get("id") for item in between] == ["gradle", "keystore", "properties"]
    assert between[0]["uses"].startswith("gradle/actions/setup-gradle@")
    assert between[1]["uses"].startswith("asleep-ai/actions/android-signing@")
    assert "uses" not in between[2] and "gradlew" not in between[2]["run"]


def test_a_qa_home_that_cannot_be_cleared_of_configuration_is_not_built_in(build, tmp_path):
    # An init script that the step cannot delete. The build does not start in that home: it is
    # cold, and the home is moved out of the way for the builds after it.
    home = earlier_home(tmp_path, *CACHES, "init.d/stuck/evil.gradle")
    (home / "init.d" / "stuck").chmod(0o500)
    try:
        result, cold, outputs = choose_home(build, tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        # The step had taken the home and says so, and then that the build is cold: the step after
        # the build has nothing to do, because this one gave the home back itself.
        assert cold == tmp_path / "temp" / "gradle-user-home" and outputs["warm"] == "false"
        assert set(outputs) == {"root", "home", "token", "warm"}
        leftover, warning = [line for line in result.stdout.splitlines() if line.startswith("::")]
        assert leftover.startswith("::warning title=QA Gradle home not deleted completely::")
        assert warning == "::warning title=QA Gradle home not used::The QA home could not be prepared; the reason is in the lines above. The build is cold."
        # Given back, with no home in it: the next build starts with an empty one.
        assert not home.exists() and not (home.parent / "in-use").exists() and not (home.parent / "intact").exists()
        result, again, outputs = choose_home(build, tmp_path, GITHUB_RUN_ID="78")
        assert result.returncode == 0 and again == home and outputs["warm"] == "true" and list(home.iterdir()) == []
    finally:
        for path in (tmp_path / "host").rglob("stuck"):
            path.chmod(0o700)


def test_each_repository_has_a_qa_home_of_its_own(build, tmp_path):
    homes = {}
    for repository in ("acme/app", "acme/app-v2", "other/app", "acme-app/v2", "acme/app.v2", "acme/app_v2"):
        result, home, _ = choose_home(build, tmp_path, REPOSITORY=repository)
        assert result.returncode == 0, result.stdout + result.stderr
        assert home == tmp_path / "host" / "android-qa-gradle" / repository / "home"
        fill(home, "caches/owner")
        homes[repository] = home
    assert len(set(homes.values())) == len(homes)
    for repository, home in homes.items():
        # Owner and repository are two directories: "acme/app-v2" and "acme-app/v2" do not meet.
        # Each has its own file that says which build has it, so a build of one keeps none of the others out.
        assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"], repository


@pytest.mark.parametrize(
    "repository",
    ["", "acme", "acme/", "/app", "acme/app/extra", "acme/..", "acme/.", "../app", "-acme/app", "acme/a b", "acme/a$b", "acme/my..app"],
)
def test_a_repository_name_that_cannot_name_a_directory_is_built_cold(build, tmp_path, repository):
    # acme/my..app: a name the step after the build would not take either. The two agree, so no
    # build gets a home that is never tidied or discarded.
    result, home, outputs = choose_home(build, tmp_path, REPOSITORY=repository)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert "::warning title=QA Gradle home not used::The name of the repository cannot name a directory. The build is cold." in result.stdout
    assert not (tmp_path / "host" / "android-qa-gradle").exists()


@pytest.mark.parametrize("home_directory", ["", "relative/home", "{tmp}/missing", "{tmp}/a-file", "{tmp}/host/../host"])
def test_a_host_without_a_home_directory_is_built_cold(build, tmp_path, home_directory):
    (tmp_path / "a-file").write_text("")
    result, home, outputs = choose_home(build, tmp_path, HOME=home_directory.replace("{tmp}", str(tmp_path)))
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert "::warning title=QA Gradle home not used::HOME is not a directory" in result.stdout


def test_a_qa_home_that_cannot_be_made_is_built_cold(build, tmp_path):
    # A file where the directory of the QA homes belongs: mkdir fails, and the build goes on without.
    (tmp_path / "host").mkdir()
    (tmp_path / "host" / "android-qa-gradle").write_text("")
    result, home, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert "::warning title=QA Gradle home not used::The QA home could not be prepared" in result.stdout


@pytest.mark.parametrize("minutes", ["", "soon", "-5", "1e3"])
def test_a_build_that_cannot_say_how_long_it_runs_does_not_take_the_qa_home(build, tmp_path, minutes):
    result, home, outputs = choose_home(build, tmp_path, BUILD_TIMEOUT_MINUTES=minutes)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert "::warning title=QA Gradle home not used::build-timeout-minutes is not a number" in result.stdout
    assert not (tmp_path / "host" / "android-qa-gradle").exists()


def test_gradle_home_reset_starts_with_an_empty_qa_home(build, tmp_path):
    home = earlier_home(tmp_path, *CACHES, "caches/8.9/transforms/damaged/metadata.bin")
    result, again, outputs = choose_home(build, tmp_path, GRADLE_HOME="reset", EVENT_NAME="workflow_dispatch")
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true"
    assert "Discarded the QA home: gradle-home is reset." in result.stdout
    assert home.is_dir() and list(home.iterdir()) == []
    # Moved away and deleted: nothing of it is left next to the new home.
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]
    # A reset where there is no home yet is a first build.
    result, other, _ = choose_home(build, tmp_path, GRADLE_HOME="reset", REPOSITORY="acme/other")
    assert result.returncode == 0 and other.is_dir() and "Discarded" not in result.stdout


def test_what_an_interrupted_discard_left_is_deleted_by_the_next_build(build, tmp_path):
    home = earlier_home(tmp_path, *CACHES)
    fill(home.parent / "discarded-76-1-4242-7", "caches/half/deleted.bin")
    # And what a build left that was killed in the moment it took the home, hours ago. The same
    # file of a build that is taking the home right now is not this build's to delete.
    hours_ago = time.time() - 3 * 3600
    for name in ("claim-76-1-4242-7", "stale-76-1-4242-7", "claim-80-1-1-1"):
        (home.parent / name).write_text("76-1-4242-7 1\n")
        if name != "claim-80-1-1-1":
            os.utime(home.parent / name, (hours_ago, hours_ago))
    result, again, _ = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and sorted(path.name for path in home.parent.iterdir()) == ["claim-80-1-1-1", "home", "in-use"]
    assert (home / CACHES[0]).exists() and "::" not in result.stdout


@pytest.mark.parametrize(
    "linked",
    [
        "home", "caches", "wrapper", "init.d", "caches/modules-2", "wrapper/dists", "jdks/temurin-17",
        # Further down, where the review found the deleting to follow a link into the other home
        # (the init.d and the gradle.properties of a distribution) and the build to read its jars.
        "wrapper/dists/gradle-8.9-bin", "wrapper/dists/gradle-8.9-bin/abc", "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9",
        "caches/modules-2/files-2.1",
    ],
)
def test_a_link_to_another_gradle_user_home_is_not_followed(build, tmp_path, linked):
    # The home the pull request builds share, with what a pull request's build may have put there.
    shared = tmp_path / "host" / ".gradle"
    fill(
        shared, "caches/modules-2/files-2.1/poisoned.jar", "caches/build-cache-1/entry",
        "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/init.d/evil.gradle", "init.d/evil.gradle", "jdks/temurin-17/bin/java",
    )
    before = files(shared)
    home = tmp_path / "host" / QA_HOME
    if linked == "home":
        home.parent.mkdir(parents=True)
        home.symlink_to(shared, target_is_directory=True)
    else:
        earlier_home(tmp_path, "caches/own.jar" if not linked.startswith("caches") else "wrapper/own")
        (home / linked).parent.mkdir(parents=True, exist_ok=True)
        (home / linked).symlink_to(shared / linked, target_is_directory=True)
    result, again, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    # An empty home of its own, and the other home as it was.
    assert again == home and outputs["warm"] == "true"
    assert home.is_dir() and not home.is_symlink() and list(home.iterdir()) == []
    assert "::warning title=QA Gradle home discarded::" in result.stdout and "was a symbolic link" in result.stdout
    assert files(shared) == before
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]


@pytest.mark.parametrize("linked", ["android-qa-gradle", "android-qa-gradle/acme", "android-qa-gradle/acme/app"])
def test_a_linked_directory_above_the_qa_home_is_not_used(build, tmp_path, linked):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    path = tmp_path / "host" / linked
    path.parent.mkdir(parents=True)
    path.symlink_to(elsewhere, target_is_directory=True)
    result, home, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert home == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert f"::warning title=QA Gradle home not used::{path} is a symbolic link, and the QA home is a directory of its own. The build is cold." in result.stdout
    assert list(elsewhere.iterdir()) == []


# --- build: one build at a time in the QA home ---------------------------------------------


def test_one_build_at_a_time_has_the_qa_home(build, tmp_path):
    host = tmp_path / "host"
    result, home, first = choose_home(build, tmp_path, GITHUB_RUN_ID="77", RUNNER_NAME="tr-r5")
    assert result.returncode == 0 and first["warm"] == "true"
    fill(home, *CACHES, "daemon/8.9/daemon-1.out.log")
    held = (host / QA_LOCK).read_text()
    # The build, and the time by which its job is over: its timeout, a minute for a fraction, and
    # ten more. The second line is the runner the job is on.
    named, runner = held.splitlines()
    token, expires = named.split()
    assert token == first["token"] and 0 <= 60 * 61 + 600 - (int(expires) - int(time.time())) <= 60
    assert runner == "tr-r5"

    # A build that starts on another runner of the host meanwhile is cold. It reads nothing of the
    # home, deletes nothing in it and does not get to discard it.
    result, other, second = choose_home(build, tmp_path, GITHUB_RUN_ID="78")
    assert result.returncode == 0, result.stdout + result.stderr
    assert other == tmp_path / "temp" / "gradle-user-home" and second == {"warm": "false"}
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    # Which run has it, and until when at the latest: the time in the file, as a time of day.
    until = time.strftime("%H:%M UTC", time.gmtime(int(expires)))
    assert notice == (
        "::notice title=QA Gradle home in use::Another QA build of acme/app has the QA home (run 77), "
        f"and one build at a time uses it. The build is cold. It is that build's until {until} at the latest, "
        "and sooner when its job ends."
    )
    assert "(cold: the QA home is in use)" in result.stdout
    assert files(home) == sorted([*CACHES, "daemon/8.9/daemon-1.out.log"]) and (host / QA_LOCK).read_text() == held
    # Not even to empty it.
    result, _, second = choose_home(build, tmp_path, GITHUB_RUN_ID="78", GRADLE_HOME="reset")
    assert second == {"warm": "false"} and "The home was not emptied: start the run again when that build has ended." in result.stdout
    assert files(home) == sorted([*CACHES, "daemon/8.9/daemon-1.out.log"]) and (host / QA_LOCK).read_text() == held
    # The step after the build is not run for a build that did not get the home: it took none
    # (no token), and the step that chose says that the build is cold.
    assert step(build, TIDY)["if"] == TIDY_IF
    assert "token" not in second

    # The first build gives the home back, and the build after it has it.
    assert finish_home(build, tmp_path, "success", first).returncode == 0
    assert not (host / QA_LOCK).exists()
    result, again, third = choose_home(build, tmp_path, GITHUB_RUN_ID="79")
    assert result.returncode == 0 and again == home and third["warm"] == "true" and "The QA home exists" in result.stdout
    assert files(home) == sorted(CACHES)


def test_of_two_builds_that_start_together_one_gets_the_qa_home(build, tmp_path):
    host = tmp_path / "host"
    home = earlier_home(tmp_path, *CACHES)
    script = step_by_id(build, "gradle-home")["run"]
    builds = []
    for number in range(6):
        directory = tmp_path / f"runner-{number}"
        (directory / "temp").mkdir(parents=True)
        (directory / "output").write_text("")
        env = {
            "PATH": os.environ["PATH"], "HOME": str(host), "RUNNER_TEMP": str(directory / "temp"),
            "GITHUB_ENV": str(directory / "env"), "GITHUB_OUTPUT": str(directory / "output"),
            "GITHUB_RUN_ID": str(100 + number), "GITHUB_RUN_ATTEMPT": "1", **QA_RUN,
        }
        builds.append((directory, subprocess.Popen(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=directory, env=env,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )))
    warm = []
    for directory, process in builds:
        stdout, stderr = process.communicate(timeout=60)
        assert process.returncode == 0, stdout + stderr
        outputs = dict(line.split("=", 1) for line in (directory / "output").read_text().splitlines())
        if outputs["warm"] == "true":
            warm.append(outputs["token"])
        else:
            assert "::notice title=QA Gradle home in use::" in stdout and "::warning" not in stdout
    assert len(warm) == 1
    assert (host / QA_LOCK).read_text().split()[0] == warm[0]
    assert files(home) == sorted(CACHES)
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]


def test_a_qa_home_that_a_dead_job_never_gave_back_is_taken_over_and_discarded(build, tmp_path):
    host = tmp_path / "host"
    home = host / QA_HOME
    # As a build leaves it that is killed half way: its name next to the home, and no `intact`.
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin", "daemon/8.9/daemon-1.out.log")
    # The runner of run 70 went away during the build. Its time is not up yet: the job may still run.
    (host / QA_LOCK).write_text(f"70-1-4242-7 {int(time.time()) + 900}\n")
    result, cold, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0 and outputs == {"warm": "false"} and "::notice title=QA Gradle home in use::" in result.stdout
    assert (home / "caches/8.9/transforms/half-written/metadata.bin").exists()
    # Its time is up. The home it did not finish in is not used again.
    (host / QA_LOCK).write_text(f"70-1-4242-7 {int(time.time()) - 1}\n")
    result, again, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true"
    assert home.is_dir() and list(home.iterdir()) == []
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith(
        "::warning title=QA Gradle home discarded::The build that had the QA home before (run 70) did not finish in it"
    )
    assert "The QA home is new: this build fills it." in result.stdout
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]
    assert (host / QA_LOCK).read_text().split()[0] == outputs["token"]


@contextlib.contextmanager
def jobs_api():
    """A local GitHub API that lists the jobs of a run attempt: `jobs` maps (run, attempt) to them.

    `total` is the total_count of the answer when it is not the number of jobs listed, `body` the
    whole answer when it is not a list of jobs at all, `status` the status of every answer.
    """

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            server.requests.append((self.path, self.headers.get("Authorization")))
            asked = re.fullmatch(r"/repos/acme/app/actions/runs/(\d+)/attempts/(\d+)/jobs\?per_page=100", self.path)
            jobs = server.jobs.get((int(asked[1]), int(asked[2]))) if asked else None
            if server.status != 200 or (jobs is None and server.body is None):
                self.send_response(server.status if server.status != 200 else 404)
                self.end_headers()
                self.wfile.write(b'{"message": "Not Found"}')
                return
            body = server.body if server.body is not None else {"total_count": len(jobs) if server.total is None else server.total, "jobs": jobs}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.jobs, server.requests, server.status, server.total, server.body = {}, [], 200, None, None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        # Closed, so that a request made afterwards is refused at once instead of timing out.
        server.server_close()


def job_on(runner: str, status: str = "completed", conclusion: str | None = "success", name: str = "qa / primary / build") -> dict:
    return {"name": name, "runner_name": runner, "status": status, "conclusion": conclusion if status == "completed" else None}


# sleephub-android on 2026-11-14. Run 43564408430 had the QA home on the runner tr-r5 when its
# Gradle step was stopped after 46 seconds ("The operation was canceled"), and no step of the job
# ran after that, the ones with always() included: the home was never given back. The run went on,
# with a second build on a GitHub-hosted runner. Run 43566745095 started on tr-r1 meanwhile.
STOPPED = 43564408430
NEXT = 43566745095


def stopped_build(tmp_path: Path, minutes_left: int = 55) -> Path:
    """The QA home as the stopped job left it: half used, named by its build, and no `intact`."""
    host = tmp_path / "host"
    home = host / QA_HOME
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin", "daemon/8.9/daemon-1.out.log")
    (host / QA_LOCK).write_text(f"{STOPPED}-1-4242-7 {int(time.time()) + minutes_left * 60}\ntr-r5\n")
    return home


def next_build(build, tmp_path, api, **overrides):
    env = {
        "GITHUB_RUN_ID": str(NEXT), "RUNNER_NAME": "tr-r1", "TOKEN": "job-token",
        "GITHUB_API_URL": f"http://127.0.0.1:{api.server_port}", **overrides,
    }
    return choose_home(build, tmp_path, **env)


@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_a_home_that_a_stopped_job_never_gave_back_is_taken_over_once_github_says_the_job_is_over(build, tmp_path, conclusion):
    # The next build does not wait for the time the stopped job had, which was an hour and more:
    # it asks GitHub for the jobs of that run attempt, and the one on tr-r5 is completed. That the
    # run itself is still going, with its second build, does not keep the home taken.
    host = tmp_path / "host"
    home = stopped_build(tmp_path)
    with jobs_api() as api:
        api.jobs[(STOPPED, 1)] = [
            job_on("GitHub Actions 12", name="qa / plan"),
            job_on("tr-r5", conclusion=conclusion),
            job_on("GitHub Actions 13", status="in_progress", name="qa / fallback / build"),
        ]
        result, again, outputs = next_build(build, tmp_path, api)
        assert api.requests == [(f"/repos/acme/app/actions/runs/{STOPPED}/attempts/1/jobs?per_page=100", "Bearer job-token")]
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true" and outputs["token"].startswith(f"{NEXT}-1-")
    assert f"GitHub says the job is over, as {conclusion} (run {STOPPED}, attempt 1, runner tr-r5)." in result.stdout
    assert f"Taking the QA home over from the build of run {STOPPED}, which did not give it back." in result.stdout
    # What the stopped build left half written is not built in: the home is new, and says why.
    assert home.is_dir() and list(home.iterdir()) == []
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith(
        f"::warning title=QA Gradle home discarded::The build that had the QA home before (run {STOPPED}) did not finish in it"
    )
    # It is this build's now, under its own name and runner, and the builds after it find a home.
    named, runner = (host / QA_LOCK).read_text().splitlines()
    assert named.split()[0] == outputs["token"] and runner == "tr-r1"
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]
    fill(home, *CACHES)
    assert finish_home(build, tmp_path, "success", outputs).returncode == 0
    result, again, outputs = choose_home(build, tmp_path, GITHUB_RUN_ID="43566800000")
    assert outputs["warm"] == "true" and "The QA home exists" in result.stdout and "::" not in result.stdout


def test_the_attempt_that_took_the_home_is_the_one_github_is_asked_about(build, tmp_path):
    # The run of the stopped job was started again, and its new attempt is building on the same
    # runner, in a cold home because the old attempt still holds this one. The old attempt is over.
    home = stopped_build(tmp_path)
    with jobs_api() as api:
        api.jobs[(STOPPED, 1)] = [job_on("tr-r5", conclusion="failure")]
        api.jobs[(STOPPED, 2)] = [job_on("tr-r5", status="in_progress")]
        result, again, outputs = next_build(build, tmp_path, api)
    assert again == home and outputs["warm"] == "true"


@pytest.mark.parametrize(
    ("jobs", "answer", "said"),
    [
        # The job runs, or waits: the build has the home.
        ([job_on("tr-r5", status="in_progress")], {}, "GitHub says the job is in_progress"),
        ([job_on("tr-r5", status="queued")], {}, "GitHub says the job is queued"),
        # Another job of the attempt is on that runner now. Which of the two took the home is not
        # told apart: while one of them runs, the home is taken.
        ([job_on("tr-r5", conclusion="failure"), job_on("tr-r5", status="in_progress", name="qa / other")], {}, "GitHub says the job is in_progress"),
        # No job of the attempt names the runner: nothing says that the build is over.
        ([job_on("tr-r1"), job_on("GitHub Actions 12")], {}, "GitHub lists no job of the run on that runner"),
        ([{"name": "qa / primary / build", "status": "completed"}], {}, "GitHub lists no job of the run on that runner"),
        ([], {}, "GitHub lists no job of the run on that runner"),
        # More jobs than the answer lists: the one that has the home may be among the rest.
        ([job_on("tr-r5")], {"total": 101}, "GitHub did not list every job of the run"),
        # Not an answer.
        ([job_on("tr-r5")], {"body": {"message": "no jobs here"}}, "GitHub did not list every job of the run"),
        ([job_on("tr-r5")], {"body": ["a list"]}, "GitHub did not list every job of the run"),
        # A token that may not read the runs, a run that is gone, a server error.
        ([job_on("tr-r5")], {"status": 403}, "GitHub did not say whether the job is over (run 43564408430, attempt 1, runner tr-r5): HTTP 403."),
        ([job_on("tr-r5")], {"status": 404}, "GitHub did not say whether the job is over (run 43564408430, attempt 1, runner tr-r5): HTTP 404."),
        ([job_on("tr-r5")], {"status": 502}, "GitHub did not say whether the job is over (run 43564408430, attempt 1, runner tr-r5): HTTP 502."),
    ],
)
def test_only_a_job_that_github_says_is_over_gives_up_the_home_before_its_time(build, tmp_path, jobs, answer, said):
    # Anything but "every job of that attempt on that runner is completed" is not a yes. The home
    # stays the other build's until the time in its file, as before, and this build is cold.
    host = tmp_path / "host"
    home = stopped_build(tmp_path)
    held, before = (host / QA_LOCK).read_text(), files(home)
    with jobs_api() as api:
        api.jobs[(STOPPED, 1)] = jobs
        for name, value in answer.items():
            setattr(api, name, value)
        result, cold, outputs = next_build(build, tmp_path, api)
        assert len(api.requests) == 1
    assert result.returncode == 0, result.stdout + result.stderr
    assert cold == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert said in result.stdout
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert notice.startswith(f"::notice title=QA Gradle home in use::Another QA build of acme/app has the QA home (run {STOPPED})")
    assert (host / QA_LOCK).read_text() == held and files(home) == before
    # When the time is up, the home is taken over without asking, as it always was.
    stopped_build(tmp_path, minutes_left=-1)
    with jobs_api() as api:
        api.status = 502
        result, again, outputs = next_build(build, tmp_path, api)
        assert api.requests == []
    assert again == home and outputs["warm"] == "true"


@pytest.mark.parametrize("without", ["runner", "token", "api"])
def test_github_is_not_asked_without_a_runner_to_ask_about_or_a_token(build, tmp_path, without):
    host = tmp_path / "host"
    home = stopped_build(tmp_path)
    if without == "runner":
        # A file that a build of an earlier version of the workflow wrote: one line.
        (host / QA_LOCK).write_text(f"{STOPPED}-1-4242-7 {int(time.time()) + 900}\n")
    with jobs_api() as api:
        api.jobs[(STOPPED, 1)] = [job_on("tr-r5", conclusion="failure"), job_on("", conclusion="failure")]
        if without != "api":
            result, cold, outputs = next_build(build, tmp_path, api, **({"TOKEN": ""} if without == "token" else {}))
            assert api.requests == []
    if without == "api":
        # The server is gone. The request fails, and that is not a yes either.
        result, cold, outputs = next_build(build, tmp_path, api)
        assert "GitHub could not be asked whether the job is over (run 43564408430, attempt 1, runner tr-r5): " in result.stdout
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"warm": "false"} and "::notice title=QA Gradle home in use::" in result.stdout
    assert (home / "caches/8.9/transforms/half-written/metadata.bin").exists()


def test_the_question_is_asked_with_the_job_token_and_a_script_that_reads_no_module_of_the_checkout(build):
    chosen = step_by_id(build, "gradle-home")
    assert chosen["env"]["TOKEN"] == "${{ github.token }}"
    # The step runs in the checkout of the commit that is built: -I keeps Python from importing
    # json or urllib from there. The script is handed over as an argument, and reads the run, the
    # attempt and the runner from the environment, never from its own text.
    assert 'python3 -I -c "$ask_github"' in chosen["run"]
    script = chosen["run"].split("ask_github=$(cat <<'OVER'\n", 1)[1].split("\nOVER\n", 1)[0]
    compile(script, "ask_github", "exec")
    assert "actions/runs/{run}/attempts/{attempt}/jobs?per_page=100" in script
    # What is asked about comes from the file next to the home, and is numbers before it is used.
    assert '[[ ! "$holder" =~ ^[0-9]+-[0-9]+-[0-9]+-[0-9]+$' in chosen["run"]
    # An answer can only free the home sooner. No answer makes a build wait, fail or share a home.
    assert 'if (( now <= 10#$held_until )) && ! over "$holder" "$holder_runner"; then\n    return 2\n  fi' in chosen["run"]
    assert chosen["run"].count('over "$') == 1


def write_ln(directory: Path, body: str) -> dict:
    """An `ln` that does what `body` says, first on the PATH of the step."""
    directory.mkdir()
    executable(directory / "ln", "#!/usr/bin/env bash\n" + body)
    return {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}


def test_a_file_that_cannot_be_made_is_not_reported_as_a_file_to_delete(build, tmp_path):
    # The host cannot make the link (a file system without hard links). There is no `in-use`, so
    # "delete it on the host" would send someone looking for a file that is not there.
    host = tmp_path / "host"
    home = earlier_home(tmp_path, *CACHES)
    stub = write_ln(tmp_path / "stub", 'echo "ln: failed to create hard link: Operation not permitted" >&2\nexit 1\n')
    result, cold, outputs = choose_home(build, tmp_path, **stub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert cold == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning == (
        f"::warning title=QA Gradle home not used::{host / QA_LOCK}, the file that names the build that has the QA home, "
        "could not be made, and no other build has made it: ln: failed to create hard link: Operation not permitted. "
        "The build is cold."
    )
    assert "Delete it on the host" not in result.stdout
    assert files(home) == sorted(CACHES) and sorted(path.name for path in home.parent.iterdir()) == ["home", "intact"]


def test_a_home_that_another_build_took_between_two_tries_is_that_builds(build, tmp_path):
    # The file was not there when this build read it (given back a moment before), and another
    # build made it before this one tried again. Its name is read then: the home is in use, by a
    # build that runs, and nobody is told to delete its file.
    host = tmp_path / "host"
    home = earlier_home(tmp_path, *CACHES)
    lock, expires = host / QA_LOCK, int(time.time()) + 900
    stub = write_ln(
        tmp_path / "stub",
        f'if [[ -e "{tmp_path}/tried" ]]; then printf \'90-1-4242-7 {expires}\\ntr-r2\\n\' > "{lock}"; fi\n'
        f'touch "{tmp_path}/tried"\necho "ln: File exists" >&2\nexit 1\n',
    )
    result, cold, outputs = choose_home(build, tmp_path, **stub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"warm": "false"}
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert notice.startswith("::notice title=QA Gradle home in use::Another QA build of acme/app has the QA home (run 90)")
    assert lock.read_text() == f"90-1-4242-7 {expires}\ntr-r2\n" and files(home) == sorted(CACHES)


def test_a_build_whose_home_was_not_ready_when_it_was_stopped_gives_it_back(build, tmp_path):
    # The run is cancelled while the step that chose the home deletes an old one, which can take
    # long. That step had taken the home and had said so, but not yet that the home is ready.
    host = tmp_path / "host"
    home = earlier_home(tmp_path, *CACHES)
    result, again, outputs = choose_home(build, tmp_path)
    assert outputs["warm"] == "true"
    stopped = {name: outputs[name] for name in ("root", "home", "token")}
    result = finish_home(build, tmp_path, "skipped", stopped)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "The step that chose the QA home was stopped before the home was ready, and Gradle did not run in it. The home is given back as it is." in result.stdout
    assert "::" not in result.stdout
    # Given back, and nothing in it touched. Its preparing was begun, so it has no `intact`, and
    # the next build starts with an empty home and can use it at once.
    assert sorted(path.name for path in home.parent.iterdir()) == ["home"] and files(home) == sorted(CACHES)
    result, again, later = choose_home(build, tmp_path, GITHUB_RUN_ID="78")
    assert again == home and later["warm"] == "true" and list(home.iterdir()) == []
    # The step that chose the home says that it has it before it makes it ready, and the step
    # after the build runs on that word alone. `warm=false` is what a step says that gave the
    # home back itself, and `warm=true` comes last.
    script = step_by_id(build, "gradle-home")["run"]
    assert script.index('echo "token=$token"') < script.index("if ! prepare; then") < script.index('echo "warm=true" >> "$GITHUB_OUTPUT"')
    assert script.index("take || state=$?") < script.index('echo "token=$token"')
    assert step(build, TIDY)["if"] == TIDY_IF
    # A build that is not the one the file names touches nothing, ready or not.
    result, again, current = choose_home(build, tmp_path, GITHUB_RUN_ID="79")
    held = (host / QA_LOCK).read_text()
    assert finish_home(build, tmp_path, "skipped", stopped).returncode == 0
    assert (host / QA_LOCK).read_text() == held


@pytest.mark.parametrize("gradle_home", ["warm", "reset"])
def test_a_qa_home_that_no_build_finished_in_is_discarded_whoever_has_it(build, tmp_path, gradle_home):
    # No name next to the home: the build that took it over from a dead job died as well, or the file
    # was deleted on the host. What says that a home can be used is that a build finished in it.
    host = tmp_path / "host"
    home = host / QA_HOME
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin")
    result, again, outputs = choose_home(build, tmp_path, GRADLE_HOME=gradle_home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true" and list(home.iterdir()) == []
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith("::warning title=QA Gradle home discarded::The build that had the QA home before did not finish in it")
    # This build takes the mark away as well, so a job that dies now leaves the same.
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use"]
    fill(home, *CACHES)
    assert finish_home(build, tmp_path, "success", outputs).returncode == 0
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "intact"]
    result, again, outputs = choose_home(build, tmp_path)
    assert "::" not in result.stdout and "The QA home exists" in result.stdout and files(home) == sorted(CACHES)


def test_a_build_that_ran_past_its_time_touches_nothing_of_the_build_that_took_over(build, tmp_path):
    # The review's chain: a failed build must not discard the home of the build that has it now.
    host = tmp_path / "host"
    result, home, late = choose_home(build, tmp_path, GITHUB_RUN_ID="77")
    assert late["warm"] == "true"
    (host / QA_LOCK).write_text(f"{late['token']} {int(time.time()) - 1}\n")
    result, again, current = choose_home(build, tmp_path, GITHUB_RUN_ID="78")
    assert result.returncode == 0 and again == home and current["warm"] == "true"
    fill(home, *CACHES, "daemon/8.9/daemon-1.out.log")
    held = (host / QA_LOCK).read_text()
    for outcome in ("failure", "cancelled", "success"):
        result = finish_home(build, tmp_path, outcome, late)
        assert result.returncode == 0, result.stdout + result.stderr
        (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
        assert warning.startswith(
            "::warning title=QA Gradle home left as it is::The QA home is not this build's any more: the build of run 78 has it."
        )
        assert files(home) == sorted([*CACHES, "daemon/8.9/daemon-1.out.log"]) and (host / QA_LOCK).read_text() == held
    # The build that has it ends as any build does.
    assert finish_home(build, tmp_path, "success", current).returncode == 0
    assert files(home) == sorted(CACHES) and not (host / QA_LOCK).exists() and (host / QA_MARK).exists()


@pytest.mark.parametrize("left", ["", "\n", "someone was here\n", "77-1-4242-7\n", "77-1-4242-7 soon\n", "run-77 1\n", "directory"])
def test_a_mark_that_no_build_of_the_workflow_made_keeps_the_qa_home_unused(build, tmp_path, left):
    host = tmp_path / "host"
    home = earlier_home(tmp_path, *CACHES)
    if left == "directory":
        (host / QA_LOCK).mkdir()
    else:
        (host / QA_LOCK).write_text(left)
    result, cold, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert cold == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith(f"::warning title=QA Gradle home not used::{host / QA_LOCK} ")
    assert "Delete it on the host" in warning
    assert files(home) == sorted(CACHES)
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "in-use", "intact"]
    if left == "directory":
        assert list((host / QA_LOCK).iterdir()) == []


# --- build: the QA home after the build ----------------------------------------------------


def test_a_qa_home_that_a_failed_gradle_run_used_is_not_used_again(build, tmp_path, outcome="failure"):
    other = tmp_path / "host" / "android-qa-gradle" / "acme" / "other" / "home"
    fill(other, *CACHES)
    result, home, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin")
    result = finish_home(build, tmp_path, outcome, outputs)
    assert result.returncode == 0, result.stdout + result.stderr
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert notice.startswith(f"::notice title=QA Gradle home discarded::The Gradle run in the QA home ended as {outcome}")
    # What to do when the failure reads as the code's and is not: the build is not made again by itself.
    assert notice.endswith("If the failure is not the code's, run the failed jobs again.")
    # Nothing of it is left, and the next build makes a new one. The home of another repository stays.
    assert list(home.parent.iterdir()) == []
    assert (other / CACHES[0]).exists()
    again, chosen, _ = choose_home(build, tmp_path)
    assert again.returncode == 0 and chosen == home and "The QA home is new" in again.stdout


def test_after_a_cancelled_gradle_run_the_home_is_discarded_and_stays_taken_until_the_job_is_over(build, tmp_path):
    # The run of a later commit cancels this one while Gradle runs, which happens with every two
    # merges in a row; a person cancels it; or the job runs into its timeout. The runner stops the
    # step, and ends what Gradle started only when the job ends, after this step. Were the home
    # given back now, the build that took it next would share it with those processes.
    host = tmp_path / "host"
    result, home, outputs = choose_home(build, tmp_path, GITHUB_RUN_ID="77", RUNNER_NAME="tr-r5")
    assert result.returncode == 0, result.stdout + result.stderr
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin", "daemon/8.9/daemon-1.out.log")
    before = time.time()
    result = finish_home(build, tmp_path, "cancelled", outputs)
    assert result.returncode == 0, result.stdout + result.stderr
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert notice.startswith("::notice title=QA Gradle home discarded::The Gradle run in the QA home ended as cancelled, so the home is not used again")
    assert notice.endswith(
        "It stays this build's until the job is over: the next QA build takes it over when GitHub says so, or two minutes from now."
    )
    # The home is gone, all of it. What is left is the name of this build, with two minutes to go
    # instead of the rest of an hour, and the runner as it was.
    assert [path.name for path in home.parent.iterdir()] == ["in-use"]
    named, runner = (host / QA_LOCK).read_text().splitlines()
    token, expires = named.split()
    assert token == outputs["token"] and runner == "tr-r5"
    assert 118 <= int(expires) - before <= 122

    # The build of the later commit starts on another runner of the host within those two minutes
    # and cannot ask GitHub: it is cold, and touches nothing.
    result, cold, later = choose_home(build, tmp_path, GITHUB_RUN_ID="78", RUNNER_NAME="tr-r1")
    assert later == {"warm": "false"} and "::notice title=QA Gradle home in use::Another QA build of acme/app has the QA home (run 77)" in result.stdout
    # After them the home is taken over without a word of warning: nothing went wrong, and there
    # is no half-written home to discard.
    (host / QA_LOCK).write_text(f"{token} {int(time.time()) - 1}\ntr-r5\n")
    result, again, later = choose_home(build, tmp_path, GITHUB_RUN_ID="79", RUNNER_NAME="tr-r1")
    assert result.returncode == 0 and again == home and later["warm"] == "true"
    assert "Taking the QA home over from the build of run 77, which did not give it back." in result.stdout
    assert "The QA home is new: this build fills it." in result.stdout and "::" not in result.stdout


def test_a_cancelled_gradle_run_whose_home_cannot_be_moved_away_leaves_it_to_the_next_build(build, tmp_path):
    host = tmp_path / "host"
    result, home, outputs = choose_home(build, tmp_path)
    fill(home, *CACHES)
    home.parent.chmod(0o500)
    try:
        result = finish_home(build, tmp_path, "cancelled", outputs)
        assert result.returncode == 0, result.stdout + result.stderr
        (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
        assert warning.startswith("::warning title=QA Gradle home not discarded::The Gradle run in the QA home ended as cancelled")
        assert warning.endswith("or after the time this build had. That build discards it.")
    finally:
        home.parent.chmod(0o700)
    # Still this build's, and without `intact`: whoever takes it over discards it.
    assert home.is_dir() and (host / QA_LOCK).read_text().split()[0] == outputs["token"] and not (host / QA_MARK).exists()
    (host / QA_LOCK).write_text(f"{outputs['token']} {int(time.time()) - 1}\n")
    result, again, later = choose_home(build, tmp_path, GITHUB_RUN_ID="79")
    assert result.returncode == 0 and again == home and later["warm"] == "true" and list(home.iterdir()) == []
    assert "::warning title=QA Gradle home discarded::The build that had the QA home before (run 77) did not finish in it" in result.stdout


@pytest.mark.parametrize("outcome", ["success", "skipped"])
def test_a_qa_home_is_kept_after_any_other_build_with_nothing_in_it_but_its_caches(build, tmp_path, outcome):
    # skipped: a step before Gradle failed, and Gradle never ran in the home.
    result, home, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    fill(home, *CACHES, *NOT_CACHES)
    result = finish_home(build, tmp_path, outcome, outputs)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Kept the QA home for the next QA build, with nothing in it but its caches: {home}" in result.stdout
    assert files(home) == sorted(CACHES)
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "intact"]
    assert "::" not in result.stdout


@pytest.mark.parametrize(
    "named",
    [
        "", "{host}/.gradle", "{host}/android-qa-gradle/acme/app", "{host}/android-qa-gradle/home",
        "{host}/android-qa-gradle/acme/home", "{host}/android-qa-gradle/acme/app/extra/home",
        "{host}/android-qa-gradle/acme/../../.gradle/home", "{host}/android-qa-gradle/acme/my..app/home",
        "{host}/elsewhere/acme/app/home", "/", "{host}",
    ],
)
def test_only_a_qa_home_is_ever_discarded(build, tmp_path, named):
    # The step deletes a directory by a path it was handed. Whatever is not a QA home stays.
    host = tmp_path / "host"
    result, home, outputs = choose_home(build, tmp_path)
    assert result.returncode == 0 and home == host / QA_HOME
    fill(
        host, ".gradle/caches/shared.jar", ".gradle/home/x", QA_HOME + "/caches/own.jar", "elsewhere/acme/app/home/x",
        "android-qa-gradle/acme/my..app/home/x",
    )
    before = files(host)
    result = finish_home(build, tmp_path, "failure", {**outputs, "home": named.replace("{host}", str(host))})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning title=QA Gradle home left as it is::" in result.stdout
    assert files(host) == before


@pytest.mark.parametrize("missing", ["root", "token"])
def test_nothing_is_discarded_without_the_outputs_of_the_step_that_chose_the_home(build, tmp_path, missing):
    result, home, outputs = choose_home(build, tmp_path)
    fill(home, *CACHES)
    before = files(tmp_path / "host")
    result = finish_home(build, tmp_path, "failure", {**outputs, missing: ""})
    assert result.returncode == 0 and "::warning title=QA Gradle home left as it is::" in result.stdout
    assert files(tmp_path / "host") == before


def test_the_step_after_the_build_reads_nothing_the_build_could_have_changed(build, tmp_path):
    names = [item.get("name") for item in build["steps"]]
    tidy = step(build, TIDY)
    # Whatever happened to the build, and only after a build that took a warm home.
    assert tidy["if"] == TIDY_IF
    # The paths and the name of the build are what the step that chose the home said before any code
    # of the repository ran, not variables the build could have set for the steps after it:
    # GRADLE_USER_HOME, or HOME, which finish_home() sets to another directory in every test here.
    # Which of the two homes it is, the kind of the build says, an input of the job as in the
    # step that chose the home.
    assert tidy["env"] == {
        "KIND": "${{ inputs.kind }}",
        "WARM_ROOT": "${{ steps.gradle-home.outputs.root }}",
        "WARM_HOME": "${{ steps.gradle-home.outputs.home }}",
        "WARM_TOKEN": "${{ steps.gradle-home.outputs.token }}",
        "WARM_READY": "${{ steps.gradle-home.outputs.warm }}",
        "BUILD_OUTCOME": "${{ steps.build.outcome }}",
    }
    assert tidy["env"]["KIND"] == step_by_id(build, "gradle-home")["env"]["KIND"]
    assert "GRADLE_USER_HOME" not in tidy["run"] and "$HOME" not in tidy["run"] and "${HOME" not in tidy["run"]
    # After the secrets are gone, and before the verdict: the step fails nothing, so the verdict is the build's.
    assert names.index("Delete the keystore and local.properties") < names.index(TIDY)
    assert names[-1] == "Report the verdict" and names[-2] == TIDY
    assert "exit 1" not in tidy["run"]


def test_a_qa_home_that_is_gone_or_became_a_link_is_not_followed(build, tmp_path):
    host = tmp_path / "host"
    shared = host / ".gradle"
    fill(
        shared, "caches/shared.jar", "caches/build-cache-1/entry", "init.d/theirs.gradle", "caches/modules-2/files-2.1/shared.jar",
        "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/init.d/theirs.gradle", "wrapper/dists/gradle-8.9-bin/abc/gradle-8.9/gradle.properties",
    )
    before = files(shared)
    # Deleted on the host during the build.
    result, home, outputs = choose_home(build, tmp_path)
    home.rmdir()
    result = finish_home(build, tmp_path, "failure", outputs)
    assert result.returncode == 0 and "The QA home is gone: it was deleted on the host." in result.stdout
    assert list(home.parent.iterdir()) == []
    # The build put a link where the home was, or inside it. What deletes does not follow it.
    cases = [
        ("", "success"), ("", "failure"), ("", "cancelled"), ("caches", "success"), ("wrapper/dists", "success"), ("caches", "cancelled"),
        # As deep as the deleting looks: a distribution, the directory it was unpacked to, and the
        # downloads. A link there is where another home's init.d or jars would come in.
        ("wrapper/dists/gradle-8.9-bin", "success"), ("wrapper/dists/gradle-8.9-bin/abc", "success"),
        ("wrapper/dists/gradle-8.9-bin/abc/gradle-8.9", "success"), ("caches/modules-2/files-2.1", "success"),
        ("caches/modules-2", "failure"),
    ]
    for linked, outcome in cases:
        result, home, outputs = choose_home(build, tmp_path)
        assert result.returncode == 0 and outputs["warm"] == "true", result.stdout + result.stderr
        if linked:
            (home / linked).parent.mkdir(parents=True, exist_ok=True)
            (home / linked).symlink_to(shared / linked, target_is_directory=True)
        else:
            home.rmdir()
            home.symlink_to(shared, target_is_directory=True)
        result = finish_home(build, tmp_path, outcome, outputs)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "QA Gradle home discarded::" in result.stdout
        if outcome == "success":
            assert f"{home / linked}".rstrip("/") + " is a symbolic link" in result.stdout
        assert files(shared) == before
        # Nothing of it is left. After a cancelled run the home stays taken for its two minutes.
        assert [path.name for path in home.parent.iterdir()] == (["in-use"] if outcome == "cancelled" else [])
        (host / QA_LOCK).unlink(missing_ok=True)


def test_a_discard_that_cannot_delete_everything_says_so_and_frees_the_home(build, tmp_path):
    # The home is moved away, which is what frees its path, and only then deleted. When the
    # deleting fails, the home is gone all the same: the message does not ask for it to be deleted.
    host = tmp_path / "host"
    result, home, outputs = choose_home(build, tmp_path)
    fill(home, *CACHES, "caches/locked/file")
    (home / "caches" / "locked").chmod(0o500)
    try:
        result = finish_home(build, tmp_path, "failure", outputs)
        assert result.returncode == 0, result.stdout + result.stderr
        warning, notice = [line for line in result.stdout.splitlines() if line.startswith("::")]
        assert warning.startswith("::warning title=QA Gradle home not deleted completely::The QA home was moved away")
        assert notice.startswith("::notice title=QA Gradle home discarded::")
        assert "could not be moved away" not in result.stdout
        (left,) = list(home.parent.iterdir())
        assert left.name.startswith(f"discarded-{outputs['token']}-") and f"delete {left} on the host" in warning
        # The next build has a home, and says what is still lying there: a warning, every time.
        for state in ("The QA home is new", "The QA home exists"):
            result, again, outputs = choose_home(build, tmp_path)
            assert result.returncode == 0 and again == home and outputs["warm"] == "true"
            assert state in result.stdout
            (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
            assert warning.startswith("::warning title=QA Gradle home leftovers::") and f"in {home.parent} on the host" in warning
            assert finish_home(build, tmp_path, "success", outputs).returncode == 0
    finally:
        for path in host.rglob("locked"):
            path.chmod(0o700)


def test_a_qa_home_that_cannot_be_tidied_is_discarded(build, tmp_path):
    result, home, outputs = choose_home(build, tmp_path)
    fill(home, *CACHES, "daemon/8.9/locked/daemon-1.out.log")
    (home / "daemon" / "8.9" / "locked").chmod(0o500)
    try:
        result = finish_home(build, tmp_path, "success", outputs)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "::warning title=QA Gradle home discarded::The QA home could not be left with nothing in it but its caches." in result.stdout
        assert "Kept the QA home" not in result.stdout
        # A log that could not be deleted is not left where the next build, or anyone, finds a home.
        assert not home.exists() and not (home.parent / "in-use").exists() and not (home.parent / "intact").exists()
    finally:
        for path in (tmp_path / "host").rglob("locked"):
            path.chmod(0o700)


@pytest.mark.parametrize("outcome", ["failure", "success"])
def test_a_qa_home_that_can_be_neither_tidied_nor_moved_away_stays_taken(build, tmp_path, outcome):
    host = tmp_path / "host"
    result, home, outputs = choose_home(build, tmp_path)
    fill(home, *CACHES, "daemon/8.9/locked/daemon-1.out.log")
    (home / "daemon" / "8.9" / "locked").chmod(0o500)
    home.parent.chmod(0o500)
    try:
        result = finish_home(build, tmp_path, outcome, outputs)
        assert result.returncode == 0, result.stdout + result.stderr
        (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
        assert warning.startswith("::warning title=QA Gradle home not discarded::")
        assert "It stays marked as in use, so QA builds on this host are cold until one of them takes it over" in warning
        assert f"Or delete {home.parent} on the host." in warning
        assert home.is_dir() and (host / QA_LOCK).read_text().split()[0] == outputs["token"]
    finally:
        home.parent.chmod(0o700)
        (home / "daemon" / "8.9" / "locked").chmod(0o700)
    # No build uses it as it is. The one that comes after its time takes it over and discards it.
    result, cold, later = choose_home(build, tmp_path, GITHUB_RUN_ID="78")
    assert later == {"warm": "false"} and "::notice title=QA Gradle home in use::" in result.stdout
    (host / QA_LOCK).write_text(f"{outputs['token']} {int(time.time()) - 1}\n")
    result, again, later = choose_home(build, tmp_path, GITHUB_RUN_ID="79")
    assert result.returncode == 0 and again == home and later["warm"] == "true" and list(home.iterdir()) == []


# --- build: the release home ----------------------------------------------------------------
#
# The two steps are the ones the tests above run for the QA home, and every rule there is the
# release home's as well. What is run again here is what a release depends on: that its home is
# another directory than the QA home, that it is kept, tidied, discarded and taken over the same
# way, and that neither kind of build touches the home of the other.


def test_the_qa_home_and_the_release_home_are_two_directories(build, tmp_path):
    host = tmp_path / "host"
    # A QA build has the QA home. A release that starts meanwhile neither waits for it nor is cold:
    # it has the release home, with a file of its own that names the build.
    result, qa, first = choose_home(build, tmp_path, GITHUB_RUN_ID="77")
    assert result.returncode == 0 and first["warm"] == "true" and qa == host / QA_HOME
    result, release, second = choose_home(build, tmp_path, **RELEASE_RUN, GITHUB_RUN_ID="78")
    assert result.returncode == 0, result.stdout + result.stderr
    assert second["warm"] == "true" and release == host / RELEASE_HOME and "::" not in result.stdout
    assert qa != release and qa.parent != release.parent
    assert (host / QA_LOCK).read_text().split()[0] == first["token"]
    assert (host / RELEASE_LOCK).read_text().split()[0] == second["token"]
    # What a QA build leaves in its caches stays there: the release home holds what releases left.
    fill(qa, *CACHES, "caches/modules-2/files-2.1/left-by-a-qa-build.jar")
    fill(release, *CACHES, "daemon/8.9/daemon-1.out.log")
    assert finish_home(build, tmp_path, "success", second, kind="release").returncode == 0
    assert (host / QA_LOCK).read_text().split()[0] == first["token"]
    assert finish_home(build, tmp_path, "success", first).returncode == 0
    assert files(release) == sorted(CACHES)
    assert files(qa) == sorted([*CACHES, "caches/modules-2/files-2.1/left-by-a-qa-build.jar"])
    for base in (QA_BASE, RELEASE_BASE):
        assert sorted(path.name for path in (host / base).iterdir()) == ["home", "intact"]
    # A release that fails costs the release home, and the QA builds keep theirs. And the other way round.
    result, release, third = choose_home(build, tmp_path, **RELEASE_RUN, GITHUB_RUN_ID="79")
    assert third["warm"] == "true" and "The release home exists: earlier release builds of acme/app left it." in result.stdout
    assert finish_home(build, tmp_path, "failure", third, kind="release").returncode == 0
    assert list((host / RELEASE_BASE).iterdir()) == []
    assert files(qa) == sorted([*CACHES, "caches/modules-2/files-2.1/left-by-a-qa-build.jar"]) and (host / QA_MARK).exists()
    result, release, fourth = choose_home(build, tmp_path, **RELEASE_RUN, GITHUB_RUN_ID="80")
    fill(release, *CACHES)
    assert finish_home(build, tmp_path, "success", fourth, kind="release").returncode == 0
    result, qa, fifth = choose_home(build, tmp_path, GITHUB_RUN_ID="81")
    assert finish_home(build, tmp_path, "failure", fifth).returncode == 0
    assert list((host / QA_BASE).iterdir()) == []
    assert files(release) == sorted(CACHES) and (host / RELEASE_MARK).exists()


def test_the_release_home_is_kept_between_releases_with_nothing_in_it_but_its_caches(build, tmp_path):
    result, home, outputs = choose_home(build, tmp_path, **RELEASE_RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    # The build ran, and left what a build can leave.
    fill(home, *CACHES, *NOT_CACHES)
    (home / "gradle.properties").write_text("KEY_PASSWORD=key-pass\n")
    result = finish_home(build, tmp_path, "success", outputs, kind="release")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Kept the release home for the next release build, with nothing in it but its caches: {home}" in result.stdout
    assert "::" not in result.stdout and "QA" not in result.stdout
    assert files(home) == sorted(CACHES)
    assert sorted(path.name for path in home.parent.iterdir()) == ["home", "intact"]

    # The next build: a preview of the next version, whose tag a person pushed. One home for the
    # releases and the previews of a repository.
    preview = {**RELEASE_RUN, "KIND": "preview", "RUN_REF": "refs/tags/v1.14.0-preview.1", "EVENT_NAME": "push"}
    result, again, outputs = choose_home(build, tmp_path, **preview, GITHUB_RUN_ID="78")
    assert result.returncode == 0, result.stdout + result.stderr
    assert again == home and outputs["warm"] == "true" and outputs["token"].startswith("78-1-")
    assert "The release home exists: earlier release builds of acme/app left it." in result.stdout
    assert "::" not in result.stdout
    for name in CACHES:
        assert (home / name).read_text() == f"left in {name}"
    assert finish_home(build, tmp_path, "success", outputs, kind="preview").returncode == 0

    # Whatever the home holds when a build finds it, the build starts without configuration.
    fill(home, "init.d/evil.gradle", "gradle.properties", "caches/build-cache-1/abcdef")
    result, again, outputs = choose_home(build, tmp_path, **RELEASE_RUN, GITHUB_RUN_ID="79")
    assert again == home and outputs["warm"] == "true" and files(home) == sorted(CACHES)
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith(
        "::warning title=Release Gradle home held more than its caches::Deleted from the release home before the build: "
        "caches/build-cache-1 gradle.properties init.d. "
    )
    # And `reset` empties it, for one build.
    assert finish_home(build, tmp_path, "success", outputs, kind="release").returncode == 0
    result, again, outputs = choose_home(build, tmp_path, **{**RELEASE_RUN, "GRADLE_HOME": "reset"}, GITHUB_RUN_ID="80")
    assert again == home and outputs["warm"] == "true" and list(home.iterdir()) == []
    assert "Discarded the release home: gradle-home is reset." in result.stdout


@pytest.mark.parametrize("outcome", ["failure", "cancelled"])
def test_a_release_home_that_a_gradle_run_did_not_succeed_in_is_not_used_again(build, tmp_path, outcome):
    host = tmp_path / "host"
    qa = earlier_home(tmp_path, *CACHES)
    result, home, outputs = choose_home(build, tmp_path, **RELEASE_RUN, RUNNER_NAME="tr-r5")
    assert result.returncode == 0, result.stdout + result.stderr
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin")
    before = time.time()
    result = finish_home(build, tmp_path, outcome, outputs, kind="release")
    assert result.returncode == 0, result.stdout + result.stderr
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert notice.startswith(
        f"::notice title=Release Gradle home discarded::The Gradle run in the release home ended as {outcome}, so the "
        "home is not used again: the next release build on this host starts with an empty one and is as slow as a cold build."
    )
    assert "QA" not in result.stdout
    if outcome == "failure":
        # Given back at once. Running the failed jobs again builds in a new home.
        assert notice.endswith("If the failure is not the code's, run the failed jobs again.")
        assert list(home.parent.iterdir()) == []
    else:
        # Taken for two more minutes, as the QA home is: what Gradle started ends with the job.
        assert notice.endswith("the next release build takes it over when GitHub says so, or two minutes from now.")
        assert [path.name for path in home.parent.iterdir()] == ["in-use"]
        named, runner = (host / RELEASE_LOCK).read_text().splitlines()
        assert named.split()[0] == outputs["token"] and runner == "tr-r5" and 118 <= int(named.split()[1]) - before <= 122
        (host / RELEASE_LOCK).unlink()
    assert files(qa) == sorted(CACHES) and (host / QA_MARK).exists()
    result, again, later = choose_home(build, tmp_path, **RELEASE_RUN, GITHUB_RUN_ID="78")
    assert result.returncode == 0 and again == home and later["warm"] == "true"
    assert "The release home is new: this build fills it." in result.stdout and "::" not in result.stdout


def test_one_release_at_a_time_has_the_release_home_and_a_dead_one_keeps_it_until_its_time_is_up(build, tmp_path):
    # The token of a release may not read the runs of the repository: the files that call
    # android-release.yml grant no `actions`, and a called workflow cannot ask for more than its
    # caller has. So a release asks GitHub whether the job that has the home is over and is told
    # 403, which is not a yes: the home is that build's until the time in its file.
    host = tmp_path / "host"
    home = host / RELEASE_HOME
    fill(home, *CACHES, "caches/8.9/transforms/half-written/metadata.bin")
    held = f"{STOPPED}-1-4242-7 {int(time.time()) + 55 * 60}\ntr-r5\n"
    (host / RELEASE_LOCK).write_text(held)
    with jobs_api() as api:
        api.jobs[(STOPPED, 1)] = [job_on("tr-r5", conclusion="failure", name="release / primary / build")]
        api.status = 403
        result, cold, outputs = next_build(build, tmp_path, api, **RELEASE_RUN)
        assert len(api.requests) == 1
    assert result.returncode == 0, result.stdout + result.stderr
    assert cold == tmp_path / "temp" / "gradle-user-home" and outputs == {"warm": "false"}
    assert f"GitHub did not say whether the job is over (run {STOPPED}, attempt 1, runner tr-r5): HTTP 403." in result.stdout
    (notice,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert notice.startswith(
        f"::notice title=Release Gradle home in use::Another release build of acme/app has the release home (run {STOPPED}), "
        "and one build at a time uses it. The build is cold. It is that build's until "
    )
    assert "(cold: the release home is in use)" in result.stdout
    assert (host / RELEASE_LOCK).read_text() == held and (home / "caches/8.9/transforms/half-written/metadata.bin").exists()
    # A QA build is not kept out by it: the file is the release home's.
    result, qa, other = choose_home(build, tmp_path, GITHUB_RUN_ID="90")
    assert other["warm"] == "true" and qa == host / QA_HOME and "::" not in result.stdout

    # Where the token may ask, the answer frees the home at once, as for a QA build.
    with jobs_api() as api:
        api.jobs[(STOPPED, 1)] = [job_on("tr-r5", conclusion="failure", name="release / primary / build")]
        result, again, outputs = next_build(build, tmp_path, api, **RELEASE_RUN)
    assert again == home and outputs["warm"] == "true"
    assert f"Taking the release home over from the build of run {STOPPED}, which did not give it back." in result.stdout
    (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert warning.startswith(
        f"::warning title=Release Gradle home discarded::The build that had the release home before (run {STOPPED}) did not finish in it"
    )
    assert list(home.iterdir()) == []

    # And without an answer, the time in the file: when it is up, the home is taken over unasked.
    (host / RELEASE_LOCK).write_text(f"{STOPPED}-1-4242-7 {int(time.time()) - 1}\ntr-r5\n")
    with jobs_api() as api:
        api.status = 403
        result, again, outputs = next_build(build, tmp_path, api, **RELEASE_RUN)
        assert api.requests == []
    assert again == home and outputs["warm"] == "true"


@pytest.mark.parametrize(
    ("kind", "theirs"),
    [("release", QA_RUN), ("preview", QA_RUN), ("qa", RELEASE_RUN), ("label", RELEASE_RUN), ("", QA_RUN), ("Release", RELEASE_RUN)],
)
def test_the_step_after_the_build_touches_only_the_home_of_its_own_kind(build, tmp_path, kind, theirs):
    # The step deletes by paths it is handed, and the kind of the build says which home they may
    # name. Handed the home of the other kind, or no kind at all, it leaves everything as it is.
    host = tmp_path / "host"
    result, home, outputs = choose_home(build, tmp_path, **theirs)
    assert result.returncode == 0 and outputs["warm"] == "true"
    fill(home, *CACHES, "daemon/8.9/daemon-1.out.log")
    before = files(host)
    for outcome in ("failure", "cancelled", "success", "skipped"):
        result = finish_home(build, tmp_path, outcome, outputs, kind=kind)
        assert result.returncode == 0, result.stdout + result.stderr
        (warning,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
        assert "Gradle home left as it is::" in warning
        assert files(host) == before
    # The build whose home it is ends as any build does.
    assert finish_home(build, tmp_path, "success", outputs, kind=theirs["KIND"]).returncode == 0
    assert files(home) == sorted(CACHES)


def shell_function(script: str, name: str) -> str:
    """The text of a function of a step's script, with the comment above it."""
    lines = script.splitlines()
    start = lines.index(f"{name}() {{")
    end = lines.index("}", start)
    while lines[start - 1].startswith("#"):
        start -= 1
    return "\n".join(lines[start : end + 1])


def test_both_steps_delete_the_same_from_a_warm_home(build):
    # What is deleted before a build and after it is one list, and a home is discarded one way:
    # the same for the QA home and for the release home, which share every line of the two steps.
    chosen = step_by_id(build, "gradle-home")["run"]
    tidy = step(build, TIDY)["run"]
    for name in ("home_of", "discard", "list_extra", "scrub", "find_link"):
        assert shell_function(chosen, name) == shell_function(tidy, name), name
        assert shell_function(chosen, name).count("\n") > 5
    # Kept by name, everything else goes: a file that nobody thought of is not kept.
    assert "! -name caches ! -name wrapper ! -name jdks -print0" in shell_function(chosen, "list_extra")
    # No name is spared in init.d, setup-gradle's included.
    assert "gradle-actions" not in chosen and "gradle-actions" not in tidy


def test_the_two_homes_differ_in_their_directory_and_their_name_and_in_nothing_else(build):
    # One function says which home a kind of build has and what it is called, and every path and
    # every message is put together from that. So there is no rule that one home has and the other
    # lacks, but for the one that has to differ: the refs whose runs may use it.
    chosen = step_by_id(build, "gradle-home")["run"]
    tidy = step(build, TIDY)["run"]
    kinds = shell_function(chosen, "home_of")
    for kind, which, title, word in (("qa|label", "qa", "QA", "QA"), ("release|preview", "release", "Release", "release")):
        assert f"  {kind})\n      which={which}\n      Name={title}\n      name={word}\n      ;;" in kinds
    assert 'root="$HOME/android-$which-gradle"' in chosen
    assert '"$root" != /*/android-"$which"-gradle' in tidy
    named = re.compile(r"\bQA\b|[Rr]elease (Gradle )?home|android-(qa|release)-gradle")
    for script, own in (
        (chosen, ['give_up "Only a run on the default branch', 'give_up "Only the run of a release tag']),
        (tidy, []),
    ):
        lines = [line.strip() for line in script.splitlines() if not line.lstrip().startswith("#") and named.search(line)]
        assert [line for line in lines if line not in ("Name=QA", "name=QA")] == [
            line for line in lines if any(line.startswith(start) for start in own)
        ]
        assert len([line for line in lines if line not in ("Name=QA", "name=QA")]) == len(own)
        # And each of the two words is used: a title and a sentence.
        assert "title=$Name Gradle home" in script and "the $name home" in script


def test_no_other_step_and_no_other_workflow_names_a_warm_home(build, entry):
    # The two directories are these builds' alone because nothing else is told where they are: the
    # pull request jobs use the home of the runner's user. The build workflow names each of them
    # once, in the comment above the step that puts the path together.
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text()
        for directory in ("android-qa-gradle", "android-release-gradle", "android-$which-gradle"):
            assert (directory in text) == (path.name == BUILD), (path.name, directory)
        if path.name != BUILD:
            assert "GRADLE_USER_HOME" not in text, path.name
    for item in build["steps"]:
        text = json.dumps(item)
        assert "android-qa-gradle" not in text and "android-release-gradle" not in text, item.get("name")
        names_it = "android-$which-gradle" in text or "steps.gradle-home.outputs.home" in text
        assert names_it == (item.get("id") == "gradle-home" or item.get("name") == TIDY), item.get("name")
        # And the home is set in one place. The Gradle step prints it.
        if "GRADLE_USER_HOME" in text:
            assert item.get("id") in ("gradle-home", "build"), item.get("name")
    # A release says warm or cold, and never where: the kind of its two builds says which home.
    for name in ("primary", "fallback"):
        assert entry["jobs"][name]["with"]["gradle-home"] in ("${{ inputs.gradle-home || 'warm' }}", "cold")
        assert entry["jobs"][name]["with"]["kind"] == "${{ needs.plan.outputs.preview == 'true' && 'preview' || 'release' }}"


def test_no_secret_is_written_to_the_gradle_user_home(build):
    # Where each secret is on disk, and for how long: the keystore and the prepared values in the
    # job's temp directory, local.properties in the work folder. All three are deleted, the work
    # folder is emptied, and none of these paths is in a Gradle user home.
    signing = (ROOT / "android-signing" / "signing.py").read_text()
    assert 'temp = env.get("RUNNER_TEMP", "").strip()' in signing and "path = Path(temp) / KEYSTORE_NAME" in signing
    assert 'os.path.join(os.environ["RUNNER_TEMP"], "android-release.properties")' in step_by_id(build, "values")["run"]
    properties = step_by_id(build, "properties")["run"]
    assert '> local.properties' in properties and "GRADLE_USER_HOME" not in properties and "$HOME" not in properties
    # No step writes a gradle.properties: the two that name it list it among what they delete.
    for item in build["steps"]:
        if "gradle.properties" in item.get("run", ""):
            assert item.get("id") == "gradle-home" or item.get("name") == TIDY
            for line in item["run"].splitlines():
                if "gradle.properties" in line:
                    assert line.lstrip().startswith(("#", "for path in ")), line
    # Memory settings go to Gradle on the command line, not into a file of the home.
    gradle = step_by_id(build, "build")["run"]
    assert '"-Dorg.gradle.jvmargs=$GRADLE_JVMARGS"' in gradle and '"-Pkotlin.daemon.jvmargs=$KOTLIN_DAEMON_JVMARGS"' in gradle
    # And the build writes no task output to a cache of the home, where the values of
    # local.properties would stay inside compiled classes: the flag is there for every kind and home.
    assert "--no-daemon --no-build-cache" in gradle
    assert "GRADLE_HOME" not in gradle and "warm" not in json.dumps(step_by_id(build, "build")["env"])


def write_local_properties(build, tmp_path, keystore: str | None = "release.jks"):
    workspace, temp = tmp_path / "workspace", tmp_path / "temp"
    workspace.mkdir()
    temp.mkdir()
    (workspace / "local.properties").write_text("STALE=1\n")
    (temp / "android-release.properties").write_text("KEYSTORE_PASSWORD=p\nKEY_ALIAS=a\nKEY_PASSWORD=k\nAPP=x\n")
    path = ""
    if keystore:
        (temp / keystore).write_text("keystore")
        path = str(temp / keystore)
    env = {"RUNNER_TEMP": str(temp), "KEYSTORE_FILE": path}
    return run_script(step_by_id(build, "properties")["run"], env, workspace), workspace, temp


def test_local_properties_gets_the_keystore_path_and_the_prepared_values(build, tmp_path):
    result, workspace, temp = write_local_properties(build, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (workspace / "local.properties").read_text().splitlines() == [
        f"KEYSTORE_FILE={temp / 'release.jks'}", "KEYSTORE_PASSWORD=p", "KEY_ALIAS=a", "KEY_PASSWORD=k", "APP=x",
    ]
    assert (workspace / "local.properties").stat().st_mode & 0o077 == 0
    assert not (temp / "android-release.properties").exists()
    assert "Wrote local.properties: 5 entries." in result.stdout


def test_local_properties_is_not_written_without_a_keystore(build, tmp_path):
    result, workspace, _ = write_local_properties(build, tmp_path, keystore=None)
    assert result.returncode == 1
    assert "The keystore was not decoded." in result.stdout
    assert (workspace / "local.properties").read_text() == "STALE=1\n"


def test_the_keystore_path_is_the_one_android_signing_decodes_to(build):
    assert step_by_id(build, "keystore")["with"] == {
        "operation": "decode",
        "keystore-base64": "${{ secrets.KEYSTORE_BASE64 }}",
    }
    assert step_by_id(build, "properties")["env"] == {"KEYSTORE_FILE": "${{ steps.keystore.outputs.keystore-file }}"}


GRADLEW_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$GRADLEW_ARGS"
echo "sentry=${SENTRY_AUTH_TOKEN:-none} home=${GRADLE_USER_HOME:-none}"
echo "BUILD ${GRADLEW_OUTCOME}"
[ "$GRADLEW_OUTCOME" = SUCCESSFUL ]
"""


def run_gradle(build, tmp_path, runner="github-hosted", outcome="SUCCESSFUL", **overrides):
    workspace, temp = tmp_path / "workspace", tmp_path / "temp"
    workspace.mkdir()
    temp.mkdir()
    (workspace / "a.Foo").write_text("")
    executable(workspace / "gradlew", GRADLEW_STUB)
    env = {
        "KIND": "release",
        "VERSION_NAME": "1.13.1",
        "VERSION_CODE": "101350100",
        "GRADLE_ARGS": "",
        "GITHUB_ACTOR": "octocat",
        "GITHUB_TOKEN": "token-for-packages",
        "TOKEN_SOURCE": "GIT_TOKEN",
        "SENTRY_AUTH_TOKEN": "sentry-token",
        "RUNNER_KIND": runner,
        "MAX_WORKERS": "32",
        "GRADLE_JVMARGS": "-Xmx16g -Dfile.encoding=UTF-8",
        "KOTLIN_DAEMON_JVMARGS": "-Xmx6g",
        "RUNNER_TEMP": str(temp),
        "GRADLE_USER_HOME": str(temp / "gradle-user-home"),
        "GRADLEW_ARGS": str(tmp_path / "gradlew-args"),
        "GRADLEW_OUTCOME": outcome,
        **overrides,
    }
    result = run_script(step_by_id(build, "build")["run"], env, workspace)
    return result, (tmp_path / "gradlew-args").read_text().splitlines(), temp / "gradle.log"


def test_gradle_builds_ci_release_with_the_version_and_no_cache(build, tmp_path):
    result, arguments, log = run_gradle(build, tmp_path, GRADLE_ARGS=" -PciBrand=sweetsleep  --tests *.Foo ")
    assert result.returncode == 0, result.stderr
    assert arguments == [
        "ciRelease",
        "-PciVersionName=1.13.1",
        "-PciVersionCode=101350100",
        # Which of the four kinds the build is, for a build that names its APK after it.
        "-PciBuildKind=release",
        "-PciBrand=sweetsleep",
        "--tests",
        "*.Foo",
        "--no-daemon",
        "--no-build-cache",
    ]
    assert "BUILD SUCCESSFUL" in log.read_text()
    assert f"sentry=sentry-token home={tmp_path / 'temp' / 'gradle-user-home'}" in log.read_text()
    # The step says that the token is there, not what it is.
    assert "SENTRY_AUTH_TOKEN is set for this step." in result.stdout
    assert "sentry-token" not in result.stdout.split("sentry=")[0]


def test_a_qa_build_runs_ci_qa_the_same_way(build, tmp_path):
    result, arguments, log = run_gradle(
        build, tmp_path, KIND="qa", VERSION_NAME="2.0.0-qa.57", VERSION_CODE="200000057", SENTRY_AUTH_TOKEN=""
    )
    assert result.returncode == 0, result.stderr
    # The same uncached build as a release, in whatever home: it is signed with the same key.
    assert arguments == [
        "ciQa", "-PciVersionName=2.0.0-qa.57", "-PciVersionCode=200000057", "-PciBuildKind=qa", "--no-daemon",
        "--no-build-cache",
    ]
    assert "Task: ciQa. Kind: qa. Version: 2.0.0-qa.57 (200000057)." in result.stdout
    assert "SENTRY_AUTH_TOKEN is not set: the build uploads nothing to Sentry." in result.stdout


@pytest.mark.parametrize(
    ("kind", "task", "version", "code"),
    [
        ("release", "ciRelease", "1.13.1", "101350100"),
        # A preview tag is built by the task of a release, a label build by the task of a QA build.
        ("preview", "ciRelease", "1.14.0-preview.2", "101449002"),
        ("qa", "ciQa", "1.13.1-qa.57", "101300057"),
        ("label", "ciQa", "1.13.1-ble-test.2", "101350002"),
    ],
)
def test_each_of_the_four_kinds_has_its_task_and_is_passed_to_the_build(build, tmp_path, kind, task, version, code):
    result, arguments, _ = run_gradle(build, tmp_path, KIND=kind, VERSION_NAME=version, VERSION_CODE=code)
    assert result.returncode == 0, result.stderr
    assert arguments[:4] == [task, f"-PciVersionName={version}", f"-PciVersionCode={code}", f"-PciBuildKind={kind}"]
    assert step_by_id(build, "build")["env"]["KIND"] == "${{ inputs.kind }}"


@pytest.mark.parametrize("kind", ["", "Release", "ciRelease", "assembleDebug", "qa; rm -rf ."])
def test_the_gradle_task_is_one_of_two_names(build, tmp_path, kind):
    # The task is chosen by the kind, never taken from a value: nothing a caller writes is run as a
    # task, and nothing but one of four words reaches the build as its kind.
    result, _, _ = run_gradle_unstarted(build, tmp_path, kind)
    assert result.returncode == 1
    assert "::error::kind is none of release, preview, qa and label." in result.stdout
    assert not (tmp_path / "gradlew-args").exists(), "gradlew is not started"


def check_planned(build, tmp_path, **overrides):
    env = {
        "KIND": "qa", "REF": SHA, "PLANNED_SHA": SHA, "VERSION_NAME": "1.13.1-qa.57", "VERSION_CODE": "101300057",
        **overrides,
    }
    return run_script(step_by_id(build, "planned")["run"], env, tmp_path)


@pytest.mark.parametrize(
    ("kind", "version"),
    [("release", "1.13.1"), ("preview", "2.0.0-preview.3"), ("qa", "1.13.1-qa.57"), ("label", "1.13.1-ble-test.2")],
)
def test_a_complete_plan_passes(build, tmp_path, kind, version):
    result = check_planned(build, tmp_path, KIND=kind, VERSION_NAME=version)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Planned: {kind} build {version} (101300057) of {SHA} at {SHA}." in result.stdout


@pytest.mark.parametrize(
    ("overrides", "named"),
    [
        ({"VERSION_NAME": ""}, "VERSION_NAME"),
        ({"VERSION_CODE": ""}, "VERSION_CODE"),
        ({"PLANNED_SHA": "", "REF": ""}, "REF, PLANNED_SHA"),
        # Put together from an output that was dropped: half a name.
        ({"VERSION_NAME": "-qa.57"}, "part of VERSION_NAME (-qa.57)"),
        ({"VERSION_NAME": "1.13.1-qa."}, "part of VERSION_NAME (1.13.1-qa.)"),
        ({"VERSION_NAME": "1.13.1-.2"}, "part of VERSION_NAME (1.13.1-.2)"),
    ],
)
def test_a_plan_with_a_dropped_output_ends_the_build_with_the_reason(build, tmp_path, overrides, named):
    # The runner drops a job output that contains the value of a secret and does not fail the job
    # that set it. Without this step the build would fail on a version Gradle cannot read, or on
    # a checkout of nothing, and name no reason.
    result = check_planned(build, tmp_path, **overrides)
    assert result.returncode == 1
    assert f"::error title=The plan is incomplete::Empty: {named}. The plan job passed, so the runner dropped an output" in result.stdout
    assert "the value of a secret" in result.stdout
    planned = step_by_id(build, "planned")
    assert planned["env"] == {
        "KIND": "${{ inputs.kind }}",
        "REF": "${{ inputs.ref }}",
        "PLANNED_SHA": "${{ inputs.sha }}",
        "VERSION_NAME": "${{ inputs.version-name }}",
        "VERSION_CODE": "${{ inputs.version-code }}",
    }
    # Another runner would be handed the same plan: the build reports code, and is not run again.
    assert "steps.planned.outcome == 'failure'" in build["outputs"]["verdict"]


def run_gradle_unstarted(build, tmp_path, kind):
    workspace, temp = tmp_path / "workspace", tmp_path / "temp"
    workspace.mkdir()
    temp.mkdir()
    executable(workspace / "gradlew", GRADLEW_STUB)
    env = {
        "KIND": kind, "VERSION_NAME": "1.13.1", "VERSION_CODE": "101350100", "GRADLE_ARGS": "", "GITHUB_ACTOR": "octocat",
        "GITHUB_TOKEN": "t", "TOKEN_SOURCE": "GIT_TOKEN", "SENTRY_AUTH_TOKEN": "", "RUNNER_KIND": "github-hosted",
        "MAX_WORKERS": "", "GRADLE_JVMARGS": "", "KOTLIN_DAEMON_JVMARGS": "", "RUNNER_TEMP": str(temp),
        "GRADLE_USER_HOME": str(temp / "gradle-user-home"), "GRADLEW_ARGS": str(tmp_path / "gradlew-args"),
        "GRADLEW_OUTCOME": "SUCCESSFUL",
    }
    return run_script(step_by_id(build, "build")["run"], env, workspace), None, None


def test_gradle_on_a_self_hosted_runner_limits_workers_and_memory(build, tmp_path):
    result, arguments, _ = run_gradle(build, tmp_path, runner="self-hosted")
    assert result.returncode == 0, result.stderr
    assert arguments[4:] == [
        "--no-daemon",
        "--no-build-cache",
        "--max-workers=32",
        "-Dorg.gradle.jvmargs=-Xmx16g -Dfile.encoding=UTF-8",
        "-Pkotlin.daemon.jvmargs=-Xmx6g",
    ]


def test_gradle_without_a_sentry_token_says_so(build, tmp_path):
    result, _, log = run_gradle(build, tmp_path, SENTRY_AUTH_TOKEN="")
    assert result.returncode == 0, result.stderr
    assert "SENTRY_AUTH_TOKEN is not set: the build uploads nothing to Sentry." in result.stdout
    assert "sentry=none" in log.read_text()


def test_a_failed_release_build_fails_the_step_despite_the_pipe(build, tmp_path):
    result, _, log = run_gradle(build, tmp_path, outcome="FAILED")
    assert result.returncode != 0
    assert "BUILD FAILED" in log.read_text()


def test_the_sentry_token_reaches_the_gradle_step_only(build, entry):
    for item in build["steps"]:
        mentions = "SENTRY_AUTH_TOKEN" in json.dumps({key: value for key, value in item.items() if key != "run"})
        assert mentions == (item.get("id") == "build"), item.get("name")
    # A release always gets it. A QA build gets it only when its caller asks for the upload.
    assert step_by_id(build, "build")["env"]["SENTRY_AUTH_TOKEN"] == (
        "${{ inputs.sentry-upload && secrets.SENTRY_AUTH_TOKEN || '' }}"
    )
    upload = trigger(load(BUILD))["inputs"]["sentry-upload"]
    assert (upload["type"], upload["default"], upload["required"]) == ("boolean", True, False)
    for name in ("primary", "fallback"):
        assert "sentry-upload" not in entry["jobs"][name]["with"]
    assert "SENTRY_AUTH_TOKEN" not in json.dumps(entry["jobs"])


# --- build: the APKs -----------------------------------------------------------------------

# Answers with the version in APK_NAME and APK_CODE, except for an APK listed in APK_OTHER, which
# answers as a local build does.
AAPT2_STUB = """#!/usr/bin/env bash
[ "$1 $2" = "dump badging" ] || exit 64
name="$APK_NAME"
code="$APK_CODE"
case " ${APK_OTHER:-} " in *" $(basename "$3") "*) name=0.0.0-dev; code=1 ;; esac
echo "package: name='ai.asleep.app' versionCode='${code}' versionName='${name}' platformBuildVersionName='16'"
echo "application-label:'App'"
"""
ONE_APK = ("app/build/outputs/apk/release/App_1.13.1.apk",)
FLAVOR_APKS = (
    "app/build/outputs/apk/sleephub/release/SleepHub_release_1.13.1_101350100.apk",
    "app/build/outputs/apk/sweet sleep/release/SweetSleep_release_1.13.1_101350100.apk",
)


def check_apks(build, tmp_path, apks=ONE_APK, **overrides):
    workspace, sdk = tmp_path / "workspace", tmp_path / "sdk"
    (workspace / "app/build/outputs/apk").mkdir(parents=True)
    # Not APKs: the files Gradle writes next to them.
    (workspace / "app/build/outputs/apk/output-metadata.json").write_text("{}")
    for name in apks:
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("apk")
    for version in ("35.0.0", "36.1.0", "9.0.0"):
        (sdk / "build-tools" / version).mkdir(parents=True)
        executable(sdk / "build-tools" / version / "aapt2", AAPT2_STUB)
    output = tmp_path / "output"
    output.write_text("")
    env = {
        "KIND": "release",
        "APK_DIRECTORY": "app/build/outputs/apk",
        "VERSION_NAME": "1.13.1",
        "VERSION_CODE": "101350100",
        "BUILD_TOOLS_VERSION": "",
        "ANDROID_HOME": str(sdk),
        "APK_NAME": "1.13.1",
        "APK_CODE": "101350100",
        "GITHUB_OUTPUT": str(output),
        **overrides,
    }
    result = run_script(step_by_id(build, "apk")["run"], env, workspace)
    lines = output.read_text().splitlines()
    # A refusal of the APKs themselves is marked, and lists no path.
    check_apks.refused = lines == ["refused=true"]
    paths = lines[1:-1] if lines and not check_apks.refused else None
    if paths is not None:
        assert (lines[0], lines[-1]) == ("paths<<android-release-apks", "android-release-apks")
    return result, paths


def test_the_one_apk_with_the_planned_version_passes(build, tmp_path):
    result, paths = check_apks(build, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths == list(ONE_APK)


def test_every_flavor_s_apk_is_checked_and_listed(build, tmp_path):
    result, paths = check_apks(build, tmp_path, apks=FLAVOR_APKS)
    assert result.returncode == 0, result.stdout + result.stderr
    # One path per line, a space in a flavor directory included.
    assert paths == list(FLAVOR_APKS)
    for name in FLAVOR_APKS:
        assert f"{name}: versionName=1.13.1 versionCode=101350100" in result.stdout


@pytest.mark.parametrize(
    ("built", "message"),
    [
        ({"APK_NAME": "0.0.0-dev", "APK_CODE": "1"}, "App_1.13.1.apk is version 0.0.0-dev (1), and the release is 1.13.1 (101350100)."),
        ({"APK_CODE": "101300001"}, "App_1.13.1.apk is version 1.13.1 (101300001)"),
        ({"APK_NAME": "1.13.1-qa.3"}, "App_1.13.1.apk is version 1.13.1-qa.3 (101350100)"),
    ],
)
def test_an_apk_with_another_version_is_refused(build, tmp_path, built, message):
    result, paths = check_apks(build, tmp_path, **built)
    assert result.returncode == 1
    assert message in result.stdout
    assert "-PciVersionName and -PciVersionCode" in result.stdout
    assert paths is None and check_apks.refused


def test_one_flavor_with_another_version_refuses_the_release(build, tmp_path):
    result, paths = check_apks(build, tmp_path, apks=FLAVOR_APKS, APK_OTHER="SweetSleep_release_1.13.1_101350100.apk")
    assert result.returncode == 1
    assert "SweetSleep_release_1.13.1_101350100.apk is version 0.0.0-dev (1)" in result.stdout
    assert result.stdout.count("::error::") == 1
    assert paths is None and check_apks.refused


def test_a_build_that_left_no_apk_is_refused(build, tmp_path):
    result, paths = check_apks(build, tmp_path, apks=())
    assert result.returncode == 1
    assert "::error::ciRelease left no APK under app/build/outputs/apk." in result.stdout
    assert paths is None and check_apks.refused


def test_a_qa_apk_has_to_carry_the_qa_version(build, tmp_path):
    qa = {"KIND": "qa", "VERSION_NAME": "2.0.0-qa.57", "VERSION_CODE": "200000057"}
    result, paths = check_apks(build, tmp_path, APK_NAME="2.0.0-qa.57", APK_CODE="200000057", **qa)
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths == list(ONE_APK)
    # A ciQa that builds the release version, or ignores the properties.
    result, paths = check_apks(build, tmp_path / "release", **qa)
    assert result.returncode == 1
    assert "App_1.13.1.apk is version 1.13.1 (101350100), and the QA build is 2.0.0-qa.57 (200000057)." in result.stdout
    assert paths is None and check_apks.refused
    result, _ = check_apks(build, tmp_path / "none", apks=(), **qa)
    assert "::error::ciQa left no APK under app/build/outputs/apk." in result.stdout
    # The other two kinds are named in the refusal as what they are.
    label = {"KIND": "label", "VERSION_NAME": "1.13.2-ble-test.1", "VERSION_CODE": "101350101"}
    result, _ = check_apks(build, tmp_path / "label", **label)
    assert "and the label build is 1.13.2-ble-test.1 (101350101)." in result.stdout
    preview = {"KIND": "preview", "VERSION_NAME": "1.14.0-preview.1", "VERSION_CODE": "101449001"}
    result, _ = check_apks(build, tmp_path / "preview", **preview)
    assert "and the preview is 1.14.0-preview.1 (101449001)." in result.stdout
    result, _ = check_apks(build, tmp_path / "preview-none", apks=(), **preview)
    assert "::error::ciRelease left no APK under app/build/outputs/apk." in result.stdout


@pytest.mark.parametrize("name", ["App 1.13.1.apk", "앱_1.13.1.apk", "App_(1.13.1).apk", "-App.apk", ".App.apk"])
def test_an_apk_whose_name_github_would_change_is_refused(build, tmp_path, name):
    # GitHub replaces other characters in the name of a release asset, and the publish jobs find
    # the APKs of a release by the names the build gave them.
    result, paths = check_apks(build, tmp_path, apks=(f"app/build/outputs/apk/release/{name}",))
    assert result.returncode == 1
    assert f"::error::APK file names may hold letters, digits and . _ - only, and these do not: {name}." in result.stdout
    assert paths is None and check_apks.refused


@pytest.mark.parametrize("directory", ["app/build/outputs/elsewhere", "", "-delete"])
def test_the_apk_directory_has_to_exist(build, tmp_path, directory):
    result, paths = check_apks(build, tmp_path, APK_DIRECTORY=directory)
    assert result.returncode == 1
    assert "is not a directory after the build" in result.stdout
    assert paths is None and check_apks.refused
    assert (tmp_path / "workspace" / ONE_APK[0]).exists()


def test_apks_that_would_collide_as_release_assets_are_refused(build, tmp_path):
    apks = ("app/build/outputs/apk/one/release/app-release.apk", "app/build/outputs/apk/two/release/app-release.apk")
    result, paths = check_apks(build, tmp_path, apks=apks)
    assert result.returncode == 1
    assert "share a file name: app-release.apk" in result.stdout
    assert paths is None and check_apks.refused


def test_aapt2_comes_from_the_named_build_tools_version(build, tmp_path):
    result, _ = check_apks(build, tmp_path, BUILD_TOOLS_VERSION="35.0.0")
    assert result.returncode == 0, result.stdout + result.stderr
    result, _ = check_apks(build, tmp_path / "missing", BUILD_TOOLS_VERSION="34.0.0")
    assert result.returncode == 1
    assert "aapt2 was not found" in result.stdout and "(version 34.0.0)" in result.stdout
    # The tool is missing on this runner; another runner may have it.
    assert not check_apks.refused


def test_without_an_sdk_the_apks_are_not_passed_unchecked(build, tmp_path):
    result, paths = check_apks(build, tmp_path, ANDROID_HOME=str(tmp_path / "no-sdk"))
    assert result.returncode == 1
    assert "No Android SDK with build-tools" in result.stdout
    assert paths is None and not check_apks.refused


def test_the_apks_are_verified_uploaded_and_the_secrets_deleted(build):
    names = [item.get("name") for item in build["steps"]]
    order = [
        "Run Gradle",
        "Check the APKs",
        "Verify the APK signatures",
        "Upload the signed APKs",
        "Delete the keystore and local.properties",
        "Empty the work folder again",
        TIDY,
        "Report the verdict",
    ]
    assert names[-len(order) :] == order
    # Every APK that was checked is verified and uploaded: both steps take the same list.
    verify = step(build, "Verify the APK signatures")["with"]
    assert verify == {
        "operation": "verify",
        "apk-file": "${{ steps.apk.outputs.paths }}",
        "expected-cert-sha256": "${{ inputs.expected-cert-sha256 }}",
        "build-tools-version": "${{ inputs.build-tools-version }}",
    }
    upload = step(build, "Upload the signed APKs")
    # Two names for four kinds: what android-release.yml downloads (a release or a preview) and
    # what android-qa.yml downloads (a QA build or a label build).
    family = "(inputs.kind == 'qa' || inputs.kind == 'label')"
    assert upload["with"]["name"] == "android-${{ " + family + " && 'qa' || 'release' }}-apk-${{ inputs.attempt }}"
    # A QA artifact is the way to the publish job and nothing else: the shortest time GitHub keeps one.
    assert upload["with"]["retention-days"] == "${{ " + family + " && 1 || 90 }}"
    assert upload["with"]["path"] == "${{ steps.apk.outputs.paths }}"
    assert upload["with"]["if-no-files-found"] == "error"
    cleanup = step(build, "Delete the keystore and local.properties")
    assert cleanup["if"] == "${{ always() }}"
    assert cleanup["with"]["operation"] == "cleanup"
    assert cleanup["with"]["paths"].splitlines() == [
        "local.properties",
        "${{ runner.temp }}/android-release.properties",
    ]


# --- build: verdict and outputs ------------------------------------------------------------


def test_the_verdict_covers_every_step_before_the_build(build):
    steps = build["steps"]
    verdict = steps[-1]
    assert verdict["id"] == "verdict"
    assert verdict["if"] == "${{ always() && steps.planned.outcome != 'failure' && steps.values.outcome != 'failure' }}"
    ids = [item.get("id") for item in steps]
    before = [identifier for identifier in ids[: ids.index("build")] if identifier not in ("planned", "values")]
    assert None not in before, "a step before the build without an id cannot be reported"
    reported = re.findall(r"\$\{\{ steps\.([a-z-]+)\.outcome \}\}", verdict["with"]["setup-outcome"])
    assert reported == before
    assert re.sub(r"\$\{\{ steps\.[a-z-]+\.outcome \}\}", "", verdict["with"]["setup-outcome"]).strip() == ""
    assert verdict["with"]["build-outcome"] == "${{ steps.build.outcome }}"
    assert verdict["with"]["job-status"] == "${{ job.status }}"
    # A step that may be skipped would read as a failed setup.
    for item in steps[: ids.index("build") + 1]:
        assert "if" not in item, item.get("name")
    # A missing secret is final, and so are an incomplete plan and APKs that cannot be released: the
    # other runner would end the same way, after another cold build. The verdict is the only output:
    # the runner drops a job output that contains a secret's value, and a file or artifact name can.
    #
    # The Gradle user home has no say in it: a failure of the code in the QA home is code, and no
    # second build follows it on the GitHub-hosted runner. The step after the build discards the home
    # of a failed Gradle run, so running the failed jobs again is what tells a damaged home from the code.
    assert build["outputs"] == {
        "verdict": (
            "${{ (steps.planned.outcome == 'failure' || steps.values.outcome == 'failure' "
            "|| steps.apk.outputs.refused == 'true') && 'code' || steps.verdict.outputs.verdict }}"
        )
    }
    assert "gradle-home" not in build["outputs"]["verdict"]
    assert set(trigger(load(BUILD))["outputs"]) == {"verdict"}


def test_the_build_job_reads_its_secrets_from_the_environment(build):
    assert build["environment"] == "${{ inputs.environment }}"
    assert build["runs-on"] == "${{ fromJSON(inputs.runs-on) }}"
    # The job has the permissions of the job that calls the build workflow, which declares none:
    # for a release, what android-release.yml gives every job. (test_qa.py has why, and what the
    # QA build gets on top.)
    assert "permissions" not in load(BUILD) and "permissions" not in build
    assert load(ENTRY)["permissions"] == {"contents": "read", "packages": "read"}
    for name in ("primary", "fallback"):
        assert "permissions" not in load(ENTRY)["jobs"][name]


# --- wiring ------------------------------------------------------------------------------------


def test_primary_and_fallback_pass_the_same_inputs(entry):
    inputs = trigger(entry)["inputs"]
    inner = trigger(load(BUILD))
    primary, fallback = entry["jobs"]["primary"], entry["jobs"]["fallback"]
    assert primary["uses"] == fallback["uses"] == f"./.github/workflows/{BUILD}"
    # The names in local-properties-secrets are known only to the caller, so every secret is handed on.
    assert primary["secrets"] == fallback["secrets"] == "inherit"
    assert "secrets" not in inner
    # sentry-upload is left at its default: a release always gets the token.
    left_out = {"sentry-upload"}
    assert set(primary["with"]) == set(fallback["with"]) == set(inner["inputs"]) - left_out
    assert primary["with"]["attempt"] == "primary" and fallback["with"]["attempt"] == "fallback"
    # release or preview, from the plan's true or false: the word itself is not a job output.
    assert primary["with"]["kind"] == fallback["with"]["kind"] == "${{ needs.plan.outputs.preview == 'true' && 'preview' || 'release' }}"
    planned = {"sha": "sha", "version-name": "version", "version-code": "version-code"}
    for name, output in planned.items():
        assert primary["with"][name] == fallback["with"][name] == f"${{{{ needs.plan.outputs.{output} }}}}"
    # gradle-home is the one input the two builds do not share: the second is cold whatever it says.
    forwarded = set(inner["inputs"]) - {"runs-on", "attempt", "kind", "ref", "gradle-home", *left_out, *planned}
    assert forwarded == set(inputs) - {
        "tag", "runner-labels", "fallback-runs-on", "source-branch", "required-checks", "release-notes-prompt", "gradle-home",
        "version-code-scheme", "version-code-floor", "asset-pattern", "version-code-from",
    }
    for name in forwarded:
        assert primary["with"][name] == fallback["with"][name] == f"${{{{ inputs.{name} }}}}"
        assert inputs[name]["type"] == inner["inputs"][name]["type"], name
        if inputs[name]["default"] == "":
            assert inner["inputs"][name]["required"] is False, name
    hosted = "(startsWith(inputs.fallback-runs-on, '[') && inputs.fallback-runs-on) || toJSON(inputs.fallback-runs-on || 'ubuntu-latest') }}"
    assert primary["with"]["runs-on"] == "${{ needs.plan.outputs.runs-on || " + hosted
    assert fallback["with"]["runs-on"] == "${{ " + hosted


def test_fallback_runs_only_after_a_self_hosted_infrastructure_failure(entry):
    condition = " ".join(entry["jobs"]["fallback"]["if"].split())
    clauses = (
        "!cancelled()",
        "needs.plan.result == 'success'",
        "needs.plan.outputs.self-hosted == 'true'",
        "(needs.primary.result == 'failure' || needs.primary.result == 'cancelled')",
        "needs.primary.outputs.verdict != 'code'",
    )
    assert condition == "${{ " + " && ".join(clauses) + " }}"
    assert entry["jobs"]["fallback"]["needs"] == ["plan", "primary"]
    assert "if" not in entry["jobs"]["primary"]


def test_publish_takes_the_apk_of_the_build_that_passed(entry):
    publish = entry["jobs"]["publish"]
    assert publish["needs"] == ["plan", "primary", "fallback"]
    assert publish["if"] == (
        "${{ !cancelled() && (needs.primary.result == 'success' || needs.fallback.result == 'success') }}"
    )
    assert publish["runs-on"] == "ubuntu-latest"
    # The only job that publishes, and it runs none of the repository's code. The plan may write
    # a ref, the build number of build-number, and runs none of it either.
    assert publish["permissions"] == {"contents": "write", "pull-requests": "read"}
    assert entry["permissions"] == {"contents": "read", "packages": "read"}
    assert entry["jobs"]["plan"]["permissions"] == {"contents": "write", "checks": "read"}
    assert "gh release" not in json.dumps(entry["jobs"]["plan"])
    download = step(publish, "Download the signed APKs")["with"]
    # The name the build job uploads under, built from the results and not read from an output.
    assert download["name"] == "android-release-apk-${{ needs.primary.result == 'success' && 'primary' || 'fallback' }}"
    assert "outputs.artifact" not in (WORKFLOWS / ENTRY).read_text()
    checkout = publish["steps"][0]["with"]
    assert checkout == {"ref": "refs/tags/${{ needs.plan.outputs.tag }}", "fetch-depth": 0, "persist-credentials": False}
    notes = step(publish, "Write the release notes")
    assert notes["uses"] == "asleep-ai/actions/release-notes@release-notes/v1"
    assert notes["if"] == "${{ steps.release.outputs.exists == 'false' }}"
    previous = step(publish, "Find the previous release of the line")
    assert previous["id"] == "previous" and previous["if"] == notes["if"]
    assert notes["with"]["previous-tag"] == "${{ steps.previous.outputs.tag }}"
    # Without a previous release the action would look for a tag itself, and could find one that was
    # left out on purpose. A pattern without a wildcard that names no tag finds none.
    pattern = notes["with"]["tag-pattern"]
    assert not set("*?[") & set(pattern) and not re.fullmatch(r"v[0-9].*", pattern)
    assert notes["with"]["openai-api-key"] == "${{ secrets.OPENAI_API_KEY }}"
    create = step(publish, "Create or update the GitHub Release")
    assert notes["with"]["output-file"] == create["env"]["NOTES_FILE"]
    assert create["env"]["LATEST"] == "${{ needs.plan.outputs.latest }}"


def previous_release(entry, tmp_path, repo: Path, tag: str, released: list[str]) -> str:
    directory = gh_directory(tmp_path, [], released=released)
    output = tmp_path / "previous-output"
    output.write_text("")
    env = {
        "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
        "GH_DIR": str(directory),
        "GH_REPO": "acme/app",
        "TAG": tag,
        "GITHUB_OUTPUT": str(output),
    }
    script = step(entry["jobs"]["publish"], "Find the previous release of the line")["run"]
    result = run_script(script, env, repo)
    assert result.returncode == 0, result.stdout + result.stderr
    return output.read_text()


def test_the_notes_start_at_the_previous_release_of_the_same_line(entry, tmp_path):
    from test_pr_check import commit, git, new_repository

    # main line:    base(v1.13.0) ── a(v2.0.0) ── b(v2.0.1, tagged, never published) ── c(v2.0.2)
    # release/1.x:    └── h1(v1.13.1) ── h2(v1.13.2)
    repo = new_repository(tmp_path / "repo")
    git(repo, "tag", "v1.13.0")
    git(repo, "tag", "v1.13.0-handok-reset-off.84")
    git(repo, "checkout", "-q", "-b", "release/1.x")
    commit(repo, {"hotfix.kt": "1"}, "hotfix one")
    git(repo, "tag", "-a", "v1.13.1", "-m", "v1.13.1")
    commit(repo, {"hotfix.kt": "2"}, "hotfix two")
    git(repo, "tag", "v1.13.2")
    git(repo, "checkout", "-q", "main")
    for number, tag in enumerate(("v2.0.0", "v2.0.1", "v2.0.2")):
        commit(repo, {"app.kt": str(number)}, f"change {number}")
        git(repo, "tag", tag)
    released = ["v2.0.0", "v1.13.1", "v1.13.0-handok-reset-off.84", "v1.13.0"]

    def previous(tag: str, name: str) -> str:
        return previous_release(entry, tmp_path / name, repo, tag, released)

    # A maintenance release starts at the release before it on its own branch, not at 2.0.0.
    assert previous("v1.13.2", "maintenance") == "tag=v1.13.1\n"
    # The first release of a new major starts where its line left the old one.
    assert previous("v2.0.0", "major") == "tag=v1.13.0\n"
    # v2.0.1 was never published: its changes belong in the notes of v2.0.2.
    assert previous("v2.0.2", "unpublished") == "tag=v2.0.0\n"
    assert previous("v1.13.0", "first") == "tag=\n"


def test_the_notes_of_a_preview_start_at_the_preview_before_it(entry, tmp_path):
    from test_pr_check import commit, git, new_repository

    # base(v1.13.0) ── a(v2.0.0-preview.1) ── b(.2, never published) ── c(.3) ── d(.10) ── e(v2.0.0) ── f(v2.1.0-preview.1)
    repo = new_repository(tmp_path / "repo")
    git(repo, "tag", "v1.13.0")
    tags = ("v2.0.0-preview.1", "v2.0.0-preview.2", "v2.0.0-preview.3", "v2.0.0-preview.10", "v2.0.0", "v2.1.0-preview.1")
    for number, tag in enumerate(tags):
        commit(repo, {"app.kt": str(number)}, f"change {number}")
        git(repo, "tag", tag)
    released = ["v1.13.0", "v2.0.0-preview.1", "v2.0.0-preview.3", "v2.0.0-preview.10", "v2.0.0"]

    def previous(tag: str, name: str) -> str:
        return previous_release(entry, tmp_path / name, repo, tag, released)

    # The first preview of a version starts where its release would: at the last release of the line.
    assert previous("v2.0.0-preview.1", "first") == "tag=v1.13.0\n"
    # The next ones list what changed since the published preview before, in the order of their numbers.
    assert previous("v2.0.0-preview.2", "second") == "tag=v2.0.0-preview.1\n"
    assert previous("v2.0.0-preview.3", "unpublished") == "tag=v2.0.0-preview.1\n"
    assert previous("v2.0.0-preview.10", "tenth") == "tag=v2.0.0-preview.3\n"
    # The release never starts at one of its previews: its notes are everything since the release before.
    assert previous("v2.0.0", "release") == "tag=v1.13.0\n"
    # And a preview of the next version starts at that release, not at a preview of another version.
    assert previous("v2.1.0-preview.1", "next") == "tag=v2.0.0\n"


def test_an_unreadable_release_list_stops_the_notes(entry, tmp_path):
    from test_pr_check import new_repository

    repo = new_repository(tmp_path / "repo")
    directory = gh_directory(tmp_path, [])
    (directory / "release-error").write_text("gh: Server Error (HTTP 502)\n")
    env = {
        "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
        "GH_DIR": str(directory),
        "GH_REPO": "acme/app",
        "TAG": "v1.0.0",
        "GITHUB_OUTPUT": str(tmp_path / "previous-output"),
    }
    result = run_script(step(entry["jobs"]["publish"], "Find the previous release of the line")["run"], env, repo)
    assert result.returncode == 1
    assert "::error::Cannot list the releases of acme/app." in result.stdout


def publish_release(
    entry, tmp_path, exists: str, apks=("SleepHub_release_1.13.1_101350100.apk",), built_on="primary", latest="true",
    **overrides,
):
    directory = gh_directory(tmp_path, [])
    apk_directory = tmp_path / "apk"
    for name in apks:
        (apk_directory / name).parent.mkdir(parents=True, exist_ok=True)
        (apk_directory / name).write_text("apk")
    apk_directory.mkdir(exist_ok=True)
    summary = tmp_path / "summary"
    env = {
        "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
        "GH_DIR": str(directory),
        "GH_REPO": "acme/app",
        "GH_TOKEN": "token",
        "TAG": "v1.13.1",
        "VERSION": "1.13.1",
        "VERSION_CODE": "101350100",
        "LATEST": latest,
        "KIND": "release",
        "EXISTS": exists,
        "APK_DIRECTORY": str(apk_directory),
        "NOTES_FILE": str(tmp_path / "notes.md"),
        "BUILT_ON": built_on,
        "SELF_HOSTED": "true",
        "GITHUB_SERVER_URL": "https://github.invalid",
        "GITHUB_STEP_SUMMARY": str(summary),
        **overrides,
    }
    script = step(entry["jobs"]["publish"], "Create or update the GitHub Release")["run"]
    result = run_script(script, env, tmp_path)
    return result, (directory / "calls").read_text().splitlines(), summary


PREVIEW = {"TAG": "v2.0.0-preview.2", "VERSION": "2.0.0-preview.2", "VERSION_CODE": "200049002", "KIND": "preview"}


def test_a_preview_is_published_as_a_pre_release_that_is_not_the_latest(entry, tmp_path):
    apks = ("HeySleep_preview_2.0.0-preview.2_200049002.apk",)
    result, calls, summary = publish_release(entry, tmp_path, "false", apks=apks, latest="false", **PREVIEW)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [
        "release create v2.0.0-preview.2 --verify-tag --title v2.0.0-preview.2 "
        f"--notes-file {tmp_path / 'notes.md'} --prerelease --latest=false {tmp_path / 'apk' / apks[0]}"
    ]
    text = summary.read_text()
    assert "### Android preview v2.0.0-preview.2" in text
    assert "Created the pre-release with HeySleep_preview_2.0.0-preview.2_200049002.apk" in text
    assert "| 2.0.0-preview.2 | 200049002 | false | a self-hosted runner |" in text


def test_a_preview_built_again_keeps_its_pre_release(entry, tmp_path):
    result, calls, _ = publish_release(entry, tmp_path, "true", apks=("a.apk",), latest="false", **PREVIEW)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"release upload v2.0.0-preview.2 {tmp_path / 'apk' / 'a.apk'} --clobber"]


def test_the_plan_decides_that_a_preview_is_a_pre_release(entry):
    create = step(entry["jobs"]["publish"], "Create or update the GitHub Release")
    assert create["env"]["KIND"] == "${{ needs.plan.outputs.preview == 'true' && 'preview' || 'release' }}"
    assert create["env"]["VERSION"] == "${{ needs.plan.outputs.version }}"


def test_a_new_release_is_created_with_the_notes_and_the_apk(entry, tmp_path):
    result, calls, summary = publish_release(entry, tmp_path, "false")
    assert result.returncode == 0, result.stdout + result.stderr
    apk = tmp_path / "apk" / "SleepHub_release_1.13.1_101350100.apk"
    assert calls == [
        f"release create v1.13.1 --verify-tag --title v1.13.1 --notes-file {tmp_path / 'notes.md'} --latest=true {apk}"
    ]
    text = summary.read_text()
    assert "Created the release with SleepHub_release_1.13.1_101350100.apk: <https://github.invalid/acme/app/releases/tag/v1.13.1>" in text
    assert "| 1.13.1 | 101350100 | true | a self-hosted runner |" in text
    assert "::warning" not in result.stdout


def test_a_release_of_a_lower_line_is_not_marked_latest(entry, tmp_path):
    result, calls, summary = publish_release(entry, tmp_path, "false", latest="false")
    assert result.returncode == 0, result.stdout + result.stderr
    assert " --latest=false " in calls[0]
    assert "| 1.13.1 | 101350100 | false | a self-hosted runner |" in summary.read_text()


def test_every_apk_of_the_build_is_attached(entry, tmp_path):
    # As the artifact arrives: the directories of the flavors, one with a space.
    apks = ("sleephub/release/SleepHub_release_1.13.1_101350100.apk", "sweet sleep/release/SweetSleep_release_1.13.1_101350100.apk")
    result, calls, summary = publish_release(entry, tmp_path, "false", apks=apks)
    assert result.returncode == 0, result.stdout + result.stderr
    first, second = (str(tmp_path / "apk" / name) for name in apks)
    assert calls == [
        f"release create v1.13.1 --verify-tag --title v1.13.1 --notes-file {tmp_path / 'notes.md'} --latest=true {first} {second}"
    ]
    assert "Created the release with SleepHub_release_1.13.1_101350100.apk, SweetSleep_release_1.13.1_101350100.apk" in summary.read_text()


def test_an_existing_release_keeps_its_notes_and_gets_the_apk(entry, tmp_path):
    result, calls, summary = publish_release(entry, tmp_path, "true", apks=("SweetSleep_release_1.13.1_101350100.apk",))
    assert result.returncode == 0, result.stdout + result.stderr
    apk = tmp_path / "apk" / "SweetSleep_release_1.13.1_101350100.apk"
    # Neither the notes nor the latest mark of an existing release are touched.
    assert calls == [f"release upload v1.13.1 {apk} --clobber"]
    text = summary.read_text()
    assert "Added SweetSleep_release_1.13.1_101350100.apk to the existing release" in text
    assert "| 1.13.1 | 101350100 | unchanged | a self-hosted runner |" in text


def test_a_release_built_on_the_fallback_runner_says_so(entry, tmp_path):
    result, _, summary = publish_release(entry, tmp_path, "false", built_on="fallback")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning title=Self-hosted runner problem::" in result.stdout
    assert "the GitHub-hosted runner, after the self-hosted build did not pass" in summary.read_text()


def test_publish_needs_an_apk(entry, tmp_path):
    result, calls, _ = publish_release(entry, tmp_path, "false", apks=())
    assert result.returncode == 1
    assert "::error::The build artifact holds no APK." in result.stdout
    assert calls == []


CHECK_NAMES = "Check the APKs against asset-pattern"


def check_names(entry, tmp_path, pattern: str, apks: tuple):
    apk_directory = tmp_path / "apk"
    apk_directory.mkdir(parents=True)
    for name in apks:
        (apk_directory / name).parent.mkdir(parents=True, exist_ok=True)
        (apk_directory / name).write_text("apk")
    (apk_directory / "output-metadata.json").write_text("{}")
    env = {"ASSET_PATTERN": pattern, "APK_DIRECTORY": str(apk_directory)}
    return run_script(step(entry["jobs"]["publish"], CHECK_NAMES)["run"], env, tmp_path)


SWEET_APK = "sweetsleep/release/SweetSleep_release_1.12.0_100000003.apk"
HUB_APK = "sleephub/release/SleepHub_release_1.12.0_100000003.apk"


def test_every_apk_of_the_build_has_to_match_asset_pattern(entry, tmp_path):
    result = check_names(entry, tmp_path / "match", "SweetSleep_*.apk", (SWEET_APK,))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "Every APK of the build matches asset-pattern SweetSleep_*.apk: SweetSleep_release_1.12.0_100000003.apk.\n"
    # Stripped, as release-version strips it.
    result = check_names(entry, tmp_path / "stripped", " SweetSleep_*.apk\n", (SWEET_APK,))
    assert result.returncode == 0, result.stdout + result.stderr
    # The run built the other app, or both: the plan's reading of the release may be wrong.
    for name, apks in (("other", (HUB_APK,)), ("both", (HUB_APK, SWEET_APK))):
        result = check_names(entry, tmp_path / name, "SweetSleep_*.apk", apks)
        assert result.returncode == 1, name
        assert (
            "::error title=An APK does not match asset-pattern::asset-pattern is SweetSleep_*.apk, and the build made "
            "SleepHub_release_1.12.0_100000003.apk, which it does not match. Nothing is published."
        ) in result.stdout, name
    # Compared case by case, as release-version and the Sleepless upload compare a pattern.
    assert check_names(entry, tmp_path / "case", "sweetsleep_*.apk", (SWEET_APK,)).returncode == 1
    # Whitespace only is no pattern, as for release-version.
    result = check_names(entry, tmp_path / "blank", " ", (HUB_APK,))
    assert (result.returncode, result.stdout) == (0, "asset-pattern is empty: every APK of the build is published.\n")


def test_the_apks_are_held_to_asset_pattern_before_anything_is_published(entry):
    publish = entry["jobs"]["publish"]
    names = [item.get("name") for item in publish["steps"]]
    assert names.index("Download the signed APKs") + 1 == names.index(CHECK_NAMES)
    assert names.index(CHECK_NAMES) < names.index("Create or update the GitHub Release")
    check = step(publish, CHECK_NAMES)
    # A calling file without the input (heysleep-android-v2) publishes as before.
    assert check["if"] == "${{ inputs.asset-pattern != '' }}"
    create = step(publish, "Create or update the GitHub Release")
    assert check["env"] == {"ASSET_PATTERN": "${{ inputs.asset-pattern }}", "APK_DIRECTORY": create["env"]["APK_DIRECTORY"]}
    assert "python3 -I - <<'NAMES'" in check["run"]
    inputs = trigger(entry)["inputs"]
    assert inputs["asset-pattern"] == {**inputs["asset-pattern"], "type": "string", "default": "", "required": False}


def test_look_for_the_release_tells_missing_from_unreachable(entry, tmp_path):
    script = step(entry["jobs"]["publish"], "Look for the GitHub Release")["run"]
    states = {"missing": ("false", 0), "present": ("true", 0), "unreachable": ("", 1)}
    for name, (exists, code) in states.items():
        directory = gh_directory(tmp_path / name, [], release_exists=name == "present")
        if name == "unreachable":
            (directory / "release-error").write_text("gh: Bad credentials (HTTP 401)\n")
        output = tmp_path / name / "output"
        output.write_text("")
        env = {
            "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
            "GH_DIR": str(directory),
            "GH_REPO": "acme/app",
            "TAG": "v1.13.1",
            "GITHUB_OUTPUT": str(output),
        }
        result = run_script(script, env, tmp_path / name)
        assert result.returncode == code, name
        assert output.read_text() == (f"exists={exists}\n" if exists else "")


def uses_lines() -> list[str]:
    lines = []
    for name in (ENTRY, BUILD):
        lines += re.findall(r"^\s*(?:- )?uses: (.+)$", (WORKFLOWS / name).read_text(), re.MULTILINE)
    return lines


def test_actions_are_referenced_as_in_the_pull_request_check():
    refs: dict[str, set[str]] = {}
    for line in uses_lines():
        assert line.startswith("./.github/workflows/") or not line.startswith("./"), line
        match = OWN_ACTION.match(line)
        if match:
            assert (ROOT / match["name"] / "action.yml").is_file()
            refs.setdefault(match["name"], set()).add(match["ref"])
    assert refs == {
        "release-version": {"android-ci/v1"},
        "android-signing": {"android-ci/v1"},
        "gradle-log-verdict": {"android-ci/v1"},
        # Released before the workflows, and referenced at their own tags.
        "pick-runner": {"pick-runner/v1"},
        "release-notes": {"release-notes/v1"},
    }
    third_party = [line for line in uses_lines() if not line.startswith(("./", "actions/", "asleep-ai/actions/"))]
    assert {line.split("@")[0] for line in third_party} == {"gradle/actions/setup-gradle"}
    for line in third_party:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line), line
    # The same Gradle setup as the pull request check.
    assert third_party[0] in (WORKFLOWS / "android-pr-check-jobs.yml").read_text()


def test_no_secret_is_required_by_the_declaration(entry):
    secrets = trigger(entry)["secrets"]
    assert list(secrets) == [
        "KEYSTORE_BASE64", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD",
        "RUNNER_READ_TOKEN", "GIT_TOKEN", "SENTRY_AUTH_TOKEN", "OPENAI_API_KEY",
    ]
    # The signing secrets may live in the environment of the build job, where a caller cannot pass them from.
    assert all(secret["required"] is False for secret in secrets.values())
    used = set(re.findall(r"secrets\.([A-Z0-9_]+)", (WORKFLOWS / ENTRY).read_text() + (WORKFLOWS / BUILD).read_text()))
    assert used <= set(secrets)
    assert {"KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD"} == set(secrets) - used, "read through toJSON(secrets)"


def test_the_example_passes_only_what_the_workflow_declares(entry):
    example = yaml.safe_load(EXAMPLE.read_text())
    (job,) = example["jobs"].values()
    assert job["uses"] == f"asleep-ai/actions/.github/workflows/{ENTRY}@android-ci/v1"
    assert set(job["with"]) <= set(trigger(entry)["inputs"])
    assert job["secrets"] == "inherit"
    # The called workflow cannot be given more than the caller has.
    assert example["permissions"] == {
        "contents": "write", "packages": "read", "checks": "read", "pull-requests": "read",
    }
    # A tag a person pushed starts the release too: a release tag, or the tag of a preview. No other
    # tag does, the rolling tags of the QA builds (qa-...) included.
    assert example[True]["push"]["tags"] == ["v[0-9]+.[0-9]+.[0-9]+", "v[0-9]+.[0-9]+.[0-9]+-preview.[0-9]+"]
    assert "workflow_dispatch" in example[True]
    # A run started by hand can ask for a cold build, and nothing else is asked of it. The input is
    # a boolean, so `inputs.cold` is false, and not the word "false", when the box is left alone.
    dispatch = example[True]["workflow_dispatch"]["inputs"]
    assert dispatch == {"cold": {**dispatch["cold"], "type": "boolean", "default": False, "required": False}}
    assert job["with"]["gradle-home"] == "${{ inputs.cold && 'cold' || 'warm' }}"
    # The version bump starts the workflow for the tag without any input, and a tag push has none:
    # `inputs.cold` is then false or empty, and the release is built warm.
    start = step(load("android-version-bump.yml")["jobs"]["tag"], "Start the release workflow")["run"]
    assert 'gh workflow run "$RELEASE_WORKFLOW" --ref "$TAG" >&2' in start
    assert " -f " not in start and " -F " not in start and "--field" not in start and "--raw-field" not in start
    # The calling file grants no `actions`, and the workflow asks for none: see the test of the
    # release home that is found taken.
    assert "actions" not in example["permissions"]


def test_readme_lists_every_input_with_its_default(entry):
    section = README.read_text().split("## android-release.yml", 1)[1].split("\n## ", 1)[0]
    inputs = trigger(entry)["inputs"]
    rows = re.findall(r"^\| `([a-z0-9-]+)` \| (.*?) \| ", section.split("### Inputs", 1)[1].split("###", 1)[0], re.MULTILINE)
    assert [name for name, _ in rows] == list(inputs), "the table follows the order of the workflow file"
    for name, shown in rows:
        default = inputs[name]["default"]
        if isinstance(default, bool):
            default = str(default).lower()
        # A default of several lines is shown line by line.
        assert shown == ("`''`" if default == "" else "<br>".join(f"`{line}`" for line in str(default).splitlines())), name
    for name in trigger(entry)["secrets"]:
        assert f"`{name}`" in section, name


def test_the_readme_shows_the_calling_file_of_the_example():
    example = yaml.safe_load(EXAMPLE.read_text())
    usage = yaml.safe_load(README.read_text().split("## android-release.yml", 1)[1].split("```yaml", 1)[1].split("```", 1)[0])
    # The triggers, the manual run's `cold` included, the group and the permissions.
    for part in (True, "concurrency", "permissions"):
        assert usage[part] == example[part], part
    (shown,), (job,) = usage["jobs"].values(), example["jobs"].values()
    assert shown == job


def test_the_readme_describes_both_homes_in_one_place_and_what_changes_for_a_caller():
    readme = README.read_text()
    homes = readme.split("\n## The warm Gradle homes\n", 1)[1].split("\n## ", 1)[0]
    # The two directories, as the step that chooses the home puts them together.
    for which in ("qa", "release"):
        assert f"`~/android-{which}-gradle/<owner>/<repo>/home`" in homes, which
    assert 'root="$HOME/android-$which-gradle"' in step_by_id(load(BUILD)["jobs"]["build"], "gradle-home")["run"]
    # What to do about a release that failed for what may be its home, here and where a release is described.
    assert "**A release that fails for what may be its home is run once more with `gradle-home: cold`**" in homes
    release = readme.split("\n## android-release.yml\n", 1)[1].split("\n## ", 1)[0]
    assert "**When a release fails for what may be its Gradle home, run it once more cold.**" in release
    assert "gh workflow run release.yml --ref vX.Y.Z -f cold=true" in release
    # The section is one for both workflows, and neither workflow's chapter keeps one of its own.
    assert "The QA Gradle home\n" not in readme and "#the-qa-gradle-home" not in readme and "#before-turning-it-on" not in readme
    # The defaults that change with the move of the tag are named where the tags are described: a
    # caller that does nothing gets both homes, and the earlier name of the input is still taken.
    changes = readme.split("### Changes within `android-ci/v1`", 1)[1].split("\n## ", 1)[0].split("`android-ci/v1.3.0` builds", 1)[1]
    for word in (
        "**the release Gradle home of the repository**", "**Its QA builds change from cold to warm**",
        "**deprecated**", "`gradle-home: cold` is the build of before", "**No calling file has to change, and none has to grant more.**",
    ):
        assert word in changes, word
    inputs = trigger(load("android-qa.yml"))["inputs"]
    assert (inputs["gradle-home"]["default"], inputs["qa-gradle-home"]["default"]) == ("warm", "")


def test_every_link_within_the_readme_names_a_heading():
    # GitHub's anchors: the heading in lower case, without punctuation, spaces as hyphens, and a
    # number after the second heading of a name. A section that is moved or renamed takes its links along.
    readme = README.read_text()
    seen: dict[str, int] = {}
    anchors = set()
    fenced = False
    for line in readme.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        heading = None if fenced else re.match(r"#{1,6} (.+)", line)
        if heading:
            slug = re.sub(r"[^\w\- ]", "", heading[1].strip().lower()).replace(" ", "-")
            anchors.add(slug if slug not in seen else f"{slug}-{seen[slug]}")
            seen[slug] = seen.get(slug, 0) + 1
    links = set(re.findall(r"\]\(#([^)\s]+)\)", readme))
    assert len(links) > 30 and "the-warm-gradle-homes" in links
    assert sorted(links - anchors) == []
