import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from scripts import package_release as release


class TestPackageRelease(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.wheel = self.root / release.WHEEL
        self.out = self.root / "dist/releases"
        for name in release.PUBLIC_FILES:
            self.write(name, name.encode())
        for name in release.WHEEL_SOURCES:
            self.write("src/" + name, name.encode())
        self.examples = self.root / "src/pineye/assets/examples.zip"
        with ZipFile(self.examples, "w") as zipfile:
            for name, src in release.EMBEDDED_EXAMPLES.items():
                zipfile.write(self.root / src, name)
        self.make_wheel()
        self.eext = self.root / "extension/dist" / release.EEXT
        self.eext.parent.mkdir(parents=True)
        with ZipFile(self.eext, "w") as zipfile:
            for name in release.EXTENSION_FILES:
                content = (json.dumps({"name": "pineye-assistant", "version": release.VERSION}).encode()
                           if name == "extension.json" else name.encode())
                self.write("extension/" + name, content)
                zipfile.writestr(name, content)

    def write(self, name, data):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def make_wheel(self):
        with ZipFile(self.wheel, "w") as wheel:
            for name in release.WHEEL_SOURCES:
                wheel.write(self.root / "src" / name, name)
            dist = f"pineye-{release.VERSION}.dist-info"
            for name in ("WHEEL", "RECORD", "top_level.txt", "entry_points.txt"):
                wheel.writestr(f"{dist}/{name}", "")
            wheel.writestr(f"{dist}/METADATA", f"Name: pineye\nVersion: {release.VERSION}\n")

    def package(self):
        return release.package_release(self.root, self.wheel, self.out)

    def test_release_contains_only_public_kit_and_verified_standalone_assets(self):
        self.write("examples/cube/baseline/customer.epro2", b"private")
        self.write("docs/customer.pdf", b"private")
        self.write(".env", b"private")
        self.package()
        with ZipFile(self.out / release.ASSETS[0]) as kit:
            expected = {*release.PUBLIC_FILES, release.WHEEL, f"extension/dist/{release.EEXT}"}
            self.assertEqual(set(kit.namelist()), {release.KIT + "/" + p for p in expected})
            self.assertTrue(kit.getinfo(release.KIT + "/start.sh").external_attr >> 16 & 0o100)
        self.assertEqual({p.name for p in self.out.iterdir()}, {*release.ASSETS, "SHA256SUMS"})
        hashes = dict(line.split("  ")[::-1] for line in (self.out / "SHA256SUMS").read_text().splitlines())
        self.assertEqual(hashes, {p: hashlib.sha256((self.out / p).read_bytes()).hexdigest() for p in release.ASSETS})
        first = (self.out / "SHA256SUMS").read_bytes()
        self.package()
        self.assertEqual(first, (self.out / "SHA256SUMS").read_bytes())

    def test_unexpected_extension_wheel_and_nested_examples_are_rejected(self):
        for src in (self.wheel, self.examples, self.eext):
            with self.subTest(file=src.name):
                original = src.read_bytes()
                with ZipFile(src, "a") as archive:
                    archive.writestr("design/customer.epro2", "private")
                if src == self.examples:
                    self.make_wheel()
                with self.assertRaisesRegex(ValueError, "archive members"):
                    self.package()
                self.assertFalse(self.out.exists())
                src.write_bytes(original)
                self.make_wheel()

    def test_mismatched_build_and_missing_video_fail_before_emitting_assets(self):
        self.write("src/pineye/cli.py", b"newer code")
        with self.assertRaisesRegex(ValueError, "Wheel differs"):
            self.package()
        self.make_wheel()
        (self.root / "docs/demo.mp4").unlink()
        with self.assertRaisesRegex(ValueError, "demo.mp4"):
            self.package()
        self.assertFalse(self.out.exists())
