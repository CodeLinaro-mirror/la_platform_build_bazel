#!/usr/bin/env python3
"""Script to update trunk-release system images in goldfish_test MODULE.bazel (Internal Google use only)."""

import argparse
from dataclasses import dataclass
import difflib
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import List, Optional, Tuple

# --- Constants ---
FETCH_ARTIFACT = "/google/data/ro/projects/android/fetch_artifact"
DEFAULT_BUCKET = "gs://emu-next-bazel"
DEFAULT_BRANCH = "git_trunk-release"

# Regex patterns for finding blocks in MODULE.bazel
GCS_ARCHIVE_PATTERN = r'(gcs_archive\s*\(\s*name\s*=\s*"{archive}".*?\))'

# Regex patterns for updating attributes within a block
URL_PATTERN = r'url\s*=\s*"[^"]*"'
SHA256_PATTERN = r'sha256\s*=\s*"[^"]*"'

ZIP_FILENAME_RE = re.compile(r"^sdk-repo-linux-system-images-(\d+)\.zip$")


@dataclass(frozen=True)
class TrunkImageTarget:
    """Represents a trunk system image target and its associated metadata."""

    arch: str
    branch: str = DEFAULT_BRANCH

    @property
    def archive_name(self) -> str:
        """Name used in MODULE.bazel markers and gcs_archive attributes."""
        return f"sysimg-trunk-release-{self.arch}"

    @property
    def target_name(self) -> str:
        """Internal Android Build target name."""
        return f"sdk_gphone16k_{self.arch}-userdebug"

    def get_gcs_path(self, bucket: str, build_id: str) -> str:
        """Full GCS path for the image zip."""
        zip_filename = f"sdk-repo-linux-system-images-{build_id}.zip"
        return (
            f"{bucket}/ab/{self.branch}/{self.target_name}/{build_id}/{zip_filename}"
        )


