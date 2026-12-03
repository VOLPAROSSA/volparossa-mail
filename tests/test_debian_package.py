# SPDX-License-Identifier: GPL-3.0-only

import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packaging"))
import mail_debian as package
from verified_archives import PackageInputError, copy_node, extract_archive, verified_archive


class DebianPackageInputs(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def archive(self, members: list[tarfile.TarInfo]) -> Path:
        archive = self.root / "input.tar"
        with tarfile.open(archive, "w") as output:
            for entry in members:
                output.addfile(entry, io.BytesIO(b"x" * entry.size))
        return archive

    def test_digest_mismatch_refuses_archive_contents(self) -> None:
        archive = self.root / "input"
        archive.write_bytes(b"substituted input")
        with self.assertRaises(PackageInputError) as error:
            with verified_archive(archive, ("sha256", "0" * 64), 100):
                self.fail("mismatched input became available")
        self.assertEqual(error.exception.reason, "archive_digest_differs")

    def test_archive_replacement_by_link_is_refused(self) -> None:
        original = self.root / "original"
        original.write_bytes(b"data")
        link = self.root / "link"
        link.symlink_to(original)
        with self.assertRaises(OSError):
            with verified_archive(link, ("sha256", hashlib.sha256(b"data").hexdigest()), 100):
                self.fail("linked input became available")

    def test_input_mutation_after_verification_is_detected(self) -> None:
        archive = self.root / "input"
        archive.write_bytes(b"verified data")
        with self.assertRaises(PackageInputError) as error:
            with verified_archive(archive, ("sha256", hashlib.sha256(b"verified data").hexdigest()), 100):
                archive.write_bytes(b"changed data")
        self.assertEqual(error.exception.reason, "archive_changed")

    def test_regular_runtime_files_retain_bytes_and_execution_mode(self) -> None:
        entry = tarfile.TarInfo("package/bin/runtime")
        entry.size, entry.mode = 3, 0o755
        archive = self.archive([entry])
        target = self.root / "extracted"
        with archive.open("rb") as source:
            extract_archive(source, target, "package")
        self.assertEqual((target / "bin/runtime").read_bytes(), b"xxx")
        self.assertEqual((target / "bin/runtime").stat().st_mode & 0o777, 0o755)

    def test_links_traversal_and_duplicate_members_are_rejected(self) -> None:
        link = tarfile.TarInfo("package/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        traversal = tarfile.TarInfo("package/../outside")
        duplicate = tarfile.TarInfo("package/file")
        rows = ([link], [traversal], [duplicate, duplicate], [tarfile.TarInfo("/package/absolute")])
        for index, members in enumerate(rows):
            with self.subTest(index=index):
                archive = self.archive(members)
                with archive.open("rb") as source, self.assertRaises(PackageInputError):
                    extract_archive(source, self.root / ("output-" + str(index)), "package")
        self.assertFalse((self.root / "outside").exists())

    def test_node_requires_original_binary_and_license(self) -> None:
        archive = self.root / "node.tar.xz"
        with tarfile.open(archive, "w:xz") as output:
            entry = tarfile.TarInfo("node-v24.19.0-linux-x64/bin/node")
            entry.size = 3
            output.addfile(entry, io.BytesIO(b"ELF"))
        with archive.open("rb") as source, self.assertRaises(PackageInputError) as error:
            copy_node(source, self.root / "node")
        self.assertEqual(error.exception.reason, "node_runtime_incomplete")

    def test_paired_archive_must_match_the_selected_source_checkout(self) -> None:
        archive = self.root / "paired.tar.gz"
        from peer_draft_install import bundle, write_bundle, HOST
        bundle(archive)
        self.assertIn(package.XPI_NAME, package.read_paired(archive))
        altered = self.root / "altered-license"
        altered.write_bytes(b"substituted original integration file")
        candidate = self.root / "substituted.tar.gz"
        sources = {name: ROOT / name for name in package.BUNDLE_FILES}
        xpi = self.root / package.XPI_NAME
        xpi.write_bytes(package.update_members(archive.read_bytes())[package.XPI_NAME])
        write_bundle(candidate, sources | {"LICENSE": altered, package.XPI_NAME: xpi}, HOST)
        with self.assertRaises(PackageInputError) as error:
            package.read_paired(candidate)
        self.assertEqual(error.exception.reason, "paired_source_differs")

    def test_preview_works_without_runtime_inputs_or_build_outputs(self) -> None:
        result = subprocess.run([sys.executable, "-B", str(ROOT / "packaging/mail_debian.py")],
                                cwd=self.root, capture_output=True, timeout=5, check=True)
        self.assertIn(b'"mode": "preview"', result.stdout)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
