"""Worktree invariants using disposable Git repos and mocked local Postgres calls.

Also runnable without app dependencies: python3 -m unittest discover -s api/src/tests
-p test_worktrees.py. No real third-party services or application database are used.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts import worktree as wt


def allocate_path(path: str) -> dict:
    return wt.allocate(wt.Checkout.find(Path(path)))


class WorktreeTests(unittest.TestCase):
    def setUp(self) -> None:
        # These fixtures model local clones even when pytest runs in a Cloud task.
        runtime = patch.dict(os.environ)
        runtime.start()
        self.addCleanup(runtime.stop)
        for key in (
            "CODEX_CLOUD",
            "CODEX_ENVIRONMENT_ID",
            wt.dev_config.CLOUD_TOKEN,
            wt.dev_config.CLOUD_SETTINGS,
        ):
            os.environ.pop(key, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.main = self.root / "main"
        self.main.mkdir()
        self.git(self.main, "init", "-b", "main")
        self.git(self.main, "config", "user.email", "tests@example.test")
        self.git(self.main, "config", "user.name", "Worktree tests")
        (self.main / ".gitignore").write_text(".env\nnode_modules/\n")
        (self.main / "file.txt").write_text("base\n")
        self.git(self.main, "add", ".")
        self.git(self.main, "commit", "-m", "Initial")
        self.remote = self.root / "remote.git"
        self.git(self.main, "clone", "--bare", str(self.main), str(self.remote))
        self.git(self.main, "remote", "add", "origin", str(self.remote))
        self.git(self.main, "fetch", "origin")

    @staticmethod
    def git(path: Path, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(path), *args], stderr=subprocess.DEVNULL, text=True
        ).strip()

    def checkout(self, name: str = "feature") -> wt.Checkout:
        path = self.root / name
        self.git(self.main, "worktree", "add", "-b", name.replace("/", "-"), str(path))
        return wt.Checkout.find(path)

    def test_external_same_basename_gets_distinct_stable_resources(self) -> None:
        first, second = self.checkout("codex-one/portfolio"), self.checkout("codex-two/portfolio")
        first_state, second_state = wt.allocate(first), wt.allocate(second)
        self.assertNotEqual(first_state["database"], second_state["database"])
        self.assertNotEqual(first_state["test_database"], second_state["test_database"])
        self.assertNotEqual(first_state["api_port"], second_state["api_port"])
        self.assertLessEqual(len(first_state["test_database"]), 63)
        self.assertEqual(wt.allocate(first), first_state)
        moved = self.root / "renamed"
        self.git(self.main, "worktree", "move", str(first.root), str(moved))
        self.assertEqual(wt.allocate(wt.Checkout.find(moved)), first_state)

    def test_concurrent_provisioning_reserves_different_port_pairs(self) -> None:
        checkouts = [self.checkout(f"task-{i}") for i in range(3)]
        with ProcessPoolExecutor(max_workers=3) as pool:
            states = list(pool.map(allocate_path, [str(c.root) for c in checkouts]))
        self.assertEqual(len({state["api_port"] for state in states}), 3)
        self.assertEqual(len({state["web_port"] for state in states}), 3)

    def test_web_pilot_only_writes_assigned_ports_in_new_checkouts(self) -> None:
        source = self.main / wt.WEB_DIR / ".env"
        source.parent.mkdir(parents=True)
        source.write_text("CLERK_SECRET_KEY=synthetic\n")
        ports = set()
        with patch.dict(os.environ, PORTFOLIO_WEB_CONFIG_SOURCE="1password"):
            for name in ("pilot-a", "pilot-b"):
                checkout = self.checkout(name)
                state = wt.allocate(checkout)
                wt.configure_local_files(checkout, state)
                settings = wt.env_settings(checkout.root / wt.WEB_DIR / ".env")
                self.assertEqual(
                    settings,
                    {
                        "VITE_PORT": str(state["web_port"]),
                        "BACKEND_PORT": str(state["api_port"]),
                    },
                )
                ports.update(settings.values())
        self.assertEqual(len(ports), 4)
        self.assertEqual(source.read_text(), "CLERK_SECRET_KEY=synthetic\n")

    def test_managed_worktree_skips_both_credential_files(self) -> None:
        checkout = self.checkout("managed")
        state = wt.allocate(checkout)
        for directory in [self.main, self.main / wt.WEB_DIR]:
            directory.mkdir(exist_ok=True, parents=True)
            (directory / ".env").write_text("CLERK_SECRET_KEY=never-copy\n")
        with patch.dict(os.environ, DEV_CONFIG_SOURCE="1password"):
            wt.configure_local_files(checkout, state)
        self.assertFalse((checkout.root / ".env").exists())
        self.assertFalse((checkout.root / wt.WEB_DIR / ".env").exists())

    def test_saved_source_covers_main_and_linked_checkouts_without_an_export(self) -> None:
        self.git(self.main, "config", "--local", "portfolio.devConfigSource", "1password")
        checkout = self.checkout("no-export")
        state = wt.allocate(checkout)
        with patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True):
            self.assertTrue(wt.managed_checkout(wt.Checkout.find(self.main)))
            self.assertTrue(wt.managed_checkout(checkout))
            wt.configure_local_files(checkout, state)
            for directory in (checkout.root, checkout.root / wt.WEB_DIR):
                file = directory / ".env"
                self.assertFalse(file.exists())
                directory.mkdir(exist_ok=True, parents=True)
                file.write_text("EXISTING=value\n")
            wt.configure_local_files(checkout, state)
            for directory in (checkout.root, checkout.root / wt.WEB_DIR):
                self.assertEqual((directory / ".env").read_text(), "EXISTING=value\n")
            with patch.dict(os.environ, DEV_CONFIG_SOURCE="local"):
                self.assertFalse(wt.managed_checkout(checkout))

    def test_invalid_saved_source_stops_provisioning_before_copy(self) -> None:
        checkout = self.checkout("invalid-source")
        self.git(self.main, "config", "--local", "portfolio.devConfigSource", "typo")
        with patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True):
            with self.assertRaises(wt.WorktreeError):
                wt.configure_local_files(checkout, wt.allocate(checkout))
        self.assertFalse((checkout.root / ".env").exists())

    def test_allocation_avoids_existing_legacy_and_listening_ports(self) -> None:
        legacy = self.checkout("legacy")
        (legacy.root / ".env").write_text("PORT=8010\n")
        new = self.checkout()
        with patch.object(wt, "port_available", side_effect=lambda port: port != 8020):
            state = wt.allocate(new)
        self.assertEqual(state["api_port"], 8030)

    def test_allocation_survives_a_partially_removed_temp_worktree(self) -> None:
        stale = self.checkout("stale")
        new = self.checkout()
        (stale.root / ".git").unlink()
        self.assertIn(stale.root, wt.registered_worktrees(self.main))
        with patch.object(wt, "port_available", return_value=True):
            self.assertEqual(wt.allocate(new)["api_port"], 8010)
        self.assertTrue(stale.git_dir.exists())

    def test_environment_copy_preserves_secrets_and_removes_duplicate_managed_keys(self) -> None:
        source, destination = self.root / "source", self.root / "destination"
        source.write_text("# keep this\nSECRET='private value'\nPORT=8000\nexport PORT=8001\n")
        wt.update_env(source, destination, {"PORT": "8050"})
        self.assertEqual(source.read_text().count("PORT="), 2)
        self.assertEqual(destination.read_text().count("PORT="), 1)
        self.assertIn("SECRET='private value'", destination.read_text())
        destination.write_text(destination.read_text() + "LOCAL_ONLY=keep\n")
        wt.update_env(source, destination, {"PORT": "8050"})
        self.assertIn("LOCAL_ONLY=keep", destination.read_text())
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
        destination.unlink()
        destination.symlink_to(source)
        with self.assertRaises(wt.WorktreeError):
            wt.update_env(source, destination, {"PORT": "8050"})
        self.assertIn("PORT=8000", source.read_text())

    def test_new_worktree_copies_both_portfolio_keys_and_omits_the_ambient_one(self) -> None:
        source, destination = self.root / "source", self.root / "destination"
        ambient = ("OPENROUTER_API_KEY",)
        source.write_text(
            "PORTFOLIO_OPENROUTER_API_KEY=operations\n"
            "PUBLIC_PORTFOLIO_OPENROUTER_API_KEY=public\n"
            " export OPENROUTER_API_KEY=generic\n"
        )
        wt.update_env(source, destination, {"PORT": "8050"}, omit_on_copy=ambient)
        self.assertEqual(
            wt.env_settings(destination),
            {
                "PORT": "8050",
                "PORTFOLIO_OPENROUTER_API_KEY": "operations",
                "PUBLIC_PORTFOLIO_OPENROUTER_API_KEY": "public",
            },
        )
        destination.unlink()
        source.write_text(
            "  export 'OPENROUTER_API_KEY'='generic' # ambient\nPORTFOLIO_OPENROUTER_API_KEY=generic\n"
        )
        with self.assertRaisesRegex(wt.WorktreeError, "separate development credential"):
            wt.update_env(source, destination, {"PORT": "8050"}, omit_on_copy=ambient)
        self.assertFalse(destination.exists())

    def test_once_skips_main_non_git_and_completed_worktrees(self) -> None:
        wt.provision(self.root, once=True)
        wt.provision(self.main, once=True)
        checkout = self.checkout()
        state = wt.allocate(checkout)
        state["provisioned"] = True
        wt.save_state(checkout, state)
        with patch.object(wt, "run_logged") as run:
            wt.provision(checkout.root, once=True)
        run.assert_not_called()

    def test_provision_rejects_node_below_react_router_eight_minimum(self) -> None:
        checkout = self.checkout()
        original = subprocess.run

        def command(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
            if args[0] == ["node", "--version"]:
                return subprocess.CompletedProcess(args[0], 0, stdout="v22.21.0\n")
            return original(*args, **kwargs)

        with (
            patch.object(wt.shutil, "which", return_value="present"),
            patch.object(wt.subprocess, "run", side_effect=command),
            patch.object(wt, "allocate") as allocate,
            self.assertRaisesRegex(wt.WorktreeError, "Node 22.22"),
        ):
            wt.provision(checkout.root)
        allocate.assert_not_called()

    def test_failed_dependency_install_does_not_mark_ready(self) -> None:
        checkout = self.checkout()
        original = subprocess.run
        with (
            patch.object(wt.shutil, "which", return_value="present"),
            patch.object(wt.subprocess, "run", wraps=subprocess.run) as run,
        ):
            # Version probing is the only non-Git subprocess before the mocked install.
            def command(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
                if args[0] == ["node", "--version"]:
                    return subprocess.CompletedProcess(args[0], 0, stdout="v24.0.0\n")
                return original(*args, **kwargs)

            run.side_effect = command
            with patch.object(wt, "run_logged", side_effect=wt.WorktreeError("install failed")):
                with self.assertRaises(wt.WorktreeError):
                    wt.provision(checkout.root)
        self.assertFalse(wt.read_state(checkout)["provisioned"])

    def advance_remote(self) -> str:
        # Keep local main and origin/main stale while the bare remote advances.
        writer = self.root / "writer"
        self.git(self.main, "clone", str(self.remote), str(writer))
        self.git(writer, "config", "user.email", "tests@example.test")
        self.git(writer, "config", "user.name", "Worktree tests")
        (writer / "file.txt").write_text("remote advance\n")
        self.git(writer, "commit", "-am", "Advance remote main")
        self.git(writer, "push", "origin", "main")
        return self.git(writer, "rev-parse", "HEAD")

    def detached(self) -> wt.Checkout:
        target = self.root / "detached"
        self.git(self.main, "worktree", "add", "--detach", str(target), "main")
        return wt.Checkout.find(target)

    def test_new_detached_main_fetches_remote_without_moving_main(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        remote = self.advance_remote()
        checkout = self.detached()
        self.assertTrue(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), remote)
        self.assertEqual(self.git(self.main, "rev-parse", "HEAD"), initial)
        record = json.loads((checkout.git_dir / "portfolio-start-ref.json").read_text())
        self.assertEqual(record["reason"], "fresh-remote-main")
        self.assertFalse(wt.choose_start(checkout))

    def test_refresh_executes_fetched_provisioner_with_original_once_argument(self) -> None:
        self.advance_remote()
        writer = self.root / "writer"
        scripts = writer / "scripts"
        scripts.mkdir()
        provisioner = scripts / "worktree-provision.sh"
        provisioner.write_text('#!/bin/sh\necho "fetched-provisioner $1 $2"\n')
        provisioner.chmod(0o755)
        self.git(writer, "add", ".")
        self.git(writer, "commit", "-m", "New provisioner")
        self.git(writer, "push", "origin", "main")
        checkout = self.detached()
        result = subprocess.run(
            [
                "python3",
                "-c",
                "from pathlib import Path; from scripts import worktree; "
                "import sys; worktree.provision(Path(sys.argv[1]), once=True)",
                str(checkout.root),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"fetched-provisioner {checkout.root} --once", result.stdout)
        self.assertFalse(checkout.state_path.exists())

    def test_refresh_preserves_ignored_file_collisions(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        self.advance_remote()
        writer = self.root / "writer"
        (writer / "collision").write_text("remote tracked file")
        self.git(writer, "add", ".")
        self.git(writer, "commit", "-m", "Track collision")
        self.git(writer, "push", "origin", "main")
        (self.main / ".git/info/exclude").write_text("collision\n")
        checkout = self.detached()
        (checkout.root / "collision").write_text("valuable ignored file")
        with self.assertRaises(wt.WorktreeError):
            wt.choose_start(checkout)
        self.assertEqual((checkout.root / "collision").read_text(), "valuable ignored file")
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)
        self.assertFalse((checkout.git_dir / "portfolio-start-ref.json").exists())

    def test_dirty_new_main_and_failed_fetch_stop_without_marker(self) -> None:
        checkout = self.detached()
        (checkout.root / "file.txt").write_text("valuable edit")
        with self.assertRaisesRegex(wt.WorktreeError, "dirty"):
            wt.choose_start(checkout)
        self.git(checkout.root, "restore", "file.txt")
        self.git(self.main, "remote", "set-url", "origin", str(self.root / "private-missing"))
        with self.assertRaisesRegex(wt.WorktreeError, "fetch") as error:
            wt.choose_start(checkout)
        self.assertNotIn("private-missing", str(error.exception))
        self.assertFalse((checkout.git_dir / "portfolio-start-ref.json").exists())

    def test_existing_worktree_resources_and_explicit_pin_preserve_ref(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        self.advance_remote()
        checkout = self.detached()
        marker = checkout.git_dir / "portfolio-start-ref.json"
        for resource in (".env", ".venv", "node_modules"):
            with self.subTest(resource=resource):
                target = checkout.root / resource
                target.touch()
                self.assertFalse(wt.choose_start(checkout))
                self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)
                target.unlink()
                marker.unlink()
        wt.allocate(checkout)
        self.assertFalse(wt.choose_start(checkout))
        checkout.state_path.unlink()
        with patch.dict(os.environ, {"PORTFOLIO_WORKTREE_KEEP_REF": "1"}):
            self.assertFalse(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)

    def start_reason(self, checkout: wt.Checkout) -> str:
        return json.loads((checkout.git_dir / wt.START_FILE).read_text())["reason"]

    def test_new_attached_branch_fast_forwards_to_remote_main(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        remote = self.advance_remote()
        checkout = self.checkout()
        self.assertTrue(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), remote)
        self.assertEqual(self.git(checkout.root, "symbolic-ref", "--short", "HEAD"), "feature")
        self.assertEqual(self.git(self.main, "rev-parse", "HEAD"), initial)
        self.assertEqual(self.start_reason(checkout), "fresh-remote-main")
        self.assertFalse(wt.choose_start(checkout))

    def test_desktop_branch_without_reflog_ignores_seeded_node_modules(self) -> None:
        remote = self.advance_remote()
        target = self.root / "desktop"
        self.git(
            self.main,
            *("-c", "core.logAllRefUpdates=false"),
            *("worktree", "add", "--no-track", "-b", "claude/desktop", str(target)),
            "origin/main",
        )
        checkout = wt.Checkout.find(target)
        self.assertEqual(wt.reflog(checkout, "HEAD"), [])
        (checkout.root / "node_modules").mkdir()
        self.assertFalse(wt.choose_start(checkout))
        self.assertEqual(self.start_reason(checkout), "existing-resources")
        (checkout.git_dir / wt.START_FILE).unlink()
        (checkout.git_dir / wt.DESKTOP_MARKER).touch()
        self.assertTrue(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), remote)
        self.assertEqual(
            self.git(checkout.root, "symbolic-ref", "--short", "HEAD"), "claude/desktop"
        )

    def test_branch_tracking_remote_main_is_still_a_new_seed(self) -> None:
        remote = self.advance_remote()
        target = self.root / "tracking"
        self.git(self.main, "worktree", "add", "-b", "tracking", str(target), "origin/main")
        checkout = wt.Checkout.find(target)
        self.assertEqual(self.git(target, "config", "branch.tracking.merge"), "refs/heads/main")
        self.assertTrue(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), remote)

    def test_feature_branches_and_existing_detached_history_are_preserved(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        remote = self.advance_remote()

        committed = self.checkout("committed")
        self.git(committed.root, "commit", "--allow-empty", "-m", "Feature work")
        work = self.git(committed.root, "rev-parse", "HEAD")
        self.assertFalse(wt.choose_start(committed))
        self.assertEqual(self.git(committed.root, "rev-parse", "HEAD"), work)

        # A commit followed by a reset back to main is still a used branch.
        rewound = self.checkout("rewound")
        self.git(rewound.root, "commit", "--allow-empty", "-m", "Abandoned")
        self.git(rewound.root, "reset", "--hard", initial)
        self.assertFalse(wt.choose_start(rewound))

        tracking = self.checkout("tracking")
        self.git(tracking.root, "config", "branch.tracking.remote", "origin")
        self.git(tracking.root, "config", "branch.tracking.merge", "refs/heads/release")
        self.assertFalse(wt.choose_start(tracking))

        published = self.checkout("published")
        self.git(published.root, "push", "origin", "published")
        self.git(self.main, "fetch", "origin", "published:refs/remotes/origin/published")
        self.assertFalse(wt.choose_start(published))

        edited = self.checkout("edited")
        (edited.root / "file.txt").write_text("work in progress")
        self.assertFalse(wt.choose_start(edited))
        self.assertEqual(self.start_reason(edited), "uncommitted-changes")
        self.assertEqual((edited.root / "file.txt").read_text(), "work in progress")

        for checkout in (committed, rewound, tracking, published):
            self.assertEqual(self.start_reason(checkout), "selected-ref")
        for checkout in (rewound, tracking, published, edited):
            self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)

        checkout = self.detached()
        self.git(self.main, "fetch", "origin")
        self.git(checkout.root, "switch", "--detach", remote)
        self.git(checkout.root, "switch", "--detach", initial)
        self.assertFalse(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)

    def test_branch_seeded_from_unpushed_local_main_keeps_those_commits(self) -> None:
        self.advance_remote()
        self.git(self.main, "commit", "--allow-empty", "-m", "Unpushed local main")
        local = self.git(self.main, "rev-parse", "HEAD")
        checkout = self.checkout()
        self.assertFalse(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), local)
        self.assertEqual(self.start_reason(checkout), "ahead-of-remote-main")

    def test_attached_refresh_preserves_ignored_file_collisions(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        self.advance_remote()
        writer = self.root / "writer"
        (writer / "collision").write_text("remote tracked file")
        self.git(writer, "add", ".")
        self.git(writer, "commit", "-m", "Track collision")
        self.git(writer, "push", "origin", "main")
        (self.main / ".git/info/exclude").write_text("collision\n")
        checkout = self.checkout()
        (checkout.root / "collision").write_text("valuable ignored file")
        with self.assertRaises(wt.WorktreeError):
            wt.choose_start(checkout)
        self.assertEqual((checkout.root / "collision").read_text(), "valuable ignored file")
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)
        self.assertFalse((checkout.git_dir / wt.START_FILE).exists())

    def test_created_worktree_keeps_its_explicit_base(self) -> None:
        initial = self.git(self.main, "rev-parse", "HEAD")
        self.advance_remote()
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.main)
        with patch.object(wt, "provision"):
            wt.create("pinned", initial)
        checkout = wt.Checkout.find(self.main / ".claude/worktrees/pinned")
        self.assertEqual(self.start_reason(checkout), "created")
        self.assertFalse(wt.choose_start(checkout))
        self.assertEqual(self.git(checkout.root, "rev-parse", "HEAD"), initial)

    def test_claude_hook_provisions_session_worktree_from_main_checkout(self) -> None:
        hook = Path(wt.__file__).parents[1] / ".claude/hooks/worktree-provision.sh"
        checkout = self.checkout()
        scripts = checkout.root / "scripts"
        scripts.mkdir()
        provisioner = scripts / "worktree-provision.sh"
        provisioner.write_text('#!/bin/sh\necho "provision $1 $2"\n')
        provisioner.chmod(0o755)

        def run(cwd: Path, payload: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["bash", str(hook)], cwd=cwd, input=payload, capture_output=True, text=True
            )

        # Desktop worktree sessions run hooks in the main checkout.
        result = run(self.main, json.dumps({"cwd": str(checkout.root / "scripts")}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"provision {checkout.root} --once")
        result = run(checkout.root, "")
        self.assertEqual(result.stdout.strip(), f"provision {checkout.root} --once")
        for cwd in (self.main, self.root):
            result = run(cwd, json.dumps({"cwd": str(cwd)}))
            self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_creation_fetches_remote_main_even_with_different_origin_head(self) -> None:
        remote = self.advance_remote()
        self.git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/other")
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.main)
        with patch.object(wt, "provision") as provision:
            wt.create("fresh", None)
        target = self.main / ".claude/worktrees/fresh"
        self.assertEqual(self.git(target, "rev-parse", "HEAD"), remote)
        provision.assert_called_once_with(target)

    def test_runtime_wrapper_activates_installed_nvm_node_only_for_child(self) -> None:
        wrapper = Path(wt.__file__).with_name("worktree-run.sh")
        old_bin, new_bin, nvm = (self.root / name for name in ("old", "new", "nvm"))
        for directory in (old_bin, new_bin, nvm):
            directory.mkdir()
        (old_bin / "node").write_text("#!/bin/sh\nexit 1\n")
        (new_bin / "node").write_text('#!/bin/sh\n[ "$1" = -e ] && exit 0\necho selected-node\n')
        for node in (old_bin / "node", new_bin / "node"):
            node.chmod(0o755)
        (nvm / "nvm.sh").write_text(f'nvm() {{ export PATH="{new_bin}:$PATH"; }}\n')
        env = dict(os.environ, PATH=f"{old_bin}:{os.environ['PATH']}", NVM_DIR=str(nvm))
        result = subprocess.run(
            ["bash", str(wrapper), "node", "--version"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "selected-node")
        self.assertTrue(env["PATH"].startswith(str(old_bin)))
        (nvm / "nvm.sh").unlink()
        result = subprocess.run(
            ["bash", str(wrapper), "node", "--version"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Node 22.23.4+", result.stderr)

    def test_macos_gui_runtime_selects_brew_python_and_preserves_overrides(self) -> None:
        wrapper = Path(wt.__file__).with_name("worktree-run.sh")
        gui_bin = self.root / "Xcode.app/Contents/Developer/usr/bin"
        prefix = self.root / "homebrew"
        bundle = prefix / "etc/ca-certificates/cert.pem"
        bundle.parent.mkdir(parents=True)
        bundle.touch()
        # Stand-ins let Linux CI exercise the macOS launcher's real PATH resolution.
        for path, body in (
            (gui_bin / "uname", "echo Darwin"),
            (gui_bin / "node", "exit 0"),
            (gui_bin / "python3", "exit 1"),
            (prefix / "bin/brew", "exit 0"),
            (prefix / "bin/python3", 'echo "$SSL_CERT_FILE"; command -v uv; command -v psql'),
            (prefix / "opt/libpq/bin/psql", "exit 0"),
            (self.root / ".local/bin/uv", "exit 0"),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        (gui_bin / "bash").symlink_to("/bin/bash")
        (gui_bin / "dirname").symlink_to("/usr/bin/dirname")
        env = {
            "HOME": str(self.root),
            "PATH": str(gui_bin),
            "HOMEBREW_PREFIX": str(prefix),
        }
        output = subprocess.check_output([wrapper, "python3"], env=env, text=True)
        self.assertEqual(
            output.splitlines(),
            list(map(str, (bundle, self.root / ".local/bin/uv", prefix / "opt/libpq/bin/psql"))),
        )
        venv = self.root / "venv/bin"
        venv.mkdir(parents=True)
        (venv / "python3").write_text('#!/bin/sh\necho "venv $SSL_CERT_FILE"\n')
        (venv / "python3").chmod(0o755)
        env.update(PATH=f"{venv}:{env['PATH']}", SSL_CERT_FILE="/explicit/ca.pem")
        output = subprocess.check_output([wrapper, "python3"], env=env, text=True)
        self.assertEqual(output.strip(), "venv /explicit/ca.pem")

    def test_tampered_state_cannot_target_shared_database(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        state["database"] = "portfolio"
        checkout.state_path.write_text(json.dumps(state))
        with self.assertRaises(wt.WorktreeError), patch.object(wt, "sql") as sql:
            wt.cleanup(checkout)
        sql.assert_not_called()

    def test_existing_unowned_database_is_never_adopted(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        with patch.object(wt, "sql", side_effect=["1", "wrong-owner"]) as sql:
            with self.assertRaises(wt.WorktreeError):
                wt.prepare_database(checkout, state)
        self.assertFalse(any("CREATE" in call.args[0] for call in sql.call_args_list))

    def test_source_schema_check_rejects_revisions_absent_from_branch(self) -> None:
        checkout = self.checkout()
        versions = checkout.root / "api/src/database/migrations/versions"
        versions.mkdir(parents=True)
        (versions / "one.py").write_text("revision: str = 'known'\n")
        with patch.object(wt, "sql", side_effect=["alembic_version", "old-removed-revision"]):
            self.assertFalse(wt.source_schema_compatible(checkout))
        with patch.object(wt, "sql", side_effect=["alembic_version", "known"]):
            self.assertTrue(wt.source_schema_compatible(checkout))

    def test_divergent_source_uses_fresh_database_without_dumping(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        with (
            patch.object(wt, "sql", side_effect=["", "", "", "1"]),
            patch.object(wt, "source_schema_compatible", return_value=False),
            patch.object(wt.subprocess, "run") as run,
            patch.object(wt, "run_logged") as migrate,
        ):
            wt.prepare_database(checkout, state)
        run.assert_not_called()
        self.assertEqual(migrate.call_count, 2)
        self.assertTrue(wt.read_state(checkout)[state["database"] + "_initialized"])

    def test_failed_snapshot_is_not_marked_initialized(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        with (
            patch.object(wt, "sql", side_effect=["", "", "", "1"]),
            patch.object(wt, "source_schema_compatible", return_value=True),
            patch.object(wt.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)),
        ):
            with self.assertRaises(wt.WorktreeError):
                wt.prepare_database(checkout, state)
        self.assertNotIn(state["database"] + "_initialized", wt.read_state(checkout))

    def test_busy_second_database_prevents_any_drop(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        owner = "portfolio-worktree:" + state["owner"]
        with patch.object(wt, "sql", side_effect=["1", owner, "", "1", owner, "1"]) as sql:
            with self.assertRaises(wt.WorktreeError):
                wt.cleanup(checkout)
        self.assertFalse(any("DROP" in call.args[0] for call in sql.call_args_list))

    def test_cleanup_refuses_active_database(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        with patch.object(
            wt, "sql", side_effect=["1", "portfolio-worktree:" + state["owner"], "1"]
        ) as sql:
            with self.assertRaises(wt.WorktreeError):
                wt.cleanup(checkout)
        self.assertFalse(any("DROP" in call.args[0] for call in sql.call_args_list))

    def test_cleanup_dry_run_has_no_database_calls(self) -> None:
        checkout = self.checkout()
        wt.allocate(checkout)
        with patch.object(wt, "sql") as sql:
            wt.cleanup(checkout, dry_run=True)
        sql.assert_not_called()

    def test_dirty_worktree_cannot_release_resources(self) -> None:
        checkout = self.checkout()
        wt.allocate(checkout)
        (checkout.root / "unsaved.txt").write_text("valuable work")
        with patch.object(wt, "cleanup") as cleanup:
            with self.assertRaises(wt.WorktreeError):
                wt.remove(checkout)
        cleanup.assert_not_called()
        self.assertTrue(checkout.root.exists())

    def test_unmerged_clean_commits_cannot_be_removed(self) -> None:
        checkout = self.checkout()
        (checkout.root / "file.txt").write_text("new work")
        self.git(checkout.root, "commit", "-am", "Unmerged")
        with patch.object(wt, "cleanup") as cleanup:
            with self.assertRaises(wt.WorktreeError):
                wt.remove(checkout)
        cleanup.assert_not_called()

    def test_new_commit_after_merge_marker_blocks_cleanup(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        state["cleanup"] = {
            "merge_commit": self.git(self.main, "rev-parse", "HEAD"),
            "head": self.git(checkout.root, "rev-parse", "HEAD"),
        }
        wt.save_state(checkout, state)
        (checkout.root / "file.txt").write_text("more work")
        self.git(checkout.root, "commit", "-am", "Later work")
        with patch.object(wt, "cleanup") as cleanup:
            with self.assertRaises(wt.WorktreeError):
                wt.remove(checkout)
        cleanup.assert_not_called()

    def test_merged_checkout_can_be_removed_and_branch_is_retained(self) -> None:
        checkout = self.checkout()
        with patch.object(wt, "cleanup") as cleanup:
            wt.remove(checkout)
        cleanup.assert_called_once()
        self.assertFalse(checkout.root.exists())
        self.git(self.main, "rev-parse", "--verify", "feature")

    def test_test_runner_matches_unhosted_ci_without_loading_dotenv(self) -> None:
        checkout = self.checkout()
        state = wt.allocate(checkout)
        with patch.dict(os.environ, {"RAILWAY_ENVIRONMENT_NAME": "production"}):
            env = wt.runtime_env(state, testing=True)
        self.assertNotIn("RAILWAY_ENVIRONMENT_NAME", env)
        self.assertEqual(env["PYTHON_DOTENV_DISABLED"], "1")
        self.assertTrue(env["DATABASE_URL"].endswith(state["test_database"]))
        self.assertFalse(env["DATABASE_URL"].endswith(state["database"]))

    def test_database_environment_ignores_inherited_remote_connection(self) -> None:
        with patch.dict(os.environ, {"PGHOST": "production.example", "PGSERVICE": "prod"}):
            env = wt.database_env("portfolio_wt_test")
        self.assertEqual(env["PGHOST"], "127.0.0.1")
        self.assertNotIn("PGSERVICE", env)
        self.assertEqual(env["PGDATABASE"], "portfolio_wt_test")


if __name__ == "__main__":
    unittest.main()
