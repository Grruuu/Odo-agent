import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import tempfile
import unittest

from odo import codexreply


class FoldOldTodo(unittest.TestCase):
    def test_folds_into_notes_and_removes(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "codex"))
            with open(os.path.join(root, "codex/notes.md"), "w", encoding="utf-8") as f:
                f.write("# 随手记\n")
            with open(os.path.join(root, "codex/在办.md"), "w", encoding="utf-8") as f:
                f.write("## 某件事（在办 #9）\n12-01 再看\n")
            self.assertTrue(codexreply.fold_old_todo(root))
            self.assertFalse(os.path.exists(os.path.join(root, "codex/在办.md")))
            text = open(os.path.join(root, "codex/notes.md"), encoding="utf-8").read()
            self.assertIn("# 随手记", text)
            self.assertIn("在办 #9", text)

    def test_nothing_to_fold(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(codexreply.fold_old_todo(root))

    def test_prompt_no_longer_points_to_old_file(self):
        src = open(codexreply.__file__, encoding="utf-8").read()
        self.assertNotIn("记进 codex/在办.md", src)
        self.assertNotIn("codex/在办.md", codexreply.NOTES)


if __name__ == "__main__":
    unittest.main()
