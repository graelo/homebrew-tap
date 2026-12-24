# Graelo Tap

## How do I install these formulae?

`brew install graelo/tap/<formula>`

Or `brew tap graelo/tap` and then `brew install <formula>`.

## Documentation

`brew help`, `man brew` or check [Homebrew's documentation](https://docs.brew.sh).

Formula-specific notes: [nemo-speech](docs/nemo-speech.md).

## Publishing formula bottles

1. **Review the formula PR and wait for Bottle CI.** Use an up-to-date, same-repo PR to `main` that changes one formula and nothing else. Multiple commits and dependency/resource updates are fine. Fork PRs can run CI; to prepare a release, bring the reviewed changes onto a branch in this tap and test that PR.
2. **Prepare the release.** From the successful build, copy the **Download the bottle patch and assets** link from the run summary. In Actions, run **Prepare bottle release** on `main` with that link and the intended release tag (for example `nemo-speech-0.4.0`). No download or upload by hand. The workflow verifies the exact artifacts and tested tree without running PR code, uploads the bottles to a private release draft, and commits only the bottle block to the PR. It cannot apply the patch over a newer source head. Don't edit or publish the draft while preparation is running.
3. **Review the final head and squash normally.** Use the PR and draft links from the preparation run. Wait for green **Bottle CI** on the prepared head. Check that `main` still matches the expected squash parent in the draft notes before merging. Don't use a bypass. No workflow merges the PR or publishes the draft.
4. **Publish the draft.** Set its target to the actual squash commit SHA, not `main`. Verify that the squash's sole parent and tree match the values in the draft notes. If they differ, leave the draft private and rebuild against what landed. There is a short gap between squash and publication when the bottles are not yet downloadable.

To check the squash commit and publish a verified draft from the CLI:

```sh
repo=graelo/homebrew-tap
sha=$(gh pr view <pr-number> --repo "$repo" --json mergeCommit --jq '.mergeCommit.oid')
gh api "repos/$repo/git/commits/$sha" --jq '{parents: [.parents[].sha], tree: .tree.sha}'
# Only if the sole parent and tree match the draft notes and the tag does not exist:
gh release edit <draft-tag> --repo "$repo" --target "$sha" --draft=false --latest=false
```

If preparation stops partway through, inspect the draft and PR, then retry with the **same artifact link**. The workflow can fill missing assets in that exact draft; it won't overwrite an asset or reuse another draft or tag. If the recipe or base moved, update the PR and rebuild. Set aside the obsolete private draft before retrying with the new artifact; if the PR already has the staged metadata, restore the bottle block from before preparation while keeping the source changes. If a partial CI rerun has no stage bundle, use **Re-run all jobs**. Bundles are retained for 14 days. Rebuilds that need assets added to an already published version are not handled by this workflow.

Earlier releases that have artifact attestations are still [verifiable](docs/bottle-attestations.md). New drafts record the original build artifact and expected squash in their notes; this workflow does not attest or publish bottles.

## Livecheck and casks

**Livecheck & open bump PRs** runs on a schedule or on demand. Homebrew checks formulae on Ubuntu and casks on macOS, and opens ordinary PRs as the tap App so CI starts automatically. Review those PRs normally. Formula PRs follow the bottle process above. Cask PRs get native macOS checks and merge manually, with no bottle preparation or release.
