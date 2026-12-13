import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("pull_release", Path(__file__).with_name("pull-release.py"))
pull_release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pull_release)


class ReleaseSelectionTest(unittest.TestCase):
    def test_failed_release_is_not_selected_again(self):
        commit = "c" * 40
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "failed").write_text(commit + "\n")
            with patch.object(pull_release, "STATE", state):
                with patch.object(pull_release, "github", return_value={"object": {"sha": commit}}) as github:
                    self.assertIsNone(pull_release.current_release())
                    github.assert_called_once_with("/git/ref/heads/main")

    def test_current_main_requires_a_successful_publish_job(self):
        commit = "a" * 40
        for conclusion, expected in (("skipped", None), ("success", commit)):
            responses = [
                {"object": {"sha": commit}},
                {"workflow_runs": [
                    {"display_title": f"Publish {'b' * 40}", "conclusion": "success", "id": 1},
                    {"display_title": f"Publish {commit}", "conclusion": "success", "id": 2},
                ]},
                {"jobs": [{"name": "publish", "conclusion": conclusion}]},
            ]
            with tempfile.TemporaryDirectory() as directory:
                with patch.object(pull_release, "STATE", Path(directory)):
                    with patch.object(pull_release, "github", side_effect=responses) as github:
                        self.assertEqual(pull_release.current_release(), expected)
                        self.assertEqual(github.call_args.args, ("/actions/runs/2/jobs",))
