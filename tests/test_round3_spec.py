import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import check_clean
from shiv import isolated, knowledge, vscode
from shiv.runner import procs, stages, store
from tests import outside_sandbox


class RoundThreeTests(unittest.TestCase):
    def test_launcher_checks_the_resolved_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            shiv_home = base / "shiv"
            review = shiv_home / "reviews" / "one"
            review.mkdir(parents=True)
            outside = base / "outside"
            outside.mkdir()
            link = review / "outside"
            link.symlink_to(outside, target_is_directory=True)

            with (
                mock.patch.object(isolated, "SHIV_HOME", shiv_home),
                mock.patch.object(store, "Store") as database,
                mock.patch.object(isolated, "run_isolated") as run,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                database.return_value.runs.return_value = []
                run.return_value = {"output": "", "problems": [], "exit": 0}
                for folder in (outside, link):
                    with self.subTest(folder=folder):
                        self.assertEqual(
                            isolated.main(["-C", str(folder), "--", "/usr/bin/true"]),
                            2,
                        )
                run.assert_not_called()
                self.assertEqual(
                    isolated.main(["-C", str(review), "--", "/usr/bin/true"]), 0
                )
                self.assertEqual(run.call_args.args[1], review)

    def test_knowledge_checks_resolved_glob_matches_before_opening_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "source"
            root.mkdir()
            outside = base / "outside.md"
            outside.write_text("test fixture\n")
            (root / "entry.md").symlink_to(outside)
            source = {"glob": str(root / "*.md"), "required": False}
            original_open = Path.open

            def checked_open(path, *args, **kwargs):
                self.assertNotEqual(path.resolve(), outside)
                return original_open(path, *args, **kwargs)

            with (
                mock.patch.object(knowledge, "sources", return_value=[source]),
                mock.patch.object(knowledge, "_root", return_value=root),
                mock.patch.object(
                    knowledge, "_inside", wraps=knowledge._inside
                ) as inside,
                mock.patch.object(Path, "open", checked_open),
            ):
                knowledge.build()
                inside.assert_any_call(outside, [root])

    def test_knowledge_skips_a_symlink_loop_in_a_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "loop.md").symlink_to("loop.md")
            source = {"glob": str(root / "*.md"), "required": False}
            with (
                mock.patch.object(knowledge, "sources", return_value=[source]),
                mock.patch.object(knowledge, "_root", return_value=root),
            ):
                knowledge.build()

    @outside_sandbox("a nested sandbox")
    def test_linked_worktree_status_reads_only_approved_home_paths(self):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(cwd, *args):
            result = subprocess.run(
                ["git", *args], cwd=cwd, env=env,
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            base = Path(tmp).resolve()
            repo = base / "repo"
            repo.mkdir()
            tree = base / "linked"
            private_file = base / "outside.txt"
            private_file.write_text("test fixture\n")

            git(repo, "init")
            git(repo, "-c", "user.name=Reviewer",
                "-c", "user.email=reviewer@example.invalid",
                "commit", "--allow-empty", "-m", "Initial commit")
            git(repo, "worktree", "add", "--detach", str(tree))
            gitdir = Path(git(tree, "rev-parse", "--absolute-git-dir")).resolve()
            common = (repo / ".git").resolve()

            for pointer in (str(gitdir), os.path.relpath(gitdir, tree)):
                with self.subTest(pointer=pointer):
                    (tree / ".git").write_text(f"gitdir: {pointer}\n")
                    self.assertEqual(git(tree, "status", "--porcelain"), "")

                    # Capture the status request and stop before removal.
                    with mock.patch.object(
                        stages, "run_isolated",
                        return_value={"exit": 1, "problems": [], "output": ""},
                    ) as run:
                        with self.assertRaisesRegex(stages.StageError, "not removed"):
                            # round 4 (Codex): cleanup requires the run's adapter, the trusted repository
                            stages.remove_worktree({"repo": str(repo)}, tree)

                    readable = run.call_args.kwargs["readable"]
                    self.assertEqual(
                        {Path(path).resolve() for path in readable},
                        {tree, gitdir, common},
                    )
                    profile = procs._sbpl([], readable=readable)
                    sandbox = ["/usr/bin/sandbox-exec", "-p", profile]
                    status = subprocess.run(
                        sandbox + run.call_args.args[0], cwd=tree, env=env,
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(status.returncode, 0, status.stderr)
                    self.assertEqual(status.stdout, "")
                    private_read = subprocess.run(
                        sandbox + ["/bin/cat", str(private_file)], cwd=tree,
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertNotEqual(private_read.returncode, 0)

    def test_history_cli_checks_each_published_ref_name(self):
        oid = "a" * 40
        refs = ("refs/heads/test-blocked-local", "refs/heads/test-blocked-remote")
        stderr = io.StringIO()
        empty_rev_list = subprocess.CompletedProcess(
            args=["git", "rev-list", oid], returncode=0, stdout=b"", stderr=b""
        )
        with (
            mock.patch.object(check_clean, "denylist", return_value=[]),
            mock.patch.object(
                check_clean, "check",
                side_effect=lambda name, data, terms: name in refs,
            ),
            mock.patch.object(
                check_clean.subprocess, "run", return_value=empty_rev_list
            ) as git,
            contextlib.redirect_stderr(stderr),
        ):
            check_clean.main(["--history", oid, "--ref", refs[0], "--ref", refs[1]])

        git.assert_called_once_with(
            ["git", "rev-list", oid], capture_output=True, check=True
        )
        for ref in refs:
            self.assertIn(f"ref {ref}:", stderr.getvalue())

    def test_vscode_disables_git_by_default(self):
        self.assertIs(vscode.SETTINGS["git.enabled"], False)


if __name__ == "__main__":
    unittest.main()
