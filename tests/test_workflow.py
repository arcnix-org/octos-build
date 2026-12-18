"""The build workflow's Plan step: which runner builds each platform.

Runs the step's own script, taken from the workflow, with bash. It needs bash 4 or later
(associative arrays), as on the Ubuntu runner; macOS's bash 3.2 skips it, and so does Windows,
where `bash` may name WSL's.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "build-package.yml"
EXPECTED = {
    "macos-arm64": "macos-15",
    "macos-x64": "macos-15-intel",
    "windows-x64": "windows-2025",
    "linux-x64": "ubuntu-24.04",
    "linux-arm64": "ubuntu-24.04-arm",
}


def plan_script():
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"        id: matrix\n        run: \|\n((?:          .*\n|\n)+?)\n  build:", text)
    assert match, "the Plan step's script was not found"
    return "\n".join(line[10:] for line in match.group(1).splitlines())


def modern_bash():
    if sys.platform == "win32":
        return False
    try:
        return subprocess.run(["bash", "-c", "declare -A x=([a]=b)"], capture_output=True).returncode == 0
    except OSError:
        return False


@unittest.skipUnless(modern_bash(), "needs bash 4 or later, not on Windows")
class PlanStep(unittest.TestCase):
    def plan(self, runner, platforms=" ".join(EXPECTED)):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder, "output")
            output.touch()
            env = dict(os.environ, BUILD="1", PLATFORMS=platforms, MACOS_ARM64_RUNNER=runner,
                       GITHUB_OUTPUT=str(output))
            result = subprocess.run(["bash", "-e", "-c", plan_script()], env=env, capture_output=True, text=True)
            return result.returncode, output.read_text()

    def runners(self, output):
        return dict(re.findall(r'"platform":"([^"]+)","runner":"([^"]+)"', output))

    def test_the_default_image_keeps_every_mapping(self):
        code, output = self.plan("macos-15")
        self.assertEqual(code, 0)
        self.assertEqual(self.runners(output), EXPECTED)

    def test_macos_26_changes_only_macos_arm64(self):
        code, output = self.plan("macos-26")
        self.assertEqual(code, 0)
        self.assertEqual(self.runners(output), dict(EXPECTED, **{"macos-arm64": "macos-26"}))

    def test_other_images_are_refused(self):
        for runner in ["", "macos-14", "macos-27", "macos-latest", "macos-15-xlarge", "macos-15 x", "macos-15\n"]:
            with self.subTest(runner=runner):
                code, output = self.plan(runner)
                self.assertNotEqual(code, 0)
                self.assertEqual(output, "")


class Inputs(unittest.TestCase):
    def test_the_input_offers_two_images_and_defaults_to_macos_15(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        block = re.search(r"      macos_arm64_runner:\n((?:        .*\n)+)", text).group(1)
        self.assertIn("type: choice\n", block)
        self.assertIn("options: [macos-15, macos-26]\n", block)
        self.assertIn("default: macos-15\n", block)
        self.assertEqual(text.count("inputs.macos_arm64_runner || 'macos-15'"), 2)


if __name__ == "__main__":
    unittest.main()
