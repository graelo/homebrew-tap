# Bottle provenance v1

This custom attestation describes **verification of a Homebrew bottle bundle for release**. It is not a standard SLSA build-provenance statement. PR CI compiles and stages the bottles without signing permissions. The trusted `main` landing workflow verifies that original bundle, signs the exact release filenames and digests, and independently checks the signatures before any new draft or squash. Recovering a private draft also requires valid attestations before publication.

- `buildDefinition.externalParameters` identifies the PR, original workflow run and attempt, artifact ID, formula, release tag, and staged PR head.
- `buildDefinition.internalParameters` records the original build base, head, and tree, plus the tree after applying its verified bottle patch.
- `buildDefinition.resolvedDependencies` binds the synthetic Git merge commit actually tested and the SHA-256 digest of the original Actions bundle.
- `runDetails.metadata.invocationId` identifies the separate trusted workflow invocation that signed the bundle. It is not the run that compiled the bottles.

An unrelated merge may change the landing base without changing the bottle bytes or the original build snapshot. The attestation deliberately records the build snapshot, not the later squash as the source of the binaries.

See [Verifying published bottles](bottle-attestations.md) for the `gh` command.
