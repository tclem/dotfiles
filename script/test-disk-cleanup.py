# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
import json
import os
import stat
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

HELPER: Path = Path(__file__).resolve().parent / "disk-cleanup.py"


class TargetResult(TypedDict, total=False):
    path: str
    status: Literal["eligible", "error", "removed", "skipped"]
    reason: str
    bytes: int
    bytes_after: int
    reclaimed_bytes: int
    workspace: str


class Report(TypedDict):
    targets: list[TargetResult]
    errors: list[str]
    reclaimed_bytes: int
    uninspected_other_user_processes: NotRequired[int]


FAKE_PS = """#!/bin/sh
cat "$FAKE_PS_OUTPUT"
"""

FAKE_LSOF = """#!/bin/sh
count=0
if [ -f "$FAKE_LSOF_COUNT" ]; then
  count=$(cat "$FAKE_LSOF_COUNT")
fi
count=$((count + 1))
printf '%s\\n' "$count" > "$FAKE_LSOF_COUNT"
cat "$FAKE_LSOF_OUTPUT"
if [ "$count" = "${FAKE_LSOF_FAIL_ON:-}" ]; then
  exit 1
fi
exit "${FAKE_LSOF_EXIT:-0}"
"""


class DiskCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="disk-cleanup-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.addCleanup(self.make_tree_writable)
        self.home = self.base / "home"
        self.home.mkdir()
        self.bazel_root = self.home / "bazel-root"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        for name, body in (("ps", FAKE_PS), ("lsof", FAKE_LSOF)):
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)
        self.ps_output = self.base / "ps.txt"
        self.lsof_output = self.base / "lsof.txt"
        self.lsof_count = self.base / "lsof-count.txt"
        self.lsof_fail_on = ""
        self.du_failure_path = ""
        self.set_processes({101: ["/dev/null"], 102: ["/"]})
        self.lsof_exit = "0"

    def make_tree_writable(self) -> None:
        for root, dirs, _ in os.walk(self.base):
            for name in dirs:
                path = os.path.join(root, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o755)

    def set_processes(
        self,
        files: dict[int, list[str]],
        missing_own: Sequence[int] = (),
        other_users: Sequence[int] = (),
    ) -> None:
        uid = os.getuid()
        rows = [(pid, uid) for pid in [*files, *missing_own]] + [
            (pid, uid + 1) for pid in other_users
        ]
        self.ps_output.write_text("".join(f"{pid} {owner} S\n" for pid, owner in rows))
        lines = []
        for pid, names in files.items():
            lines.append(f"p{pid}")
            lines.extend(f"n{name}" for name in names)
        self.lsof_output.write_text("\n".join(lines) + "\n")

    def run_helper(self, *args: str) -> tuple[int, Report, dict[str, TargetResult]]:
        env = dict(
            os.environ,
            HOME=str(self.home),
            PATH=f"{self.bin}:{os.environ['PATH']}",
            FAKE_PS_OUTPUT=str(self.ps_output),
            FAKE_LSOF_OUTPUT=str(self.lsof_output),
            FAKE_LSOF_EXIT=self.lsof_exit,
            FAKE_LSOF_FAIL_ON=self.lsof_fail_on,
            FAKE_LSOF_COUNT=str(self.lsof_count),
            FAKE_DU_FAILURE_PATH=self.du_failure_path,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            UV_CACHE_DIR=str(self.base / "uv-cache"),
            UV_OFFLINE="true",
            UV_PYTHON_DOWNLOADS="never",
        )
        result = subprocess.run(
            [
                str(HELPER),
                args[0],
                "--output-user-root",
                str(self.bazel_root),
                *args[1:],
            ],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        # The helper JSON is the command's report contract.
        report = cast(Report, json.loads(result.stdout))
        return result.returncode, report, {t["path"]: t for t in report["targets"]}

    def generated(self, path: Path) -> Path:
        (path / "deep").mkdir(parents=True)
        (path / "deep" / "out.bin").write_bytes(b"x" * 65536)
        return path

    def test_remove_measures_and_does_not_follow_symlinks(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("durable")
        target = self.generated(self.base / "work" / "target")
        (target / "deep" / "out.bin").chmod(0o444)
        (target / "link").symlink_to(outside)

        code, report, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 0, report)
        self.assertEqual(targets[str(target)]["status"], "removed")
        self.assertGreaterEqual(targets[str(target)]["reclaimed_bytes"], 65536)
        self.assertEqual(
            report["reclaimed_bytes"], targets[str(target)]["reclaimed_bytes"]
        )
        self.assertFalse(target.exists())
        self.assertEqual((outside / "keep.txt").read_text(), "durable")

    def test_check_never_deletes(self) -> None:
        target = self.generated(self.base / "work" / "target")

        code, _, targets = self.run_helper("check", str(target))

        self.assertEqual(code, 0)
        self.assertEqual(targets[str(target)]["status"], "eligible")
        self.assertTrue((target / "deep" / "out.bin").exists())

    def test_rejects_unsafe_targets(self) -> None:
        repo = self.base / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "lib.rs").write_text("fn main() {}\n")
        ignored = self.generated(repo / "target")
        (repo / ".gitignore").write_text("target/\n")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "src", ".gitignore"], check=True)
        real_dir = self.generated(self.base / "real")
        (self.base / "alias").symlink_to(real_dir)
        npm = self.generated(self.home / ".npm" / "_cacache")
        projects = self.generated(self.home / "projects")
        cases = {
            str(self.base / "alias"): "symlink",
            str(self.base / "alias" / "deep"): "resolves through a symlink",
            str(projects): "direct child of home",
            str(npm): "protected path",
            str(self.home): "protected path",
            str(repo): "git metadata",
            str(repo / "src"): "tracked files",
            "relative/target": "not an absolute path",
            str(self.base / "missing"): "does not exist",
        }

        code, _, targets = self.run_helper("remove", *cases, str(ignored))

        self.assertEqual(code, 0)
        for path, reason in cases.items():
            self.assertEqual(targets[path]["status"], "skipped", path)
            self.assertIn(reason, targets[path]["reason"], path)
        self.assertEqual(targets[str(ignored)]["status"], "removed")
        self.assertTrue((repo / "src" / "lib.rs").exists())
        self.assertTrue((npm / "deep" / "out.bin").exists())

    def test_rejects_case_variants_and_symlinked_protected_trees(self) -> None:
        target = self.generated(self.base / "work" / "target")
        external = self.generated(self.base / "external-cache")
        (self.home / ".cache").symlink_to(external)
        variant = str(target).replace("/work/", "/WORK/")
        case_insensitive = os.path.exists(variant)

        code, _, targets = self.run_helper("check", variant, str(external))

        self.assertEqual(code, 0)
        self.assertIn("protected path", targets[str(external)]["reason"])
        if case_insensitive:
            self.assertIn("on-disk spelling", targets[variant]["reason"])

    def test_live_process_blocks_removal(self) -> None:
        target = self.generated(self.base / "work" / "target")
        self.set_processes({101: ["/dev/null"], 202: [str(target / "deep")]})

        code, _, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 0)
        self.assertIn("in use by pids [202]", targets[str(target)]["reason"])
        self.assertTrue(target.exists())

    def test_process_inspection_failures_fail_closed(self) -> None:
        target = self.generated(self.base / "work" / "target")
        for setup in ("lsof-error", "uninspectable", "empty", "malformed"):
            with self.subTest(setup):
                self.lsof_exit = "1" if setup == "lsof-error" else "0"
                if setup == "uninspectable":
                    self.set_processes({101: ["/dev/null"]}, missing_own=[303])
                elif setup == "empty":
                    self.set_processes({})
                    self.ps_output.write_text(f"101 {os.getuid()} S\n")
                elif setup == "malformed":
                    self.lsof_output.write_text("pnot-a-pid\nn/dev/null\n")

                code, report, targets = self.run_helper("remove", str(target))

                self.assertEqual(code, 1)
                self.assertTrue(report["errors"])
                self.assertEqual(targets[str(target)]["status"], "skipped")
                self.assertTrue(target.exists())

    def test_other_user_processes_are_reported_not_required(self) -> None:
        target = self.generated(self.base / "work" / "target")
        self.set_processes({101: ["/dev/null"]}, other_users=[1, 2])

        code, report, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 0, report)
        self.assertEqual(report["uninspected_other_user_processes"], 2)
        self.assertEqual(targets[str(target)]["status"], "removed")

    def test_removes_read_only_tree_without_touching_outside(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("durable")
        outside.chmod(0o555)
        target = self.generated(self.base / "work" / "target")
        (target / "deep" / "nested").mkdir()
        (target / "deep" / "nested" / "f").write_text("x")
        (target / "deep" / "nested").chmod(0o555)
        (target / "deep" / "outside-link").symlink_to(outside)
        (target / "deep").chmod(0o555)
        target.chmod(0o555)

        code, report, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 0, report)
        self.assertEqual(targets[str(target)]["status"], "removed")
        self.assertFalse(target.exists())
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o555)

    def test_remove_failure_is_reported(self) -> None:
        target = self.generated(self.base / "work" / "target")
        parent = target.parent
        parent.chmod(0o555)

        code, report, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 1)
        self.assertEqual(targets[str(target)]["status"], "error")
        self.assertIn(str(target), report["errors"][0])
        self.assertTrue(target.exists())

    def test_recheck_failure_is_reported(self) -> None:
        target = self.generated(self.base / "work" / "target")
        self.lsof_fail_on = "2"

        code, report, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 1)
        self.assertTrue(report["errors"])
        self.assertEqual(targets[str(target)]["status"], "skipped")
        self.assertTrue(target.exists())

    def test_free_space_failure_prevents_removal(self) -> None:
        target = self.generated(self.base / "work" / "target")
        self.home = self.base / "missing-home"

        code, report, targets = self.run_helper("remove", str(target))

        self.assertEqual(code, 1)
        self.assertTrue(any("df failed" in error for error in report["errors"]))
        self.assertEqual(targets[str(target)]["status"], "skipped")
        self.assertTrue(target.exists())

    def test_target_measurement_failure_prevents_batch_removal(self) -> None:
        target = self.generated(self.base / "work" / "target")
        failed = self.generated(self.base / "work" / "failed")
        self.du_failure_path = str(failed)
        fake_du = self.bin / "du"
        fake_du.write_text("""#!/bin/sh
if [ "$2" = "$FAKE_DU_FAILURE_PATH" ]; then
  echo 'measurement failed' >&2
  exit 1
fi
printf '64\\t%s\\n' "$2"
""")
        fake_du.chmod(0o755)

        code, report, targets = self.run_helper("remove", str(target), str(failed))

        self.assertEqual(code, 1)
        self.assertTrue(any(str(failed) in error for error in report["errors"]))
        self.assertEqual(targets[str(failed)]["status"], "error")
        self.assertEqual(targets[str(target)]["status"], "skipped")
        self.assertTrue(target.exists())
        self.assertTrue(failed.exists())

    def test_bazel_orphans(self) -> None:
        def base(
            name: str, workspace: Path | str | None = None, pid: int | None = None
        ) -> Path:
            path = self.generated(self.bazel_root / name)
            if workspace is not None:
                (path / "DO_NOT_BUILD_HERE").write_text(str(workspace))
            if pid is not None:
                (path / "server").mkdir()
                (path / "server" / "server.pid.txt").write_text(str(pid))
            return path

        dead = subprocess.Popen(["true"])
        dead.wait()
        gone = self.base / "deleted-worktree"
        live_workspace = self.base / "live-worktree"
        live_workspace.mkdir()
        orphan = base("a" * 32, gone, pid=dead.pid)
        (orphan / "deep").chmod(0o555)
        kept = {
            base("b" * 32, live_workspace): None,
            base("c" * 32): "DO_NOT_BUILD_HERE unreadable",
            base("d" * 32, gone, pid=os.getpid()): "running",
            base("e" * 32, "relative/path"): "absolute workspace",
            base("not-a-hash", gone): None,
            base("install", gone): None,
            base("cache", gone): None,
        }

        code, _, report_only = self.run_helper("bazel-orphans")
        self.assertEqual(code, 0)
        self.assertEqual(report_only[str(orphan)]["status"], "eligible")
        self.assertEqual(report_only[str(orphan)]["workspace"], str(gone))
        self.assertTrue(orphan.exists())

        code, _, targets = self.run_helper("bazel-orphans", "--remove")

        self.assertEqual(code, 0)
        self.assertEqual(targets[str(orphan)]["status"], "removed")
        self.assertFalse(orphan.exists())
        for path, reason in kept.items():
            self.assertTrue(path.exists(), path)
            if reason:
                self.assertIn(reason, targets[str(path)]["reason"])
            else:
                self.assertNotIn(str(path), targets)


if __name__ == "__main__":
    unittest.main()
