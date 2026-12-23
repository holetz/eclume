# ruff: noqa: INP001, S101, S603, S607  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`gate-host.sh` run for real, with `docker` and `gh` replaced on the PATH: no container, no GitHub, no host."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent
SOURCE = "desktop/src/lib.rs"
CARGO_PILLARS = ("desktop", "mobile", "windows", "android")

# `docker run` stands for the pillar: it logs what the pillar would find and exits with rc/<pillar>.
DOCKER = r"""#!/bin/bash
[[ "$1" == run ]] || exit 0
pillar="${@: -1}"
for arg in "$@"; do
  case "$arg" in *:/src) src="${arg%:/src}" ;; *:/target) target="${arg%:/target}" ;; esac
done
age=older; [[ "$src/desktop/src/lib.rs" -nt "$target/last-build" ]] && age=newer
alone=alone; mkdir "$target/busy" 2>/dev/null || alone=shared
sleep "$(cat "$STATE/pillar-seconds" 2>/dev/null || echo 0)"
rmdir "$target/busy" 2>/dev/null
echo "$pillar $age $alone" >> "$STATE/runs"
exit "$(cat "$STATE/rc/$pillar" 2>/dev/null || echo 0)"
"""


@dataclass(frozen=True)
class Host:
    """A GPU host in a temporary folder."""

    root: Path
    env: dict[str, str]

    @property
    def gate_dir(self) -> Path:
        """The `~/eclume-gate` of this host."""
        return self.root / "home" / "eclume-gate"

    @property
    def state(self) -> Path:
        """What the stubs read and write."""
        return self.root / "state"

    def extract(self, sha: str) -> Path:
        """The tree `gate.sh` leaves on the host for this commit."""
        tree = self.gate_dir / f"src-{sha}-1"
        for rel in (SOURCE, "desktop/rust-toolchain.toml", "deploy/gate.Dockerfile"):
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (tree / rel).write_text('channel = "1.0.0"\n', encoding="utf-8")
        for name in ("gate-host.sh", "gate.py", "pillars.sh"):
            shutil.copy(DEPLOY / name, tree / "deploy" / name)
        return tree

    def start(self, sha: str, *args: str) -> subprocess.Popen[str]:
        """The gate of an extracted commit, running."""
        script = self.gate_dir / f"src-{sha}-1" / "deploy" / "gate-host.sh"
        return subprocess.Popen(
            ["bash", str(script), "--sha", sha, *args],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def runs(self) -> list[list[str]]:
        """One `[pillar, age of the source, who had the target]` per container, in order."""
        log = self.state / "runs"
        return [line.split() for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def host(tmp_path: Path) -> Host:
    """A host with nothing run yet."""
    for folder in ("bin", "state/rc", "home/eclume-gate"):
        (tmp_path / folder).mkdir(parents=True)
    for name, text in (("docker", DOCKER),):
        (tmp_path / "bin" / name).write_text(text, encoding="utf-8")
        (tmp_path / "bin" / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ECLUME_", "DOCKER_"))} | {
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "STATE": str(tmp_path / "state"),
        "ECLUME_DISK_LIMIT": "101",
    }
    return Host(tmp_path, env)


# --- dates and the cargo target folder (holetz/eclume#791) ------------------------------------------


def test_cargo_pillars_get_sources_newer_than_the_last_build(host: Host) -> None:
    """Another gate built while this one waited for a slot: its artifacts must not pass for this tree's."""
    sha = "a" * 40
    host.extract(sha)
    for pillar in CARGO_PILLARS:
        target = host.gate_dir / "cache" / f"target-{pillar}"
        target.mkdir(parents=True)
        (target / "last-build").touch()
    gate = host.start(sha, "--pillars", ",".join(CARGO_PILLARS))
    output, _ = gate.communicate(timeout=60)
    assert gate.returncode == 0, output
    assert sorted(host.runs()) == sorted([pillar, "newer", "alone"] for pillar in CARGO_PILLARS)


def test_two_gates_take_turns_on_a_cargo_target_folder(host: Host) -> None:
    """A build of the other gate between two cargo commands would date artifacts after this tree."""
    (host.state / "pillar-seconds").write_text("0.7", encoding="utf-8")
    shas = ["a" * 40, "b" * 40]
    for sha in shas:
        host.extract(sha)
    gates = [host.start(sha, "--pillars", "desktop") for sha in shas]
    outputs = [gate.communicate(timeout=60)[0] for gate in gates]
    assert [gate.returncode for gate in gates] == [0, 0], outputs
    assert [run[2] for run in host.runs()] == ["alone", "alone"]
