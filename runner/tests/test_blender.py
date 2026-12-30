"""The `blender` command of the agent image: which arguments it takes. bpy itself is only in the image."""

import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).parents[1] / "container" / "blender.py"
spec = importlib.util.spec_from_file_location("cq_blender", PATH)
assert spec and spec.loader
blender = importlib.util.module_from_spec(spec)
spec.loader.exec_module(blender)


class Arguments(unittest.TestCase):
    def test_script(self) -> None:
        argv = ["-b", "--factory-startup", "--python", "a.py", "--", "--python", "out"]
        self.assertEqual(blender.script_of(argv), "a.py")
        self.assertEqual(blender.script_of(["--background", "-P", "b.py"]), "b.py")

    def test_version(self) -> None:
        self.assertIsNone(blender.script_of(["--version"]))

    def test_others_are_refused(self) -> None:
        for argv in ([], ["-b"], ["scene.blend"], ["-b", "--python"], ["-b", "-P", "a.py", "-f", "1"]):
            with self.subTest(argv), self.assertRaises(SystemExit) as e:
                blender.script_of(argv)
            self.assertIn("usage:", str(e.exception))


if __name__ == "__main__":
    unittest.main()
