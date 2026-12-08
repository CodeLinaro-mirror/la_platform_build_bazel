# Shared helpers for update_hermetic_{xcode,msvc}.sh.

readonly GOOGLE3_HEAD="${GOOGLE3_HEAD:-/google/src/head/depot/google3}"
TOOLCHAIN_BZL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/extensions/toolchain.bzl"
readonly TOOLCHAIN_BZL

WORK_DIR=""
UPDATED=0

die() {
  echo "error: $*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "'$1' not found in PATH"
}

init_hermetic_update() {
  if [[ $# -ne 0 ]]; then
    echo "Usage: $(basename "$0") (takes no arguments; edit the constants at the top of the script)" >&2
    exit 2
  fi

  require_cmd blaze
  require_cmd gcloud
  [[ -d "${GOOGLE3_HEAD}" ]] || die "google3 directory not found: ${GOOGLE3_HEAD}"
  [[ -f "${TOOLCHAIN_BZL}" ]] || die "toolchain.bzl not found: ${TOOLCHAIN_BZL}"

  WORK_DIR="$(mktemp -d)"
  trap 'rm -rf "${WORK_DIR}"' EXIT
}

build_google3_bin() {
  local target="$1"
  echo "Building ${target} from ${GOOGLE3_HEAD}..." >&2
  (
    cd "${GOOGLE3_HEAD}"
    blaze build --symlink_prefix="${WORK_DIR}/blaze-" "${target}"
  ) >&2

  local target_rel="${target#//}"
  local bin="${WORK_DIR}/blaze-bin/${target_rel/://}"
  [[ -f "${bin}" && -x "${bin}" ]] || die "built binary not found: ${bin}"
  printf '%s\n' "${bin}"
}

find_single_archive() {
  local dir="$1"
  shopt -s nullglob
  local archives=("${dir}"/*.tar.zst)
  shopt -u nullglob
  [[ ${#archives[@]} -eq 1 ]] || die "expected 1 .tar.zst in ${dir}, found ${#archives[@]}"
  printf '%s\n' "${archives[0]}"
}

# Updates url and sha256 for target in bzl_file.
# Returns 0 if updated, 10 if sha256 and GCS path already match, non-zero on error.
update_gcs_archive() {
  local bzl_file="$1"
  local target="$2"
  local new_url="$3"
  local new_sha="$4"
  local gcs_dir="$5"
  local tmp_bzl="${WORK_DIR}/toolchain.bzl.tmp"
  local rc=0

  awk -v target="${target}" -v new_url="${new_url}" -v new_sha="${new_sha}" -v gcs_dir="${gcs_dir}" '
    function attr_val(line) {
      return match(line, /"[^"]*"/) ? substr(line, RSTART + 1, RLENGTH - 2) : ""
    }
    function set_attr(line, val) {
      match(line, /"[^"]*"/)
      return substr(line, 1, RSTART) val substr(line, RSTART + RLENGTH - 1)
    }
    function flush_block(    i) {
      if (block_name == target) {
        matched = 1
        if (sha_idx && attr_val(buf[sha_idx]) == new_sha &&
            url_idx && index(attr_val(buf[url_idx]), gcs_dir "/") == 1) {
          unchanged = 1
        } else if (sha_idx && url_idx) {
          buf[sha_idx] = set_attr(buf[sha_idx], new_sha)
          buf[url_idx] = set_attr(buf[url_idx], new_url)
          updated = 1
        }
      }
      for (i = 1; i <= n; i++) print buf[i]
      in_block = 0; n = 0; block_name = ""; sha_idx = 0; url_idx = 0
    }
    /^[[:space:]]*gcs_archive\([[:space:]]*$/ {
      in_block = 1; n = 1; buf[1] = $0; block_name = ""; sha_idx = 0; url_idx = 0; next
    }
    in_block {
      buf[++n] = $0
      if (/^[[:space:]]*name[[:space:]]*=[[:space:]]*"[^"]*"/) block_name = attr_val($0)
      else if (/^[[:space:]]*sha256[[:space:]]*=[[:space:]]*"[^"]*"/) sha_idx = n
      else if (/^[[:space:]]*url[[:space:]]*=[[:space:]]*"[^"]*"/) url_idx = n
      else if (/^[[:space:]]*\)[[:space:]]*$/) flush_block()
      next
    }
    { print }
    END {
      if (in_block) { print "error: unclosed gcs_archive block" > "/dev/stderr"; exit 1 }
      if (!matched) { print "error: failed to find gcs_archive \"" target "\"" > "/dev/stderr"; exit 1 }
      if (unchanged) exit 10
      if (!updated) { print "error: missing sha256 or url in gcs_archive \"" target "\"" > "/dev/stderr"; exit 1 }
    }
  ' "${bzl_file}" > "${tmp_bzl}" || rc=$?

  if [[ ${rc} -eq 10 ]]; then
    rm -f "${tmp_bzl}"
    return 10
  elif [[ ${rc} -ne 0 ]]; then
    rm -f "${tmp_bzl}"
    return "${rc}"
  fi

  mv "${tmp_bzl}" "${bzl_file}"
}

publish_gcs_archive() {
  local target="$1"
  local archive="$2"
  local gcs_dir="${3%/}"
  shift 3
  local extra_files=("$@")

  local sha256
  read -r sha256 _ < <(sha256sum "${archive}")
  local gcs_url="${gcs_dir}/$(basename "${archive}")"
  local staged_bzl="${WORK_DIR}/toolchain.bzl"
  cp "${TOOLCHAIN_BZL}" "${staged_bzl}"

  echo "${target} SHA256: ${sha256}"
  local rc=0
  update_gcs_archive "${staged_bzl}" "${target}" "${gcs_url}" "${sha256}" "${gcs_dir}" || rc=$?
  if [[ ${rc} -eq 10 ]]; then
    echo "${target}: SHA256 unchanged (${sha256}); skipping upload."
    return 0
  elif [[ ${rc} -ne 0 ]]; then
    exit "${rc}"
  fi

  local files=("${archive}")
  if [[ ${#extra_files[@]} -gt 0 ]]; then
    files+=("${extra_files[@]}")
  fi

  local f names=()
  for f in "${files[@]}"; do
    names+=("$(basename "${f}")")
  done
  echo "Uploading ${names[*]} to ${gcs_dir}/..."
  gcloud storage cp --if-generation-match=0 "${files[@]}" "${gcs_dir}/"

  cp "${staged_bzl}" "${TOOLCHAIN_BZL}"
  UPDATED=1
}

finish_hermetic_update() {
  if [[ ${UPDATED} -eq 1 ]]; then
    echo "Done. Review diff in ${TOOLCHAIN_BZL}."
  else
    echo "All packages match extensions/toolchain.bzl; nothing to upload."
  fi
}
