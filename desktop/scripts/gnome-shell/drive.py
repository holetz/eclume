# ruff: noqa: INP001, S603, S607, T201  # a script of the test container, which prints its checks and runs its programs
"""Loads the eclume GNOME extension in a real, headless GNOME Shell and uses it as a person would.

Runs inside the container of prove.sh, never on a desktop session. Keys go in through Mutter's
RemoteDesktop interface, so they take the path of a keyboard; the windows are GTK 3 clients on
Wayland (window.py); the app's command is a stub that writes down how it was called. Exit 0 when
every check passed.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
from functools import partial
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Callable

HERE = pathlib.Path(__file__).parent
SOURCE = pathlib.Path("/extension")
HOME = pathlib.Path.home()
UUID = "dictation@eclume.holetz.github.io"
PROBE = "probe@eclume.test"
EXTENSIONS = HOME / ".local/share/gnome-shell/extensions"
CONFIG = HOME / ".config/io.github.holetz.eclume/config.json"
RUNTIME = pathlib.Path(os.environ["XDG_RUNTIME_DIR"])
CALLS = RUNTIME / "calls"
SHELL_LOG = RUNTIME / "shell.log"
WAYLAND = "wayland-eclume"
NAME = "io.github.holetz.eclume.Shell"
OBJECT = "/io/github/holetz/eclume/Shell"
ACTIVE, OUT_OF_DATE = 1, 4
INTERFACE_VERSION = 3
# Clutter's CONTROL_MASK and MOD1_MASK
CTRL_ALT_MASK = 0b1100
TEXT = "text"
DICTATION = "eclume · ditado"
INDICATOR = "eclume · ditado · indicador"
# evdev key codes
CTRL, ALT, SHIFT, ESC, ZERO, ONE, TWO, NINE, A, C = 29, 56, 42, 1, 11, 2, 3, 10, 30, 46

failures: list[str] = []


def check(what: str, passed: object, seen: object = "") -> bool:
    """Writes one line, and remembers a failure for the exit code."""
    print(f"  {'ok  ' if passed else 'FAIL'} {what}" + ("" if passed else f" (saw {seen!r})"), flush=True)
    if not passed:
        failures.append(what)
    return bool(passed)


def until(read: Callable[[], Any], wanted: Callable[[Any], object], seconds: float = 6.0) -> Any:  # noqa: ANN401
    """Reads until `wanted` accepts the value or the time is over; returns the last value."""
    end = time.monotonic() + seconds
    while True:
        value = read()
        if wanted(value) or time.monotonic() > end:
            return value
        time.sleep(0.05)


class Bus:
    """The session bus: the extension's interface, the Shell's and the probe's."""

    def __init__(self) -> None:
        """Connects to the bus of dbus-run-session."""
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)

    def call(self, name: str, path: str, interface: str, method: str, args: GLib.Variant | None = None) -> tuple:
        """Calls a method and unpacks its reply."""
        reply = self.bus.call_sync(name, path, interface, method, args, None, Gio.DBusCallFlags.NONE, 10_000)
        return reply.unpack()

    def owned(self, name: str) -> bool:
        """Whether a program has this bus name."""
        path = "/org/freedesktop/DBus"
        args = GLib.Variant("(s)", (name,))
        return self.call("org.freedesktop.DBus", path, "org.freedesktop.DBus", "NameHasOwner", args)[0]

    def extensions(self, method: str, uuid: str = UUID) -> Any:  # noqa: ANN401
        """Calls the Shell's extension service, as the app and `gnome-extensions` do."""
        name = "org.gnome.Shell.Extensions"
        path = "/org/gnome/Shell/Extensions"
        return self.call(name, path, name, method, GLib.Variant("(s)", (uuid,)))[0]

    def read(self, expression: str) -> Any:  # noqa: ANN401
        """Evaluates an expression inside the Shell, through the probe."""
        args = GLib.Variant("(s)", (expression,))
        return json.loads(self.call("test.eclume.Probe", "/test/eclume/Probe", "test.eclume.Probe", "Read", args)[0])

    def paste(self, key: str) -> bool:
        """What the app calls to paste."""
        return self.call(NAME, OBJECT, NAME, "Paste", GLib.Variant("(s)", (key,)))[0]

    def version(self) -> int:
        """The interface version the app reads."""
        args = GLib.Variant("(ss)", (NAME, "Version"))
        return self.call(NAME, OBJECT, "org.freedesktop.DBus.Properties", "Get", args)[0]


