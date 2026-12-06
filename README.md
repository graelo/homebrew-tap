# Graelo Tap

## How do I install these formulae?

`brew install graelo/tap/<formula>`

Or `brew tap graelo/tap` and then `brew install <formula>`.

## Documentation

`brew help`, `man brew` or check [Homebrew's documentation](https://docs.brew.sh).

Formula-specific notes: [nemo-speech](docs/nemo-speech.md).

## Publishing formula bottles

1. Use a same-repo PR to `main` that changes one formula and nothing else. Bring it up to date with `main` before building. Wait for `Bottle CI`, then record the build run ID, attempt, and exact `bottle-stage-<attempt>` artifact ID.
2. Download that bundle. Check that its manifest names the PR and tested head, then run `git apply --check bottles.patch` and apply only that patch on the PR branch. Commit and push it, and obtain any required approval on the **new** head. Wait for `Bottle CI` again. Keep the original bundle and IDs even if the second run stages different bottles or no patch at all. If `main` or the recipe changes, build and stage again against the new base or recipe.
3. Run **Verify Homebrew publication** on `main` with the PR number, full final head SHA, and the original run ID, attempt, and artifact ID. This is read-only. After it passes and you’ve reviewed the final head, run **Squash and publish Homebrew bottles** on `main` with the same inputs. That dispatch performs the squash; do not merge the PR separately.

The publisher uploads assets to a draft before squashing and checks that the public tag points to the verified squash commit. If a write fails, inspect the logged request, PR, draft, and tag before retrying with the **same inputs**. A retry of a merged PR can only resume its matching release; don't move a tag, overwrite assets, or create a replacement draft. Use the staged bundle before it expires (requested retention: 14 days).

Cask-only PRs get macOS validation and merge normally without this publisher.
