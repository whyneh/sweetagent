import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fingerprint.py"
spec = importlib.util.spec_from_file_location("fingerprint", SCRIPT)
fp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fp)


class FingerprintIOTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"data")
        return path

    def scan(self, include=(".",), exclude=(), deliverable=()):
        scope = dict(include=include, exclude=exclude, deliverable=deliverable)
        return fp.scan(self.root, scope, Path(".sweetagent/tasks/demo/evidence"))

    def test_only_root_git_directory_is_excluded(self):
        self.put(".git/HEAD")
        self.put(".git/objects/blob")
        self.put("nested/.git/HEAD")
        self.put(".gitignore")
        normal = {"nested/.git/HEAD", ".gitignore"}
        self.assertEqual(set(self.scan()), normal)
        self.assertEqual(set(self.scan(deliverable=[".git/HEAD"])), normal | {".git/HEAD"})
        self.assertEqual(set(self.scan(deliverable=[".git"])),
                         normal | {".git/HEAD", ".git/objects/blob"})

    def test_worktree_git_file_is_excluded_unless_delivered(self):
        self.put(".git")
        self.assertEqual(self.scan(), {})
        self.assertEqual(set(self.scan(deliverable=[".git"])), {".git"})
        with self.assertRaises(ValueError):
            self.scan(deliverable=[".git/HEAD"])

    def test_regular_file_cannot_block_a_deliverable(self):
        self.put("src/cache")
        for exclude in ([], ["src/cache"]):
            with self.subTest(exclude=exclude), self.assertRaises(ValueError):
                self.scan(include=["src"], exclude=exclude, deliverable=["src/cache/keep"])

    def test_missing_directory_and_future_delivery_are_allowed(self):
        options = dict(include=["src"], exclude=["src/cache"],
                       deliverable=["src/cache/keep"])
        self.assertEqual(self.scan(**options), {})
        self.put("src/cache/other")
        self.assertEqual(self.scan(**options), {})
        self.put("src/cache/keep")
        self.assertEqual(set(self.scan(**options)), {"src/cache/keep"})

    @unittest.skipUnless(os.name == "nt", "Windows short names")
    def test_short_name_alias_of_existing_parent(self):
        import ctypes

        parent = self.put("long_directory_name/file").parent
        buf = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(parent), buf, len(buf))
        if not length or Path(buf.value).name == parent.name:
            self.skipTest("8.3 short names unavailable")
        alias = Path(buf.value).name
        for options in [dict(include=[alias + "/file"]),
                        dict(exclude=[alias]),
                        dict(exclude=["long_directory_name"], deliverable=[alias + "/file"]),
                        dict(deliverable=[alias + "/future"])]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.scan(**options)

    @unittest.skipUnless(os.name == "nt", "Windows short names")
    def test_short_name_cannot_reuse_another_task_partition(self):
        import ctypes
        import subprocess
        import sys

        folder = self.root / ".sweetagent/tasks/long_task_identifier"
        folder.mkdir(parents=True)
        buf = ctypes.create_unicode_buffer(32768)
        if not ctypes.windll.kernel32.GetShortPathNameW(str(folder), buf, len(buf)):
            self.skipTest("8.3 short names unavailable")
        alias = Path(buf.value).name
        if alias == folder.name:
            self.skipTest("8.3 short names unavailable")
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "baseline",
                                 "--task", alias, "--root", str(self.root)], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(list(folder.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive lookup")
    def test_windows_case_alias_cannot_hide_excluded_delivery(self):
        self.put("src/ΟΣ")
        if not (self.root / "src/οσ").exists():
            self.skipTest("case-sensitive filesystem")
        # Greek final sigma can make Python path equality disagree with Windows.
        try:
            files = self.scan(exclude=["src"], deliverable=["src/οσ"])
        except ValueError:
            return
        self.assertEqual(set(files), {"src/ΟΣ"})

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive lookup")
    def test_pathlib_match_must_identify_the_requested_file(self):
        expected = self.put("src/οσ")
        other = self.put("src/ος")
        alias = self.root / "src/ΟΣ"
        if expected.samefile(other) or not alias.exists() or not alias.samefile(expected):
            self.skipTest("filesystem lacks separate sigma and final-sigma names")
        for paths in [["src/ΟΣ"], ["src/ος", "src/ΟΣ"]]:
            with self.subTest(deliverable=paths):
                try:
                    files = self.scan(exclude=["src"], deliverable=paths)
                except ValueError:
                    continue
                self.assertIn("src/οσ", files)

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive lookup")
    def test_unambiguous_case_match_preserves_real_names(self):
        self.put("Src/File")
        if not (self.root / "src/file").exists():
            self.skipTest("case-sensitive filesystem")
        files = self.scan(exclude=["src"], deliverable=["src/file"])
        self.assertEqual(set(files), {"Src/File"})

    def test_publish_never_overwrites_prior_evidence(self):
        path = self.put("evidence.json")
        with self.assertRaises(FileExistsError):
            fp.publish(path, b"replacement")
        self.assertEqual(path.read_bytes(), b"data")
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_interrupted_write_leaves_no_evidence_and_can_retry(self):
        path = self.root / "evidence.json"
        data = b"complete evidence"
        temp = tempfile.NamedTemporaryFile(dir=self.root, delete=False)
        self.addCleanup(temp.close)
        write = temp.write

        def interrupted(payload):
            write(payload[:4])
            temp.flush()
            self.assertFalse(path.exists())
            raise OSError("simulated interruption")

        with patch.object(tempfile, "NamedTemporaryFile", return_value=temp), \
                patch.object(temp, "write", interrupted), self.assertRaisesRegex(OSError, "simulated"):
            fp.publish(path, data)
        self.assertEqual(list(self.root.iterdir()), [])
        fp.publish(path, data)
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(path.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
