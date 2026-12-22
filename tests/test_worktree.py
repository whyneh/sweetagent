import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "worktree.py"


@unittest.skipUnless(shutil.which("git"), "requires Git")
class WorktreeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "my project"
        self.root.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git(self.root, "init", "-qb", "main")
        self.git(self.root, "config", "user.name", "Test")
        self.git(self.root, "config", "user.email", "test@example.invalid")
        self.git(self.root, "config", "core.autocrlf", "false")
        self.put(self.root, "feature", "before")
        self.put(self.root, "other", "original")
        self.put(self.root, ".gitignore", "*.cache\n")
        self.base = self.save("feature", "other", ".gitignore")
        self.work = self.root.parent / "my project-sweetagent-demo"

    def git(self, root, *args):
        return subprocess.check_output(["git", "-C", str(root), *args], env=self.env).decode().strip()

    def put(self, root, name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return path

    def save(self, *paths):
        self.git(self.root, "add", "--", *paths)
        self.git(self.root, "commit", "-qm", "fixture")
        return self.git(self.root, "rev-parse", "HEAD")

    def cli(self, action, *extra, blocked=False):
        cmd = [sys.executable, "-B", str(SCRIPT), action, "--root", str(self.root), "--task", "demo"]
        if action == "inspect":
            cmd.extend(["--target", "refs/heads/main", "--base", self.base])
        result = subprocess.run([*cmd, *extra], capture_output=True, env=self.env)
        self.assertEqual(result.returncode, int(blocked), (cmd, result.stdout, result.stderr))
        data = json.loads(result.stdout)
        self.assertEqual(data["status"] == "BLOCKED", blocked, data)
        return data

    def start(self, *extra):
        data = self.cli("start", *extra)
        self.assertEqual(data["status"], "STARTED")
        self.assertEqual(data["target"], "refs/heads/main")
        self.assertEqual(data["base"], self.base)
        self.assertEqual(Path(data["worktree"]).resolve(), self.work.resolve())
        self.assertEqual(self.git(self.work, "branch", "--show-current"), "sweetagent/demo")
        self.assertFalse((self.root / ".sweetagent").exists())

    def test_lite_external_tree_no_records_no_commit_no_merge(self):
        other = self.put(self.root, "other", "staged")
        self.git(self.root, "add", "other")
        self.put(self.root, "personal", "untracked")
        self.start()
        self.assertFalse((self.work / ".sweetagent").exists())
        self.assertEqual((self.work / "other").read_text(), "original")
        self.assertFalse((self.work / "personal").exists())
        self.put(self.work, "feature", "implementation")
        self.put(self.work, "new file", "test")
        other.write_text("edited during review")
        before = self.git(self.root, "status", "--porcelain", "-uall")
        data = self.cli("inspect")
        self.assertEqual(data["status"], "NO_PATH_OVERLAP")
        self.assertEqual(data["paths"], ["feature", "new file"])
        self.assertEqual(self.git(self.root, "status", "--porcelain", "-uall"), before)
        self.assertEqual(self.git(self.root, "show", ":other"), "staged")
        self.assertEqual(other.read_text(), "edited during review")
        self.assertEqual((self.root / "feature").read_text(), "before")
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.work, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.work, "diff", "--cached"), "")
        self.assertEqual((self.work / "feature").read_text(), "implementation")
        self.assertEqual(self.git(self.root, "stash", "list"), "")

    def test_full_preserves_tracked_project_rules(self):
        rules = ".sweetagent/agents.md"
        self.put(self.root, rules, "no new dependencies")
        self.base = self.save(rules)
        self.cli("start", "--full")
        self.assertEqual((self.work / rules).read_text(), "no new dependencies")
        self.assertEqual(self.git(self.work, "status", "--porcelain", "-uall"), "")

    def test_rules_do_not_allow_other_tracked_records(self):
        self.put(self.root, ".sweetagent/agents.md", "rules")
        self.put(self.root, ".sweetagent/contract.md", "reserved")
        self.save(".sweetagent")
        self.cli("start", blocked=True)
        self.assertFalse(self.work.exists())

    def test_full_records_only_inside_ignored_task_directory(self):
        self.start("--full")
        self.put(self.work, ".sweetagent/contract.md", "process")
        self.put(self.work, ".sweetagent/tmp/run.log", "process")
        self.assertEqual(self.git(self.root, "status", "--porcelain", "-uall"), "")
        self.assertEqual(self.git(self.work, "status", "--porcelain", "-uall"), "")
        self.assertEqual(self.cli("inspect")["status"], "NO_CHANGES")
        self.assertEqual(self.git(self.root, "show", "HEAD:.gitignore"), "*.cache")
        self.assertEqual((self.root / ".gitignore").read_text(), "*.cache\n")

    def test_same_path_edits_are_advisory_and_preserved(self):
        self.start()
        self.put(self.work, "feature", "task")
        local = self.put(self.root, "feature", "mine")
        for staged in (False, True):
            if staged:
                self.git(self.root, "add", "feature")
                local.write_text("before")  # original bytes, but the index is different
            data = self.cli("inspect")
            self.assertEqual(data["status"], "REVIEW")
            self.assertEqual(data["local_overlap"], ["feature"])
            self.assertEqual(local.read_text(), "before" if staged else "mine")
            self.assertEqual((self.work / "feature").read_text(), "task")
            self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.base)

    def test_new_files_and_ignored_or_untracked_obstructions(self):
        self.start()
        names = ["new file", "中 文", "[pattern]", "missing/sub", "tree"]
        for name in names:
            self.put(self.work, name, "task")
        for name in names[:3] + ["missing", "tree/x"]:
            self.put(self.root, name, "user")
        self.put(self.root, ".gitignore", "new file\n")
        result = self.cli("inspect")
        self.assertEqual(set(result["local_overlap"]), set(names))
        self.assertEqual((self.root / "new file").read_text(), "user")

    def test_multiple_batches_detect_ignored_file_and_directory_collisions(self):
        self.start("--full")
        names = [f"group/item-{n:03}" for n in range(300)]
        for name in names:
            self.put(self.work, name, "task")
        self.put(self.root, names[0] + "/user.cache", "ignored directory contents")
        self.put(self.root, names[-1], "ignored file")
        self.put(self.root, ".gitignore", "*.cache\n" + names[-1] + "\n")
        self.put(self.root, "unrelated/note", "personal")
        result = self.cli("inspect")
        self.assertEqual(result["paths"], names)
        self.assertEqual(result["local_overlap"], [names[0], names[-1]])
        self.assertEqual(result["status"], "REVIEW")

    def test_unstaged_rename_and_hidden_index_flags(self):
        self.start()
        old = self.work / "feature"
        new = self.work / " new name"
        self.assertEqual(old.resolve(), self.work.resolve() / "feature")
        self.assertEqual(new.resolve(), self.work.resolve() / " new name")
        old.rename(new)
        self.git(self.root, "update-index", "--assume-unchanged", "feature")
        self.put(self.root, "feature", "local edit")
        result = self.cli("inspect")
        self.assertEqual(result["paths"], [" new name", "feature"])
        self.assertEqual(result["local_overlap"], ["feature"])
        self.assertEqual(self.git(self.work, "diff", "--cached"), "")

    def test_unresolved_index_warns_in_original_and_blocks_in_task(self):
        self.git(self.root, "switch", "-qc", "other-version")
        self.put(self.root, "other", "alternative")
        self.save("other")
        self.git(self.root, "switch", "-q", "main")
        self.put(self.root, "other", "main version")
        self.base = self.save("other")
        self.start()
        self.put(self.work, "new", "task")

        def conflict(directory):
            # Create a real unmerged index in this disposable fixture only.
            result = subprocess.run(["git", "-C", str(directory), "merge", "--no-edit", "other-version"],
                                    capture_output=True, env=self.env)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertTrue(self.git(directory, "ls-files", "--unmerged"))

        conflict(self.root)
        before = self.git(self.root, "ls-files", "--unmerged")
        data = self.cli("inspect")
        self.assertEqual(data["status"], "REVIEW")
        self.assertIn("unresolved entries in original worktree", data["cautions"])
        self.assertEqual(self.git(self.root, "ls-files", "--unmerged"), before)
        conflict(self.work)
        self.assertEqual(self.cli("inspect", blocked=True)["reason"],
                         "unresolved entries in task worktree")

    def test_new_target_commits_not_integrated_even_without_conflicts(self):
        self.start()
        self.put(self.work, "feature", "task")
        self.put(self.root, "other", "new commit")
        self.save("other")
        self.assertEqual(self.cli("inspect")["status"], "NO_PATH_OVERLAP")
        self.put(self.root, "feature", "my edit")
        tip = self.save("feature")
        result = self.cli("inspect")
        self.assertEqual(result["status"], "REVIEW")
        self.assertEqual(result["committed_overlap"], ["feature"])
        self.assertEqual(result["target_tip"], tip)
        self.assertEqual(self.git(self.work, "rev-parse", "HEAD"), self.base)
        self.assertFalse((self.root / ".git/MERGE_HEAD").exists())

    def test_wrong_branch_does_not_get_a_merge_recommendation(self):
        self.start()
        self.put(self.work, "feature", "new work")
        self.git(self.root, "switch", "-qc", "different")
        data = self.cli("inspect")
        self.assertEqual(data["status"], "REVIEW")
        self.assertTrue(data["cautions"])
        self.assertEqual(self.git(self.root, "branch", "--show-current"), "different")
        self.git(self.work, "add", "feature")
        self.cli("inspect", blocked=True)
        self.assertEqual(self.git(self.work, "show", ":feature"), "new work")

    def test_refuse_reuse_unsafe_paths_or_wrong_commit(self):
        self.cli("start", "--task", "../unsafe", blocked=True)
        self.cli("start", "--parent", str(self.root), blocked=True)
        self.cli("start", "--base", "0" * 40, blocked=True)
        self.start()
        self.cli("start", blocked=True)
        self.cli("inspect", "--base", "0" * 40, blocked=True)

    def test_unknown_target_allows_development_but_never_recommends_merge(self):
        # With both conventional names present there is no unique default.
        self.git(self.root, "branch", "master")
        self.assertIsNone(self.cli("start")["target"])
        self.put(self.work, "file", "new")
        data = self.cli("inspect", "--target", "")
        self.assertEqual(data["status"], "REVIEW")
        self.assertIsNone(data["target_tip"])
        self.assertTrue(data["cautions"])

    def test_external_parent_and_unmerged_feature_history(self):
        parent = self.root.parent / "isolated work"
        parent.mkdir()
        self.git(self.root, "switch", "-qc", "feature-branch")
        self.put(self.root, "extra", "not on main")
        self.base = self.save("extra")
        start = self.cli("start", "--parent", str(parent), "--full")
        work = Path(start["worktree"])
        self.assertEqual(work.parent, parent.resolve())
        self.put(work, "new", "task change")
        self.git(self.root, "switch", "-q", "main")
        result = self.cli("inspect", "--parent", str(parent))
        self.assertEqual(result["status"], "REVIEW")
        self.assertTrue(any("ancestor" in reason for reason in result["cautions"]))
        self.assertFalse((self.root / "extra").exists())
        self.assertFalse((self.root / ".sweetagent").exists())

    def test_task_directory_cannot_escape_through_link(self):
        try:
            self.work.symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.cli("start", "--full", blocked=True)
        self.assertFalse((self.root / ".sweetagent").exists())


if __name__ == "__main__":
    unittest.main()
