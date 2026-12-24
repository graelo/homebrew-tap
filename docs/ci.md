# Tap CI and releases

The tap uses Homebrew's `brew bump --no-fork --open-pr` and `brew test-bot`. It does not use stock `brew pr-pull` to land formulae: that workflow publishes bottles before pushing the default branch. Here, `main` stays protected and the normal squash merge is the approval to tag and publish the verified bottles.

| Scenario | What runs | What you do |
| --- | --- | --- |
| Formula bump or same-repo formula PR | Native builds on macOS and the supported Linux architectures. Ubuntu stages the bottles. | Review, run **Prepare bottles** with the PR number, wait for **Bottle CI**, and squash. |
| macOS-only formula | One macOS build. Checks that don't need a native platform run on Ubuntu. | Same formula flow. |
| Dependency pin, resource, or other recipe amendment | A new source head gets fresh native CI. Superseded PR runs are cancelled. | Amend freely. If already prepared, wait for the amended source build and prepare again. |
| Verified bottle metadata commit | Ubuntu checks the exact prepared head, tested base, tree, and evidence from the trusted preparation workflow; no repeat native build. | Wait for **Bottle CI** and squash while up to date. |
| Cask PR | One macOS fetch/audit job; no bottle or release. | Review and squash. |
| Only docs, workflows, or helpers | Ubuntu lint and helper tests; no routine macOS job. | Open and merge normally. |
| Formula PR from a fork | Read-only PR CI, subject to GitHub's normal fork approvals. | Review and bring the changes to a same-repo PR before preparation. |
| Prepared formula PR squashed | Ubuntu checks the landed tree, its sole parent, and the draft assets. The release tag is created on the exact squash commit, not the current tip of `main`. | Nothing after merging. |

## Runner and permission boundaries

PR CI uses Ubuntu for routing, lint, helper tests, staging, and the required **Bottle CI** result. `macos-latest` is reserved for native formula checks and cask validation; `ubuntu-26.04-arm` is for native ARM Linux tests and bottles. There is no routine native matrix on pushes to `main`. Formula discovery runs on Ubuntu; scheduled cask discovery remains on macOS until its version and both download checksums match on Linux.

PR jobs have read-only credentials. Trusted `main` workflows use the existing tap App to open bump PRs or commit verified bottle metadata, and the Actions token to manage draft releases and tag the actual squash. They don't execute PR Ruby or push to `main`, and neither token has a ruleset bypass. No public Git tag is created during preparation. There is a short delay after squash while the draft is verified and published.

## Stale builds and retries

- Preparation handles one formula per same-repo PR. A normal multi-commit bump is fine. If `main` or the recipe changes before squash, update the branch, wait for fresh CI, and prepare again. Superseded drafts are private and are not candidates for that merge. If the selected CI attempt has no stage bundle, use **Re-run all jobs**.
- If preparation is interrupted, dispatch it again for the same PR. It resumes the matching private draft without overwriting existing assets. An incomplete empty upload may need to be removed from that exact private draft if the run reports its asset ID.
- If publication fails after merging, rerun **Publish prepared bottles**; the manual retry accepts the exact squash SHA. It won't move a conflicting tag or replace an asset. A squash with a different parent or tree leaves the draft private; don't publish it by hand to bypass the check.
- This path doesn't replace published bottles for an existing version. Earlier bottle attestations remain [verifiable](bottle-attestations.md).
