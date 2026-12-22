"""Isolate a SweetAgent task and report path overlap without staging or merging."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


class Blocked(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Blocked(message)


def git(root, *args, allowed=(0,)):
    proc = subprocess.run(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(root), *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1"),
    )
    if proc.returncode not in allowed:
        raise Blocked(f"git {args[0]}: {proc.stderr.decode(errors='replace').strip() or 'failed'}")
    return proc


def text(root, *args):
    return os.fsdecode(git(root, *args).stdout).rstrip("\n")


def paths(root, *args):
    return {os.fsdecode(name) for name in git(root, *args).stdout.split(b"\0") if name}


def repo(root):
    require(Path(text(root, "rev-parse", "--show-toplevel")).samefile(root),
            "expected the root of a Git worktree")
    return Path(text(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def branch(root):
    ref = git(root, "symbolic-ref", "--quiet", "HEAD", allowed=(0, 1))
    return os.fsdecode(ref.stdout).rstrip("\n") or None


def commit(root, ref):
    return text(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")


def target_ref(root, selected):
    if selected:
        ref = selected if selected.startswith("refs/heads/") else "refs/heads/" + selected
        git(root, "check-ref-format", ref)
        return ref
    remote = git(root, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", allowed=(0, 1))
    default = os.fsdecode(remote.stdout).strip()
    if default.startswith("refs/remotes/origin/"):
        return "refs/heads/" + default[len("refs/remotes/origin/"):]
    candidates = [ref for ref in ("refs/heads/main", "refs/heads/master")
                  if git(root, "show-ref", "--verify", "--quiet", ref, allowed=(0, 1)).returncode == 0]
    return candidates[0] if len(candidates) == 1 else None


def tracked_changes(root, *revisions):
    return paths(root, "diff", "--name-only", "--no-renames", "--no-ext-diff", "-z",
                 "--ignore-submodules=none", *revisions, "--")


def task_changes(work):
    # One read-only status covers staged, unmerged, modified and new files.
    rows = paths(work, "status", "--porcelain=v1", "-z", "--no-renames",
                 "--untracked-files=all", "--ignore-submodules=none")
    changed = set()
    for row in rows:
        require(row[:2] not in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"},
                "unresolved entries in task worktree")
        require(row.startswith((" ", "?? ")), "unexpected staged changes in task worktree")
        changed.add(row[3:])
    return changed


def local_changes(root, incoming):
    if not incoming:
        return set()
    # Include both index and worktree edits, even when their net diff is empty.
    # Staged ancestors can be missing on disk, so retain the index-wide check.
    local = tracked_changes(root, "--cached") | tracked_changes(root)
    # Inspect only incoming paths for untracked/ignored files and special flags.
    # Do not enumerate unrelated untracked directories in the user's checkout.
    batch_size = 64 if os.name == "nt" else 256  # Windows has a shorter command line limit.
    for offset in range(0, len(incoming), batch_size):
        group = incoming[offset:offset + batch_size]
        for row in paths(root, "ls-files", "-v", "-z", "--cached", "--others", "--", *group):
            if row[0] != "H":
                local.add(row[2:])
    checked = set()
    for name in incoming:
        for parent in reversed(PurePosixPath(name).parents):
            if parent in checked:
                continue
            path = root / parent
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                local.add(str(parent))
                break
            checked.add(parent)
    return local


def overlapping(task, other):
    """Return task paths at risk, including file/directory collisions on either side."""
    def parents(items):
        return {str(parent) for name in items for parent in PurePosixPath(name).parents}

    other_parents = parents(other)
    return sorted(name for name in task if name in other or name in other_parents or
                  any(str(p) in other for p in PurePosixPath(name).parents))


def inspect(root, work, base, target, info):
    require(commit(work, "HEAD") == base, "task HEAD changed; inspect the worktree instead of resetting it")
    changed = task_changes(work)
    require(not any(name.split("/")[0].casefold() == ".sweetagent" for name in changed),
            "unexpected non-ignored task records")
    known = target and git(root, "show-ref", "--verify", "--quiet", target, allowed=(0, 1)).returncode == 0
    tip = commit(root, target) if known else None
    current = branch(root)
    ordered = sorted(changed)
    overlaps = overlapping(changed, local_changes(root, ordered))
    committed = []
    reasons = []
    if not tip:
        reasons.append("local target unavailable or ambiguous; confirm the intended branch")
    else:
        if base != tip:
            committed = overlapping(changed, tracked_changes(root, base, tip))
        if current != target:
            reasons.append("target is not checked out in original worktree")
        if base != tip and git(root, "merge-base", "--is-ancestor", base, tip, allowed=(0, 1)).returncode:
            reasons.append("starting commit is not an ancestor of target; check branch history")
        if tip != commit(root, target) or branch(root) != current:
            reasons.append("target changed during inspection")
    if paths(root, "ls-files", "--unmerged", "-z"):
        reasons.append("unresolved entries in original worktree")
    status = "REVIEW" if reasons or overlaps or committed else "NO_PATH_OVERLAP"
    return dict(info, status=status if changed else "NO_CHANGES", paths=ordered,
                target_tip=tip, local_overlap=overlaps, committed_overlap=committed, cautions=reasons)


def run(args):
    require(not any(os.environ.get(key) for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE")),
        "use a shell without Git directory or index overrides")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", args.task), "invalid task ID")
    root = args.root.resolve(strict=True)
    common = repo(root)
    name = "sweetagent/" + args.task
    parent = args.parent.resolve(strict=True) if args.parent else root.parent
    require(parent.is_dir() and root != parent and root not in parent.parents,
            "choose a parent directory outside the original worktree")
    work = parent / (root.name + "-sweetagent-" + args.task)
    require(work.resolve() == work, "refuse a linked worktree path")
    target = target_ref(root, args.target)
    require(target != "refs/heads/" + name, "target cannot be the task branch")
    if args.action == "start":
        base = commit(root, "HEAD")
        require(not args.base or args.base == base, "starting commit changed before worktree creation")
        require(not os.path.lexists(work), "task path exists; resume it or choose another ID")
        require(git(root, "show-ref", "--verify", "--quiet", "refs/heads/" + name,
                    allowed=(0, 1)).returncode == 1, "task branch exists; do not overwrite it")
        entries = paths(root, "ls-tree", "-r", "-z", base, "--", ".sweetagent")
        require(all(re.fullmatch(r"100(?:644|755) blob [0-9a-f]+\t\.sweetagent/agents\.md", entry)
                    for entry in entries),
                "only a regular .sweetagent/agents.md may be tracked in starting commit")
        # Avoid nesting a new worktree inside an unrelated project.
        require(git(parent, "rev-parse", "--git-dir", allowed=(0, 128)).returncode != 0,
                "choose a parent directory outside other Git repositories")
        git(root, "worktree", "add", "-b", name, str(work), base)
    else:
        base = args.base
        require(base and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base), "supply the starting commit")
    require(repo(work).samefile(common) and branch(work) == "refs/heads/" + name,
            "wrong task worktree or branch")
    info = dict(target=target, base=base, branch=name, worktree=str(work))
    if args.action == "start":
        require(commit(work, "HEAD") == base, "unexpected starting commit")
        if args.full:
            records = work / ".sweetagent"
            records.mkdir(mode=0o700, exist_ok=bool(entries))
            require(not records.is_symlink(), "refuse a linked records directory")
            with (records / ".gitignore").open("x", encoding="utf-8") as ignore:
                ignore.write("*\n")
        return dict(info, status="STARTED")
    return inspect(root, work, base, target, info)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("start", "inspect"))
    parser.add_argument("--root", type=Path, required=True, help="original Git worktree root")
    parser.add_argument("--task", required=True)
    parser.add_argument("--parent", type=Path, help="existing external worktree parent (default: sibling)")
    parser.add_argument("--target", help="local branch for advice only (default: detected main branch)")
    parser.add_argument("--base", help="full starting commit; required for inspect")
    parser.add_argument("--full", action="store_true", help="start: create ignored task records directory")
    try:
        print(json.dumps(run(parser.parse_args())))
        return 0
    except (Blocked, OSError, ValueError) as exc:
        print(json.dumps(dict(status="BLOCKED", reason=str(exc))))
        return 1


if __name__ == "__main__":
    sys.exit(main())
