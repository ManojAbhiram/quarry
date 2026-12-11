"""Regression test for the disk-pressure cleanup, using fake Docker commands."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("prune-images.sh")
BASH = shutil.which("bash")
if os.name == "nt":
    BASH = r"C:\Program Files\Git\bin\bash.exe"


class PruneImagesTest(unittest.TestCase):
    def test_only_prunes_old_quarry_release_when_disk_is_full(self):
        old = "quarry-api:cd-" + "1" * 40
        running = "quarry-api:cd-" + "2" * 40
        rollback = "quarry-web:cd-" + "3" * 40
        stopped = "quarry-web:cd-" + "4" * 40
        with tempfile.TemporaryDirectory() as folder:
            helper = Path(folder) / "fakes.sh"
            helper.write_text(
                f"""
df() {{ printf 'Filesystem Blocks Used Available Use%% Mounted\nmock 1 1 1 %s%% /\n' "$USAGE"; }}
docker() {{
    case "$1 $2" in
        'info --format') printf '/var/lib/docker\n';;
        'ps -aq') [[ "$4" == ancestor=stopped ]] && echo container; return 0;;
        'image ls') printf '%s\n' '{old}' '{running}' '{rollback}' '{stopped}' 'other:latest';;
        'image inspect')
            for ref in "${{@:5}}"; do
                case "$ref" in
                    '{old}') echo obsolete;;
                    '{running}'|quarry-api:latest) echo active;;
                    '{rollback}'|quarry-web:rollback) echo previous;;
                    '{stopped}') echo stopped;;
                esac
            done;;
        'image rm') echo "removed $3"; USAGE=50;;
        *) printf 'Unexpected Docker command: %s\n' "$*" >&2; return 1;;
    esac
}}
""",
                encoding="utf-8",
            )
            for usage, expected in (("84", []), ("85", [f"removed {old}"])):
                result = subprocess.run(
                    [BASH, "-c", 'source "$1"; source "$2"; prune_quarry_images', "_",
                     helper.as_posix(), SCRIPT.as_posix()],
                    env={**os.environ, "USAGE": usage},
                    text=True, capture_output=True, check=True,
                )
                removed = [line for line in result.stdout.splitlines() if line.startswith("removed ")]
                self.assertEqual(removed, expected)


if __name__ == "__main__":
    unittest.main()
