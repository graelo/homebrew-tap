# Verifying published bottles

Some earlier bottle releases have GitHub artifact attestations for the individual `.bottle*.tar.gz` files. The current **Prepare bottle release** workflow does not issue these attestations. For a release that has one, verify the downloaded bottle with the GitHub CLI:

```sh
gh attestation verify ./NAME-VERSION.PLATFORM.bottle.tar.gz \
  --repo graelo/homebrew-tap \
  --signer-workflow graelo/homebrew-tap/.github/workflows/land-bottles.yml \
  --predicate-type 'https://github.com/graelo/homebrew-tap/blob/main/docs/bottle-provenance-v1.md' \
  --source-ref refs/heads/main \
  --deny-self-hosted-runners
```

This works with the released archive, not an installed binary or the GitHub Actions artifact ZIP. GitHub stores the attestations in the tap repository; there is no separate signature file to download. Add `--format json` to inspect `verificationResult.statement`, which lists the signed names and SHA-256 digests and the provenance of the original build. Releases without these attestations are not backfilled.

See [Bottle provenance v1](bottle-provenance-v1.md) for what the custom attestation claims and how its fields are used.
