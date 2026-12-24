# Bottle provenance v1

This documents the predicate used by the retired automatic landing workflow. It describes **verification of a Homebrew bottle bundle for release**, not a standard SLSA build-provenance statement. PR CI compiled and staged the bottles without signing permissions. The trusted `main` landing workflow verified the original bundle, signed the exact release filenames and digests, and checked the signatures before draft creation or squash. The current **Prepare bottle release** workflow does not issue this predicate.

- `buildDefinition.externalParameters` identifies the PR, original workflow run and attempt, artifact ID, formula, release tag, and staged PR head.
- `buildDefinition.internalParameters` records the original build base, head, and tree, plus the tree after applying its verified bottle patch.
- `buildDefinition.resolvedDependencies` binds the synthetic Git merge commit actually tested and the SHA-256 digest of the original Actions bundle.
- `runDetails.metadata.invocationId` identifies the separate trusted workflow invocation that signed the bundle. It is not the run that compiled the bottles.

An unrelated merge may change the landing base without changing the bottle bytes or the original build snapshot. The attestation deliberately records the build snapshot, not the later squash as the source of the binaries.

See [Verifying published bottles](bottle-attestations.md) for the `gh` command.
