# ruff: noqa: INP001, T201  # a script of the test container, which answers on stdout
"""The windows of the test, in one GTK 3 process on Wayland, as the desktop app is.

Reads commands on stdin, one JSON list per line: ["open", title, width, height] and ["close", title].
Writes one JSON object per line: every key a window's text field gets, and its text when it changes.
"""

import json
import sys

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

windows: dict[str, Gtk.Window] = {}


def say(**event: object) -> None:
    """Writes one event."""
    print(json.dumps(event), flush=True)


def open_window(title: str, width: int, height: int) -> None:
    """A window with one text field that tells its keys and its text."""
    window = Gtk.Window(title=title)
    window.set_default_size(width, height)
    window.set_decorated(False)
    entry = Gtk.Entry()
    for signal, pressed in (("key-press-event", True), ("key-release-event", False)):
        entry.connect(
            signal,
            lambda _entry, event, pressed=pressed: say(
                window=title, key=Gdk.keyval_name(event.keyval), pressed=pressed
            ),
        )
    entry.connect("changed", lambda entry: say(window=title, text=entry.get_text()))
    window.add(entry)
    window.show_all()
    windows[title] = window


def command(channel: GLib.IOChannel, _condition: GLib.IOCondition) -> bool:
    """Runs one command; the end of stdin ends the process."""
    line = channel.readline()
    if not line:
        Gtk.main_quit()
        return False
    name, title, *size = json.loads(line)
    if name == "open":
        open_window(title, *size)
    else:
        windows.pop(title).destroy()
    return True


GLib.io_add_watch(GLib.IOChannel.unix_new(sys.stdin.fileno()), GLib.IO_IN | GLib.IO_HUP, command)
Gtk.main()
