"""SweetAgent contract fingerprints. Python 3.8+, standard library only."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath


PROCESS = (Path(".sweetagent/INDEX.md"), Path(".sweetagent/tasks"))
SHA256 = re.compile("[0-9a-f]{64}")


def relative(value):
    """Contract paths use literal project-relative names, never patterns."""
    if not isinstance(value, str) or not value or re.search(r'[\x00\\:*?]', value):
        raise ValueError(f"invalid relative path: {value!r}")
    path = Path(value)
    if path.anchor or ".." in path.parts or path.as_posix() != value:
        raise ValueError(f"unsafe or noncanonical path: {value!r}")
    if os.name == "nt":
        for part in path.parts:
            reserved = (os.path.isreserved(part) if hasattr(os.path, "isreserved")
                        else PureWindowsPath(part).is_reserved())
            if reserved or re.search(r'[\x00-\x1f"<>|]', part) or part.endswith((".", " ")):
                raise ValueError(f"unsafe Windows path: {value!r}")
    return path


def checked_stat(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"link or reparse point: {path}")
    return info


def evidence_file(root, name, create=False):
    """Check every ancestor before reading a baseline or creating evidence."""
    directory = root
    for part in name.parts[:-1]:
        directory /= part
        if create:
            directory.mkdir(exist_ok=True)
        if not stat.S_ISDIR(checked_stat(directory).st_mode):
            raise ValueError(f"expected directory: {directory}")
    path = root / name
    if not create and not stat.S_ISREG(checked_stat(path).st_mode):
        raise ValueError(f"invalid evidence file: {name}")
    return path


def publish(path, data):
    """Publish fully written evidence without ever replacing an existing file."""
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    pending = Path(temp.name)
    try:
        with temp:
            if temp.write(data) != len(data):
                raise OSError("incomplete evidence write")
            temp.flush()
            os.fsync(temp.fileno())
        if os.name == "nt":
            # Windows rename fails if the destination exists, even on FAT.
            pending.rename(path)
            pending = None
        else:
            # POSIX rename would replace the old evidence. Fail if links are unavailable.
            os.link(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def hash_file(path, info):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    if not os.path.samestat(info, after) or (
        info.st_size, info.st_mtime_ns
    ) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"file changed while reading: {path}")
    return digest.hexdigest()


def checked_names(directory, requested):
    """Reconcile literal scope names with enumeration in this verified directory."""
    names = os.listdir(directory)
    for missing in requested.difference(names):
        try:
            info = checked_stat(directory / missing)
        except FileNotFoundError:
            continue  # A future file or directory is allowed.
        # Windows short names and Unicode case aliases may fool pathlib.
        # Only accept a spelling if the walk will select the same entry.
        alias = Path(missing)
        matches = [name for name in names if Path(name) == alias]
        if len(matches) != 1 or not os.path.samestat(info, checked_stat(directory / matches[0])):
            raise ValueError(f"ambiguous path alias: {directory / missing}")
    return names


def scan(root, scope, evidence):
    requested = defaultdict(set)

    def declared(value):
        path = relative(value)
        # Keep original spellings even if pathlib equates two declarations.
        for parent, name in zip(path.parents, reversed(path.parts)):
            requested[parent].add(name)
        return path

    includes, excludes, products = [
        {declared(item) for item in scope[key]}
        for key in ("include", "exclude", "deliverable")
    ]
    excludes.update(PROCESS)
    if not scope.get("legacy_git"):
        excludes.add(Path(".git"))
    if not includes or any(p == evidence or evidence in p.parents or p in evidence.parents
                           for p in products):
        raise ValueError("empty scope or deliverable overlaps task evidence")

    # Walk through excluded ancestors only to reach explicit deliverables.
    ancestors = {parent for p in includes | products for parent in p.parents}
    product_parents = {parent for p in products for parent in p.parents}
    files = {}

    def walk(rel):
        parents = set(rel.parents) | {rel}
        product = bool(parents & products)
        if not product and rel not in product_parents and parents & excludes:
            return
        selected = product or bool(parents & includes)
        if not selected and rel not in ancestors:
            return
        path = root / rel
        info = checked_stat(path)
        if stat.S_ISDIR(info.st_mode):
            for name in checked_names(path, requested.get(rel, set())):
                walk(rel / name)
        elif selected and rel not in product_parents and stat.S_ISREG(info.st_mode):
            files[rel.as_posix()] = hash_file(path, info)
        else:
            raise ValueError(f"unexpected file type or blocked path: {rel}")

    walk(Path("."))
    return files


def fingerprint(before, now):
    digest = hashlib.sha256()
    rows = []
    for path in sorted(before.keys() | now.keys(), key=str.encode):
        old, new = before.get(path, "-"), now.get(path, "-")
        status = "A" if old == "-" else "D" if new == "-" else "U" if old == new else "M"
        row = [status, path, old, new]
        digest.update(("\0".join(row) + "\0").encode("utf-8"))
        rows.append(row)
    return rows, digest.hexdigest()


def baseline_file(evidence, version):
    if version == "legacy":
        return evidence / "commander-baseline/baseline.json"
    if len(relative(version).parts) != 1:
        raise ValueError("baseline version must be a single path component")
    return evidence / f"commander-baseline-{version}/baseline.json"


def check_partition(root, evidence):
    """Keep a short name or case alias from selecting another task's partition."""
    parent = root
    for name in evidence.parts:
        child = parent / name
        try:
            info = checked_stat(child)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode) or name not in os.listdir(parent):
            raise ValueError(f"not a canonical task directory: {child}")
        parent = child


