# ruff: noqa: INP001, S101  # loose test of the deploy scripts; deploy/ is not a Python package
"""CI jobs get ffmpeg from the shared cached action, never from an inline apt-get install."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/ci.yml"
ACTION = "./.github/actions/ffmpeg"


def steps(job: str) -> list[dict[str, object]]:
    """The steps of one `ci.yml` job."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs[job]["steps"]


def action_steps() -> list[dict[str, object]]:
    """The steps of the composite action."""
    action = yaml.safe_load((ROOT / ".github/actions/ffmpeg/action.yml").read_text(encoding="utf-8"))
    return action["runs"]["steps"]


def run_step(step: dict[str, object], env: dict[str, str]) -> None:
    """Run one script step of the action the way the runner does."""
    subprocess.run(  # noqa: S603
        ["bash", "-eo", "pipefail", "-c", str(step["run"])],  # noqa: S607
        env={**os.environ, **env},
        check=True,
    )


def test_no_job_installs_ffmpeg_inline() -> None:
    """No line of `ci.yml` runs `apt-get install` for ffmpeg."""
    for line in WORKFLOW.read_text(encoding="utf-8").splitlines():
        assert not ("apt-get install" in line and "ffmpeg" in line), line


def test_jobs_that_need_ffmpeg_use_the_shared_action() -> None:
    """`python` and `web-browser` both call the shared action."""
    for job in ("python", "web-browser"):
        assert any(step.get("uses") == ACTION for step in steps(job)), job


def test_action_caches_the_packages_and_bounds_each_step() -> None:
    """The action restores a cache and every script step has its own timeout."""
    composite = action_steps()
    assert any(str(step.get("uses", "")).startswith("actions/cache@") for step in composite)
    scripts = [step for step in composite if "run" in step]
    # Composite actions reject `timeout-minutes`, so each script bounds itself with `timeout`.
    assert not any("timeout-minutes" in step for step in composite)
    assert all(str(step["run"]).lstrip().startswith("timeout ") for step in scripts)


def test_cache_key_carries_the_runner_image_version(tmp_path: Path) -> None:
    """The key takes the version from a step that reads it from the runner's environment."""
    composite = action_steps()
    (cache,) = [s for s in composite if str(s.get("uses", "")).startswith("actions/cache@")]
    (image,) = [s for s in composite if s.get("id") == "image"]
    assert composite.index(image) < composite.index(cache)
    assert "${{ steps.image.outputs.version }}" in str(cache["with"]["key"])  # type: ignore[index]

    output = tmp_path / "output"
    run_step(image, {"ImageVersion": "20261201.1.0", "GITHUB_OUTPUT": str(output)})

    assert output.read_text(encoding="utf-8") == "version=20261201.1.0\n"


def test_download_leaves_only_what_the_cache_can_save(tmp_path: Path) -> None:
    """The `lock` and `partial/` that apt leaves as root are gone before the save."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "sudo").write_text('#!/bin/sh\nexec "$@"\n')
    (stubs / "apt-get").write_text(
        '#!/bin/sh\ncase "$*" in *install*) touch "$HOME/ffmpeg-debs/lock" "$HOME/ffmpeg-debs/ffmpeg.deb" ;; esac\n'
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    (download,) = [s for s in action_steps() if "apt-get" in str(s.get("run", ""))]

    run_step(download, {"HOME": str(tmp_path), "PATH": f"{stubs}:{os.environ['PATH']}"})

    assert [path.name for path in (tmp_path / "ffmpeg-debs").iterdir()] == ["ffmpeg.deb"]
