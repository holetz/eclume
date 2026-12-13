# ruff: noqa: INP001, S101, S603, S607, D103  # loose tests of the deploy scripts; deploy/ is not a Python package
"""Tests of `publish-desktop.sh` against a temp DEST with a fake `gh`; never a real host or GitHub."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).with_name("publish-desktop.sh")
ALL = ["linux-x86_64", "windows-x86_64"]


def _release(tmp_path: Path, version: str, platforms: list[str]) -> Path:
    """Fake release assets for `version`, with a valid SHA256SUMS."""
    folder = tmp_path / "assets" / version
    folder.mkdir(parents=True)
    (folder / "latest.json").write_text(json.dumps({"version": version, "platforms": {p: {} for p in platforms}}))
    (folder / "instaladores.json").write_text(json.dumps({"version": version}))
    (folder / "INSTALACAO.md").write_text(f"install {version}\n")
    sums = "".join(
        f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n"
        for n in ("latest.json", "instaladores.json", "INSTALACAO.md")
    )
    (folder / "SHA256SUMS").write_text(sums)
    return folder


def _run(tmp_path: Path, dest: Path, version: str, **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(
        '#!/usr/bin/env bash\n[ "$1 $2" = "release download" ] || exit 1\n'
        f'cp "{tmp_path}/assets/${{3#desktop-v}}"/* "${{@: -1}}"/\n'
    )
    gh.chmod(0o755)
    full_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DEST": str(dest), **env}
    return subprocess.run(
        ["bash", str(SCRIPT), f"desktop-v{version}"], env=full_env, capture_output=True, text=True, check=False
    )


def _setup(tmp_path: Path, new_platforms: list[str]) -> tuple[Path, str]:
    dest = tmp_path / "dest"
    dest.mkdir()
    _release(tmp_path, "1.0.0", ALL)
    assert _run(tmp_path, dest, "1.0.0").returncode == 0
    _release(tmp_path, "1.1.0", new_platforms)
    return dest, (dest / "latest.json").read_text()


def test_root_swap_refused_when_a_platform_is_dropped(tmp_path: Path) -> None:
    dest, before = _setup(tmp_path, ["linux-x86_64"])
    result = _run(tmp_path, dest, "1.1.0")
    assert result.returncode != 0
    assert "windows-x86_64" in result.stderr
    assert (dest / "latest.json").read_text() == before
    assert json.loads((dest / "instaladores.json").read_text())["version"] == "1.0.0"
    assert (dest / "INSTALACAO.md").read_text() == "install 1.0.0\n"


def test_force_overrides_the_platform_check(tmp_path: Path) -> None:
    dest, _ = _setup(tmp_path, ["linux-x86_64"])
    assert _run(tmp_path, dest, "1.1.0", FORCE="1").returncode == 0
    assert json.loads((dest / "latest.json").read_text())["version"] == "1.1.0"


def test_complete_release_swaps(tmp_path: Path) -> None:
    dest, _ = _setup(tmp_path, ALL)
    assert _run(tmp_path, dest, "1.1.0").returncode == 0
    assert json.loads((dest / "latest.json").read_text())["version"] == "1.1.0"


def _tree(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_same_version_republish_without_a_platform_is_refused_before_touching_the_folder(tmp_path: Path) -> None:
    dest, before = _setup(tmp_path, ALL)
    folder_before = _tree(dest / "1.0.0")
    (tmp_path / "assets" / "1.0.0").rename(tmp_path / "assets" / "1.0.0.full")
    _release(tmp_path, "1.0.0", ["linux-x86_64"])
    result = _run(tmp_path, dest, "1.0.0")
    assert result.returncode != 0
    assert "windows-x86_64" in result.stderr
    assert _tree(dest / "1.0.0") == folder_before
    assert (dest / "latest.json").read_text() == before
    assert not [p for p in dest.iterdir() if p.name.startswith(".downloading-")]


def test_root_with_null_platforms_does_not_crash(tmp_path: Path) -> None:
    dest, _ = _setup(tmp_path, ALL)
    (dest / "latest.json").write_text(json.dumps({"version": "1.0.0", "platforms": None}))
    result = _run(tmp_path, dest, "1.1.0")
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    assert json.loads((dest / "latest.json").read_text())["version"] == "1.1.0"
