# Bazel Build Utilities

This directory contains utility scripts for managing the Bazel build environment.

## `update_hermetic_xcode.sh`

This script builds `//experimental/users/zachyu/xcode-prep:xcode-prep` from google3 head, repacks an Xcode Command Line Tools DMG and macOS SDK into a `.tar.zst` archive, uploads it to GCS, and updates `xcode_tools` in `extensions/toolchain.bzl`.

**Note: This script is for internal Google use only.**

### Requirements

*   **Google3 head access:** `/google/src/head/depot/google3` and `blaze` (for building `xcode-prep`).
*   **Google Cloud SDK (`gcloud storage`):** Required to upload the archive to GCS.
*   **Xcode CLT DMG:** Default points to `/google/data/rw/teams/xcode/...`. Files under `/google/` are copied to local temp disk before running `xcode-prep`.

### Usage

The script takes no arguments. Edit the constants at the top of `utils/update_hermetic_xcode.sh` (`XCODE_DMG`, `MACOS_SDK_VERSION`, `XCODE_PREP_FLAGS`, `GCS_PATH`) before running:

```bash
./build/bazel/utils/update_hermetic_xcode.sh
```

To inspect available macOS SDK versions inside a DMG, run `xcode-prep --list_sdks <clt.dmg>`. If the archive's SHA-256 already matches `extensions/toolchain.bzl`, the script skips uploading; if the destination GCS object already exists, it aborts without overwriting.

## `update_hermetic_msvc.sh`

This script builds `//experimental/users/zachyu/vs-prep:vs-prep` from google3 head, downloads and repacks MSVC, Windows SDK, and ADK DismApi into `.tar.zst` archives (plus `.pkginfo` sidecars), uploads them to GCS, and updates `vctools`, `windows_sdk`, and `dism_adk` in `extensions/toolchain.bzl`.

**Note: This script is for internal Google use only.**

### Requirements

*   **OS:** Runs on Linux (no Windows host or Visual Studio install required).
*   **Google3 head access:** `/google/src/head/depot/google3` and `blaze` (for building `vs-prep`).
*   **Google Cloud SDK (`gcloud storage`):** Required to upload archives and `.pkginfo` sidecars to GCS.

### Usage

The script takes no arguments. Edit the constants at the top of `utils/update_hermetic_msvc.sh` (`VS_CHANNEL`, `HOST_ARCHS`, `TARGET_ARCHS`, `MSVC_VERSION`, `MSVC_COMPONENTS`, `WINDOWS_SDK_VERSION`, `WINDOWS_SDK_COMPONENTS`, `ADK_URL`, `ADK_VERSION`, `GCS_PATH`) before running:

```bash
./build/bazel/utils/update_hermetic_msvc.sh
```

To inspect available versions in a Visual Studio channel or ADK bundle, run:

```bash
vs-prep msvc --channel 18 --list
vs-prep sdk --channel 18 --list
vs-prep adk --adk-url 'https://go.microsoft.com/fwlink/?linkid=2289980' --list
```

Review the diff in `extensions/toolchain.bzl` and commit the updated URLs and SHA-256 digests. Any package whose SHA-256 already matches `extensions/toolchain.bzl` is skipped, and any existing destination GCS object causes the script to abort without overwriting.

## `update_sysimage.py`

This script updates the default system images used for emulator testing in `extensions/android_repos.bzl`. It fetches the images from the internal Android Build server, calculates their SHA256 hash, uploads them to GCS, and updates the corresponding `goog` source entries in `extensions/android_repos.bzl`.

**Note: This script is for internal Google use only.** AOSP users should use the public URLs defined in the `aosp` source entries in `extensions/android_repos.bzl`.

### Requirements
*   **Python 3**
*   **Google Cloud SDK (`gcloud storage`)**
*   **Access to internal Android build artifacts** (requires the `fetch_artifact` tool).

### Usage
```bash
python utils/update_sysimage.py -b <build_id> [options]
```

### Common Arguments
*   `-b, --build-id <id>`: **Required**. The Android build ID to fetch from.
*   `--gcs-bucket <bucket>`: Override the target GCS bucket.
*   `-f, --force`: Force download and upload even if the file exists on GCS.
*   `-v, --verbose`: Enable verbose logging.

## `update_sysimage_trunk.py`

This script updates the trunk-release system images (`sysimg-trunk-release-x86_64` and `sysimg-trunk-release-arm64`) in `registry/modules/goldfish_test/*/MODULE.bazel`. It fetches the latest green build (or a specified `--build-id`) from `git_trunk-release`, calculates SHA256 hashes, uploads the archives to `gs://emu-next-bazel/ab/git_trunk-release/...`, and updates `MODULE.bazel`.

### Usage
```bash
# Update to the latest green git_trunk-release build
python utils/update_sysimage_trunk.py

# Update to a specific build ID
python utils/update_sysimage_trunk.py -b 17072455
```

### Common Arguments
*   `-b, --build-id <id>`: Android build ID to fetch. If omitted, fetches the latest green build from `--branch`.
*   `--branch <branch>`: Android build branch (default: `git_trunk-release`).
*   `--gcs-bucket <bucket>`: Override the target GCS bucket.
*   `-f, --force`: Force upload even if the file exists on GCS.
*   `-n, --dry-run`: Show diff without uploading or modifying `MODULE.bazel`.
*   `-v, --verbose`: Enable verbose logging.

## `update_repo_bazel.py`

This script uses `bazel mod show_repo --all_repos` to discover all external repositories pointing to workspace subdirectories, optionally merges extra ignored glob patterns from a file, shortens the list by removing nested paths and collapsing fully ignored sibling directories, and updates the `ignore_directories([...])` list in a target `REPO.bazel` file (such as `build/bazel/toplevel.REPO.bazel`).

### Usage

```bash
# Update toplevel.REPO.bazel in-place
bazel run @goldfish_build//utils:update_repo_bazel -- \
    --repo_file=build/bazel/toplevel.REPO.bazel

# Update with an extra ignore file
bazel run @goldfish_build//utils:update_repo_bazel -- \
    --repo_file=build/bazel/toplevel.REPO.bazel \
    --extra_ignore_file=path/to/extra.ignore

# Check if toplevel.REPO.bazel needs an update (prints unified diff and exits with 1 if out of date)
bazel run @goldfish_build//utils:update_repo_bazel -- \
    --repo_file=build/bazel/toplevel.REPO.bazel \
    --extra_ignore_file=path/to/extra.ignore \
    --diff
```

### Arguments
*   `--repo_file <file>`: **Required**. Path to the `REPO.bazel` file to update or check.
*   `--extra_ignore_file <file>`: Path to a file containing extra ignored glob patterns (one per line, allowing `#` line comments and blank lines).
*   `--diff`: Output a unified diff and exit with status `1` if the file needs updating, without modifying the file.

