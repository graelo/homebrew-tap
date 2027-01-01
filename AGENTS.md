# Graelo Homebrew Tap

This repository is `graelo/homebrew-tap`, published as the Homebrew tap `graelo/tap`.

## Layout

- `Formula/`: Homebrew formulae. Most package Graelo’s own software; a few package external upstream projects.
- `Casks/`: Homebrew casks for macOS applications, including external software such as EdgeTX Buddy.
- `scripts/` and `tests/`: CI and bottle-release helpers, with Python `unittest` coverage.
- `docs/`: Formula-specific notes and CI/release documentation.

## Working in this repo

- Follow the existing Homebrew Ruby style and keep changes focused on the formula, cask, or helper being updated.
- Formula and cask PRs are validated with `brew test-bot`.
- Run the helper tests with:

  ```sh
  python3 -m unittest discover -s tests -q
  ```

- **Livecheck & open bump PRs** runs on Tuesdays, Fridays, and Sundays at 18:00 UTC, and on demand. It opens update PRs using `brew bump --no-fork --open-pr`; formulae are checked on Ubuntu and casks on macOS.
- Formula bottles follow the prepare → Bottle CI → squash → publish flow described in `README.md` and `docs/ci.md`. Don’t hand-publish drafts or bypass its verification. Casks don’t use bottle preparation.
