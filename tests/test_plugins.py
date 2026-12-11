from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]

PLUGINS_SPEC = importlib.util.spec_from_file_location("dotfiles_plugins", ROOT / "scripts/plugins.py")
assert PLUGINS_SPEC and PLUGINS_SPEC.loader
PLUGINS = importlib.util.module_from_spec(PLUGINS_SPEC)
PLUGINS_SPEC.loader.exec_module(PLUGINS)

INSTALL_SPEC = importlib.util.spec_from_file_location("dotfiles_install", ROOT / "scripts/install.py")
assert INSTALL_SPEC and INSTALL_SPEC.loader
INSTALL = importlib.util.module_from_spec(INSTALL_SPEC)
INSTALL_SPEC.loader.exec_module(INSTALL)


def make_fixture_repo(directory: Path, content: str = "let g:original = 1\n") -> str:
    subprocess.run(["git", "init", "--quiet", str(directory)], check=True)
    plugin = directory / "plugin/main.vim"
    plugin.parent.mkdir(parents=True, exist_ok=True)
    plugin.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(directory), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(directory),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--quiet",
            "-m",
            "fixture",
        ],
        check=True,
    )
    return subprocess.check_output(["git", "-C", str(directory), "rev-parse", "HEAD"], text=True).strip()


class PluginVerificationAndInstallTests(unittest.TestCase):
    def test_cached_plugin_git_configuration_cannot_execute_hooks_or_filters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            (source / ".git").mkdir()
            configuration = source / ".git/config"
            for extension in (
                "\tfsmonitor = unreviewed-command\n",
                "[filter \"custom\"]\n\tclean = unreviewed-command\n",
                "[remote \"origin\"]\n\turl = https://example.invalid/repo.git\n",
            ):
                configuration.write_text("[core]\n\trepositoryformatversion = 0\n\tbare = false\n" + extension)
                with patch.object(PLUGINS.subprocess, "run") as commands:
                    self.assertFalse(PLUGINS.verified_plugin(source, "0" * 40))
                    commands.assert_not_called()
            with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_TRACE": "1", "GIT_TEMPLATE_DIR": "/unreviewed"}):
                environment = PLUGINS.plugin_git_environment()
            self.assertNotIn("GIT_CONFIG_COUNT", environment)
            self.assertNotIn("GIT_TRACE", environment)
            self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)
            self.assertEqual(environment["GIT_CONFIG_SYSTEM"], os.devnull)
            self.assertEqual(environment["GIT_TEMPLATE_DIR"], "")
            self.assertEqual(environment["GIT_NO_REPLACE_OBJECTS"], "1")

    def test_standard_user_windows_core_symlinks_false_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary) / "checkout"
            commit = make_fixture_repo(checkout)
            config = checkout / ".git/config"
            config.write_text(
                "[core]\n\trepositoryformatversion = 0\n\tfilemode = false\n\tbare = false\n"
                "\tlogallrefupdates = true\n\tsymlinks = false\n\tignorecase = true\n",
                encoding="utf-8",
            )
            self.assertTrue(PLUGINS.verified_plugin(checkout, commit))
            config.write_text(
                "[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tsymlinks = maybe\n",
                encoding="utf-8",
            )
            self.assertFalse(PLUGINS.verified_plugin(checkout, commit))

    def test_pinned_plugin_rejects_ignored_executable_files_without_deleting_them(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary) / "checkout"
            commit = make_fixture_repo(checkout)
            self.assertTrue(PLUGINS.verified_plugin(checkout, commit))
            ignored = checkout / "plugin/personal.vim"
            ignored.write_text("let g:personal = 1\n", encoding="utf-8")
            (checkout / ".git/info/exclude").write_text("plugin/personal.vim\n", encoding="utf-8")
            self.assertFalse(PLUGINS.verified_plugin(checkout, commit))
            self.assertEqual(ignored.read_text(encoding="utf-8"), "let g:personal = 1\n")

    def test_pinned_plugin_ignores_cached_index_flags_and_preserves_changes(self) -> None:
        for flag, expected in (("--assume-unchanged", "h"), ("--skip-worktree", "S")):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as temporary:
                checkout = Path(temporary) / "checkout"
                commit = make_fixture_repo(checkout)
                self.assertTrue(PLUGINS.verified_plugin(checkout, commit))
                subprocess.run(["git", "-C", str(checkout), "update-index", flag, "plugin/main.vim"], check=True)
                plugin = checkout / "plugin/main.vim"
                plugin.write_text("let g:personal_change = 1\n", encoding="utf-8")
                self.assertFalse(PLUGINS.verified_plugin(checkout, commit))
                self.assertEqual(plugin.read_text(encoding="utf-8"), "let g:personal_change = 1\n")
                index_state = subprocess.check_output(["git", "-C", str(checkout), "ls-files", "-v"], text=True)
                self.assertTrue(index_state.startswith(expected + " "), index_state)

                home = Path(temporary) / "home"
                home.mkdir()
                cache = PLUGINS.plugin_cache_dir(home)
                cache.mkdir(parents=True)
                source = cache / f"fixture-{commit}"
                checkout.rename(source)
                manifest = Path(temporary) / "plugins.json"
                manifest.write_text(
                    json.dumps({"fixture": {"commit": commit, "url": "https://github.com/example/fixture.git"}}),
                    encoding="utf-8",
                )
                with self.assertRaises(RuntimeError):
                    PLUGINS.fetch_plugins(home, manifest_path=manifest)
                installed, missing, conflicts = INSTALL.install_plugins(home, manifest_path=manifest)
                self.assertEqual(installed, [])
                self.assertEqual(missing, [])
                self.assertEqual(len(conflicts), 1)
                self.assertFalse((home / ".vim/pack/dotfiles/start/fixture").exists())
                self.assertEqual((source / "plugin/main.vim").read_text(encoding="utf-8"), "let g:personal_change = 1\n")

    def test_git_replace_refs_cannot_reinterpret_the_pinned_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary) / "checkout"
            pinned = make_fixture_repo(checkout, "original\n")
            plugin = checkout / "plugin/main.vim"
            plugin.write_text("replacement content\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(checkout), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "replacement",
                ],
                check=True,
            )
            replacement = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
            subprocess.run(["git", "-C", str(checkout), "replace", pinned, replacement], check=True)
            subprocess.run(["git", "-C", str(checkout), "update-ref", "HEAD", pinned], check=True)
            self.assertFalse(PLUGINS.verified_plugin(checkout, pinned))
            self.assertEqual(plugin.read_text(encoding="utf-8"), "replacement content\n")

    def test_fetch_offline_install_missing_diagnostics_and_pin_migration(self) -> None:
        with tempfile.TemporaryDirectory(prefix="plugin spaces ") as temporary:
            base = Path(temporary)
            upstream = base / "upstream-fixture"
            commit_v1 = make_fixture_repo(upstream, "let g:ver = 1\n")
            (upstream / "plugin/main.vim").write_text("let g:ver = 2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(upstream),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "v2",
                ],
                check=True,
            )
            commit_v2 = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()

            home = base / "home dir"
            home.mkdir()
            manifest_v1 = base / "plugins-v1.json"
            manifest_v1.write_text(
                json.dumps({"fixture": {"commit": commit_v1, "url": str(upstream)}}),
                encoding="utf-8",
            )

            # Before fetch: offline install succeeds and reports missing plugin cleanly.
            installed0, missing0, conflicts0 = INSTALL.install_plugins(
                home, manifest_path=manifest_v1, allow_local_urls=True
            )
            self.assertEqual(installed0, [])
            self.assertEqual(conflicts0, [])
            self.assertEqual(len(missing0), 1)
            self.assertIn("fixture", missing0[0])

            # Nonexistent alternate home is created automatically by fetch_plugins.
            fresh_home = base / "nonexistent plugin home" / "nested"
            self.assertFalse(fresh_home.exists())
            PLUGINS.fetch_plugins(fresh_home, manifest_path=manifest_v1, allow_local_urls=True)
            self.assertTrue((PLUGINS.plugin_cache_dir(fresh_home) / f"fixture-{commit_v1}").is_dir())

            # Fetch v1, then offline install twice.
            PLUGINS.fetch_plugins(home, manifest_path=manifest_v1, allow_local_urls=True)
            installed1, missing1, conflicts1 = INSTALL.install_plugins(
                home, manifest_path=manifest_v1, allow_local_urls=True
            )
            self.assertEqual(conflicts1, [])
            self.assertEqual(missing1, [])
            link = home / ".vim/pack/dotfiles/start/fixture"
            self.assertEqual(installed1, [str(link)])
            self.assertTrue(link.is_symlink())
            self.assertEqual((link / "plugin/main.vim").read_text(encoding="utf-8"), "let g:ver = 1\n")

            # Repeat offline install is idempotent.
            installed1b, missing1b, conflicts1b = INSTALL.install_plugins(
                home, manifest_path=manifest_v1, allow_local_urls=True
            )
            self.assertEqual((installed1b, missing1b, conflicts1b), ([str(link)], [], []))

            # Clean upgrade from v1 to v2 retargets managed symlink safely.
            manifest_v2 = base / "plugins-v2.json"
            manifest_v2.write_text(
                json.dumps({"fixture": {"commit": commit_v2, "url": str(upstream)}}),
                encoding="utf-8",
            )
            PLUGINS.fetch_plugins(home, manifest_path=manifest_v2, allow_local_urls=True)
            installed2, missing2, conflicts2 = INSTALL.install_plugins(
                home, manifest_path=manifest_v2, allow_local_urls=True
            )
            self.assertEqual((installed2, missing2, conflicts2), ([str(link)], [], []))
            self.assertEqual((link / "plugin/main.vim").read_text(encoding="utf-8"), "let g:ver = 2\n")

            # Dirty old-pin cache blocks migration and preserves user modification.
            (PLUGINS.plugin_cache_dir(home) / f"fixture-{commit_v2}" / "plugin/main.vim").write_text(
                "let g:user_edit = 1\n", encoding="utf-8"
            )
            installed3, missing3, conflicts3 = INSTALL.install_plugins(
                home, manifest_path=manifest_v1, allow_local_urls=True
            )
            self.assertEqual(installed3, [])
            self.assertEqual(missing3, [])
            self.assertEqual(conflicts3, [str(link)])
            self.assertEqual((link / "plugin/main.vim").read_text(encoding="utf-8"), "let g:user_edit = 1\n")

            # Foreign symlink is never replaced.
            foreign = base / "foreign-plugin"
            foreign.mkdir()
            (foreign / "keep.vim").write_text("foreign\n", encoding="utf-8")
            link.unlink()
            link.symlink_to(foreign)
            installed4, missing4, conflicts4 = INSTALL.install_plugins(
                home, manifest_path=manifest_v1, allow_local_urls=True
            )
            self.assertEqual(installed4, [])
            self.assertEqual(conflicts4, [str(link)])
            self.assertEqual(link.resolve(), foreign.resolve())


if __name__ == "__main__":
    unittest.main()