class Keyboard:
    """Mutter's RemoteDesktop session: a keyboard outside the Shell's own code."""

    NAME = "org.gnome.Mutter.RemoteDesktop"

    def __init__(self, bus: Bus) -> None:
        """Opens and starts the session."""
        self.bus = bus
        path = "/org/gnome/Mutter/RemoteDesktop"
        self.session = bus.call(self.NAME, path, self.NAME, "CreateSession")[0]
        self._session("Start")

    def _session(self, method: str, args: GLib.Variant | None = None) -> None:
        self.bus.call(self.NAME, self.session, f"{self.NAME}.Session", method, args)

    def key(self, code: int, *, pressed: bool) -> None:
        """One key going down or coming up."""
        self._session("NotifyKeyboardKeycode", GLib.Variant("(ub)", (code, pressed)))
        time.sleep(0.03)

    def down(self, *codes: int) -> None:
        """Keys going down, in order."""
        for code in codes:
            self.key(code, pressed=True)

    def up(self, *codes: int) -> None:
        """Keys coming up, in order."""
        for code in codes:
            self.key(code, pressed=False)

    def tap(self, *codes: int) -> None:
        """A combination pressed and let go."""
        self.down(*codes)
        self.up(*reversed(codes))


class Windows:
    """The process of window.py."""

    def __init__(self) -> None:
        """Starts it on the Shell's Wayland display."""
        self.log = RUNTIME / "windows.log"
        env = {**os.environ, "WAYLAND_DISPLAY": WAYLAND, "GDK_BACKEND": "wayland", "NO_AT_BRIDGE": "1"}
        self.process = subprocess.Popen(
            [sys.executable, str(HERE / "window.py")],
            stdin=subprocess.PIPE,
            stdout=self.log.open("w"),
            env=env,
            text=True,
        )

    def _send(self, *command: object) -> None:
        self.process.stdin.write(json.dumps(command) + "\n")
        self.process.stdin.flush()

    def open(self, title: str, width: int, height: int) -> None:
        """Opens a window with a text field."""
        self._send("open", title, width, height)

    def close(self, title: str) -> None:
        """Closes a window."""
        self._send("close", title)

    def events(self) -> list[dict]:
        """Everything the windows wrote down so far."""
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def text(self) -> str:
        """What the text window has written in it."""
        texts = [event["text"] for event in self.events() if event.get("window") == TEXT and "text" in event]
        return texts[-1] if texts else ""

    def keys(self, since: int) -> list[tuple[str, bool]]:
        """The keys the windows got after the event number `since`."""
        return [(event["key"], event["pressed"]) for event in self.events()[since:] if "key" in event]


def calls() -> list[str]:
    """How the app's command was called, one line for each time."""
    return CALLS.read_text().splitlines() if CALLS.exists() else []


def start_shell() -> subprocess.Popen:
    """Starts the Shell with the two extensions enabled."""
    system = f"unix:path={RUNTIME}/system_bus"
    policy = RUNTIME / "system.conf"
    policy.write_text(
        f"<busconfig><type>system</type><listen>{system}</listen><auth>EXTERNAL</auth>"
        '<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>'
        '<allow own="*"/><allow user="*"/></policy></busconfig>'
    )
    # An empty system bus: the Shell looks for logind and friends there and goes on without them.
    subprocess.run(["dbus-daemon", f"--config-file={policy}", "--fork"], check=True)
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = system
    # What gnome-session does: the Shell's helper services, started by the bus, need the display.
    session = [f"WAYLAND_DISPLAY={WAYLAND}", "XDG_CURRENT_DESKTOP=GNOME", "XDG_SESSION_TYPE=wayland"]
    subprocess.run(["dbus-update-activation-environment", *session], check=True)
    for schema, key, value in (
        ("org.gnome.shell", "enabled-extensions", f"['{UUID}', '{PROBE}']"),
        ("org.gnome.shell", "welcome-dialog-last-shown-version", "'999'"),
        # The layout the key codes above are for. Without one GNOME 47 asks localed, absent here, and crashes.
        ("org.gnome.desktop.input-sources", "sources", "[('xkb', 'us')]"),
    ):
        subprocess.run(["gsettings", "set", schema, key, value], check=True)
    arguments = ["--headless", "--wayland", "--no-x11", "--virtual-monitor", "1280x720", "--wayland-display", WAYLAND]
    return subprocess.Popen(["gnome-shell", *arguments], stdout=SHELL_LOG.open("w"), stderr=subprocess.STDOUT)


def running_version() -> str:
    """The version of the Shell in this image."""
    text = subprocess.run(["gnome-shell", "--version"], capture_output=True, text=True, check=True).stdout
    return text.split()[-1]


