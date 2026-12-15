"""The job work directories: claimed with a lock held for the job, swept at startup when nobody holds it."""

import subprocess
import sys
from pathlib import Path

from eclume_worker.workdirs import claim_workdir, sweep_orphans


def test_a_claimed_directory_survives_the_sweep_and_goes_when_released(tmp_path: Path):
    claim = claim_workdir(tmp_path, "rec-")
    try:
        assert claim.path.parent == tmp_path
        (claim.path / "source").write_bytes(b"x")
        assert sweep_orphans(tmp_path) == []
        assert claim.path.is_dir()
    finally:
        claim.release()
    assert not claim.path.exists()


def test_the_sweep_removes_unlocked_directories_and_nothing_else(tmp_path: Path):
    orphan = tmp_path / "01928f3a-1c00-7a00-8000-000000000401-ab12_cd9"
    orphan.mkdir()
    (orphan / "audio.wav").write_bytes(b"x")
    stray = tmp_path / "keep.txt"
    stray.write_text("not mine")
    assert sweep_orphans(tmp_path) == [orphan]
    assert not orphan.exists()
    assert stray.read_text() == "not mine"


def test_the_sweep_of_a_missing_directory_is_empty(tmp_path: Path):
    assert sweep_orphans(tmp_path / "absent") == []


def test_a_directory_held_by_another_process_is_never_swept(tmp_path: Path):
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from eclume_worker.workdirs import claim_workdir\n"
        "claim = claim_workdir(Path(sys.argv[1]), 'rec-')\n"
        "print(claim.path, flush=True)\n"
        "sys.stdin.readline()\n"
    )
    child = subprocess.Popen(  # noqa: S603 — the interpreter running this test
        [sys.executable, "-c", code, str(tmp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout is not None
        held = Path(child.stdout.readline().strip())
        assert held.is_dir()
        assert sweep_orphans(tmp_path) == []
        assert held.is_dir()
    finally:
        assert child.stdin is not None
        child.stdin.write("\n")
        child.stdin.flush()
        child.wait(timeout=30)
    # The holder exited without releasing: the kernel dropped its lock, so the directory is now an orphan.
    assert sweep_orphans(tmp_path) == [held]


def test_the_sweep_leaves_a_directory_the_worker_did_not_create(tmp_path: Path):
    unrelated = tmp_path / "unrelated-project"
    unrelated.mkdir()
    (unrelated / "data").write_text("someone else's")
    assert sweep_orphans(tmp_path) == []
    assert (unrelated / "data").read_text() == "someone else's"


def test_the_sweep_removes_a_marked_directory_and_a_legacy_named_one(tmp_path: Path):
    dead = claim_workdir(tmp_path, "rec-")
    dead.path.joinpath("source").write_bytes(b"x")
    # Simulate the death of the holder: drop the lock without removing the directory.
    import os  # noqa: PLC0415

    os.close(dead._fd)
    legacy = tmp_path / "eclume-dictation-a1b2c3d4"
    legacy.mkdir()
    assert sorted(sweep_orphans(tmp_path)) == sorted([dead.path, legacy])
