// eclume dictation: hold-to-talk for the eclume desktop app on GNOME Shell 46+ (Wayland).
//
// What the Shell lets an extension do and an app cannot: grab a key combination for the whole
// session and watch it come back up, type into another app's window, and place that window. The
// app side is documented in docs/standards/code/desktop-interface.md (GNOME Shell extension).
//
// - key down  -> `eclume-desktop --dictate-start <slot>`; key up -> `--dictate-stop`; Esc ->
//   `--dictate-cancel`; the window key -> `--dictate-window` (the app's single-instance hand-off)
// - the app calls back on the session bus (`io.github.holetz.eclume.Shell`): `Paste` types the
//   paste key through a virtual keyboard
// - the dictation indicator window (`eclume · ditado · indicador`) is placed centred under the top
//   bar, kept above and on every workspace, and never keeps the focus: it goes back to the window
//   that had it (GTK3 on Wayland ignores the app's own placement, keep-above and no-focus flags)
// - nothing is drawn: the dictation state and actions live in the eclume tray icon
// - no network, and no key is read other than the bindings and, while one is held, its release.
import Clutter from "gi://Clutter";
import Gio from "gi://Gio";
import GLib from "gi://GLib";
import Meta from "gi://Meta";
import Shell from "gi://Shell";
import St from "gi://St";
import { Extension } from "resource:///org/gnome/shell/extensions/extension.js";
import * as Main from "resource:///org/gnome/shell/ui/main.js";

import { CANCEL_ARGUMENTS, STOP_ARGUMENTS, configPath, parseBindings, pressArguments } from "./lib/config.js";
import { HoldTracker } from "./lib/hold.js";
import { FocusMemory, indicatorPosition, isIndicatorTitle } from "./lib/indicator.js";
import { pasteEvents } from "./lib/paste.js";

const APP_COMMAND = "eclume-desktop";
const BUS_NAME = "io.github.holetz.eclume.Shell";
const OBJECT_PATH = "/io/github/holetz/eclume/Shell";
const INTERFACE_XML = `
<node>
  <interface name="${BUS_NAME}">
    <method name="Paste">
      <arg type="s" direction="in" name="key"/>
      <arg type="b" direction="out" name="sent"/>
    </method>
    <property name="Version" type="u" access="read"/>
  </interface>
</node>`;
const WINDOW_TITLE = "eclume · ditado";
const POLL_MS = 50;
const RELOAD_DEBOUNCE_MS = 300;
// The action modes a grabbed shortcut fires in: the desktop, the overview and an open popup menu.
const ALLOWED_MODES = Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW | Shell.ActionMode.POPUP;

