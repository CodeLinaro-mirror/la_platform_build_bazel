# tink_cc 3.0.0.aemu

Local BCR overlay on top of upstream `tink_cc` 3.0.0 carrying one upstream commit:

- `patches/ml_dsa_jwk_set_converter.patch`: Backport of upstream `tink-crypto/tink-cc` commit
  `8c528b572ad730931b587eed66b8263b073bb4e7` (PiperOrigin-RevId: 1036351095, b/586582460),
  adding RFC 9964 `AKP` (`ML-DSA-44`, `ML-DSA-65`, `ML-DSA-87`) support to
  `JwkSetToPublicKeysetHandle` and `JwkSetFromPublicKeysetHandle`.
- `patches/module_dot_bazel_version.patch`: Updates `MODULE.bazel` version to `3.0.0.aemu`.

Drop this local overlay once a BCR release newer than `3.0.0` includes commit `8c528b57`.
