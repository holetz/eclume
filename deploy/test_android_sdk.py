# ruff: noqa: INP001, S101, S603, S607  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`mobile/scripts/android-sdk.sh` run for real over a fake home: which packages it asks for and what else it writes."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "mobile" / "scripts" / "android-sdk.sh"
BUILD = ["platform-tools", "platforms;android-36", "build-tools;36.0.0", "ndk;28.2.13676358"]
EMULATOR = ["emulator", "system-images;android-35;google_apis;x86_64"]

# `sdkmanager` creates the folder of each package, as the real one does.
SDKMANAGER = r"""#!/bin/bash
for package in "${@:2}"; do echo "$package" >> "$HOME/asked"; mkdir -p "$ANDROID_HOME/${package//;//}"; done
"""
AVDMANAGER = r"""#!/bin/bash
[[ "$1" == create ]] || exit 0
mkdir -p "$HOME/.android/avd/eclume-35.avd" && touch "$HOME/.android/avd/eclume-35.avd/config.ini"
"""


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _install(home: Path, *args: str) -> list[str]:
    """Runs the script where the JDK and the command-line tools are already in place; the packages it asked for."""
    tools = home / "sdk" / "cmdline-tools" / "latest"
    _executable(home / "jdk-21" / "bin" / "javac", "#!/bin/sh\n")
    _executable(tools / "bin" / "sdkmanager", SDKMANAGER)
    _executable(tools / "bin" / "avdmanager", AVDMANAGER)
    (tools / "source.properties").write_text("Pkg.Revision=22.0\n", encoding="utf-8")
    _executable(home / ".cargo" / "bin" / "rustup", '#!/bin/sh\necho "$*" >> "$HOME/rustup"\n')
    _executable(home / "bin" / "ninja", "#!/bin/sh\n")
    _executable(home / "bin" / "df", "#!/bin/sh\necho 'size avail'\necho '100 90'\n")
    env = {"HOME": str(home), "ANDROID_HOME": str(home / "sdk"), "PATH": f"{home / 'bin'}:{os.environ['PATH']}"}
    subprocess.run(["bash", str(SCRIPT), *args], env=env, check=True, capture_output=True)
    asked = home / "asked"
    return asked.read_text(encoding="utf-8").splitlines() if asked.exists() else []


def test_build_only_installs_what_the_android_pillar_uses(tmp_path: Path) -> None:
    """CI builds the APK and starts no emulator: no image, no AVD, no `rustup` target, no environment file."""
    assert _install(tmp_path, "--build-only") == BUILD
    assert not (tmp_path / ".android").exists()
    assert not (tmp_path / ".config").exists()
    assert not (tmp_path / "rustup").exists()


def test_the_host_still_gets_the_emulator(tmp_path: Path) -> None:
    """Without the flag, everything as before, with the same versions."""
    assert _install(tmp_path) == BUILD + EMULATOR
    assert (tmp_path / ".android/avd/eclume-35.avd/config.ini").exists()
    assert (tmp_path / ".config/eclume/android-env.sh").exists()
    assert "target add x86_64-linux-android" in (tmp_path / "rustup").read_text(encoding="utf-8")