def read_baseline(root, evidence, task, version, expected):
    # Pin the scope as well as the files, including an initially empty scope.
    path = evidence_file(root, baseline_file(evidence, version))
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("baseline file differs from contract")
    doc = json.loads(data)
    if (doc["stage"] != "baseline" or doc["task"] != task or
            doc.get("baseline_version", "legacy") != version):
        raise ValueError("wrong baseline identity")
    files = {}
    for status, name, old, new in doc["entries"]:
        if status != "U" or old != new or not SHA256.fullmatch(old) or name in files:
            raise ValueError("invalid baseline entry")
        files[name] = old
    rows, digest = fingerprint(files, files)
    if rows != doc["entries"] or digest != doc["overall"]:
        raise ValueError("invalid baseline manifest")
    if version == "legacy":
        # The old script included .git unless the contract explicitly excluded it.
        doc["scope"]["legacy_git"] = True
    return doc, files


def verify_git(root, files, commit="HEAD"):
    """Compare raw bytes with local Git blobs, never the index or a checkout."""
    git = ["git", "--no-replace-objects", "-C", str(root)]
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    if commit == "HEAD":
        commit = subprocess.check_output(git + ["rev-parse", "--verify", "HEAD^{commit}"],
                                         env=env).decode("ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
        raise ValueError("invalid Git commit")
    tree = subprocess.check_output(git + ["ls-tree", "-rz", commit, "--", "."], env=env)
    blobs = {}
    for row in tree.split(b"\0"):
        if row:
            meta, name = row.split(b"\t", 1)
            mode, kind, oid = meta.split()
            if mode in (b"100644", b"100755") and kind == b"blob":
                blobs[name] = oid

    # Batch to avoid starting a process per file, but stream large objects.
    with subprocess.Popen(git + ["cat-file", "--batch"], env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        for name, expected in files.items():
            oid = blobs.get(name.encode("utf-8"))
            if not oid:
                raise ValueError(f"missing Git original for {name!r}, check local changes")
            proc.stdin.write(oid + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise ValueError(f"cannot read Git original for {name!r}")
            left = int(header[2])
            digest = hashlib.sha256()
            while left:
                part = proc.stdout.read(min(left, 1024 * 1024))
                if not part:
                    raise ValueError("truncated Git blob")
                digest.update(part)
                left -= len(part)
            if proc.stdout.read(1) != b"\n" or digest.hexdigest() != expected:
                raise ValueError(f"Git bytes differ for {name!r}, check local changes/filters")
        proc.stdin.close()
        if proc.wait():
            raise ValueError("Git could not verify originals")
    return commit


def original_copy(baseline, digest):
    return baseline.parent / "originals" / f"{digest}.bin"


def save_once(root, target, data):
    """Allow exact retries of a copy, without replacing earlier evidence."""
    try:
        publish(evidence_file(root, target, create=True), data)
    except FileExistsError:
        if evidence_file(root, target).read_bytes() != data:
            raise ValueError("previously saved original differs")


def preserve_originals(root, baseline, files, selected):
    """Only copy explicitly reviewed files. Never expand a directory or a glob."""
    for name in selected:
        path = relative(name)
        if name not in files:
            raise ValueError(f"not a selected regular file: {name!r}")
        for part in path.parts:
            if re.fullmatch(r"\.env(?:\..*)?|\.git|\.ssh|\.aws|\.npmrc|\.netrc|id_(?:rsa|ed25519|ecdsa|dsa)|"
                            r"(?:credentials?|secrets?)(?:\..*)?|.*\.(?:pem|key|p12|pfx|jks)", part, re.I):
                raise ValueError(f"cannot archive sensitive path: {name!r}")
    # Protect local originals from a routine git add, without editing the project ignore file.
    save_once(root, baseline.parent / "originals/.gitignore", b"*\n")
    for name in selected:
        data = evidence_file(root, relative(name)).read_bytes()
        if hashlib.sha256(data).hexdigest() != files[name]:
            raise ValueError(f"file changed before archival: {name!r}")
        if re.search(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----", data):
            raise ValueError("cannot archive private keys")
        save_once(root, original_copy(baseline, files[name]), data)


def verify_originals(root, evidence, baseline, files, doc, source):
    selected = set(doc.get("preserved", []))
    for name in selected:
        path = evidence_file(root, original_copy(baseline, files[name]))
        if hash_file(path, checked_stat(path)) != files[name]:
            raise ValueError(f"damaged original for {name!r}")
    remaining = {k: v for k, v in files.items() if k not in selected}
    if doc.get("git_commit"):
        verify_git(root, remaining, doc["git_commit"])
    if source is not None:
        if scan(source, doc["scope"], evidence) != files:
            raise ValueError("original snapshot differs from baseline")
        return True
    if doc.get("external_original"):
        raise ValueError("supply the original tree with --original")
    return bool(doc.get("git_commit")) or not remaining


def build_baseline(args, root, evidence, source, info):
    if args.round is not None or args.expect is not None or args.contract == "legacy":
        raise ValueError("invalid baseline parameters")
    output = baseline_file(evidence, args.contract)
    # Validate all ancestors before enumerating the task's evidence partitions.
    directory = evidence_file(root, evidence / "baseline.json", create=True).parent
    existing = list(directory.iterdir())
    if args.absent and not (source and args.baseline_version):
        raise ValueError("--absent is only for confirmed additions in a scope revision")
    if args.baseline_version or args.base:
        if not args.baseline_version or not args.base or args.baseline_version == args.contract:
            raise ValueError("a revision needs a distinct prior --baseline-version and --base")
        previous, old_files = read_baseline(root, evidence, args.task, args.baseline_version, args.base)
        info["previous_base"] = args.base
        if args.redraft:
            reports = directory.parent / "reports"
            if os.path.lexists(reports):
                if not stat.S_ISDIR(checked_stat(reports).st_mode) or any(reports.iterdir()):
                    raise ValueError("work reports already exist")
            if source or any(re.fullmatch(r"commander-start|(?:commander|review)-R[0-9]+",
                                          p.name) for p in existing):
                raise ValueError("--redraft only applies to the live tree before any work")
            info["redraft"] = True
        elif source is None or scan(source, previous["scope"], evidence) != old_files:
            raise ValueError("revision requires the original tree matching the previous scope")
    elif args.redraft or any(p.name.startswith("commander-baseline") and p.name != output.parent.name
                             for p in existing):
        raise ValueError("specify the previous --baseline-version and --base for this task")
    if any(p.name == output.parent.name for p in existing):
        target = evidence_file(root, output, create=True)
        if os.path.lexists(target):
            raise FileExistsError("baseline already exists")
    if source and (args.git_head or args.preserve):
        raise ValueError("use either an external original tree or local preservation")
    scope = dict(include=args.include or ["."], exclude=args.exclude, deliverable=args.deliverable)
    files = scan(source or root, scope, evidence)
    if source and args.baseline_version:
        # A partial snapshot cannot prove that a newly covered live file was absent.
        unknown = scan(root, scope, evidence).keys() - files.keys()
        if unknown:
            unknown.difference_update(scan(root, previous["scope"], evidence))
        if unknown != set(args.absent):
            raise ValueError(f"verify original coverage or explicit --absent for {sorted(unknown)!r}")
        if unknown:
            info["confirmed_absent"] = sorted(unknown)
    selected = set(args.preserve)
    remaining = {k: v for k, v in files.items() if k not in selected}
    if args.git_head:
        info["git_commit"] = verify_git(root, remaining)
    elif selected and remaining:
        raise ValueError("missing original sources: use --git-head, a complete tree or approved copies")
    if selected:
        info["preserved"] = sorted(selected)
        preserve_originals(root, output, files, info["preserved"])
    if source:
        info["external_original"] = True
    return scope, files, output


def stage_file(evidence, stage, number):
    role = "review" if stage in ("F2", "F3") else "commander"
    return evidence / f"{role}-R{number}" / f"{stage}.json"


def verify_round(root, evidence, report, rows):
    """Compare saved manifests to this F4 scan, without rescanning the product."""
    identity = ("task", "contract", "baseline_version", "round", "base", "scope")
    later = datetime.fromisoformat(report["time"])
    for stage in ("F3", "F2", "F1"):
        name = stage_file(evidence, stage, report["round"])
        saved = json.loads(evidence_file(root, name).read_bytes())
        if (saved["stage"] != stage or saved["path"] != name.as_posix() or
                any(saved[key] != report[key] for key in identity)):
            raise ValueError(f"{stage} freeze identity differs from F4")
        timestamp = datetime.fromisoformat(saved["time"])
        if timestamp > later:
            raise ValueError(f"{stage} recorded out of order")
        later = timestamp
        expected_match = None if stage == "F1" else True
        if (saved["matches"] is not expected_match or saved["overall"] != report["overall"] or
                saved["counts"] != report["counts"] or saved["entries"] != rows):
            raise ValueError(f"{stage} manifest differs from F4")
        if stage == "F2":
            # A separate original source is allowed; its evidence belongs in the review.
            if not isinstance(saved["original_checked"], bool):
                raise ValueError("invalid F2 original check status")
            report["f2_original_checked"] = saved["original_checked"]


def run(args):
    if args.verify_round and args.stage != "F4":
        raise ValueError("--verify-round only applies to F4")
    root = args.root.absolute()
    if not stat.S_ISDIR(checked_stat(root).st_mode):
        raise ValueError("project root must be a directory")
    if len(relative(args.task).parts) != 1:
        raise ValueError("task ID must be a single path component")
    if args.stage == "baseline" and args.contract is None:
        args.contract = "V1"
    if not args.contract or len(relative(args.contract).parts) != 1:
        raise ValueError("use a single version name for --contract")
    if args.start and (args.stage != "check" or args.expect is not None):
        raise ValueError("--start is only for the first check against the baseline")
    source = None
    if args.original is not None:
        if args.stage not in ("baseline", "check", "F2"):
            raise ValueError("--original only applies to baseline, check or F2")
        source = args.original.absolute()
        if not stat.S_ISDIR(checked_stat(source).st_mode) or source.samefile(root):
            raise ValueError("--original requires a separate snapshot directory")
    evidence = Path(".sweetagent/tasks") / args.task / "evidence"
    check_partition(root, evidence)
    version = args.baseline_version or args.contract
    info = {}
    expected = args.expect
    if args.stage == "baseline":
        version = args.contract
        scope, original, output = build_baseline(args, root, evidence, source, info)
        current = original
    else:
        if (args.include or args.exclude or args.deliverable or args.git_head
                or args.preserve or args.redraft or args.absent):
            raise ValueError("scope and original sources are fixed by the baseline")
        if not SHA256.fullmatch(args.base or ""):
            raise ValueError("expected --base with the pinned baseline file digest")
        if args.stage == "check":
            if args.round is not None:
                raise ValueError("check precedes review and takes no --round")
        elif not args.round or args.round < 1:
            raise ValueError("F1-F4 require a positive --round")
        if args.stage == "F1" and expected is not None:
            raise ValueError("F1 has no expected value")
        if (expected is not None or args.stage in ("F2", "F3", "F4")) and not SHA256.fullmatch(expected or ""):
            raise ValueError("expected --expect with a valid overall digest")
        doc, original = read_baseline(root, evidence, args.task, version, args.base)
        scope = doc["scope"]
        info["base"] = args.base
        if args.stage in ("check", "F2"):
            info["original_checked"] = verify_originals(
                root, evidence, baseline_file(evidence, version), original, doc, source)
        current = scan(root, scope, evidence)
        if args.stage == "check":
            expected = expected or doc["overall"]
        else:
            output = stage_file(evidence, args.stage, args.round)

    entries, overall = fingerprint(original, current)
    matches = expected == overall if expected is not None else None
    report = dict(task=args.task, stage=args.stage, contract=args.contract,
                  baseline_version=version, round=args.round, scope=scope,
                  time=datetime.now(timezone.utc).isoformat(), overall=overall,
                  counts=dict(Counter(row[0] for row in entries)), matches=matches, **info)
    if args.verify_round:
        # Preserve the usual mismatch manifest and exit code if the live tree changed.
        if matches:
            verify_round(root, evidence, report, entries)
        report["round_verified"] = matches
    if args.start and matches:
        marker = evidence / "commander-start/start.json"
        publish(evidence_file(root, marker, create=True), json.dumps(report).encode("utf-8"))
    if args.stage != "check":
        report["path"] = output.as_posix()
        data = (json.dumps(dict(report, entries=entries), ensure_ascii=False, indent=2)
                + "\n").encode("utf-8")
        publish(evidence_file(root, output, create=True), data)
        if args.stage == "baseline":
            report["base"] = hashlib.sha256(data).hexdigest()
        elif args.stage == "F1":
            # Show the commander only the changed paths; keep full entries in evidence.
            report["changes"] = [[status, name] for status, name, _, _ in entries if status != "U"]
    print(json.dumps(report))
    return 1 if matches is False else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("stage", choices=["baseline", "check", "F1", "F2", "F3", "F4"])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    parser.add_argument("--task", required=True, help="task ID, a single directory name")
    for key in ("include", "exclude", "deliverable"):
        parser.add_argument("--" + key, action="append", default=[], metavar="PATH",
                            help="baseline only, repeat for each project-relative path")
    parser.add_argument("--contract", help="contract version (default V1 for baseline)")
    parser.add_argument("--baseline-version", help="prior baseline for revisions, or reused baseline")
    parser.add_argument("--redraft", action="store_true",
                        help="replace a draft with a new version before any development")
    parser.add_argument("--start", action="store_true",
                        help="check: mark the first successful pre-dispatch check")
    parser.add_argument("--absent", action="append", default=[], metavar="FILE",
                        help="scope revision: newly covered path proven absent at task start")
    parser.add_argument("--git-head", action="store_true",
                        help="baseline: verify unpreserved files against the current Git commit")
    parser.add_argument("--preserve", action="append", default=[], metavar="FILE",
                        help="baseline: copy one reviewed, non-sensitive file (repeatable)")
    parser.add_argument("--round", type=int, help="positive review round")
    parser.add_argument("--base", help="SHA-256 of baseline.json recorded in the contract")
    parser.add_argument("--expect", help="F1 digest for F2-F4, or known pre-approval value for check")
    parser.add_argument("--verify-round", action="store_true",
                        help="F4: also check F1-F3 identities, order, results and full manifests")
    parser.add_argument("--original", type=Path, help="original tree for baseline, check or F2")
    try:
        return run(parser.parse_args())
    except (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError) as exc:
        print(f"UNVERIFIED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
