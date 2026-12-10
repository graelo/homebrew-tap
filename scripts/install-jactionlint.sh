#!/usr/bin/env bash
set -euo pipefail

# Both lint workflows run on GitHub's x86-64 Ubuntu runner.
: "${RUNNER_TEMP:?GitHub Actions temporary directory is required}"
: "${GITHUB_OUTPUT:?GitHub Actions output file is required}"
dir=$(mktemp -d "${RUNNER_TEMP}/jactionlint.XXXXXX")
repo=jdx/jactionlint
version=2.7.1
archive="jactionlint_${version}_linux_amd64.tar.gz"
gh release download "v${version}" --repo "${repo}" --pattern "${archive}" --dir "${dir}"
# Verify the signed attestation for the immutable release before extracting.
gh release verify-asset "v${version}" "${dir}/${archive}" --repo "${repo}"
tar -xzf "${dir}/${archive}" -C "${dir}" jactionlint
printf 'binary=%s\n' "${dir}/jactionlint" >>"${GITHUB_OUTPUT}"
