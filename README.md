# Graelo Tap

## How do I install these formulae?

`brew install graelo/tap/<formula>`

Or `brew tap graelo/tap` and then `brew install <formula>`.

## Documentation

`brew help`, `man brew` or check [Homebrew's documentation](https://docs.brew.sh).

Formula-specific notes: [nemo-speech](docs/nemo-speech.md).

## Publishing formula bottles

Same-repo PRs opened by the App or the tap maintainer (`graelo`) on `bump-<formula>-<version>` or `livecheck/<formula>-<version>` can publish unattended. A push by either account can start the process, including a maintainer rebase of an App bump. Authorization uses the original CI actor, not who clicks **Re-run jobs**. The initial bump must be one commit on `main` and change only an existing formula's numeric GitHub release URL version and source checksum. Dependency, source repository, and other recipe changes still use the manual path.

1. The first green `Bottle CI` run provides the original `bottle-stage-<attempt>` bundle. The publisher workflow verifies and replays its patch without running PR code, then uses the App to commit only the bottle metadata to the PR branch. The commit records the original run ID, attempt, artifact ID, digest, and its expected tree.
2. The App commit starts PR CI again. After `Bottle CI` passes on that exact head, the publisher independently verifies the original bundle. It checks the exact tree it expects to squash, uploads and checks the draft assets, squashes under the normal branch rules, and verifies the squash parent and tree before publishing. No review or dispatch is needed for an eligible bump.

Builds can run in parallel. Cask and formula landing jobs share a queue, including the final integration check. If `main` advances, the publisher can reuse the original bottles for the audited leaf formulae (`dvoratt`, `gh-board`, `podfeed`) when the intervening tree changes are other audited version/checksum/bottle bumps. It checks the new tree by pouring and testing the original bottles on each selected runner. A recipe edit outside an audited profile opts out of reuse. For other base changes, the App can replay a still-eligible source-only bump onto the new base and trigger a fresh build. It never overwrites a newer PR head or resolves an overlapping formula change. An initial run with no stage bundle does not write or publish anything.

If a separate writer moves `main` during the final check, re-run **all jobs** in the publisher to check a fresh candidate. If the squash already happened but its parent or tree did not match, inspect the private draft and repair forward; don't publish or move a tag manually. For a failed partial `Bottle CI` retry, use **Re-run all jobs** so staging has artifacts from the same attempt.

New releases include GitHub artifact attestations for each bottle archive. See [Verifying published bottles](docs/bottle-attestations.md) for the `gh attestation verify` command and provenance fields.

### Manual publication and recovery

1. Use a same-repo PR to `main` that changes one formula and nothing else. Bring it up to date with `main` before building. Wait for `Bottle CI`, then record the build run ID, attempt, and exact `bottle-stage-<attempt>` artifact ID.
2. Download that bundle. Check that its manifest names the PR and tested head, then run `git apply --check bottles.patch` and apply only that patch on the PR branch. Commit and push it, and obtain any required approval on the **new** head. Wait for `Bottle CI` again. Keep the original bundle and IDs even if the second run stages different bottles or no patch at all. If `main` advances, the same narrow audited reuse policy applies; otherwise build and stage again against the new base. A changed recipe always needs a new build.
3. Run **Verify Homebrew publication** on `main` with the PR number, full final head SHA, and the original run ID, attempt, and artifact ID. This is read-only. After it passes and you’ve reviewed the final head, run **Squash and publish Homebrew bottles** on `main` with the same inputs. That dispatch performs the squash; do not merge the PR separately.

The publisher uploads assets to a draft before squashing and checks that the public tag points to the verified squash commit. If a write fails, inspect the logged request, PR, draft, and tag before retrying with the **same inputs**. A retry of a merged PR can only resume its matching release; don't move a tag, overwrite assets, or create a replacement draft. Use the staged bundle before it expires (requested retention: 14 days).

## Cask bumps

Livecheck opens cask PRs using the tap's GitHub App so CI starts without manual workflow approval. A same-repo livecheck PR that only updates existing casks' numeric versions and checksums is automatically squash-merged when `Bottle CI` is green on its exact head, the macOS check passed, and bottle staging was skipped. It never uses the bottle publisher or creates a release.

Other cask PRs get macOS validation and merge normally. If the automatic path stops, inspect **Merge green cask bumps** in Actions. It will not auto-merge a stale branch or an unexpected diff; if necessary, review and merge the cask PR normally, or close it before dispatching livecheck again.
