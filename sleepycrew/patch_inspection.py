"""Inspect a patch against an isolated copy of a committed Git index."""

import ntpath
import os
import re
import stat
import tempfile
from functools import partial
from pathlib import Path

from .snapshot import GitFailure, git

MAX_PATCH_BYTES = 16 * 1024 * 1024
local_git = partial(git, offline=True)
UNSTRIPPED_HEADER = re.compile(
    rb"^(?:(?:---|\+\+\+) (?!/dev/null(?:\t|$))|diff --git )"
    rb'"?(?:/|[A-Za-z]:|\\|(?:\.\.|\.git)/)',
    re.IGNORECASE | re.MULTILINE,
)


def is_ancestor(repo, ancestor, descendant):
    try:
        local_git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    except GitFailure as exc:
        if exc.returncode == 1:
            return False
        raise
    return True


def verify_base(repo, base):
    if not base:
        raise ValueError("No base commit recorded or supplied. Pass --base with a full commit SHA.")
    if not isinstance(base, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", base):
        raise ValueError("Base must be a full commit SHA (40 or 64 hexadecimal characters)")
    base = base.lower()
    object_format = local_git(repo, "rev-parse", "--show-object-format")
    if len(base) != {"sha1": 40, "sha256": 64}.get(object_format):
        raise ValueError(f"Base SHA length does not match repository object format {object_format}")
    try:
        kind = local_git(repo, "cat-file", "-t", base)
    except GitFailure as exc:
        raise ValueError(f"Base commit {base} is unavailable in {str(repo)!r}") from exc
    if kind != "commit":
        raise ValueError(f"Base {base} is a Git {kind}, expected a commit")

    try:
        head = local_git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    except GitFailure as exc:
        if exc.returncode != 1:
            raise
        head = None
    if head is None:
        relation = "unborn"
    elif head == base:
        relation = "equal"
    elif is_ancestor(repo, base, head):
        relation = "ahead"
    elif is_ancestor(repo, head, base):
        relation = "behind"
    else:
        relation = "diverged"
    objects = local_git(repo, "rev-parse", "--git-path", "objects", binary=True)
    return base, head, relation, object_format, repo / os.fsdecode(objects.removesuffix(b"\n"))


def read_patch(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Patch must be a regular file")
        data = stream.read(MAX_PATCH_BYTES + 1)
    if len(data) > MAX_PATCH_BYTES:
        raise ValueError("Patch exceeds 16 MiB")
    if not data:
        raise ValueError("Patch is empty")
    return data


def numstat(repo, patch, *options):
    output = local_git(repo, "apply", "--numstat", "-z", *options, "--", patch, binary=True)
    rows = []
    for line in output.split(b"\0")[:-1]:
        added, deleted, path = line.split(b"\t", 2)
        rows.append(
            {
                "path": os.fsdecode(path),
                "added": None if added == b"-" else int(added),
                "deleted": None if deleted == b"-" else int(deleted),
            }
        )
    return rows


def path_risks(path):
    parts = path.replace("\\", "/").split("/")
    if path.startswith(("/", "\\")) or ntpath.splitdrive(path)[0]:
        yield "absolute-path"
    if ".." in parts:
        yield "path-traversal"
    if any(part.casefold().rstrip(" .") == ".git" for part in parts):
        yield "git-metadata"


def unstripped_risks(repo, patch, data):
    # Git can parse mode-only and binary headers with its default prefix
    # stripping even when it cannot infer a filename with -p0. Parse each
    # Git diff separately so such headers do not mask other unstripped paths.
    parts = [
        part
        for part in re.split(rb"(?m)(?=^diff --git )", data)
        if UNSTRIPPED_HEADER.search(part.split(b"\n@@", 1)[0])
    ]
    if not parts:
        return
    probe = patch.with_name("path-probe.patch")
    probe.write_bytes(b"".join(parts))
    for options in (("-p0",), ("-p0", "--reverse")):
        try:
            for entry in numstat(repo, probe, *options):
                yield from ((kind, entry["path"]) for kind in path_risks(entry["path"]))
        except GitFailure:
            yield "unsafe-header", ""


def inspect_patch(repo, patch, base):
    base, head, relation, object_format, objects = verify_base(repo, base)
    data = read_patch(patch)
    result = {
        "patch": str(patch),
        "repo": str(repo),
        "base": base,
        "head": head,
        "head_status": relation,
        "paths": [],
        "risks": [],
        "stats": {"files": 0, "added": 0, "deleted": 0, "binary": 0},
        "check": {"status": "skipped"},
    }
    with tempfile.TemporaryDirectory(prefix="sleepycrew-inspect-") as directory:
        temp = Path(directory)
        copy = temp / "repo"
        copy.mkdir()
        saved_patch = temp / "input.patch"
        saved_patch.write_bytes(data)
        local_git(copy, "init", "--quiet", "--template=", f"--object-format={object_format}")

        try:
            paths = numstat(copy, saved_patch)
            # Git reverses both the paths within each diff and the diff order.
            old_paths = numstat(copy, saved_patch, "--reverse")[::-1]
            summary = local_git(copy, "apply", "--summary", "--", saved_patch, binary=True)
        except GitFailure as exc:
            raise ValueError(f"Invalid patch. {exc}") from exc
        if len(paths) != len(old_paths):
            raise ValueError("Git returned inconsistent forward and reverse patch statistics")

        risks = set(unstripped_risks(copy, saved_patch, data))
        for entry in paths + old_paths:
            risks.update((kind, entry["path"]) for kind in path_risks(entry["path"]))
        for row, old in zip(paths, old_paths):
            if old["path"] != row["path"]:
                row["old_path"] = old["path"]
            if row["added"] is None:
                risks.add(("binary", row["path"]))
        for line in summary.split(b"\n"):
            # Summary paths can be abbreviated or contain control characters.
            # Use it only for mode metadata, never to identify file paths.
            match = re.match(
                rb" (?:mode change ([0-7]{6}) => ([0-7]{6})|(?:create|delete) mode ([0-7]{6})) ", line
            )
            if match:
                if line.startswith(b" mode change"):
                    risks.add(("mode-change", ""))
                if b"120000" in match.groups():
                    risks.add(("symlink", ""))
        result["paths"] = paths
        result["stats"] = {
            "files": len(paths),
            "added": sum(row["added"] or 0 for row in paths),
            "deleted": sum(row["deleted"] or 0 for row in paths),
            "binary": sum(row["added"] is None for row in paths),
        }

        blocked = {"absolute-path", "path-traversal", "git-metadata", "symlink", "unsafe-header"}
        if not any(kind in blocked for kind, _ in risks):
            # Only the temporary repo holds an index. Alternates provide
            # read-only access to base objects, including detached commits.
            object_path = os.fsencode(objects)
            if b"\n" in object_path:
                raise ValueError("Git object directory contains a newline")
            (copy / ".git/objects/info/alternates").write_bytes(object_path + b"\n")
            local_git(copy, "read-tree", base)
            index = local_git(copy, "ls-files", "--stage", "-z", binary=True)
            symlinks = {
                os.fsdecode(row.split(b"\t", 1)[1]).casefold()
                for row in index.split(b"\0")
                if row.startswith(b"120000 ")
            }
            if symlinks:
                for row in paths + old_paths:
                    path = row["path"]
                    parts = Path(path.casefold()).parts
                    if any("/".join(parts[:i]) in symlinks for i in range(1, len(parts) + 1)):
                        risks.add(("symlink", path))

        result["risks"] = [{"kind": kind, **({"path": path} if path else {})} for kind, path in sorted(risks)]
        if any(kind in blocked for kind, _ in risks):
            result["check"] = {"status": "failed", "message": "Unsafe paths or symlinks in patch"}
        else:
            try:
                local_git(copy, "apply", "--check", "--cached", "--whitespace=nowarn", "--", saved_patch)
            except GitFailure as exc:
                result["check"] = {"status": "failed", "message": str(exc)}
            else:
                result["check"] = {"status": "passed"}
    return result
