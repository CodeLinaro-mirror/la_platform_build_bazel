#!/usr/bin/env bash
# Builds a hermetic Xcode CLT + macOS SDK archive with xcode-prep, uploads it
# to GCS, and updates xcode_tools in extensions/toolchain.bzl.
#
# Takes no arguments; edit the constants below before running.

set -euo pipefail

# --- Configuration (edit these constants before running) ---
# Path to the Xcode CLT DMG (see /google/data/rw/teams/xcode/).
readonly XCODE_DMG="/google/data/rw/teams/xcode/Xcode26.4.1/Command_Line_Tools_for_Xcode_26.4.1.dmg"
# Exact or major macOS SDK version inside the DMG (list with: xcode-prep --list_sdks <dmg>).
readonly MACOS_SDK_VERSION="26.4"
# Optional xcode-prep filter flags: --nogit, --noswift, --nollvm (implies --noswift).
readonly XCODE_PREP_FLAGS=(--nogit --nollvm)

# --- Tooling & destination (rarely changed) ---
readonly GCS_PATH="gs://emu-next-bazel/hermetic-xcode"
readonly XCODE_PREP_TARGET="//experimental/users/zachyu/xcode-prep:xcode-prep"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/hermetic_update.sh
source "${SCRIPT_DIR}/lib/hermetic_update.sh"

main() {
  init_hermetic_update "$@"
  [[ -f "${XCODE_DMG}" ]] || die "Xcode DMG not found: ${XCODE_DMG}"

  local xcode_prep_bin
  xcode_prep_bin="$(build_google3_bin "${XCODE_PREP_TARGET}")"

  local dmg_path
  if [[ "${XCODE_DMG}" == /google/* ]]; then
    mkdir -p "${WORK_DIR}/dmg"
    dmg_path="${WORK_DIR}/dmg/$(basename "${XCODE_DMG}")"
    echo "Copying DMG to local temp disk (${dmg_path})..."
    cp "${XCODE_DMG}" "${dmg_path}"
  else
    dmg_path="$(realpath "${XCODE_DMG}")"
  fi

  local out_dir="${WORK_DIR}/out"
  mkdir -p "${out_dir}"
  echo "Running xcode-prep for SDK ${MACOS_SDK_VERSION}..."
  (
    cd "${out_dir}"
    "${xcode_prep_bin}" ${XCODE_PREP_FLAGS[@]+"${XCODE_PREP_FLAGS[@]}"} "${dmg_path}" "${MACOS_SDK_VERSION}"
  )

  local archive
  archive="$(find_single_archive "${out_dir}")"
  publish_gcs_archive "xcode_tools" "${archive}" "${GCS_PATH}"
  finish_hermetic_update
}

main "$@"
