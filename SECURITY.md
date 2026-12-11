# Security policy

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Please report privately through **Security → Report a vulnerability** on this repository. If that button is not available, open an issue titled "Security contact request" **without any details** and a maintainer will arrange a private channel.

Useful details: version, platform, install method, steps to reproduce, and impact.

## Verifying downloads

Every release ships `SHA256SUMS` and build provenance attestations:

```bash
sha256sum --ignore-missing -c SHA256SUMS
gh attestation verify <file> --repo xilya0x/VectorZero
```
