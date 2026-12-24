// Lets drive.py read what only the Shell knows (a window's place, the focus, the open modals).
// It evaluates what it is sent, so it lives in the throwaway test container and is never packaged.
import Gio from "gi://Gio";
import { Extension } from "resource:///org/gnome/shell/extensions/extension.js";
import * as Main from "resource:///org/gnome/shell/ui/main.js";

const NAME = "test.eclume.Probe";
const XML = `<node><interface name="${NAME}"><method name="Read">
  <arg type="s" direction="in" name="expression"/><arg type="s" direction="out" name="json"/>
</method></interface></node>`;

export default class Probe extends Extension {
  enable() {
    this._exported = Gio.DBusExportedObject.wrapJSObject(XML, this);
    this._exported.export(Gio.DBus.session, "/test/eclume/Probe");
    this._nameId = Gio.DBus.own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, null, null, null);
  }

  disable() {
    Gio.DBus.unown_name(this._nameId);
    this._exported.unexport();
  }

  Read(expression) {
    const windows = () => global.get_window_actors().map((actor) => actor.meta_window);
    const window = (title) => windows().find((candidate) => candidate.get_title() === title);
    const read = new Function("Main", "global", "window", `return (${expression});`);
    return JSON.stringify(read(Main, global, window) ?? null);
  }
}