def install(versions: list[str] | None) -> None:
    """The extension as the package has it; `versions` replaces only what its metadata declares."""
    target = EXTENSIONS / UUID
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(SOURCE, target)
    if versions is not None:
        metadata = json.loads((SOURCE / "metadata.json").read_text())
        (target / "metadata.json").write_text(json.dumps({**metadata, "shell-version": versions}))


def expect_calls(what: str, before: int, wanted: list[str]) -> None:
    """The app's command was called with exactly `wanted` since call number `before`."""
    seen = until(lambda: calls()[before:], lambda value: len(value) >= len(wanted), 3)
    time.sleep(0.2)
    seen = calls()[before:]
    check(what, seen == wanted, seen)


def modals(bus: Bus) -> int:
    """How many grabs of the keyboard the Shell holds."""
    return bus.read("Main.modalCount")


def focus_title(bus: Bus) -> str | None:
    """The title of the window that has the focus."""
    return bus.read("global.display.focus_window?.get_title()")


def rect(bus: Bus, title: str) -> dict | None:
    """Where a window is and how it is kept."""
    return bus.read(
        f"((w) => w && {{ x: w.get_frame_rect().x, y: w.get_frame_rect().y, width: w.get_frame_rect().width,"
        f" above: w.is_above(), sticky: w.is_on_all_workspaces() }})(window({json.dumps(title)}))"
    )


def work_area(bus: Bus) -> dict:
    """The primary monitor without the top bar."""
    return bus.read(
        "((a) => ({ x: a.x, y: a.y, width: a.width }))"
        "(Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex))"
    )


def holds(bus: Bus, keyboard: Keyboard, windows: Windows) -> None:
    """The key grab: hold, let go, cancel, the keys that are free, and where it works."""
    print(" the keys", flush=True)
    before, seen = len(calls()), len(windows.events())
    keyboard.down(CTRL, ALT, ONE)
    expect_calls("Ctrl+Alt+1 down starts a dictation", before, ["--dictate-start"])
    check("the hold takes the keyboard", modals(bus) == 1, modals(bus))
    mask = bus.read("global.get_pointer()[2]")
    check("the polled mask has Ctrl and Alt", mask & CTRL_ALT_MASK == CTRL_ALT_MASK, mask)
    keyboard.up(ONE)
    expect_calls("letting go of 1 stops it", before, ["--dictate-start", "--dictate-stop"])
    keyboard.up(ALT, CTRL)
    check("the keyboard is given back", modals(bus) == 0, modals(bus))
    typed = [key for key, _ in windows.keys(seen) if key == "1"]
    check("the focused window never gets the 1", typed == [], typed)

    before = len(calls())
    keyboard.down(CTRL, ALT, ONE)
    keyboard.up(ALT)
    expect_calls("letting go of Alt first stops it too", before, ["--dictate-start", "--dictate-stop"])
    keyboard.up(ONE, CTRL)

    before = len(calls())
    keyboard.down(CTRL, ALT, ONE)
    keyboard.tap(ESC)
    keyboard.up(ONE, ALT, CTRL)
    expect_calls("Esc cancels, and nothing stops after it", before, ["--dictate-start", "--dictate-cancel"])
    check("the keyboard is given back after Esc", modals(bus) == 0, modals(bus))

    before = len(calls())
    keyboard.tap(CTRL, ALT, TWO)
    keyboard.tap(CTRL, ALT, ZERO)
    expect_calls("Ctrl+Alt+2 and Ctrl+Alt+0 are free for other apps", before, [])

    menu = "Main.panel.statusArea.dateMenu.menu"
    for place, show, shown, hide in (
        ("the overview", "Main.overview.show()", "Main.overview.visible", "Main.overview.hide()"),
        ("an open menu", f"{menu}.open()", f"{menu}.isOpen", f"{menu}.close()"),
    ):
        bus.read(show)
        time.sleep(1)
        check(f"{place} is there", bus.read(shown) is True)
        before = len(calls())
        keyboard.down(CTRL, ALT, ONE)
        time.sleep(0.2)
        keyboard.up(ONE, ALT, CTRL)
        expect_calls(f"a hold works in {place}", before, ["--dictate-start", "--dictate-stop"])
        bus.read(hide)
        time.sleep(1)


def complete(count: int, events: list) -> bool:
    """Whether every event expected is there."""
    return len(events) >= count


