#!/usr/bin/env python3
"""Tests for update_sysimage_trunk.py."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import update_sysimage_trunk
from update_sysimage_trunk import TrunkImageTarget


class TestUpdateSysimageTrunk(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.module_file = Path(self.temp_dir.name) / "MODULE.bazel"
        self.module_content = """
# BEGIN sysimg-trunk-release-arm64
gcs_archive(
    name = "sysimg-trunk-release-arm64",
    build_file_content = _generic_build,
    sha256 = "old_arm64_sha256",
    url = "gs://emu-next-bazel/ab/git_trunk-release/sdk_gphone16k_arm64-userdebug/1000/sdk-repo-linux-system-images-1000.zip",
)
# END sysimg-trunk-release-arm64

# BEGIN sysimg-trunk-release-x86_64
gcs_archive(
    name = "sysimg-trunk-release-x86_64",
    build_file_content = _generic_build,
    sha256 = "old_x86_64_sha256",
    url = "gs://emu-next-bazel/ab/git_trunk-release/sdk_gphone16k_x86_64-userdebug/1000/sdk-repo-linux-system-images-1000.zip",
)
# END sysimg-trunk-release-x86_64
"""
        self.module_file.write_text(self.module_content, encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_validate_targets_success(self):
        targets = [TrunkImageTarget("x86_64"), TrunkImageTarget("arm64")]
        success, error_msg = update_sysimage_trunk.validate_targets(
            targets, self.module_file
        )
        self.assertTrue(success)
        self.assertIsNone(error_msg)

    def test_validate_targets_missing(self):
        self.module_file.write_text(
            "# BEGIN sysimg-trunk-release-x86_64\n# END sysimg-trunk-release-x86_64",
            encoding="utf-8",
        )
        targets = [TrunkImageTarget("x86_64"), TrunkImageTarget("arm64")]
        success, error_msg = update_sysimage_trunk.validate_targets(
            targets, self.module_file
        )
        self.assertFalse(success)
        self.assertIn("sysimg-trunk-release-x86_64", error_msg)
        self.assertIn("sysimg-trunk-release-arm64", error_msg)

    @patch("update_sysimage_trunk.subprocess.run")
    @patch("update_sysimage_trunk.calculate_sha256")
    def test_update_target_with_build_id_uploads_and_updates(
        self, mock_sha256, mock_run
    ):
        mock_sha256.return_value = "new_sha256"

        def mock_run_cmd(args, **kwargs):
            if "gcloud" in args and "ls" in args:
                return MagicMock(returncode=1)
            return MagicMock(returncode=0)

        mock_run.side_effect = mock_run_cmd

        target = TrunkImageTarget("x86_64")
        updated = update_sysimage_trunk.update_target(
            target=target,
            build_id="17072455",
            gcs_bucket="gs://emu-next-bazel",
            force=False,
            dry_run=False,
            current_content=self.module_content,
        )

        self.assertIn(
            'url = "gs://emu-next-bazel/ab/git_trunk-release/sdk_gphone16k_x86_64-userdebug/17072455/sdk-repo-linux-system-images-17072455.zip"',
            updated,
        )
        self.assertIn('sha256 = "new_sha256"', updated)
        # Arm64 block should remain untouched.
        self.assertIn('sha256 = "old_arm64_sha256"', updated)

        cp_called = any(
            "gcloud" in call.args[0] and "cp" in call.args[0]
            for call in mock_run.call_args_list
        )
        self.assertTrue(cp_called)

    @patch("update_sysimage_trunk.subprocess.run")
    @patch("update_sysimage_trunk.calculate_sha256")
    def test_update_target_latest_resolves_build_id_from_zip(
        self, mock_sha256, mock_run
    ):
        mock_sha256.return_value = "latest_sha256"

        def mock_run_cmd(args, **kwargs):
            if args[0] == update_sysimage_trunk.FETCH_ARTIFACT:
                cwd = Path(kwargs["cwd"])
                (cwd / "sdk-repo-linux-system-images-17079999.zip").write_bytes(b"zip")
                return MagicMock(returncode=0)
            if "gcloud" in args and "ls" in args:
                return MagicMock(returncode=1)
            return MagicMock(returncode=0)

        mock_run.side_effect = mock_run_cmd

        target = TrunkImageTarget("arm64")
        updated = update_sysimage_trunk.update_target(
            target=target,
            build_id=None,
            gcs_bucket="gs://emu-next-bazel",
            force=False,
            dry_run=False,
            current_content=self.module_content,
        )

        self.assertIn(
            'url = "gs://emu-next-bazel/ab/git_trunk-release/sdk_gphone16k_arm64-userdebug/17079999/sdk-repo-linux-system-images-17079999.zip"',
            updated,
        )
        self.assertIn('sha256 = "latest_sha256"', updated)

    @patch("update_sysimage_trunk.subprocess.run")
    @patch("update_sysimage_trunk.calculate_sha256")
    def test_update_target_skips_upload_if_exists_on_gcs(
        self, mock_sha256, mock_run
    ):
        mock_sha256.return_value = "existing_sha256"
        mock_run.return_value = MagicMock(returncode=0)

        target = TrunkImageTarget("x86_64")
        updated = update_sysimage_trunk.update_target(
            target=target,
            build_id="17072455",
            gcs_bucket="gs://emu-next-bazel",
            force=False,
            dry_run=False,
            current_content=self.module_content,
        )

        self.assertIn('sha256 = "existing_sha256"', updated)
        cp_called = any(
            "gcloud" in call.args[0] and "cp" in call.args[0]
            for call in mock_run.call_args_list
        )
        self.assertFalse(cp_called)

    @patch("update_sysimage_trunk.subprocess.run")
    @patch("update_sysimage_trunk.calculate_sha256")
    def test_update_target_dry_run_skips_upload(self, mock_sha256, mock_run):
        mock_sha256.return_value = "dry_run_sha256"

        def mock_run_cmd(args, **kwargs):
            if "gcloud" in args and "ls" in args:
                return MagicMock(returncode=1)
            return MagicMock(returncode=0)

        mock_run.side_effect = mock_run_cmd

        target = TrunkImageTarget("arm64")
        updated = update_sysimage_trunk.update_target(
            target=target,
            build_id="17072455",
            gcs_bucket="gs://emu-next-bazel",
            force=False,
            dry_run=True,
            current_content=self.module_content,
        )

        self.assertIn('sha256 = "dry_run_sha256"', updated)
        cp_called = any(
            "gcloud" in call.args[0] and "cp" in call.args[0]
            for call in mock_run.call_args_list
        )
        self.assertFalse(cp_called)

    @patch("update_sysimage_trunk.subprocess.run")
    def test_update_target_fetch_fail_leaves_content_unchanged(self, mock_run):
        mock_run.side_effect = subprocess.CalledProcessError(1, "fetch_artifact")

        target = TrunkImageTarget("x86_64")
        updated = update_sysimage_trunk.update_target(
            target=target,
            build_id="17072455",
            gcs_bucket="gs://emu-next-bazel",
            force=False,
            dry_run=False,
            current_content=self.module_content,
        )
        self.assertEqual(updated, self.module_content)


if __name__ == "__main__":
    unittest.main()
