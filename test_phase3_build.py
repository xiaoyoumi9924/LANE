"""Offline build preflight failures. Never invoke a real kernel, signer or release service."""
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(platform.system() == "Darwin" and platform.machine() == "arm64",
                     "The pinned kernel targets macOS arm64")
class BuildPreflightTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "macOS").mkdir()
        source = Path(__file__).resolve().parent
        shutil.copyfile(source / "build-macos.sh", self.root / "build-macos.sh")
        info = plistlib.loads((source / "macOS/Info.plist").read_bytes())
        info["LANEUpdateTeamID"] = ""
        (self.root / "macOS/Info.plist").write_bytes(plistlib.dumps(info))
        self.kernel = self.root / "dummy"
        self.output = self.root / "output"

    def blocked(self, *args, reason):
        result = subprocess.run(
            ["/bin/bash", "build-macos.sh", *args, "--output-dir", str(self.output)],
            cwd=self.root, timeout=10, capture_output=True, text=True,
            env={"HOME": str(self.root), "TMPDIR": str(self.root), "MIHOMO_BIN": str(self.kernel),
                 "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertFalse((self.output / "LANE-macOS.zip").exists())
        self.assertFalse((self.root / "dist").exists())

    def test_missing_kernel(self):
        self.blocked("--dev", "--offline", reason="MIHOMO_BIN")

    def test_wrong_digest(self):
        self.kernel.write_bytes(b"fake")
        self.blocked("--offline", reason="SHA-256")

    def test_no_overwrite(self):
        app = self.output / "代理分配.app"
        app.mkdir(parents=True)
        (app / "sentinel").write_bytes(b"preserve")
        self.blocked("--dev", "--offline", reason="已有")
        self.assertEqual((app / "sentinel").read_bytes(), b"preserve")

    def test_no_implicit_release(self):
        self.blocked("--release", reason="正式归档需要")
        self.blocked("--dev", "--prepare-release", reason="一种构建模式")

    def test_no_unpinned_publisher(self):
        (self.root / "fake.app").mkdir()
        self.blocked("--prepare-release", reason="Team ID")
        self.blocked("--release", "fake.app", reason="Team ID")