def pastes(bus: Bus, keyboard: Keyboard, windows: Windows) -> None:
    """The virtual keyboard, into a real text field."""
    print(" Paste", flush=True)
    keyboard.tap(A)
    keyboard.tap(CTRL, A)
    keyboard.tap(CTRL, C)
    check("the window has a text to copy", until(windows.text, lambda text: text == "a") == "a", windows.text())
    for key, wanted, text in (
        ("ctrl-v", ["Control_L", "v"], "a"),
        ("shift-insert", ["Shift_L", "Insert"], "aa"),
        ("ctrl-shift-v", ["Control_L", "Shift_L", "V"], None),
    ):
        since = len(windows.events())
        check(f"Paste {key} answers true", bus.paste(key) is True)
        events = until(partial(windows.keys, since), partial(complete, len(wanted) * 2))
        pressed = [name for name, down in events if down]
        check(f"Paste {key} presses its keys in the window", pressed == wanted, pressed)
        check(f"Paste {key} lets go of them", len(events) - len(pressed) == len(wanted), events)
        if text is not None:
            seen = until(windows.text, partial(str.__eq__, text))
            check(f"Paste {key} puts the text there", seen == text, seen)
    check("Paste of an unknown key answers false", bus.paste("none") is False)


def placement(bus: Bus, keyboard: Keyboard, windows: Windows) -> None:
    """The place of the app's two windows, and who has the focus."""
    print(" the windows", flush=True)
    area = work_area(bus)
    check("the work area starts under the top bar", area["y"] > 0, area)
    windows.open(DICTATION, 380, 300)

    def right(r: dict | None) -> bool:
        return bool(r) and (r["x"] + r["width"], r["y"]) == (area["x"] + area["width"] - 12, area["y"] + 8)

    seen = until(lambda: rect(bus, DICTATION), right)
    check("the dictation window goes to the top right", right(seen), seen)
    windows.close(DICTATION)
    until(lambda: focus_title(bus), lambda title: title == TEXT)

    def centred(r: dict | None) -> bool:
        middle = area["x"] + (area["width"] - (r or {}).get("width", 0)) / 2
        return bool(r) and abs(r["x"] - middle) <= 1 and r["y"] == area["y"] + 8

    windows.open(INDICATOR, 260, 48)
    seen = until(lambda: rect(bus, INDICATOR), centred)
    check("the indicator goes to the centre, under the top bar", centred(seen), seen)
    check("the indicator stays above", bool(seen) and seen["above"], seen)
    check("the indicator is on every workspace", bool(seen) and seen["sticky"], seen)
    time.sleep(0.5)
    check("the text window keeps the focus", focus_title(bus) == TEXT, focus_title(bus))
    # What the Shell does when a client is given the focus: the extension hands it back.
    bus.read(f"window({json.dumps(INDICATOR)}).focus(global.get_current_time())")
    title = until(lambda: focus_title(bus), lambda value: value == TEXT)
    check("the indicator hands the focus back", title == TEXT, title)

    keyboard.down(CTRL, ALT, ONE)
    time.sleep(0.3)
    bus.read(f"window({json.dumps(INDICATOR)}).focus(global.get_current_time())")
    time.sleep(0.3)
    check("under a hold the indicator may have the focus", focus_title(bus) == INDICATOR, focus_title(bus))
    keyboard.up(ONE, ALT, CTRL)
    title = until(lambda: focus_title(bus), lambda value: value == TEXT)
    check("the focus is back when a hold ends", title == TEXT, title)
    seen = len(windows.events())
    bus.paste("ctrl-v")
    where = until(lambda: windows.events()[seen:], len)
    check("the paste goes to the text window", {e["window"] for e in where} == {TEXT}, where)
    windows.close(INDICATOR)


def changes(bus: Bus, keyboard: Keyboard, windows: Windows) -> None:
    """A changed key, and the extension off and on again."""
    print(" the settings, off and on", flush=True)
    CONFIG.write_text(json.dumps({"dictation": {"shortcuts": {"dictate-raw": "Ctrl+Shift+9"}}}))
    time.sleep(1)
    before = len(calls())
    keyboard.tap(CTRL, ALT, ONE)
    keyboard.tap(CTRL, SHIFT, NINE)
    expect_calls("a changed key replaces the old one", before, ["--dictate-start", "--dictate-stop"])

    bus.extensions("DisableExtension")
    check("off, its bus name goes", until(lambda: bus.owned(NAME), lambda owned: not owned) is False)
    before = len(calls())
    keyboard.tap(CTRL, SHIFT, NINE)
    expect_calls("off, its keys do nothing", before, [])
    # The same windows without the extension, so the checks above can fail.
    windows.open(INDICATOR, 260, 48)
    seen = until(lambda: rect(bus, INDICATOR), bool)
    bus.read(f"window({json.dumps(INDICATOR)}).focus(global.get_current_time())")
    time.sleep(1)
    check("off, the indicator is an ordinary window", bool(seen) and not (seen["above"] or seen["sticky"]), seen)
    check("off, the indicator keeps the focus", focus_title(bus) == INDICATOR, focus_title(bus))
    windows.close(INDICATOR)
    until(lambda: focus_title(bus), lambda title: title == TEXT)
    bus.extensions("EnableExtension")
    check("on again, its bus name is back", until(lambda: bus.owned(NAME), bool) is True)
    before = len(calls())
    keyboard.tap(CTRL, SHIFT, NINE)
    expect_calls("on again, its keys work", before, ["--dictate-start", "--dictate-stop"])


