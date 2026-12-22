# Releasing espilon-probe

How a version goes from the private mirror to PyPI. Everything up to the public gates is routine
work on the GitLab mirror. The two public gates, **G1** and **G2**, each need the president's own
go, given for that gate alone: a go for G1 does not cover G2.

The mechanism is `.github/workflows/release.yml`. It publishes with PyPI Trusted Publishing: no API
token exists anywhere, and no upload happens before a person approves it in a GitHub environment.
Nobody runs `twine upload` from a laptop.

Two people, two roles. The **operator** prepares the release and pushes `main` and the tag, from
the operator's own GitHub account. The **president** configures the accounts once and approves
each upload, and never pushes a release tag: whoever triggers a run cannot approve it ("Prevent
self-review"), so a run the president triggered could never be approved.

Version sequence: `1.0.0rc1` on TestPyPI, `1.0.0rc2` and later if the candidate needs fixes, then
`1.0.0` on PyPI. **A version number can be uploaded only once**, on PyPI and on TestPyPI alike, even
after the file is deleted. A broken candidate is never re-tagged: it is followed by the next number.

The public repository `EspilonOrg/espilon-probe` already exists: `main` at `3af8da5`, the tag
`v0.1.0`, three old branches and five pull requests, none open (#1, #3, #4 and #5 merged, #2
closed without merging). `3af8da5` is an ancestor of the release branch, so G1 is a fast-forward of
`main`.

## 0. One-time setup, before G1 (the president)

The header of `.github/workflows/release.yml` gives every field. This is the checklist; every line
is mandatory unless marked optional, and each is checked before G1.

**PyPI and TestPyPI**

- [ ] PyPI, the association's account, owned by the president, 2FA on: a *pending publisher* for
      project `espilon-probe`, owner `EspilonOrg`, repository `espilon-probe`, workflow
      `release.yml`, environment `pypi`.
- [ ] TestPyPI, a separate account (same identity), 2FA on: the same, environment `testpypi`.

**GitHub environments** (Settings > Environments), `testpypi` and `pypi`, each:

- [ ] Required reviewers: the president, as a person, not a team.
- [ ] "Prevent self-review" **ticked**: the operator pushes the tag, the president approves.
- [ ] "Allow administrators to bypass configured protection rules" **unticked**.
- [ ] Deployment branches and tags: "Selected branches and tags", one rule, type Tag, `v*`.
- [ ] No environment secret.

**Rules** (Settings > Rules > Rulesets):

- [ ] Tags `refs/tags/v*`: creation restricted to the operator and the president; update and
      deletion restricted to the president. A ruleset has one bypass list, so this is two
      rulesets: one "Restrict creations", one "Restrict updates" and "Restrict deletions".
- [ ] Branch `main`: "Block force pushes" and "Restrict deletions".

**Actions** (Settings > Actions > General):

- [ ] Workflow permissions: "Read repository contents and packages permissions".
- [ ] "Allow GitHub Actions to create and approve pull requests": unticked.
- [ ] Fork pull request workflows: approval required for all outside contributors.
- [ ] Actions permissions: "Require actions to be pinned to a full-length commit SHA".

**Variables** (Settings > Secrets and variables > Actions > Variables), optional:

- [ ] `REQUIRE_SIGNED_TAG=true`: only a tag signed by a key of `.github/allowed_signers` *as it
      stands on `main`* can release. The president adds their SSH public key to that file by a
      commit on `main` first; tags are then signed with
      `git -c gpg.format=ssh -c user.signingkey=<key.pub> tag -s ...`. Without the variable, the
      run only warns about an unsigned tag.
- [ ] `PUBLISH_RC_TO_PYPI`: decision M2, see section 5. Unset means option (b).

## 1. Prepare the candidate (routine, GitLab only)

On the release branch of the GitLab mirror (`origin`):

1. `__version__` in `src/espilon_probe/__init__.py` is the only place the version is written.
   While it is a pre-release the classifier is `Development Status :: 4 - Beta`; for a final
   version it must be `5 - Production/Stable`. `tests/test_version.py` fails if the two disagree.
2. For a final version, `CHANGELOG.md` has a non-empty `## [X.Y.Z]` section: it becomes the
   release notes, and the release run refuses to start without it.
3. The local gates, all green:

       make test                         # the full suite
       pip install --require-hashes -r .github/release-requirements.txt
       make check BUILD_FLAGS=--no-isolation
                                         # wheel and sdist with the pinned chain, twine --strict,
                                         # the wheel installed in a fresh venv: --version, demo,
                                         # info, stdlib only; HEAD built at the last
                                         # SOURCE_DATE_EPOCH it takes, and refused one past it
       make conformance                  # needs vcan0 for the CAN leg, see below

   `make build` is reproducible: the same commit gives the same wheel and sdist bytes. Its
   `SOURCE_DATE_EPOCH` is the time of the last commit that changed a wheel input
   (`scripts/source_date_epoch.py`: `src/`, `pyproject.toml`, `README.md`, `LICENSE`,
   `MANIFEST.in`), so a later commit that changes only the docs, the tests or the tooling gives
   the same wheel bytes: a wheel tested on one commit (the Windows run) is the one released from a
   later docs-only commit, and no commit date is ever edited for that. The sdist holds the docs
   and the tests, so it changes with them. Nor do the bytes depend on the builder's umask (022 in
   the CI, 002 for a user on Debian or Ubuntu): `scripts/reproducible_wheel.py` sets the file
   modes in the wheel, `scripts/reproducible_sdist.py` in the sdist. `make reproducible
   BUILD_FLAGS=--no-isolation` builds the committed HEAD in two fresh clones, under umask 022 and
   0002, and fails unless both give the same wheel and sdist (the CI `package` job runs it); it
   prints the sha256 the CI will publish. The build needs the whole history: in a shallow clone it
   stops (`git fetch --unshallow`).

   The CI `vcan` job can be reproduced without root when the `vcan` module is loaded, inside a
   user and network namespace:

       unshare -rn sh -c 'ip link set lo up && ip link add dev vcan0 type vcan &&
         ip link set up vcan0 && PYTHONPATH=src python3 -m pytest tests/test_socketcan_live.py
         tests/test_conformance_can.py tests/test_wirecheck.py -q -rs && make conformance-can'