def setup_logging(verbose: bool = False) -> None:
    """Configures the logging module."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level, format="%(levelname)s: %(message)s", stream=sys.stderr
    )


def run_command(
    args: List[str],
    capture_output: bool = True,
    check: bool = True,
    text: bool = True,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess:
    """Wrapper for subprocess.run with common defaults."""
    logging.debug(f"Running: {' '.join(args)}")
    try:
        return subprocess.run(
            args,
            capture_output=capture_output,
            check=check,
            text=text,
            cwd=str(cwd) if cwd else None,
        )
    except subprocess.CalledProcessError as e:
        logging.debug(f"Command failed with exit code {e.returncode}")
        if e.stderr:
            logging.debug(f"Error output: {e.stderr}")
        raise


def calculate_sha256(file_path: Path) -> str:
    """Calculates the SHA256 hash of a file."""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(1024 * 1024), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


def find_source_block(
    content: str, target: TrunkImageTarget
) -> Tuple[Optional[str], Optional[str]]:
    """Finds the gcs_archive block and surrounding marker block in MODULE.bazel."""
    archive = target.archive_name
    start_marker = f"# BEGIN {archive}"
    end_marker = f"# END {archive}"

    pattern = re.compile(
        f"({re.escape(start_marker)}.*?{re.escape(end_marker)})", re.DOTALL
    )
    match = pattern.search(content)
    if not match:
        return None, None

    block = match.group(1)
    gcs_match = re.search(
        GCS_ARCHIVE_PATTERN.format(archive=re.escape(archive)), block, re.DOTALL
    )
    if gcs_match:
        return gcs_match.group(1), block

    return None, block


def validate_targets(
    targets: List[TrunkImageTarget], module_file: Path
) -> Tuple[bool, Optional[str]]:
    """Checks if all targets have the required markers in MODULE.bazel."""
    content = module_file.read_text(encoding="utf-8")
    missing = [t.archive_name for t in targets if not find_source_block(content, t)[0]]

    if missing:
        error_msg = (
            f"Error: Required markers or gcs_archive blocks for the following targets "
            f"were not found in {module_file}:\n  "
            + "\n  ".join(missing)
            + "\n\nPlease ensure your MODULE.bazel contains both # BEGIN <target> and "
            "# END <target> markers surrounding a valid 'gcs_archive' block.\n"
            "\nUse --force to ignore this check and proceed anyway."
        )
        return False, error_msg

    return True, None


def check_gcs_existence(gcs_path: str) -> bool:
    """Checks if a file already exists on Google Cloud Storage."""
    try:
        res = run_command(["gcloud", "storage", "ls", gcs_path])
        return res.returncode == 0
    except subprocess.CalledProcessError:
        return False


def _find_downloaded_zip(download_dir: Path) -> Optional[Tuple[Path, str]]:
    """Finds the downloaded system image zip and extracts its build ID."""
    for entry in sorted(download_dir.iterdir()):
        if not entry.is_file():
            continue
        match = ZIP_FILENAME_RE.match(entry.name)
        if match:
            return entry, match.group(1)
    return None


def fetch_and_hash(
    target: TrunkImageTarget, build_id: Optional[str], download_dir: Path
) -> Optional[Tuple[Path, str, str]]:
    """Downloads the artifact and returns (zip_path, resolved_build_id, sha256)."""
    if build_id:
        zip_filename = f"sdk-repo-linux-system-images-{build_id}.zip"
        fetch_cmd = [
            FETCH_ARTIFACT,
            "--bid",
            build_id,
            "--target",
            target.target_name,
            zip_filename,
        ]
        logging.info(f"Fetching {zip_filename} for {target.target_name}...")
    else:
        fetch_cmd = [
            FETCH_ARTIFACT,
            "--latest",
            "--branch",
            target.branch,
            "--target",
            target.target_name,
            "sdk-repo-linux-system-images-*.zip",
        ]
        logging.info(
            f"Fetching latest build from {target.branch} for {target.target_name}..."
        )

    try:
        run_command(fetch_cmd, capture_output=False, cwd=download_dir)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        logging.error(f"Failed to fetch artifact for {target.archive_name}: {e}")
        logging.error(
            "Hint: Ensure you have active 'gcert' credentials and internal network access."
        )
        return None

    if build_id:
        zip_path = download_dir / f"sdk-repo-linux-system-images-{build_id}.zip"
        resolved_build_id = build_id
    else:
        found = _find_downloaded_zip(download_dir)
        if not found:
            logging.error(
                f"Could not find downloaded system image zip in {download_dir} "
                f"for {target.target_name}."
            )
            return None
        zip_path, resolved_build_id = found
        logging.info(f"Resolved latest build ID for {target.target_name}: {resolved_build_id}")

    logging.info(f"Calculating SHA256 for {zip_path.name}...")
    try:
        sha256 = calculate_sha256(zip_path)
    except Exception as e:
        logging.error(f"Failed to calculate hash: {e}")
        return None

    return zip_path, resolved_build_id, sha256


def upload_to_gcs(zip_path: Path, gcs_path: str) -> bool:
    """Uploads a local file to GCS."""
    logging.info(f"Uploading {zip_path} to {gcs_path}...")
    try:
        run_command(
            ["gcloud", "storage", "cp", str(zip_path), gcs_path], capture_output=False
        )
        return True
    except subprocess.CalledProcessError as e:
        logging.error(f"Failed to upload to GCS: {e}")
        return False


def update_target(
    target: TrunkImageTarget,
    build_id: Optional[str],
    gcs_bucket: str,
    force: bool,
    dry_run: bool,
    current_content: str,
) -> str:
    """Coordinates the update process for a single trunk system image target."""
    logging.info("-" * 50)
    logging.info(f"Processing {target.archive_name}...")
    logging.info("-" * 50)

    with tempfile.TemporaryDirectory(prefix="sysimg_trunk_") as tmp_dir:
        fetch_result = fetch_and_hash(target, build_id, Path(tmp_dir))
        if not fetch_result:
            return current_content

        zip_path, resolved_build_id, sha256 = fetch_result
        gcs_full_path = target.get_gcs_path(gcs_bucket, resolved_build_id)

        exists_on_gcs = check_gcs_existence(gcs_full_path)
        if exists_on_gcs:
            logging.info(f"Object {gcs_full_path} already exists on GCS.")
            logging.info(
                f"If you believe this image is corrupt, use --force to overwrite it, "
                f"or manually delete it using: gcloud storage rm {gcs_full_path}"
            )

        if not dry_run and (not exists_on_gcs or force):
            if not upload_to_gcs(zip_path, gcs_full_path):
                return current_content
        elif dry_run:
            logging.info(f"Dry-run: Skipping upload to {gcs_full_path}.")

        source_block, full_marker_block = find_source_block(current_content, target)
        if not source_block:
            logging.warning(
                f"Markers or source block not found for {target.archive_name}. Skipping."
            )
            return current_content

        updated_source = re.sub(URL_PATTERN, f'url = "{gcs_full_path}"', source_block)
        updated_source = re.sub(
            SHA256_PATTERN, f'sha256 = "{sha256}"', updated_source
        )

        new_marker_block = full_marker_block.replace(source_block, updated_source)
        logging.info(
            f"Successfully prepared update for {target.archive_name} (build {resolved_build_id})."
        )
        return current_content.replace(full_marker_block, new_marker_block)


def check_prerequisites() -> None:
    """Verifies that all required tools and authentications are available."""
    if not shutil.which("gcloud"):
        logging.error("Error: 'gcloud' not found. Please install Google Cloud SDK.")
        sys.exit(1)

    try:
        res = run_command(
            [
                "gcloud",
                "auth",
                "list",
                "--filter=status:ACTIVE",
                "--format=value(account)",
            ]
        )
        if not res.stdout.strip():
            logging.error("Error: No active gcloud account. Run 'gcloud auth login'.")
            sys.exit(1)
    except subprocess.CalledProcessError as e:
        logging.warning(f"Could not verify gcloud authentication: {e}")

    if not Path(FETCH_ARTIFACT).exists():
        logging.error(
            f"Error: {FETCH_ARTIFACT} not found. This script requires internal Android build access."
        )
        sys.exit(1)


def find_module_file(bazel_dir: Optional[Path] = None) -> Path:
    """Locates the goldfish_test MODULE.bazel file in the registry."""
    if bazel_dir is None:
        workspace_dir = os.environ.get("BUILD_WORKSPACE_DIRECTORY")
        if workspace_dir and (Path(workspace_dir) / "build" / "bazel" / "registry").is_dir():
            bazel_dir = Path(workspace_dir) / "build" / "bazel"
        else:
            bazel_dir = Path(__file__).resolve().parent.parent

    goldfish_test_dir = bazel_dir / "registry" / "modules" / "goldfish_test"
    if goldfish_test_dir.is_dir():
        versions = sorted(
            (
                p
                for p in goldfish_test_dir.iterdir()
                if p.is_dir() and (p / "MODULE.bazel").is_file()
            ),
            key=lambda p: tuple(
                int(part) if part.isdigit() else part for part in p.name.split(".")
            ),
        )
        if versions:
            return versions[-1] / "MODULE.bazel"
    return goldfish_test_dir / "0.0.4" / "MODULE.bazel"


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Fetch trunk-release system images, upload to GCS, and update "
            "goldfish_test MODULE.bazel (Internal Google use only)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-b",
        "--build-id",
        help=(
            "Android build ID to fetch. If omitted, fetches the latest green build "
            "from --branch."
        ),
    )
    parser.add_argument(
        "--branch",
        default=DEFAULT_BRANCH,
        help=f"Android build branch to fetch from (default: {DEFAULT_BRANCH}).",
    )
    parser.add_argument(
        "--module-file",
        type=Path,
        help="Path to the target goldfish_test MODULE.bazel file.",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable verbose logging."
    )
    parser.add_argument("--gcs-bucket", help="Override target GCS bucket.")
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Force upload even if file exists on GCS.",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Show diff without uploading or modifying.",
    )
    args = parser.parse_args()

    setup_logging(args.verbose)
    check_prerequisites()

    module_file = args.module_file or find_module_file()
    if not module_file.exists():
        logging.error(f"Module file not found: {module_file}")
        sys.exit(1)

    gcs_bucket = args.gcs_bucket or os.environ.get(
        "AEMU_BUILD_GCS_BUCKET", DEFAULT_BUCKET
    )
    targets = [
        TrunkImageTarget("x86_64", branch=args.branch),
        TrunkImageTarget("arm64", branch=args.branch),
    ]

    if not args.force:
        success, error_msg = validate_targets(targets, module_file)
        if not success:
            logging.error(error_msg)
            sys.exit(1)

    original_content = module_file.read_text(encoding="utf-8")
    current_content = original_content

    for target in targets:
        current_content = update_target(
            target,
            args.build_id,
            gcs_bucket,
            args.force,
            args.dry_run,
            current_content,
        )

    if args.dry_run:
        logging.info("Dry-run complete. Showing diff:")
        diff = difflib.unified_diff(
            original_content.splitlines(keepends=True),
            current_content.splitlines(keepends=True),
            fromfile=f"a/{module_file}",
            tofile=f"b/{module_file}",
        )
        sys.stdout.writelines(diff)
    elif current_content != original_content:
        logging.info(f"Writing updates to {module_file}...")
        module_file.write_text(current_content, encoding="utf-8")
        logging.info("Update process complete.")
    else:
        logging.info("No changes were made to MODULE.bazel.")


if __name__ == "__main__":
    main()
