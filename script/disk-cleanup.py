#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Validate, measure, and remove exact disk cleanup targets.

Usage:
  disk-cleanup check [OPTIONS] PATH...            # validate and measure; never deletes
  disk-cleanup remove [OPTIONS] PATH...           # validate, recheck, delete, measure
  disk-cleanup bazel-orphans [OPTIONS] [--remove] # output bases whose workspace is gone

Options:
  --protect DIR          never touch DIR, anything inside it, or any ancestor of it
  --output-user-root DIR Bazel output_user_root (default: Bazel's per-user default)

The caller decides eligibility (inactivity, ownership by a session) and passes
exact generated directories. This helper never searches for targets, except
bazel-orphans, which only considers 32-hex direct children of the
output_user_root whose readable DO_NOT_BUILD_HERE names a missing workspace.

Each target is removed only if its safety checks succeed. Batch preflight
errors prevent removal; post-cleanup measurement errors are reported.
One lsof snapshot covers all targets and must account for every live process
owned by this account; it is retaken once for the whole batch immediately
before deletion. Other users' processes are not visible without privileges;
their count is reported as uninspected_other_user_processes. Removal
never follows symlinks. Before removal, real directories inside the validated
target that this account owns get u+w (Bazel and other tools leave read-only
trees); nothing outside the target or owned by another account is changed.

Prints one JSON report on stdout. Exits 1 if process inspection, du, df, or a
removal failed; safety skips alone exit 0.
"""

import argparse
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TypedDict

BAZEL_BASE_NAME: re.Pattern[str] = re.compile(r"[0-9a-f]{32}")


class Coverage(TypedDict):
    inspected_processes: int
    uninspected_other_user_processes: int


class TargetResult(TypedDict, total=False):
    path: str
    status: str
    reason: str
    bytes: int
    bytes_after: int
    reclaimed_bytes: int
    workspace: str


class Report(TypedDict, total=False):
    command: str
    free_bytes_before: int
    free_bytes_after: int
    inspected_processes: int
    uninspected_other_user_processes: int
    targets: list[TargetResult]
    reclaimed_bytes: int
    errors: list[str]


class SnapshotError(Exception):
    pass


def default_output_user_root() -> Path:
    user = getpass.getuser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "bazel" / f"_bazel_{user}"
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "bazel" / f"_bazel_{user}"


def real(path: str | os.PathLike[str]) -> str:
    return os.path.realpath(path)


def is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def literal_and_real(paths: Sequence[str]) -> list[str]:
    """Each path as given and as resolved, so a symlinked protected location is
    protected at both ends, and a dangling link still protects its literal path."""
    result = []
    for path in paths:
        for form in (os.path.normpath(path), real(path)):
            if form not in result:
                result.append(form)
    return result


class Policy:
    def __init__(self, output_user_root: str, extra_protected: Sequence[str]) -> None:
        home = real(Path.home())
        bazel_root = real(output_user_root)
        # Nothing may be removed at, above, or inside these trees: durable
        # state, toolchains, and shared package/download caches.
        self.trees: list[str] = literal_and_real(
            [*extra_protected]
            + [
                os.path.join(home, rel)
                for rel in (
                    ".copilot",
                    ".cargo",
                    ".rustup",
                    ".npm",
                    ".bun",
                    ".pnpm-store",
                    "Library/pnpm",
                    ".local/share/pnpm",
                    ".cache/bazelisk",
                    "Library/Caches/bazelisk",
                )
            ]
            + [os.path.join(bazel_root, "install"), os.path.join(bazel_root, "cache")]
        )
        # Nothing may be removed at or above these points; their children may qualify.
        self.points: list[str] = literal_and_real(
            [
                "/",
                home,
                os.path.join(home, "Library"),
                os.path.join(home, "Library", "Caches"),
                os.path.join(home, ".cache"),
                bazel_root,
            ]
        )
        self.homes: list[str] = literal_and_real([str(Path.home())])

    def violation(self, path: str) -> str | None:
        for tree in self.trees:
            if is_within(path, tree) or is_within(tree, path):
                return f"protected path {tree}"
        for point in self.points:
            if is_within(point, path):
                return f"at or above protected path {point}"
        if os.path.dirname(path) in self.homes:
            return "direct child of home"
        return None


def live_pids() -> tuple[set[int], set[int]]:
    """Return (own, other): live non-zombie pids owned by this account and by others."""
    result = subprocess.run(
        ["ps", "-axo", "pid=,uid=,stat="], check=False, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise SnapshotError(f"ps exited {result.returncode}: {result.stderr.strip()}")
    own, other = set(), set()
    uid = os.getuid()
    for line in result.stdout.splitlines():
        try:
            pid, owner, state = line.split(None, 2)
        except ValueError as error:
            raise SnapshotError(f"invalid ps process row: {line!r}") from error
        if not state.startswith("Z"):
            try:
                (own if int(owner) == uid else other).add(int(pid))
            except ValueError as error:
                raise SnapshotError(f"invalid ps process row: {line!r}") from error
    if not own:
        raise SnapshotError("ps listed no processes for this account")
    return own, other


def process_snapshot() -> tuple[dict[str, set[int]], Coverage]:
    """Return ({path: set(pids)}, coverage) from one lsof run.

    Coverage is every process visible to this account: lsof cannot inspect
    other users' processes without privileges, so those are counted and
    reported, not checked. Every live process owned by this account must appear
    in the snapshot; a missing one is an inspection failure.
    """
    try:
        own_before, other = live_pids()
        result = subprocess.run(
            ["lsof", "-nP", "-w", "-F", "pn"],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
        )
        own_after, _ = live_pids()
    except (OSError, ValueError) as error:
        raise SnapshotError(f"process inspection unavailable: {error}")
    if result.returncode != 0:
        raise SnapshotError(f"lsof exited {result.returncode}: {result.stderr.strip()}")
    files = {}
    pid = None
    seen = set()
    own = os.getpid()
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            try:
                pid = int(line[1:])
            except ValueError as error:
                raise SnapshotError(
                    f"lsof returned an invalid pid: {line!r}"
                ) from error
            seen.add(pid)
        elif line.startswith("n/") and pid is not None and pid != own:
            files.setdefault(line[1:], set()).add(pid)
    if not seen or not files:
        raise SnapshotError("lsof snapshot was empty")
    # This account's processes alive across the whole snapshot must appear in it.
    missing = (own_before & own_after) - seen
    if missing:
        sample = sorted(missing)[:10]
        raise SnapshotError(
            f"lsof could not inspect {len(missing)} of this account's processes (e.g. pids {sample})"
        )
    coverage: Coverage = {
        "inspected_processes": len(seen),
        "uninspected_other_user_processes": len(other - seen),
    }
    return files, coverage


def users_of(path: str, files: dict[str, set[int]]) -> list[int]:
    pids = set()
    for name, owners in files.items():
        if is_within(name, path):
            pids |= owners
    return sorted(pids)


def git(path: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", path, *args], check=False, capture_output=True, text=True
    )


def raise_walk_error(error: OSError) -> None:
    raise error


def tracked_reason(path: str) -> str | None:
    """Fail closed unless path holds no git metadata and no tracked files."""
    try:
        for root, dirs, files in os.walk(
            path, onerror=raise_walk_error, followlinks=False
        ):
            if ".git" in dirs or ".git" in files:
                return f"contains git metadata at {os.path.join(root, '.git')}"
    except OSError as error:
        return f"cannot inspect target tree: {error}"
    try:
        inside = git(path, "rev-parse", "--is-inside-work-tree", "--is-inside-git-dir")
    except OSError as error:
        return f"git unavailable: {error}"
    if inside.returncode != 0:
        if "not a git repository" in inside.stderr:
            return None
        return f"git rev-parse failed: {inside.stderr.strip()}"
    work_tree, git_dir = inside.stdout.split()
    if git_dir == "true":
        return "inside a git directory"
    if work_tree != "true":
        return "inside a bare repository"
    listed = git(path, "ls-files", "-z", "--", ".")
    if listed.returncode != 0:
        return f"git ls-files failed: {listed.stderr.strip()}"
    if listed.stdout:
        return "contains tracked files"
    return None


def case_mismatch(path: str) -> str | None:
    """Return the first component whose spelling differs from the on-disk name.

    Case-insensitive filesystems accept any casing, but every policy and lsof
    comparison here is an exact string match, so only on-disk spelling is safe.
    """
    parent = "/"
    for name in Path(path).parts[1:]:
        try:
            names = os.listdir(parent)
        except OSError as error:
            return f"cannot list {parent}: {error}"
        if name not in names:
            return f"{os.path.join(parent, name)} does not match on-disk spelling"
        parent = os.path.join(parent, name)
    return None


def static_reason(path: str, policy: Policy) -> str | None:
    if not os.path.isabs(path):
        return "not an absolute path"
    if not os.path.lexists(path):
        return "does not exist"
    if os.path.islink(path):
        return "is a symlink"
    if real(path) != os.path.normpath(path):
        return f"path resolves through a symlink to {real(path)}"
    mismatch = case_mismatch(path)
    if mismatch:
        return mismatch
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        return "not a directory"
    if info.st_uid != os.getuid():
        return "not owned by current user"
    return policy.violation(path) or tracked_reason(path)


class MeasureError(Exception):
    pass


def allocated_bytes(path: str | os.PathLike[str]) -> int:
    if not os.path.lexists(path):
        return 0
    try:
        result = subprocess.run(
            ["du", "-skx", path], check=False, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise MeasureError(
                f"du exited {result.returncode}: {result.stderr.strip()}"
            )
        return int(result.stdout.split()[0]) * 1024
    except (OSError, ValueError, IndexError) as error:
        raise MeasureError(f"du failed: {error}")


def free_bytes(path: str | os.PathLike[str]) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError as error:
        raise MeasureError(f"df failed for {path}: {error}")


def make_dirs_writable(path: str) -> None:
    """Add u+w to real, account-owned directories under path; never follows symlinks."""
    uid = os.getuid()
    for root, dirs, _ in os.walk(path, onerror=raise_walk_error, followlinks=False):
        info = os.lstat(root)
        mode = info.st_mode
        if stat.S_ISDIR(mode) and info.st_uid == uid and not mode & stat.S_IWUSR:
            os.chmod(root, stat.S_IMODE(mode) | stat.S_IWUSR, follow_symlinks=False)
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]


def evaluate(
    paths: Sequence[str], policy: Policy, files: dict[str, set[int]]
) -> list[TargetResult]:
    results: list[TargetResult] = []
    for path in paths:
        entry: TargetResult = {"path": path}
        reason = static_reason(path, policy)
        if reason is None:
            pids = users_of(path, files)
            if pids:
                reason = f"in use by pids {pids}"
        if reason:
            entry.update(status="skipped", reason=reason)
        else:
            try:
                entry.update(status="eligible", bytes=allocated_bytes(path))
            except MeasureError as error:
                entry.update(status="error", reason=str(error))
        results.append(entry)
    return results


def remove(results: list[TargetResult], policy: Policy) -> list[str]:
    eligible = [r for r in results if r["status"] == "eligible"]
    if not eligible:
        return []
    try:
        files, _ = process_snapshot()
    except SnapshotError as error:
        for entry in eligible:
            entry.update(status="skipped", reason=f"recheck failed: {error}")
        return [f"process recheck failed: {error}"]
    for entry in eligible:
        path = entry["path"]
        reason = static_reason(path, policy)
        if reason is None:
            pids = users_of(path, files)
            if pids:
                reason = f"in use by pids {pids}"
        if reason:
            entry.update(status="skipped", reason=f"recheck: {reason}")
            continue
        try:
            make_dirs_writable(path)
            shutil.rmtree(path)
            entry["status"] = "removed"
        except OSError as error:
            entry.update(status="error", reason=f"remove failed: {error}")
        try:
            after = allocated_bytes(path)
            entry["bytes_after"] = after
            entry["reclaimed_bytes"] = max(entry["bytes"] - after, 0)
        except MeasureError as error:
            entry.update(
                status="error", reason=f"{entry.get('reason', 'removed')}; {error}"
            )
    return []


def bazel_orphans(
    root: str | os.PathLike[str],
) -> tuple[list[tuple[str, str]], list[TargetResult]]:
    """Output bases whose recorded workspace is gone; returns (candidates, skips)."""
    candidates: list[tuple[str, str]] = []
    skips: list[TargetResult] = []
    if not os.path.isdir(root):
        return candidates, skips
    for child in sorted(Path(root).iterdir()):
        if (
            not BAZEL_BASE_NAME.fullmatch(child.name)
            or child.is_symlink()
            or not child.is_dir()
        ):
            continue
        path = str(child)
        try:
            workspace = (child / "DO_NOT_BUILD_HERE").read_text().strip()
        except OSError:
            skips.append(
                {
                    "path": path,
                    "status": "skipped",
                    "reason": "DO_NOT_BUILD_HERE unreadable",
                }
            )
            continue
        if not os.path.isabs(workspace):
            skips.append(
                {
                    "path": path,
                    "status": "skipped",
                    "reason": "DO_NOT_BUILD_HERE has no absolute workspace",
                }
            )
            continue
        if os.path.lexists(workspace):
            continue
        pid_file = child / "server" / "server.pid.txt"
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text().strip())
            except (OSError, ValueError):
                skips.append(
                    {
                        "path": path,
                        "status": "skipped",
                        "reason": "server.pid.txt unreadable",
                    }
                )
                continue
            if pid_running(pid):
                skips.append(
                    {
                        "path": path,
                        "status": "skipped",
                        "reason": f"server pid {pid} running",
                    }
                )
                continue
        candidates.append((path, workspace))
    return candidates, skips


def pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def main(argv: Sequence[str]) -> int:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--protect", action="append", default=[])
    shared.add_argument("--output-user-root", default=str(default_output_user_root()))
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "remove"):
        commands.add_parser(name, parents=[shared]).add_argument("paths", nargs="+")
    commands.add_parser("bazel-orphans", parents=[shared]).add_argument(
        "--remove", action="store_true"
    )
    args = parser.parse_args(argv)

    policy = Policy(args.output_user_root, args.protect)
    report: Report = {"command": args.command}
    workspaces: dict[str, str] = {}
    results: list[TargetResult] = []
    if args.command == "bazel-orphans":
        candidates, results = bazel_orphans(real(args.output_user_root))
        paths = [path for path, _ in candidates]
        workspaces = dict(candidates)
        deleting = args.remove
    else:
        paths = [os.path.normpath(p) if os.path.isabs(p) else p for p in args.paths]
        deleting = args.command == "remove"

    errors = []
    try:
        report["free_bytes_before"] = free_bytes(Path.home())
    except MeasureError as error:
        errors.append(str(error))
    try:
        files, coverage = process_snapshot()
        report["inspected_processes"] = coverage["inspected_processes"]
        report["uninspected_other_user_processes"] = coverage[
            "uninspected_other_user_processes"
        ]
        results += evaluate(paths, policy, files)
    except SnapshotError as error:
        errors.append(str(error))
        results += [
            {"path": p, "status": "skipped", "reason": f"process check failed: {error}"}
            for p in paths
        ]

    for entry in results:
        if entry["path"] in workspaces:
            entry["workspace"] = workspaces[entry["path"]]
    if deleting:
        if errors or any(entry["status"] == "error" for entry in results):
            for entry in results:
                if entry["status"] == "eligible":
                    entry.update(status="skipped", reason="preflight failed")
        else:
            errors += remove(results, policy)
    report["targets"] = results
    report["reclaimed_bytes"] = sum(r.get("reclaimed_bytes", 0) for r in results)
    try:
        report["free_bytes_after"] = free_bytes(Path.home())
    except MeasureError as error:
        errors.append(str(error))
    errors += [f"{r['path']}: {r['reason']}" for r in results if r["status"] == "error"]
    report["errors"] = errors
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
