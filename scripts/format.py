#!/usr/bin/env python3
"""Format Vim buffer input safely, leaving buffer contents untouched on error."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


PRETTIER_FILETYPES = {
    "javascript",
    "javascriptreact",
    "typescript",
    "typescriptreact",
    "yaml",
    "json",
    "markdown",
}


def find_up(start: Path, *relatives: str) -> Path | None:
    for parent in (start, *start.parents):
        for relative in relatives:
            candidate = parent / relative
            if candidate.is_file():
                return candidate
    return None


def project_root(filetype: str, filename: Path) -> Path:
    marker_sets = {
        "go": ("go.mod", "go.work"),
        "rust": ("Cargo.toml", "rustfmt.toml", ".rustfmt.toml"),
        "python": ("pyproject.toml", "ruff.toml", ".ruff.toml", "setup.cfg", "tox.ini"),
        "javascript": ("package.json", "prettier.config.js", ".prettierrc"),
        "javascriptreact": ("package.json", "prettier.config.js", ".prettierrc"),
        "typescript": ("package.json", "prettier.config.js", ".prettierrc"),
        "typescriptreact": ("package.json", "prettier.config.js", ".prettierrc"),
        "yaml": ("package.json", "prettier.config.js", ".prettierrc"),
        "json": ("package.json", "prettier.config.js", ".prettierrc"),
        "markdown": ("package.json", "prettier.config.js", ".prettierrc"),
    }
    markers = marker_sets.get(filetype, ())
    for parent in (filename.parent, *filename.parent.parents):
        if any((parent / marker).exists() for marker in markers):
            return parent
    return filename.parent


def formatter(filetype: str, name: Path, *, windows: bool | None = None) -> list[str] | None:
    is_windows = (os.name == "nt") if windows is None else windows
    parent = name.parent

    if is_windows:
        prettier_rel = ("node_modules/.bin/prettier.cmd", "node_modules/.bin/prettier.exe", "node_modules/.bin/prettier")
        ruff_rel = (".venv/Scripts/ruff.exe", "venv/Scripts/ruff.exe", ".venv/bin/ruff", "venv/bin/ruff")
        black_rel = (".venv/Scripts/black.exe", "venv/Scripts/black.exe", ".venv/bin/black", "venv/bin/black")
        goimports_rel = ("bin/goimports.exe", "bin/goimports")
        gofmt_rel = ("bin/gofmt.exe", "bin/gofmt")
        rustfmt_rel = (".cargo/bin/rustfmt.exe", "bin/rustfmt.exe", ".cargo/bin/rustfmt", "bin/rustfmt")
    else:
        prettier_rel = ("node_modules/.bin/prettier",)
        ruff_rel = (".venv/bin/ruff", "venv/bin/ruff")
        black_rel = (".venv/bin/black", "venv/bin/black")
        goimports_rel = ("bin/goimports",)
        gofmt_rel = ("bin/gofmt",)
        rustfmt_rel = (".cargo/bin/rustfmt", "bin/rustfmt")

    if filetype == "go":
        tool = (
            find_up(parent, *goimports_rel)
            or find_up(parent, *gofmt_rel)
            or shutil.which("goimports")
            or shutil.which("gofmt")
        )
        return [str(tool)] if tool else None

    if filetype == "rust":
        local_rustfmt = find_up(parent, *rustfmt_rel)
        path = str(local_rustfmt) if local_rustfmt else shutil.which("rustfmt")
        return [path, "--emit", "stdout", "--edition", "2021"] if path else None

    if filetype == "python":
        local_ruff = find_up(parent, *ruff_rel)
        if local_ruff:
            return [str(local_ruff), "format", "--stdin-filename", str(name), "-"]
        local_black = find_up(parent, *black_rel)
        if local_black:
            return [str(local_black), "--quiet", "--stdin-filename", str(name), "-"]
        ruff = shutil.which("ruff")
        if ruff:
            return [ruff, "format", "--stdin-filename", str(name), "-"]
        black = shutil.which("black")
        return [black, "--quiet", "--stdin-filename", str(name), "-"] if black else None

    if filetype in PRETTIER_FILETYPES:
        local_prettier = find_up(parent, *prettier_rel)
        prettier = str(local_prettier) if local_prettier else shutil.which("prettier")
        return [prettier, "--stdin-filepath", str(name)] if prettier else None

    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--filetype", required=True)
    parser.add_argument("--name", required=True, type=Path)
    args = parser.parse_args()
    resolved_name = args.name.expanduser().resolve(strict=False)
    command = formatter(args.filetype, resolved_name)
    if command is None or not command[0]:
        print(
            f"No formatter configured for filetype {args.filetype!r} or required tool is missing.",
            file=sys.stderr,
        )
        return 2
    try:
        result = subprocess.run(
            command,
            input=sys.stdin.buffer.read(),
            capture_output=True,
            check=False,
            cwd=project_root(args.filetype, resolved_name),
        )
    except OSError as exc:
        print(f"Could not start formatter: {exc}", file=sys.stderr)
        return 2
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        print(
            f"Formatter failed ({result.returncode}); buffer was not changed. {message}",
            file=sys.stderr,
        )
        return result.returncode
    sys.stdout.buffer.write(result.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