4. The candidate review (lot P11) is signed.

## 2. Gate G1: GitHub main and TestPyPI (president's go)

Needs the president's go for G1, and the checklist of section 0 done. The operator runs the steps;
the president approves.

1. Push the reviewed branch to GitHub `main`, fast-forward only, after checking the commit:

       git log -1 --format='%H %s' release/1.0
       git merge-base --is-ancestor 3af8da5 release/1.0 && git push github release/1.0:main

2. Wait for the `ci` workflow on that commit: `test` (3.10 to 3.13), `vcan`, `bleak` (lowest and
   newest) and `package` must all be green. The release run refuses a commit without it. macOS
   runs the same `test` steps in its own workflow, `ci-macos` (not validated for 1.0.0), which
   the release run does not read: its first runs failed pty, termios and timing tests, and a
   macOS job no runner picks up ends cancelled. Read its result anyway; making macOS gate is
   tracked for 1.0.1.
3. Tag that same commit, annotated (signed with `-s` if `REQUIRE_SIGNED_TAG` is set), and push it:

       git tag -a v1.0.0 -m "espilon-probe 1.0.0" <that commit>
       git push github v1.0.0
       git push origin v1.0.0

4. In Actions, the `release` run: `guard`, `build`, `test` (the suite and the built wheel on 3.10
   to 3.13). Then `publish-testpypi` **waits for approval**. Before approving, the president checks
   in the run page:
   - the commit of the run is the one announced by the operator (full sha, step 1);
   - `guard` is green, and its log shows the version, "ci.yml green on <sha>" and the signature
     line;
   - `build` and every `test` job are green.

   Then the president approves.
5. `publish-testpypi` checks that `dist` holds exactly the two files `build` summed, with those
   sums, and that the tag still points at the commit built; then it uploads. `verify-testpypi`
   follows: TestPyPI must serve exactly those bytes (sha256 from its JSON API), and they must
   install and run in a fresh venv.
6. For a release candidate the run stops there (unless option M2 (a) is chosen, section 5).
7. Delete the three old public branches, merged into this release:

       git push github --delete plugsmith/i2c-protocol \
           probe-dev/ftdi-spi-read-increment probe-dev/real-bus-backends-ftdi-openocd

   No pull request needs closing: the five of the public repository are already merged or
   closed, and none has one of these branches as its head.

Verification after G1, on any machine:

    python3 -m venv /tmp/rc && /tmp/rc/bin/pip install \
        --index-url https://test.pypi.org/simple/ espilon-probe==1.0.0
    /tmp/rc/bin/probe --version          # espilon-probe 1.0.0 (wire protocol 1)
    /tmp/rc/bin/probe demo               # rc 0