export default class EclumeDictation extends Extension {
  enable() {
    this._hold = new HoldTracker();
    this._grabs = new Map();
    this._grab = null;
    this._pollId = 0;
    this._reloadId = 0;
    this._virtualKeyboard = null;

    this._acceleratorId = global.display.connect("accelerator-activated", (_display, action) =>
      this._onAccelerator(action),
    );
    this._loadBindings();
    this._watchConfig();

    this._focusMemory = new FocusMemory(
      (window) => isIndicatorTitle(window.get_title()),
      (window) => window.get_compositor_private() !== null,
    );
    this._mapId = global.window_manager.connect("map", (_wm, actor) => this._anchor(actor.meta_window));
    this._createdId = global.display.connect("window-created", (_display, window) => this._anchor(window));
    this._focusId = global.display.connect("notify::focus-window", () => this._onFocusWindow());

    this._exported = Gio.DBusExportedObject.wrapJSObject(INTERFACE_XML, this);
    this._exported.export(Gio.DBus.session, OBJECT_PATH);
    this._nameId = Gio.DBus.own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE, null, null, null);
  }

  disable() {
    if (this._nameId) Gio.DBus.unown_name(this._nameId);
    this._nameId = 0;
    this._exported?.unexport();
    this._exported = null;

    if (this._mapId) global.window_manager.disconnect(this._mapId);
    this._mapId = 0;
    if (this._createdId) global.display.disconnect(this._createdId);
    this._createdId = 0;
    if (this._focusId) global.display.disconnect(this._focusId);
    this._focusId = 0;
    this._focusMemory = null;

    this._endGrab();
    this._hold = null;
    if (this._reloadId) GLib.source_remove(this._reloadId);
    this._reloadId = 0;
    this._monitor?.cancel();
    this._monitor = null;
    this._ungrabAll();
    if (this._acceleratorId) global.display.disconnect(this._acceleratorId);
    this._acceleratorId = 0;

    this._virtualKeyboard?.run_dispose();
    this._virtualKeyboard = null;
  }

  // ---- the app calls these on the session bus -------------------------------------------------

  Paste(key) {
    const events = pasteEvents(key);
    if (!events) return new GLib.Variant("(b)", [false]);
    try {
      if (!this._virtualKeyboard) {
        // GNOME 51 removed `Clutter.get_default_backend`; 46 has no way to the backend but that one.
        const backend = Clutter.get_default_backend?.() ?? global.stage.get_context().get_backend();
        const seat = backend.get_default_seat();
        this._virtualKeyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
      }
      let time = GLib.get_monotonic_time();
      for (const { keyval, pressed } of events) {
        const state = pressed ? Clutter.KeyState.PRESSED : Clutter.KeyState.RELEASED;
        this._virtualKeyboard.notify_keyval(time, keyval, state);
        time += 1000;
      }
      return new GLib.Variant("(b)", [true]);
    } catch (error) {
      console.error(`eclume dictation: could not send the paste key: ${error}`);
      return new GLib.Variant("(b)", [false]);
    }
  }

  get Version() {
    return 3;
  }

  // ---- bindings -------------------------------------------------------------------------------

  _loadBindings() {
    this._ungrabAll();
    let text = "";
    try {
      const [, contents] = this._configFile().load_contents(null);
      text = new TextDecoder().decode(contents);
    } catch {
      // No config yet: the app's defaults.
    }
    for (const binding of parseBindings(text).bindings) {
      const action = global.display.grab_accelerator(binding.accelerator, Meta.KeyBindingFlags.NONE);
      if (action === Meta.KeyBindingAction.NONE) {
        console.warn(`eclume dictation: ${binding.accelerator} is taken by something else`);
        continue;
      }
      // The Shell drops every non-builtin binding not allowed for the current action mode, so the
      // accelerator would never fire; shellDBus.js GrabAccelerator allows its grabs the same way.
      Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), ALLOWED_MODES);
      this._grabs.set(action, binding);
    }
  }

  _configFile() {
    const env = { HOME: GLib.get_home_dir(), XDG_CONFIG_HOME: GLib.getenv("XDG_CONFIG_HOME") };
    return Gio.File.new_for_path(configPath(env));
  }

  _ungrabAll() {
    for (const action of this._grabs?.keys() ?? []) {
      Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.NONE);
      global.display.ungrab_accelerator(action);
    }
    this._grabs?.clear();
  }

  _watchConfig() {
    try {
      this._monitor = this._configFile().monitor_file(Gio.FileMonitorFlags.NONE, null);
    } catch (error) {
      console.warn(`eclume dictation: not watching the app config: ${error}`);
      return;
    }
    this._monitor.connect("changed", () => {
      if (this._reloadId) GLib.source_remove(this._reloadId);
      this._reloadId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, RELOAD_DEBOUNCE_MS, () => {
        this._reloadId = 0;
        if (!this._hold?.holding) this._loadBindings();
        return GLib.SOURCE_REMOVE;
      });
    });
  }

  _onAccelerator(action) {
    const binding = this._grabs.get(action);
    if (binding) this._apply(this._hold.press(binding, GLib.get_monotonic_time() / 1000));
  }

  // ---- hold -----------------------------------------------------------------------------------

  _apply(effects) {
    for (const effect of effects) {
      switch (effect.type) {
        case "start":
          this._run(pressArguments(effect.binding));
          this._beginGrab();
          break;
        case "stop":
          this._endGrab();
          this._run(STOP_ARGUMENTS);
          break;
        case "cancel":
          this._endGrab();
          this._run(CANCEL_ARGUMENTS);
          break;
        case "window":
          this._run(["--dictate-window"]);
          break;
      }
    }
  }

  /**
   * A key combination reports its press only. While it is held the Shell takes the keyboard, so
   * the key coming up reaches this actor; polling the modifier mask is the second witness, and the
   * hold's own watchdog (in the tracker) is the last one: the grab never outlives a dictation.
   */
  _beginGrab() {
    this._grabActor = new St.Widget({ reactive: true, can_focus: true, width: 0, height: 0 });
    Main.uiGroup.add_child(this._grabActor);
    try {
      this._grab = Main.pushModal(this._grabActor);
    } catch (error) {
      console.warn(`eclume dictation: no keyboard grab, polling the modifiers only: ${error}`);
      this._grab = null;
    }
    this._grabActor.grab_key_focus();
    this._grabActor.connect("key-release-event", (_actor, event) => {
      this._apply(this._hold.keyRelease(Clutter.keyval_name(event.get_key_symbol())));
      return Clutter.EVENT_STOP;
    });
    this._grabActor.connect("key-press-event", (_actor, event) => {
      this._apply(this._hold.keyPress(Clutter.keyval_name(event.get_key_symbol())));
      return Clutter.EVENT_STOP;
    });
    this._pollId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, POLL_MS, () => {
      const [, , mask] = global.get_pointer();
      this._apply(
        this._hold.modifiers({
          ctrl: Boolean(mask & Clutter.ModifierType.CONTROL_MASK),
          alt: Boolean(mask & Clutter.ModifierType.MOD1_MASK),
          shift: Boolean(mask & Clutter.ModifierType.SHIFT_MASK),
          super: Boolean(mask & Clutter.ModifierType.MOD4_MASK),
        }),
      );
      this._apply(this._hold.tick(GLib.get_monotonic_time() / 1000));
      return this._hold.holding ? GLib.SOURCE_CONTINUE : GLib.SOURCE_REMOVE;
    });
  }

  _endGrab() {
    if (this._pollId) GLib.source_remove(this._pollId);
    this._pollId = 0;
    if (this._grab) Main.popModal(this._grab);
    this._grab = null;
    this._grabActor?.destroy();
    this._grabActor = null;
    this._restoreFocus();
  }

  // ---- the app ----------------------------------------------------------------------------------

  _run(args) {
    try {
      Gio.Subprocess.new([APP_COMMAND, ...args], Gio.SubprocessFlags.NONE);
    } catch (error) {
      console.error(`eclume dictation: could not run ${APP_COMMAND} ${args.join(" ")}: ${error}`);
    }
  }

  /** The dictation window opens at the top right, under the panel, near the clock. */
  _anchor(window) {
    const title = window?.get_title();
    if (title === WINDOW_TITLE) {
      this._placeWindow(window, (area, frame) => ({ x: area.x + area.width - frame.width - 12, y: area.y + 8 }));
    } else if (isIndicatorTitle(title)) {
      this._holdIndicator(window);
    }
  }

  /** The indicator: centred under the top bar, above every window, on every workspace. */
  _holdIndicator(window) {
    this._placeWindow(window, indicatorPosition);
    window.make_above();
    window.stick();
  }

  _placeWindow(window, position) {
    GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
      const monitor = Main.layoutManager.primaryMonitor;
      if (!monitor || !window.get_compositor_private()) return GLib.SOURCE_REMOVE;
      const { x, y } = position(window.get_work_area_for_monitor(monitor.index), window.get_frame_rect());
      window.move_frame(true, x, y);
      return GLib.SOURCE_REMOVE;
    });
  }

  /**
   * The indicator must never keep the focus: the paste key goes to whatever has it. The window
   * the person was in gets it back. Under a hold the modal grab is active, so the return waits for
   * `_endGrab` instead of fighting it.
   */
  _onFocusWindow() {
    const back = this._focusMemory?.focusChanged(global.display.focus_window);
    if (back && !this._grab) back.focus(global.get_current_time());
  }

  _restoreFocus() {
    const focused = global.display.focus_window;
    if (!focused || !isIndicatorTitle(focused.get_title())) return;
    this._focusMemory?.restore()?.focus(global.get_current_time());
  }
}
