"""Exercise the OCI ZIP builder without cloud credentials or real keys."""

import base64
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


def field(value):
    return len(value).to_bytes(4, "big") + value


ED25519 = b"ssh-ed25519 " + base64.b64encode(
    field(b"ssh-ed25519") + field(bytes(range(32)))
)
RSA = b"ssh-rsa " + base64.b64encode(
    field(b"ssh-rsa") + field(b"\x01\x00\x01") + field(b"\x00" + b"\xa1" * 256)
)


class OciPackageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "deploy/oci"
        self.source.mkdir(parents=True)
        for filename in ("package.py", "main.tf", "bootstrap.sh"):
            shutil.copyfile(
                Path(__file__).with_name("oci") / filename, self.source / filename
            )
        (self.source / ".env.production").write_text("secret")
        (self.source / "terraform.tfstate").write_text("state")
        self.key = self.root / "admin key.pub"
        self.output = self.root / "build/quarry-oci.zip"

    def cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                self.source / "package.py",
                "--public-key",
                self.key,
                *args,
            ],
            cwd=self.source,
            capture_output=True,
            check=False,
            timeout=15,
        )

    def test_only_allowed_files_and_public_key_without_comment(self):
        bootstrap = self.source / "bootstrap.sh"
        bootstrap.write_bytes(bootstrap.read_text().replace("\n", "\r\n").encode())
        for key in (ED25519, RSA):
            with self.subTest(algorithm=key.split()[0]):
                self.key.write_bytes(key + b" identity@example.org\r\n")
                result = self.cli()
                self.assertEqual(result.returncode, 0, result.stderr)
                with zipfile.ZipFile(self.output) as bundle:
                    self.assertCountEqual(
                        bundle.namelist(), ["main.tf", "admin.pub", "bootstrap.sh"]
                    )
                    self.assertEqual(bundle.read("admin.pub"), key + b"\n")
                    self.assertEqual(
                        bundle.read("bootstrap.sh"), bootstrap.read_text().encode()
                    )
                    self.assertEqual(
                        bundle.read("main.tf"),
                        (self.source / "main.tf").read_text().encode(),
                    )

    def test_reject_invalid_keys_without_overwriting_archive(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        for key in (
            b"-----BEGIN OPENSSH PRIVATE KEY-----",
            ED25519 + b"\n" + RSA,
            b"ssh-ed25519 AAAA",
            b"ssh-rsa invalid",
            b"",
        ):
            with self.subTest(key=key):
                self.key.write_bytes(key)
                result = self.cli()
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(b"PRIVATE KEY", result.stderr)
                self.assertEqual(self.output.read_bytes(), b"previous")

    def test_output_must_be_zip_and_input_must_be_public(self):
        self.key.write_bytes(ED25519)
        self.assertEqual(self.cli("--output", self.key).returncode, 2)
        self.assertEqual(self.key.read_bytes(), ED25519)
        self.key = self.key.rename(self.key.with_suffix(""))
        self.assertEqual(self.cli().returncode, 2)
        self.assertFalse(self.output.exists())
