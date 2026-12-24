# Graelo Tap

## How do I install these formulae?

`brew install graelo/tap/<formula>`

Or `brew tap graelo/tap` and then `brew install <formula>`.

## Documentation

`brew help`, `man brew` or check [Homebrew's documentation](https://docs.brew.sh).

Formula-specific notes: [nemo-speech](docs/nemo-speech.md).

## Publishing formula bottles

1. Review an up-to-date, same-repo PR changing one formula and wait for **Bottle CI**. Follow-up commits, including dependency and resource updates, are fine.
2. In Actions, run **Prepare bottles** on `main` with the PR number. It selects the tested build, stages bottles in a private draft, and adds the bottle block to the PR. There is no artifact link or tag to enter.
3. Wait for **Bottle CI** on the prepared head, then squash while the branch is up to date. The merge approves publication: CI verifies what landed, tags that exact squash commit, and publishes the draft. Don't edit or publish the draft by hand.

See [CI and release scenarios](docs/ci.md) for what runs where, retries, and how to handle an amended or stale PR. Earlier releases with artifact attestations are still [verifiable](docs/bottle-attestations.md).

## Livecheck and casks

**Livecheck & open bump PRs** runs on a schedule or on demand. Homebrew checks formulae on Ubuntu and casks on macOS, and opens ordinary PRs as the tap App so CI starts automatically. Review those PRs normally. Formula PRs follow the bottle process above. Cask PRs get native macOS checks and merge manually, with no bottle preparation or release.
