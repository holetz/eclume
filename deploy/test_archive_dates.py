# ruff: noqa: INP001, S101, S603, S607  # loose tests of the deploy scripts; deploy/ is not a Python package
"""The tree the scripts extract on the host carries the date of the extraction, not the commit's.

cargo rebuilds a crate when a source is newer than the last build in the target folder, which the host
keeps. With the commit's date, code that arrives after a newer build counts as already compiled
(holetz/eclume#791). The scripts run for real, with `ssh`, `docker` and `gh` replaced on the PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent
OLD = "2020-01-02T03:04:05Z"
SOURCE = "desktop/src/lib.rs"

# Runs the host's command here, with the host's home and its secrets folder inside the test's.
SSH = """#!/bin/bash
while [[ "$1" == -* ]]; do shift 2; done
shift
exec env HOME="$HOST_HOME" bash -c "${*//\\/srv\\/eclume\\/secrets/$HOST_HOME/secrets}"
"""
# The build is not under test: the first container ends the script.
DOCKER = """#!/bin/bash
case "$1" in context) echo ssh://user@host ;; run) echo "first container" >&2; exit 1 ;; esac
"""
GH = """#!/bin/bash
case "$*" in
  "release view"*) exit 1 ;;
  *"/status") echo '{"statuses": [{"context": "eclume/gate", "state": "success"}]}' ;;
esac
"""
FILES = {
    SOURCE: "pub fn answer() -> u32 { 42 }\n",
    "deploy/gate-host.sh": "echo gate\n",
    "desktop/build.Dockerfile": "FROM scratch\n",
    "desktop/build-windows.Dockerfile": "FROM scratch\n",
    "mobile/build.Dockerfile": "FROM scratch\n",
    "mobile/certificado-release.sha256": "ab" * 32 + "\n",
    "desktop/rust-toolchain.toml": '[toolchain]\nchannel = "1.0.0"\n',
    "mobile/rust-toolchain.toml": '[toolchain]\nchannel = "1.0.0"\n',
    "desktop/src-tauri/tauri.conf.json": '{"version": "1.2.3"}\n',
    "mobile/src-tauri/tauri.conf.json": '{"version": "1.2.3"}\n',
}
SECRETS = ("tauri-updater.key", "tauri-updater.key.password", "eclume-android.jks", "android-keystore-password")


@pytest.mark.parametrize(
    ("script", "args", "extracted"),
    [
        ("gate.sh", [], "eclume-gate/src-*"),
        ("release-desktop.sh", ["--notes", "x", "--no-windows"], "eclume-build/release/src"),
        ("release-mobile.sh", ["--notes", "x"], "eclume-build/movel/src"),
    ],
)
def test_the_extracted_tree_is_dated_at_the_extraction(
    script: str, args: list[str], extracted: str, tmp_path: Path
) -> None:
    """The commit is from 2020; its files reach the host newer than whatever was built there before."""
    repo, home, bindir = tmp_path / "repo", tmp_path / "home", tmp_path / "bin"
    for folder in (repo / "deploy", home / "secrets", bindir):
        folder.mkdir(parents=True)
    for rel, text in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    for name in (script, "gate.py", "pillars.sh", "context-lib.sh"):
        shutil.copy(DEPLOY / name, repo / "deploy" / name)
    for name in SECRETS:
        (home / "secrets" / name).write_text("x", encoding="utf-8")
    for name, text in (("ssh", SSH), ("docker", DOCKER), ("gh", GH)):
        (bindir / name).write_text(text, encoding="utf-8")
        (bindir / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ECLUME_", "DOCKER_", "GIT_"))} | {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOST_HOME": str(home),
        "ECLUME_DOCKER_CONTEXT": "host",
        "ECLUME_DISK_LIMIT": "101",
        "ECLUME_SERVER_URL": "https://eclume.example.test",
        "ECLUME_SERVER_CA_SHA256": "00",
        "ECLUME_DOWNLOADS_URL": "https://eclume.example.test/downloads",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_DATE": OLD,
        "GIT_COMMITTER_DATE": OLD,
    }
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run(["git", *identity, *command], cwd=repo, env=env, check=True)
    last_build = tmp_path / "last-build"
    last_build.touch()

    result = subprocess.run(
        ["bash", f"deploy/{script}", *args], cwd=repo, env=env, capture_output=True, text=True, check=False, timeout=60
    )

    found = list(home.glob(f"{extracted}/{SOURCE}"))
    assert len(found) == 1, result.stderr
    assert found[0].read_text(encoding="utf-8") == FILES[SOURCE]
    assert found[0].stat().st_mtime_ns >= last_build.stat().st_mtime_ns
