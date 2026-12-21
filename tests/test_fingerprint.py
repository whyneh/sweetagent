import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fingerprint.py"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, path, data=b""):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def cli(self, stage, *options, code=0):
        args = [sys.executable, "-B", str(SCRIPT), stage, "--root", str(self.root),
                "--task", "demo"]
        if stage != "baseline":
            args += ["--contract", "V1", "--base", self.base]
            if stage != "check":
                args += ["--round", "1"]
        result = subprocess.run(args + list(options), capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        if code == 2:
            self.assertIn(b"UNVERIFIED", result.stderr)
            return
        summary = json.loads(result.stdout)
        if stage == "F1":
            self.assertNotIn("entries", summary)
            self.changes = summary["changes"]
        if stage == "check":
            self.assertEqual(summary["matches"], code == 0)
            return summary
        manifest = json.loads((self.root / summary["path"]).read_text(encoding="utf-8"))
        self.assertEqual(summary["overall"], manifest["overall"])
        if "--verify-round" in options:
            self.assertEqual(summary["round_verified"], code == 0)
            if code == 0:
                self.assertEqual(summary["f2_original_checked"], manifest["f2_original_checked"])
        if stage == "baseline":
            self.base_file = self.root / summary["path"]
            self.base = sha(self.base_file.read_bytes())
            self.assertEqual(summary["base"], self.base)
        else:
            self.assertEqual(summary["base"], self.base)
        return manifest

    def test_byte_format_and_full_cycle(self):
        self.put("src/中 文", b"\x00\xff")
        self.put("src/.hidden")
        old = self.put("src/old", b"old")
        self.put("other")
        self.put("src/cache/skip")
        keep = self.put("src/cache/keep", b"\r\n")
        baseline = self.cli("baseline", "--include", "src", "--include", "src/old",
                            "--exclude", "src/cache", "--deliverable", "src/cache/keep")
        # Reference values independently calculated with Node.js crypto.
        self.assertEqual(baseline["overall"],
                         "7561c336a42372ed74ebf5a457df0b1f0c9763972d4aead9aa1d70757670bfef")
        old.rename(self.root / "src/new")
        keep.write_bytes(b"\n")
        rows = [
            ["U", "src/.hidden", sha(b""), sha(b"")],
            ["M", "src/cache/keep", sha(b"\r\n"), sha(b"\n")],
            ["A", "src/new", "-", sha(b"old")],
            ["D", "src/old", sha(b"old"), "-"],
            ["U", "src/中 文", sha(b"\x00\xff"), sha(b"\x00\xff")],
        ]
        expected = "fc510058653b0b333d5e38ad8b8f769e1862103f38a5b5c495074ed7f1610c17"
        for stage in ("F1", "F2", "F3", "F4"):
            opts = [] if stage == "F1" else ["--expect", expected]
            manifest = self.cli(stage, *opts)
            self.assertEqual(manifest["entries"], rows)
            self.assertEqual(manifest["overall"], expected)
            self.assertEqual(manifest["stage"], stage)
            self.assertIn("review-R1" if stage in ("F2", "F3") else "commander-R1",
                          manifest["path"])

        self.assertEqual(self.changes, [row[:2] for row in rows if row[0] != "U"])

    def review(self, *baseline_options):
        self.put("src/file", b"old")
        self.cli("baseline", *baseline_options)
        self.put("src/file", b"new")
        first = self.cli("F1")
        common = ("--expect", first["overall"])
        second = self.cli("F2", *common)
        third = self.cli("F3", *common)
        return (first, second, third), (*common, "--verify-round")

    def test_f4_verifies_saved_round_and_reports_external_original_requirement(self):
        _, opts = self.review()
        verified = self.cli("F4", *opts)
        self.assertTrue(verified["round_verified"])
        self.assertFalse(verified["f2_original_checked"])

    def test_f4_rejects_missing_mismatched_or_corrupted_evidence(self):
        (first, second, third), opts = self.review("--preserve", "src/file")
        for original, key, bad in [
            (first, "stage", "F2"), (first, "contract", "V2"), (first, "round", 2),
            (first, "base", "0" * 64), (first, "scope", {}), (second, "matches", False),
            (second, "original_checked", "true"), (second, "overall", "0" * 64),
            (third, "time", "2000-01-01T00:00:00+00:00"), (third, "path", "elsewhere"),
            (third, "entries", []), (third, "counts", {}),
        ]:
            with self.subTest(stage=original["stage"], key=key):
                path = self.root / original["path"]
                path.write_text(json.dumps({**original, key: bad}), encoding="utf-8")
                self.cli("F4", *opts, code=2)
                path.write_text(json.dumps(original), encoding="utf-8")
        self.cli("F4", *opts, "--round", "2", code=2)
        self.cli("F1", "--round", "2", "--verify-round", code=2)
        result = self.cli("F4", *opts)
        self.assertTrue(result["f2_original_checked"])
        self.assertTrue(result["round_verified"])

    def test_f4_live_mismatch_preserves_evidence_without_verifying_round(self):
        _, opts = self.review()
        self.put("unexpected")
        result = self.cli("F4", *opts, code=1)
        self.assertFalse(result["round_verified"])
        self.assertEqual(result["counts"], {"M": 1, "A": 1})

    def test_process_records_excluded_and_new_files_detected(self):
        self.put(".sweetagent/INDEX.md")
        self.put(".sweetagent/tasks/other/reports/w.md")
        baseline = self.cli("baseline")["overall"]
        self.assertEqual(baseline, sha(b""))
        frozen = self.cli("F1")["overall"]
        self.assertEqual(frozen, baseline)
        self.put(".unreported")
        actual = self.cli("F2", "--expect", frozen, code=1)
        self.assertEqual(actual["entries"], [["A", ".unreported", "-", sha(b"")]])

    def test_missing_paths_and_delivery_inside_exclusion(self):
        self.cli("baseline", "--include", "future", "--deliverable",
                 ".sweetagent/tasks/other/result")
        self.put("future/nested/file")
        self.put(".sweetagent/tasks/other/result")
        self.assertEqual(len(self.cli("F1")["entries"]), 2)

    def test_history_is_not_overwritten(self):
        self.cli("baseline")
        original = self.base_file.read_bytes()
        self.put("new")
        self.cli("baseline", code=2)
        self.assertEqual(self.base_file.read_bytes(), original)
        first = self.cli("F1")
        self.put("another")
        self.cli("F1", code=2)
        self.assertEqual(json.loads((self.root / first["path"]).read_bytes()), first)
        second = self.cli("F1", "--round", "2")
        self.assertNotEqual(first["overall"], second["overall"])
        self.assertIn("commander-R2", second["path"])

    def test_baseline_is_checked(self):
        self.put("file")
        manifest = self.cli("baseline")
        manifest["entries"].clear()
        self.base_file.write_text(json.dumps(manifest), encoding="utf-8")
        self.base = sha(self.base_file.read_bytes())
        self.cli("F1", code=2)

    def test_scope_change_cannot_hide_added_file(self):
        manifest = self.cli("baseline")
        self.put("new")
        manifest["scope"]["exclude"].append("new")
        self.base_file.write_text(json.dumps(manifest), encoding="utf-8")
        self.cli("F1", code=2)

    def test_reviewer_can_check_original_without_writing_to_it(self):
        with tempfile.TemporaryDirectory() as snapshot:
            original = Path(snapshot) / "file"
            self.put("file", b"before")
            self.cli("baseline")
            self.put("file", b"after")
            frozen = self.cli("F1")["overall"]
            opts = ("--expect", frozen, "--original", snapshot)
            self.cli("F2", *opts, code=2)
            original.write_bytes(b"before")
            self.assertTrue(self.cli("F2", *opts)["matches"])
            self.assertEqual(list(Path(snapshot).iterdir()), [original])
            self.assertEqual(original.read_bytes(), b"before")

    def test_versioned_baseline_from_original_and_reuse(self):
        source = self.put("src/app", b"old")
        self.put("tests/a", b"old test")
        with tempfile.TemporaryDirectory() as snapshot:
            shutil.copytree(self.root, snapshot, dirs_exist_ok=True)
            first = self.cli("baseline", "--contract", "V1", "--include", "src")
            path, pin = self.base_file, self.base
            self.assertIn("commander-baseline-V1", first["path"])
            source.write_bytes(b"changed")
            self.put("tests/a", b"new test")
            self.cli("F1", "--contract", "V2", code=2)
            self.cli("baseline", "--contract", "V2", code=2)
            expand = ["--contract", "V2", "--baseline-version", "V1", "--base", pin,
                      "--include", "src", "--include", "tests"]
            self.cli("baseline", *expand, code=2)
            self.cli("baseline", *expand, "--original", str(self.root), code=2)
            before = Path(snapshot) / "src/app"
            before.write_bytes(b"changed")
            self.cli("baseline", *expand, "--original", snapshot, code=2)
            before.write_bytes(b"old")
            second = self.cli("baseline", *expand, "--original", snapshot)
            self.assertIn("commander-baseline-V2", second["path"])
            self.assertEqual(sha(path.read_bytes()), pin)
            self.assertEqual(second["counts"], {"U": 2})
            v2 = ["--contract", "V2"]
            frozen = self.cli("F1", *v2)
            self.assertEqual(frozen["counts"], {"M": 2})
            for stage in ("F2", "F3", "F4"):
                opts = ["--original", snapshot] if stage == "F2" else []
                row = self.cli(stage, *v2, "--expect", frozen["overall"], *opts)
                self.assertEqual(row["baseline_version"], "V2")
            reused = self.cli("F1", "--contract", "V3", "--baseline-version", "V2",
                              "--round", "2")
            self.assertEqual(reused["overall"], frozen["overall"])

    def test_check_before_dispatch_detects_user_edits_without_writing(self):
        file = self.put("a", b"before")
        self.cli("baseline")
        self.cli("check")
        file.write_bytes(b"during approval")
        changed = self.cli("check", code=1)
        self.assertEqual(changed["counts"], {"M": 1})
        self.put("also new")
        self.cli("check", "--expect", changed["overall"], code=1)
        self.assertEqual(list(self.root.rglob("*.json")), [self.base_file])
        self.cli("baseline", "--contract", "V2", "--redraft", "--base", self.base,
                 "--baseline-version", "V1")
        self.cli("check", "--contract", "V2")
        self.cli("F1", "--contract", "V2")
        self.cli("baseline", "--contract", "V3", "--redraft", "--base", self.base,
                 "--baseline-version", "V2", code=2)

    def test_start_protects_against_redrafting_before_first_freeze(self):
        file = self.put("a", b"initial")
        self.cli("baseline", "--preserve", "a")
        file.write_bytes(b"while waiting")
        self.cli("check", "--start", code=1)
        file.write_bytes(b"initial")
        self.cli("check", "--start")
        file.write_bytes(b"developer edit")
        self.cli("baseline", "--contract", "V2", "--redraft", "--base", self.base,
                 "--baseline-version", "V1", code=2)
        self.assertEqual(self.cli("F1")["counts"], {"M": 1})

    def test_revision_does_not_assume_incomplete_snapshot_means_new_file(self):
        self.put("a", b"old")
        self.cli("baseline", "--include", "a")
        with tempfile.TemporaryDirectory() as snapshot:
            (Path(snapshot) / "a").write_bytes(b"old")
            self.put("new")
            opts = ["--contract", "V2", "--baseline-version", "V1", "--base", self.base,
                    "--original", snapshot]
            self.cli("baseline", *opts, code=2)
            self.cli("baseline", *opts, "--absent", "a", code=2)
            updated = self.cli("baseline", *opts, "--absent", "new")
            self.assertEqual(updated["confirmed_absent"], ["new"])
            self.assertEqual(self.cli("F1", "--contract", "V2")["counts"], {"A": 1, "U": 1})

    def test_reports_also_block_redraft(self):
        self.cli("baseline")
        self.put(".sweetagent/tasks/demo/reports/A-R1.md")
        self.cli("baseline", "--contract", "V2", "--redraft", "--base", self.base,
                 "--baseline-version", "V1", code=2)

    def test_preserve_only_named_files_and_detect_damaged_original(self):
        dirty = self.put("src/未提交", b"local\r\n")
        self.put("untracked", b"new")
        self.put(".env", b"do not archive")
        self.cli("baseline", "--preserve", ".env", code=2)
        self.cli("baseline", "--preserve", "src", code=2)
        self.cli("baseline", "--preserve", "../unknown", code=2)
        baseline = self.cli("baseline", "--include", "src", "--include", "untracked",
                            "--preserve", "src/未提交", "--preserve", "untracked")
        stored = list((self.base_file.parent / "originals").glob("*.bin"))
        self.assertEqual({f.read_bytes() for f in stored}, {b"new", b"local\r\n"})
        self.assertEqual(len(baseline["preserved"]), 2)
        self.assertTrue(self.cli("check")["original_checked"])
        dirty.write_bytes(b"after")
        frozen = self.cli("F1")["overall"]
        checked = self.cli("F2", "--expect", frozen)
        self.assertTrue(checked["original_checked"])
        stored[0].write_bytes(b"broken")
        self.cli("F2", "--round", "2", "--expect", frozen, code=2)

    @unittest.skipUnless(shutil.which("git"), "requires an existing Git installation")
    def test_git_originals_plus_local_copies(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), *args])

        git("init", "-q")
        git("config", "core.autocrlf", "false")
        self.put("clean.txt", b"from commit")
        dirty = self.put("dirty", b"old")
        git("add", "--", "clean.txt", "dirty")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "sample")
        commit = git("rev-parse", "HEAD").decode().strip()
        dirty.write_bytes(b"user version")
        self.put("untracked", b"not in git")
        self.cli("baseline", "--git-head", code=2)
        self.cli("baseline", "--git-head", "--preserve", "dirty", code=2)
        baseline = self.cli("baseline", "--git-head", "--preserve", "dirty",
                            "--preserve", "untracked")
        self.assertEqual(baseline["git_commit"], commit)
        copies = list((self.base_file.parent / "originals").glob("*.bin"))
        self.assertEqual(len(copies), 2)
        for copy in copies:
            git("check-ignore", "--quiet", "--", str(copy.relative_to(self.root)))
        self.cli("check")
        self.put("clean.txt", b"work")
        dirty.write_bytes(b"work")
        self.put("untracked", b"work")
        frozen = self.cli("F1")["overall"]
        self.assertTrue(self.cli("F2", "--expect", frozen)["original_checked"])

    def test_preserve_rejects_private_key_in_ordinary_file(self):
        self.put("sample.txt", b"-----BEGIN PRIVATE KEY-----\nexample\n")
        self.cli("baseline", "--preserve", "sample.txt", code=2)
        self.assertFalse(list(self.root.rglob("*.bin")))

    def test_pre_version_manifest_keeps_its_git_scope(self):
        self.put(".git/index", b"existing")
        self.put("user", b"before")
        doc = self.cli("baseline", "--deliverable", ".git")
        doc["scope"]["deliverable"] = []
        del doc["baseline_version"]
        legacy = self.base_file.parent.parent / "commander-baseline/baseline.json"
        legacy.parent.mkdir()
        legacy.write_text(json.dumps(doc), encoding="utf-8")
        self.base = sha(legacy.read_bytes())
        self.assertEqual(self.cli("F1", "--baseline-version", "legacy")["counts"], {"U": 2})

    def test_unsafe_paths(self):
        for args in [("--include", "../outside"), ("--exclude", "/tmp"),
                     ("--deliverable", "C:/data"), ("--task", "../other"),
                     ("--include", "src/*"), ("--exclude", "a?"),
                     ("--contract", "../V2"), ("--contract", "C:/V1")]:
            with self.subTest(args=args):
                self.cli("baseline", *args, code=2)

    def test_link_in_selected_path_or_output(self):
        target = self.root / "real"
        target.mkdir()

        def link(path):
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(target), str(path))
            else:
                path.symlink_to(target, target_is_directory=True)

        output = self.root / ".sweetagent"
        try:
            link(output)
        except PermissionError as exc:
            self.skipTest(f"cannot create a test link here: {exc}")
        self.cli("baseline", "--include", "real", code=2)
        self.assertFalse(list(target.iterdir()))
        if sys.platform == "win32":
            output.rmdir()
        else:
            output.unlink()
        link(self.root / "link")
        self.cli("baseline", "--include", "link/file", code=2)


if __name__ == "__main__":
    unittest.main()
