from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORMAT = ROOT / "scripts/format.py"
SPEC = importlib.util.spec_from_file_location("dotfiles_format", FORMAT)
assert SPEC and SPEC.loader
FORMAT_MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FORMAT_MOD)


def executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(0o755)


class FormatterTests(unittest.TestCase):
    def test_supported_filetypes_choose_deterministic_tools(self) -> None:
        with tempfile.TemporaryDirectory(prefix="project with spaces ") as name:
            project = Path(name)
            cases = {
                "go": "gofmt",
                "rust": "rustfmt",
                "python": "ruff",
                "javascript": "prettier",
                "javascriptreact": "prettier",
                "typescript": "prettier",
                "typescriptreact": "prettier",
                "yaml": "prettier",
                "json": "prettier",
                "markdown": "prettier",
            }
            for filetype, tool in cases.items():
                filename = project / "file with spaces.txt"
                filename.touch()
                env = os.environ.copy()
                fake_bin = project / "fake-bin"
                fake_bin.mkdir(exist_ok=True)
                fake_tool = project / ".cargo/bin/rustfmt" if filetype == "rust" else fake_bin / tool
                executable(fake_tool, "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())\n")
                env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
                result = subprocess.run(
                    [sys.executable, str(FORMAT), "--filetype", filetype, "--name", str(filename)],
                    input="sample\n",
                    text=True,
                    capture_output=True,
                    env=env,
                )
                self.assertEqual(result.returncode, 0, f"{filetype}: {result.stderr}")
                self.assertEqual(result.stdout, "sample\n")

    def test_windows_project_local_launcher_discovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="win project spaces ") as name:
            project = Path(name)
            src_dir = project / "sub dir"
            src_dir.mkdir()
            cases = (
                ("python", ".venv/Scripts/ruff.exe", src_dir / "app.py"),
                ("python", ".venv/Scripts/black.exe", src_dir / "app2.py"),
                ("typescriptreact", "node_modules/.bin/prettier.cmd", src_dir / "view.tsx"),
                ("go", "bin/goimports.exe", src_dir / "main.go"),
                ("rust", ".cargo/bin/rustfmt.exe", src_dir / "lib.rs"),
            )
            for filetype, relative, target_file in cases:
                with self.subTest(filetype=filetype, relative=relative):
                    if relative.endswith("black.exe"):
                        ruff_path = project / ".venv/Scripts/ruff.exe"
                        if ruff_path.exists():
                            ruff_path.unlink()
                    launcher = project / relative
                    launcher.parent.mkdir(parents=True, exist_ok=True)
                    launcher.write_text("stub\n")
                    cmd = FORMAT_MOD.formatter(filetype, target_file, windows=True)
                    self.assertIsNotNone(cmd)
                    assert cmd is not None
                    self.assertEqual(Path(cmd[0]), launcher)

    def test_project_local_prettier_wins_and_receives_spaced_filename(self) -> None:
        with tempfile.TemporaryDirectory(prefix="project with spaces ") as name:
            project = Path(name)
            filename = project / "src" / "a file.tsx"
            filename.parent.mkdir()
            filename.touch()
            (project / "package.json").write_text("{}\n")
            record = project / "arguments.json"
            cwd_record = project / "formatter-cwd.txt"
            local_prettier = project / "node_modules/.bin/prettier"
            executable(
                local_prettier,
                "import json, os, sys\n"
                "open(os.environ['ARGS_RECORD'], 'w').write(json.dumps(sys.argv[1:]))\n"
                "open(os.environ['CWD_RECORD'], 'w').write(os.getcwd())\n"
                "sys.stdout.buffer.write(sys.stdin.buffer.read().upper())\n",
            )
            env = os.environ.copy()
            env["ARGS_RECORD"] = str(record)
            env["CWD_RECORD"] = str(cwd_record)
            result = subprocess.run(
                [sys.executable, str(FORMAT), "--filetype", "typescriptreact", "--name", str(filename)],
                input="hello\n",
                text=True,
                capture_output=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "HELLO\n")
            args = json.loads(record.read_text())
            self.assertEqual(args[0], "--stdin-filepath")
            self.assertEqual(args[1], str(filename.resolve()))
            self.assertEqual(cwd_record.read_text(), str(project))

    def test_go_prefers_goimports_when_both_tools_are_available(self) -> None:
        with tempfile.TemporaryDirectory(prefix="go project ") as name:
            root = Path(name)
            filename = root / "file.go"
            filename.touch()
            fake_bin = root / "bin"
            for tool in ("goimports", "gofmt"):
                executable(fake_bin / tool, f"import sys\nsys.stdout.write('{tool}')\n")
            env = os.environ.copy()
            env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
            result = subprocess.run(
                [sys.executable, str(FORMAT), "--filetype", "go", "--name", str(filename)],
                input="source\n",
                text=True,
                capture_output=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "goimports")

    def test_real_gofmt_formats_stdin_without_a_dash_filename(self) -> None:
        gofmt = shutil.which("gofmt")
        if not gofmt:
            self.skipTest("gofmt is not installed")
        with tempfile.TemporaryDirectory(prefix="go project ") as name:
            filename = Path(name) / "file with spaces.go"
            filename.touch()
            env = os.environ.copy()
            env["PATH"] = str(Path(gofmt).parent) + os.pathsep + env.get("PATH", "")
            result = subprocess.run(
                [sys.executable, str(FORMAT), "--filetype", "go", "--name", str(filename)],
                input='package main\nfunc main(){println("ok")}\n',
                text=True,
                capture_output=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'package main\n\nfunc main() { println("ok") }\n')

    def test_real_rustfmt_reads_stdin_without_a_dash_filename(self) -> None:
        rustfmt = shutil.which("rustfmt")
        if not rustfmt:
            self.skipTest("rustfmt is not installed")
        with tempfile.TemporaryDirectory(prefix="rust project ") as name:
            filename = Path(name) / "file with spaces.rs"
            filename.touch()
            env = os.environ.copy()
            env["PATH"] = str(Path(rustfmt).parent) + os.pathsep + env.get("PATH", "")
            result = subprocess.run(
                [sys.executable, str(FORMAT), "--filetype", "rust", "--name", str(filename)],
                input='fn main(){println!("ok");}\n',
                text=True,
                capture_output=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'fn main() {\n    println!("ok");\n}\n')

    def test_formatter_failure_and_missing_tool_return_nonzero_without_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="formatter ") as name:
            root = Path(name)
            filename = root / "file.py"
            filename.touch()
            fake_bin = root / "bin"
            executable(fake_bin / "ruff", "import sys\nsys.stderr.write('synthetic failure')\nsys.exit(7)\n")
            env = os.environ.copy()
            env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
            failed = subprocess.run(
                [sys.executable, str(FORMAT), "--filetype", "python", "--name", str(filename)],
                input="unchanged\n",
                text=True,
                capture_output=True,
                env=env,
            )
            self.assertEqual(failed.returncode, 7)
            self.assertEqual(failed.stdout, "")
            self.assertIn("buffer was not changed", failed.stderr)

            empty_path = subprocess.run(
                [sys.executable, str(FORMAT), "--filetype", "python", "--name", str(filename)],
                input="unchanged\n",
                text=True,
                capture_output=True,
                env={"PATH": str(fake_bin)},
            )
            self.assertNotEqual(empty_path.returncode, 0)
            self.assertEqual(empty_path.stdout, "")


class VimFormatIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="vim format spaces ")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "home with spaces"
        self.home.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "DOTFILES_HOME": str(self.home)}
        install = subprocess.run(
            [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(self.home), "--skip-plugins", "--skip-terminfo"],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(install.returncode, 0, install.stderr)

    def test_vim_mappings_and_format_unsaved_buffer_with_project_local_and_failure(self) -> None:
        vim = shutil.which("vim")
        if not vim:
            self.skipTest("Vim is not installed")
        maps_out = Path(self.temp.name) / "vim-maps.txt"
        cmd = (
            "call writefile([maparg('<C-j>', 'n'), string(exists(':Format')), "
            "string(get(g:, 'dotfiles_format_on_save', -1)), string(&mouse)], " + repr(str(maps_out)) + ")"
        )
        res = subprocess.run(
            [vim, "-Nu", str(self.home / ".vimrc"), "-n", "-i", "NONE", "-es", "-c", cmd, "-c", "qa!"],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(maps_out.read_text().splitlines(), ["<C-W>j", "2", "0", "''"])

        # Project-local prettier in a spaced directory formats unsaved buffer.
        project = Path(self.temp.name) / "spaced project"
        source = project / "src files" / "unsaved buffer.tsx"
        source.parent.mkdir(parents=True)
        source.write_text("on-disk\n")
        (project / "package.json").write_text("{}\n")
        executable(
            project / "node_modules/.bin/prettier",
            "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read().upper())\n",
        )
        output = Path(self.temp.name) / "formatted.txt"
        edit = "execute 'edit' fnameescape(" + repr(str(source)) + ")"
        write = "call writefile(getline(1, '$'), " + repr(str(output)) + ")"
        success = subprocess.run(
            [
                vim,
                "-Nu",
                str(self.home / ".vimrc"),
                "-n",
                "-i",
                "NONE",
                "-es",
                "-c",
                edit,
                "-c",
                "call setline(1, ['unsaved', 'buffer'])",
                "-c",
                "Format",
                "-c",
                write,
                "-c",
                "qa!",
            ],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertEqual(output.read_text().splitlines(), ["UNSAVED", "BUFFER"])
        self.assertEqual(source.read_text(), "on-disk\n")

        # Failing formatter keeps unsaved buffer unchanged.
        fake_bin = Path(self.temp.name) / "failing bin"
        executable(fake_bin / "ruff", "import sys\nsys.stderr.write('synthetic failure')\nsys.exit(7)\n")
        py_source = project / "src files" / "unsaved buffer.py"
        py_source.write_text("on-disk\n")
        fail_env = {**self.env, "PATH": str(fake_bin) + os.pathsep + self.env.get("PATH", "")}
        edit_py = "execute 'edit' fnameescape(" + repr(str(py_source)) + ")"
        failure = subprocess.run(
            [
                vim,
                "-Nu",
                str(self.home / ".vimrc"),
                "-n",
                "-i",
                "NONE",
                "-es",
                "-c",
                edit_py,
                "-c",
                "call setline(1, ['still unsaved'])",
                "-c",
                "Format",
                "-c",
                write,
                "-c",
                "qa!",
            ],
            env=fail_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(failure.returncode, 0, failure.stderr)
        self.assertEqual(output.read_text().splitlines(), ["still unsaved"])

    def test_persistent_undo_survives_vim_restart(self) -> None:
        vim = shutil.which("vim")
        if not vim:
            self.skipTest("Vim is not installed")
        source = Path(self.temp.name) / "undo-test.txt"
        result_path = Path(self.temp.name) / "undo-result.txt"
        source.write_text("before\n")
        first = subprocess.run(
            [
                vim,
                "-Nu",
                str(self.home / ".vimrc"),
                "-n",
                "-i",
                "NONE",
                "-es",
                str(source),
                "-c",
                "call setline(1, 'after')",
                "-c",
                "write",
                "-c",
                "qa!",
            ],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        second = subprocess.run(
            [
                vim,
                "-Nu",
                str(self.home / ".vimrc"),
                "-n",
                "-i",
                "NONE",
                "-es",
                str(source),
                "-c",
                "undo",
                "-c",
                "call writefile(getline(1, '$'), " + repr(str(result_path)) + ")",
                "-c",
                "qa!",
            ],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(result_path.read_text().splitlines(), ["before"])


if __name__ == "__main__":
    unittest.main()
