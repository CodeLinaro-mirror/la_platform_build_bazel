#!/usr/bin/env bash
# Builds hermetic MSVC, Windows SDK, and ADK DismApi archives with vs-prep,
# uploads them (and their .pkginfo sidecars) to GCS, and updates vctools,
# windows_sdk, and dism_adk in extensions/toolchain.bzl.
#
# Takes no arguments; edit the constants below before running.

set -euo pipefail

# --- Configuration (edit these constants before running) ---
# Visual Studio major release channel: 16 (VS 2019), 17 (VS 2022), 18 (VS 2026).
readonly VS_CHANNEL="18"
# Comma-separated architectures (valid values: x64, arm64).
readonly HOST_ARCHS="x64"
readonly TARGET_ARCHS="x64,arm64"

# MSVC toolset version in VS_CHANNEL (list with: vs-prep msvc --channel <N> --list).
readonly MSVC_VERSION="14.50"
# Comma-separated short names (atl, mfc, msdia, asan, redist, uwp, cli, modules, onecore) or VS package IDs.
readonly MSVC_COMPONENTS="atl,mfc,msdia,asan,redist"

# Windows SDK build in VS_CHANNEL, e.g. 22621 or 26100 (list with: vs-prep sdk --channel <N> --list).
readonly WINDOWS_SDK_VERSION="26100"
# Optional Windows SDK extra components (only "redist" is supported; leave empty for none).
readonly WINDOWS_SDK_COMPONENTS="redist"

# Direct or fwlink URL to adksetup.exe (see https://learn.microsoft.com/windows-hardware/get-started/adk-install).
readonly ADK_URL="https://go.microsoft.com/fwlink/?linkid=2289980"
# Expected ADK version prefix check (leave empty to accept any version served by ADK_URL).
readonly ADK_VERSION="10.1.26100.9457"

# --- Tooling & destination (rarely changed) ---
readonly GCS_PATH="gs://emu-next-bazel/hermetic-msvc"
readonly VS_PREP_TARGET="//experimental/users/zachyu/vs-prep:vs-prep"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/hermetic_update.sh
source "${SCRIPT_DIR}/lib/hermetic_update.sh"

publish_vs_package() {
  local target="$1"
  local dir="$2"
  local archive
  archive="$(find_single_archive "${dir}")"
  local pkginfo="${archive%.tar.zst}.pkginfo"
  [[ -f "${pkginfo}" ]] || die "missing .pkginfo sidecar: ${pkginfo}"
  publish_gcs_archive "${target}" "${archive}" "${GCS_PATH}" "${pkginfo}"
}

main() {
  init_hermetic_update "$@"

  local vs_prep_bin
  vs_prep_bin="$(build_google3_bin "${VS_PREP_TARGET}")"

  local cache_dir="${WORK_DIR}/cache"
  local msvc_dir="${WORK_DIR}/out/vctools"
  local sdk_dir="${WORK_DIR}/out/windows_sdk"
  local adk_dir="${WORK_DIR}/out/dism_adk"
  mkdir -p "${cache_dir}" "${msvc_dir}" "${sdk_dir}" "${adk_dir}"

  echo "Creating vctools package (channel ${VS_CHANNEL}, MSVC ${MSVC_VERSION})..."
  (
    cd "${msvc_dir}"
    "${vs_prep_bin}" msvc --channel "${VS_CHANNEL}" --version "${MSVC_VERSION}" \
      --host-arch "${HOST_ARCHS}" --target-arch "${TARGET_ARCHS}" \
      --component="${MSVC_COMPONENTS}" --cache-dir "${cache_dir}"
  )

  echo "Creating windows_sdk package (channel ${VS_CHANNEL}, SDK ${WINDOWS_SDK_VERSION})..."
  (
    cd "${sdk_dir}"
    "${vs_prep_bin}" sdk --channel "${VS_CHANNEL}" --version "${WINDOWS_SDK_VERSION}" \
      --host-arch "${HOST_ARCHS}" --target-arch "${TARGET_ARCHS}" \
      --component="${WINDOWS_SDK_COMPONENTS}" --cache-dir "${cache_dir}"
  )

  echo "Creating dism_adk package..."
  (
    cd "${adk_dir}"
    "${vs_prep_bin}" adk --adk-url "${ADK_URL}" --version="${ADK_VERSION}" \
      --target-arch "${TARGET_ARCHS}" --cache-dir "${cache_dir}"
  )

  publish_vs_package "vctools" "${msvc_dir}"
  publish_vs_package "windows_sdk" "${sdk_dir}"
  publish_vs_package "dism_adk" "${adk_dir}"
  finish_hermetic_update
}

main "$@"
