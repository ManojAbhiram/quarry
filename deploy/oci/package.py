"""Build the Quarry Arm VM ZIP for Oracle Resource Manager."""

import argparse
import subprocess
import tempfile
import zipfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent


def public_key(path):
    if (
        path.suffix.lower() != ".pub"
        or not path.is_file()
        or path.stat().st_size > 8192
    ):
        raise ValueError("Supply a single OpenSSH public key in a .pub file")
    lines = path.read_bytes().splitlines()
    fields = lines[0].split() if len(lines) == 1 else []
    if len(fields) < 2 or fields[0] not in (b"ssh-ed25519", b"ssh-rsa"):
        raise ValueError("Expected one Ed25519 or RSA public key")
    key = b" ".join(fields[:2]) + b"\n"
    check = subprocess.run(
        ["ssh-keygen", "-lf", "-"], input=key, capture_output=True, check=False
    )
    if check.returncode:
        raise ValueError("Invalid OpenSSH public key")
    return key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument(
        "--output", type=Path, default=SOURCE.parents[1] / "build/quarry-oci.zip"
    )
    args = parser.parse_args()
    target = args.output
    if target.suffix.lower() != ".zip":
        parser.error("--output must end in .zip")

    try:
        key = public_key(args.public_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as work:
            archive = Path(work) / "stack.zip"
            with zipfile.ZipFile(
                archive, "w", compression=zipfile.ZIP_DEFLATED
            ) as bundle:
                bundle.writestr("admin.pub", key)
                for name in ("main.tf", "bootstrap.sh"):
                    # Normalize Windows line endings for cloud-init's Linux shebang.
                    bundle.writestr(name, (SOURCE / name).read_text(encoding="utf-8"))
            archive.replace(target)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(target)


if __name__ == "__main__":
    main()
