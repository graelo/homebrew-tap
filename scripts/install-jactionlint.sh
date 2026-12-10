#!/usr/bin/env bash
set -euo pipefail

# Both lint workflows run on GitHub's x86-64 Ubuntu runner.
dir=$(mktemp -d "$RUNNER_TEMP/jactionlint.XXXXXX")
archive=jactionlint_2.7.1_linux_amd64.tar.gz
gh release download v2.7.1 --repo jdx/jactionlint --pattern "$archive" --dir "$dir"
cd "$dir"
printf '%s  %s\n' 4aea8bb6a67b0a08820d6990a9abcede410ceff0b357d51ae6c854840a53fdbb "$archive" | sha256sum --check --strict
tar -xzf "$archive" jactionlint
printf 'binary=%s\n' "$dir/jactionlint" >> "$GITHUB_OUTPUT"