or, from a checkout, the same checks the CI ran:

    python3 scripts/smoke_wheel.py --from-index https://test.pypi.org/simple/ \
        --expect-version 1.0.0

## 3. Gate G2: PyPI 1.0.0 (president's go, irreversible)

Needs the president's go for G2, given separately from G1. Uploading to PyPI cannot be undone: the
number is burned for good.

1. On the release branch: `__version__ = "1.0.0"`, the classifier to `5 - Production/Stable`, the
   `## [1.0.0] - <date>` section in `CHANGELOG.md`. The local gates of section 1, then push to
   GitHub `main` and wait for `ci` green, as in G1.
2. Tag and push `v1.0.0` exactly as in G1 step 3.
3. The `release` run: `guard`, `build`, `test`, then:
   - `publish-testpypi` waits for approval: a rehearsal of the same bytes on TestPyPI;
   - `verify-testpypi`;
   - `publish-pypi` waits for approval. **This is the irreversible click.** Before it, the same
     checks as in G1 step 4, plus `verify-testpypi` green;
   - `verify-pypi`: PyPI serves exactly the tested bytes, they install and run;
   - `github-release`: checks the bytes and the tag again, then creates the GitHub Release for the
     tag, notes from the CHANGELOG section, with the wheel, the sdist and `SHA256SUMS` attached.

Verification after G2:

    python3 -m venv /tmp/v1 && /tmp/v1/bin/pip install espilon-probe==1.0.0
    /tmp/v1/bin/probe --version          # espilon-probe 1.0.0 (wire protocol 1)
    /tmp/v1/bin/probe demo               # rc 0
    python3 scripts/smoke_wheel.py --from-index https://pypi.org/simple/ --expect-version 1.0.0

Then check by eye: the PyPI page renders the README (images and links absolute), shows the licence
`GPL-3.0-or-later` and the project links; the GitHub Release lists three files whose sha256 match
`SHA256SUMS` and the `verify-pypi` log.

## 4. When a job fails, and rollback

**A job failed after an upload** (a `verify-*` job hit a slow index, the GitHub Release could not be
created): use "Re-run failed jobs" on the same run. It reuses the same built artifacts and the same
`build` output, so the bytes stay the ones tested. Never delete and re-push the tag to retry: a new
run builds again, and an index that already holds the number refuses the upload.

**`guard` failed on "ci.yml green"** because `ci` was still running: wait for it, then "Re-run
failed jobs".

**Before an approval** nothing is public on PyPI. Reject the waiting deployment (or cancel the run).
The president then removes the tag (only the president can, by the tag ruleset), on both remotes and locally:

    git push github :refs/tags/vX.Y.Z && git push origin :refs/tags/vX.Y.Z && git tag -d vX.Y.Z

A tag that was public stays seen by anyone who fetched it; the next attempt takes the next number.

**After TestPyPI**: nothing to undo for users. The number is burned on TestPyPI; fix and go on with
the next `rcN`.

**After PyPI**: a release cannot be replaced. Yank it: PyPI > the project > Manage > Releases >
`X.Y.Z` > Options > Yank, with the reason. A yanked version is skipped by `pip install
espilon-probe` and by any version range, and still installs when pinned with `==X.Y.Z`, so nobody
who pinned it breaks. Then fix and release `X.Y.Z+1` through G2 again. Delete instead of yank only
for a file that must not be served at all (a leaked secret, a hostile file); a deletion does not
free the number either. The publishing itself used no secret, so there is no token to rotate.

**The GitHub Release** can be edited or deleted from its page; deleting it leaves the tag and does
not touch PyPI.

## 5. Decision M2, pending: the release candidate on PyPI or not

The president chooses; until then, option (b) applies.

- **(a) Publish the candidate on PyPI too.** Set the repository variable
  `PUBLISH_RC_TO_PYPI=true`. A tag `vX.Y.ZrcN` then also runs `publish-pypi`, behind the same
  `pypi` approval, and `verify-pypi`; the GitHub Release stays for final versions only. It
  reserves the name `espilon-probe` on PyPI from G1 on. A plain `pip install espilon-probe`
  skips pre-releases once a final version exists; while the candidate is the only version, it
  installs the candidate. G1 then includes an irreversible PyPI upload (the `pypi` approval).
- **(b) TestPyPI only for candidates** (the default, variable unset). PyPI receives nothing before
  G2; the name stays unreserved until then (it was free on 2026-12-19).
