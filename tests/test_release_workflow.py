"""The release workflow keeps its safety properties: a regression here is a publishing hole.

release.yml cannot run before gate G1, so these checks read the file. They pin what the release
chain review asked for: the trigger, the pinned actions and runners, the human gate on every job
that can publish, the bytes and tag checks before each upload, and which versions go where.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
BYTES_CHECK = "- name: dist is exactly what build built, and the tag has not moved"


def _jobs(text: str) -> dict:
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


JOBS = _jobs(RELEASE)


def test_only_a_pushed_version_tag_starts_a_release():
    on = RELEASE.split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert on.strip() == 'push:\n    tags: ["v*"]'


# Runner images by their fixed name: a moving `-latest` label changes the host under a green run.
FIXED_RUNNERS = {"ubuntu-24.04", "windows-2025", "macos-15"}


def test_actions_are_pinned_and_runners_fixed():
    for wf in WORKFLOWS.glob("*.yml"):
        text = wf.read_text(encoding="utf-8")
        for ref in re.findall(r"uses: (\S+)", text):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), (wf.name, ref)
        assert "-latest" not in text, wf.name
        runners = set(re.findall(r"runs-on: (\S+)", text))
        if "${{" in runners:                     # `runs-on: ${{ matrix.os }}`: the matrix names them
            runners.discard("${{")
            for listed in re.findall(r"^\s+os: \[([^\]]*)\]", text, re.M):
                runners.update(v.strip() for v in listed.split(","))
            assert "${{ matrix.os }}" in text, wf.name
        assert runners and runners <= FIXED_RUNNERS, (wf.name, runners)
        if wf.name != "ci-macos.yml":           # the one workflow that is macOS by its purpose
            assert "ubuntu-24.04" in runners, (wf.name, runners)


def _steps(text: str) -> list[str]:
    """The `test` job's steps, comment lines left out."""
    steps = _jobs(text)["test"].split("\n    steps:\n", 1)[1]
    return [line for line in steps.splitlines() if line.strip() and
            not line.strip().startswith("#")]


def test_ci_macos_runs_the_steps_of_ci_and_gates_nothing():
    """macOS, not validated for 1.0.0, runs in its own workflow so that ci.yml's result, the one
    the release guard reads, depends on the gating jobs only. It runs the very steps of ci.yml's
    `test` job, and the guard never reads it."""
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    macos = (WORKFLOWS / "ci-macos.yml").read_text(encoding="utf-8")
    assert _steps(macos) == _steps(ci)
    gating = [os for listed in re.findall(r"^\s+os: \[([^\]]*)\]", ci, re.M)
              for os in listed.replace(" ", "").split(",")]
    assert gating == ["ubuntu-24.04", "windows-2025"], gating
    assert re.findall(r"runs-on: (\S+)", macos) == ["${{"]
    assert re.findall(r"^\s+os: \[([^\]]*)\]", macos, re.M) == ["macos-15"]
    assert "actions/workflows/ci.yml/runs" in RELEASE and "ci-macos" not in RELEASE


def test_every_job_that_can_publish_waits_for_a_human_and_checks_the_bytes_first():
    publishers = {name for name, job in JOBS.items() if "id-token: write" in job}
    assert publishers == {"publish-testpypi", "publish-pypi"}
    assert "id-token" not in RELEASE.split("\njobs:\n", 1)[0]       # never workflow-wide
    for name in publishers:
        job = JOBS[name]
        assert re.search(r"environment:\n      name: (testpypi|pypi)\n", job), name
        assert "build" in re.search(r"needs: \[([^\]]*)\]", job).group(1), name
        check, upload = job.index(BYTES_CHECK), job.index("pypa/gh-action-pypi-publish@")
        assert check < upload, name
    assert "environment:\n      name: testpypi" in JOBS["publish-testpypi"]
    assert "environment:\n      name: pypi" in JOBS["publish-pypi"]


def test_the_bytes_check_is_complete_wherever_the_files_leave():
    for name in ("publish-testpypi", "publish-pypi", "github-release"):
        job = JOBS[name]
        assert "needs.build.outputs.sha256sums" in job, name
        assert "sha256sum --strict -c" in job, name
        assert "find dist -mindepth 1" in job, name                   # exactly these two files
        assert 'refs/tags/$TAG^{}' in job and '"$GITHUB_SHA"' in job, name  # tag not moved
    release = JOBS["github-release"]
    assert release.index("refs/tags/$TAG^{}") < release.index("gh release create")


def test_which_versions_go_where():
    assert JOBS["publish-testpypi"].count("\n    if:") == 0              # every version
    assert ("if: needs.guard.outputs.prerelease == 'false' || vars.PUBLISH_RC_TO_PYPI == 'true'"
            in JOBS["publish-pypi"])
    assert "if: needs.guard.outputs.prerelease == 'false'\n" in JOBS["github-release"]
    assert "contents: write" in JOBS["github-release"]
    assert sum("contents: write" in job for job in JOBS.values()) == 1


def test_the_guard_requires_ci_green_and_reads_the_signers_from_main():
    guard = JOBS["guard"]
    assert "actions/workflows/ci.yml/runs" in guard and "status=success" in guard
    assert "git show origin/main:.github/allowed_signers" in guard
    assert "gpg.ssh.allowedSignersFile" in guard
    assert (ROOT / ".github" / "allowed_signers").is_file()


def test_the_build_chain_is_pinned_by_hash():
    for name in ("release", "test"):
        lines = (ROOT / ".github" / f"{name}-requirements.txt").read_text().splitlines()
        reqs = [ln for ln in lines if ln and not ln.startswith((" ", "#"))]
        assert reqs and all(re.match(r"[\w.-]+==\S+", r) for r in reqs), name
        assert all(any("--hash=sha256:" in ln for ln in lines[i + 1:i + 2])
                   for i, ln in enumerate(lines) if ln in reqs), name
    assert "pip install --require-hashes -r .github/release-requirements.txt" in JOBS["build"]
    assert "BUILD_FLAGS=--no-isolation" in JOBS["build"]
    # The build time comes from the history (scripts/source_date_epoch.py, through make build):
    # the job needs all of it, a shallow clone stops the build.
    assert "make build" in JOBS["build"] and "fetch-depth: 0" in JOBS["build"]
    assert "--require-hashes -r .github/test-requirements.txt" in JOBS["test"]