def supported(bus: Bus) -> None:
    """A Shell the metadata names: everything the extension does."""
    info = until(lambda: bus.extensions("GetExtensionInfo"), lambda value: value.get("state") == ACTIVE)
    if not check("the Shell loads it without an error", (info.get("state"), info.get("error")) == (ACTIVE, ""), info):
        return
    check("it owns its bus name", bus.owned(NAME))
    check(f"Version is {INTERFACE_VERSION}", bus.version() == INTERFACE_VERSION, bus.version())
    keyboard, windows = Keyboard(bus), Windows()
    bus.read("Main.overview.hide()")
    windows.open(TEXT, 500, 300)
    title = until(lambda: focus_title(bus), lambda value: value == TEXT, 15)
    if check("a text window has the focus", title == TEXT, title):
        time.sleep(1)
        holds(bus, keyboard, windows)
        pastes(bus, keyboard, windows)
        placement(bus, keyboard, windows)
        changes(bus, keyboard, windows)
    windows.process.kill()


def unsupported(bus: Bus, updated: list[str]) -> None:
    """A Shell the metadata does not name, and then an update that names it in the same session."""

    def state() -> float:
        return bus.extensions("GetExtensionInfo").get("state")

    seen = until(state, lambda value: value == OUT_OF_DATE)
    check("a version it does not declare is out of date", seen == OUT_OF_DATE, seen)
    check("and it has no bus name", not bus.owned(NAME))
    # What gnome_extension.rs compares with the files to say "log out and in" and not "unsupported".
    name = "org.gnome.Shell.Extensions"
    call = ["gdbus", "call", "--session", "--dest", name, "--object-path", "/org/gnome/Shell/Extensions"]
    method = ["--method", "org.freedesktop.DBus.Properties.Get", name, "ShellVersion"]
    answer = subprocess.run([*call, *method], capture_output=True, text=True, check=False).stdout.strip()
    check("the Shell tells its version", answer == f"(<'{running_version()}'>,)", answer)
    install(updated)
    subprocess.run(["gnome-extensions", "enable", UUID], check=False)
    time.sleep(1)
    check("an update that declares it waits for the next session", state() == OUT_OF_DATE, state())


def main() -> int:
    """Runs the scenario given and says whether it passed."""
    scenario = sys.argv[1]
    version = running_version()
    major = version.split(".")[0]
    declared = json.loads((SOURCE / "metadata.json").read_text())["shell-version"]
    supporting = [*declared, major]
    print(f"GNOME Shell {version}, {scenario}", flush=True)
    shutil.copytree(HERE / "probe", EXTENSIONS / PROBE)
    CONFIG.parent.mkdir(parents=True)
    if scenario == "unsupported":
        install([other for other in declared if other != major])
    else:
        check(f"metadata.json declares {major}", major in declared, declared)
        install(None if major in declared else supporting)
    shell = start_shell()
    try:
        bus = Bus()
        until(lambda: bus.owned("test.eclume.Probe") or shell.poll() is not None, bool, 60)
        if not bus.owned("test.eclume.Probe"):
            check("the Shell starts", None, SHELL_LOG.read_text()[-3000:])
        else:
            supported(bus) if scenario == "supported" else unsupported(bus, supporting)
            check("the Shell is still running", shell.poll() is None, shell.poll())
        log = [line for line in SHELL_LOG.read_text().splitlines() if UUID in line or "eclume dictation" in line]
        check("the Shell's log has nothing against it", not log, log)
    finally:
        shell.send_signal(signal.SIGKILL)
        shell.wait()
    if failures:
        print(SHELL_LOG.read_text()[-4000:])
    print(f"GNOME Shell {version}, {scenario}: {'FAILED' if failures else 'passed'}", flush=True)
    return 1 if failures else 0


sys.exit(main())
