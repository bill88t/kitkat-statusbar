"""Fullscreen application drawer and a small, line-preserving dmenu picker."""

import argparse
from pathlib import Path
import signal
import subprocess
import sys
import threading

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, GtkLayerShell, Pango

from .config import load_config
from .notifications import request_dismiss_all
from .power_menu import PowerMenu


_COLUMNS = 4
_ROWS = 3
_MENU_OWNER = "io.github.bill88t.NiriKat.ActiveMenu"


class Drawer:
    def __init__(self, application, config, rows=None, select=None, prompt=None, nth=None, *, compact=False):
        self.application = application
        self.rows = rows
        self.nth = nth
        self.result = None
        self.page = 0
        self.buttons = []
        self.window = Gtk.ApplicationWindow(application=application)
        self.window.set_title("NiriKat Launcher")
        self.window.set_decorated(False)
        if compact:
            self.window.set_size_request(340, -1)
            self.window.set_resizable(False)
        else:
            self.window.set_default_size(800, 600)
        visual = self.window.get_screen().get_rgba_visual()
        if visual is not None:
            self.window.set_visual(visual)
        self.window.connect("destroy", lambda *_: application.quit())
        self.window.connect("key-press-event", self._key)
        self.layer = GtkLayerShell.is_supported()
        if self.layer:
            GtkLayerShell.init_for_window(self.window)
            GtkLayerShell.set_layer(self.window, GtkLayerShell.Layer.OVERLAY)
            if not compact:
                for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                             GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
                    GtkLayerShell.set_anchor(self.window, edge, True)
            GtkLayerShell.set_exclusive_zone(self.window, -1)
            # The compositor releases the keyboard grab when the surface unmaps.
            GtkLayerShell.set_keyboard_mode(self.window, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        elif not compact:
            print("NiriKat: layer shell unsupported; using a fullscreen window", file=sys.stderr)
            self.window.fullscreen()

        bar = config["bar"]
        # Escape strings before inserting them into CSS.
        font = str(bar.get("font", "Roboto")).replace("\\", "\\\\").replace('"', '\\"')
        foreground = str(bar.get("foreground", "#f5f5f5"))
        accent = str(bar.get("accent", "#33b5e5"))
        css = ('.drawer { background: rgba(0,0,0,0.86); color: %s; font-family: "%s"; } '
               '.drawer entry.launcher-search, .drawer button.launcher-close '
               '{ border-radius: 2px; -gtk-outline-radius: 2px; } '
               '.drawer button { color: %s; } .drawer button:focus { outline: 2px solid %s; } '
               '.drawer .app-button { background: transparent; border: 0; box-shadow: none; } '
               '.drawer.compact { background: #262626; border: 1px solid #191919; } '
               '.drawer.compact list { background: transparent; } '
               '.drawer.compact row { border-bottom: 1px solid #3e3e3e; border-radius: 0; -gtk-outline-radius: 0; } '
               '.drawer .dots { font-size: 18px; }' % (foreground, font, foreground, accent))
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode())
        Gtk.StyleContext.add_provider_for_screen(self.window.get_screen(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window.get_style_context().add_class("drawer")
        if compact:
            self.window.get_style_context().add_class("compact")
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_border_width(8 if compact else 20)
        self.window.add(outer)
        header = Gtk.Box(spacing=10)
        outer.pack_start(header, False, False, 0)
        self.entry = Gtk.SearchEntry()
        self.entry.get_style_context().add_class("launcher-search")
        self.entry.set_placeholder_text(prompt or ("Choose an item" if rows is not None else "Search apps"))
        self.entry.connect("changed", self._refresh)
        self.entry.connect("activate", self._entry_activate)
        self.entry.connect("key-press-event", self._entry_key)
        header.pack_start(self.entry, True, True, 0)
        close = Gtk.Button(label="✕")
        close.get_style_context().add_class("launcher-close")
        close.set_tooltip_text("Close")
        close.set_size_request(48, 48)
        close.connect("clicked", lambda *_: self.window.destroy())
        header.pack_start(close, False, False, 0)
        self.error = Gtk.Label()
        self.error.set_line_wrap(True)
        self.error.set_no_show_all(True)
        outer.pack_start(self.error, False, False, 0)
        if rows is None:
            self.apps = []
            self._refresh_generation = 0
            self._closed = False
            self.window.connect("destroy", self._drawer_destroyed)
            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
            self.stack.set_vexpand(True)
            outer.pack_start(self.stack, True, True, 0)
            self.dots = Gtk.Label()
            self.dots.get_style_context().add_class("dots")
            outer.pack_start(self.dots, False, False, 0)
            self.gesture = Gtk.GestureDrag.new(self.stack)
            self.gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            self._pressed_app = None
            self._drag_active = False
            self.gesture.connect("drag-begin", self._drag_begin)
            self.gesture.connect("drag-update", self._drag_update)
            self.gesture.connect("drag-end", self._drag_end)
            self.gesture.connect("cancel", self._drag_cancel)
        else:
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_vexpand(True)
            if compact:
                scroll.set_min_content_height(120)
                scroll.set_max_content_height(380)
                scroll.set_propagate_natural_height(True)
            self.listbox = Gtk.ListBox()
            self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            self.listbox.connect("row-activated", self._row_activated)
            scroll.add(self.listbox)
            outer.pack_start(scroll, True, True, 0)
            self.select = select
        self._refresh()
        self.window.show_all()
        self.entry.grab_focus()
        if rows is None:
            GLib.timeout_add(30, self._start_app_loading)

    def _drawer_destroyed(self, *_):
        self._closed = True

    def _start_app_loading(self):
        if not self._closed:
            threading.Thread(target=self._load_apps, daemon=True).start()
        return False

    def _load_apps(self):
        try:
            apps = sorted((app for app in Gio.AppInfo.get_all() if app.should_show()),
                          key=lambda app: app.get_display_name().casefold())
        except Exception as error:
            GLib.idle_add(self._app_load_failed, str(error))
            return
        GLib.idle_add(self._apps_loaded, apps)

    def _app_load_failed(self, message):
        if not self._closed:
            self.error.set_text(message)
            self.error.show()
        return False

    def _apps_loaded(self, apps):
        if not self._closed:
            self.apps = apps
            self._refresh()
        return False

    def _display(self, row):
        if self.nth == 2:
            columns = row.split(b"\t", 2)
            row = columns[1] if len(columns) > 1 else b""
        return row.decode("utf-8", errors="replace").replace("\0", "\ufffd")

    def _refresh(self, *_):
        query = self.entry.get_text().casefold()
        if self.rows is not None:
            for child in self.listbox.get_children():
                self.listbox.remove(child)
            selected = None
            for row in self.rows:
                text = self._display(row)
                if query not in text.casefold():
                    continue
                item = Gtk.ListBoxRow()
                item.original = row
                label = Gtk.Label(label=text, xalign=0)
                label.set_ellipsize(Pango.EllipsizeMode.END)
                label.set_margin_start(12)
                label.set_margin_end(12)
                label.set_margin_top(10)
                label.set_margin_bottom(10)
                item.add(label)
                self.listbox.add(item)
                matches = self.select is not None and self.select in (row.decode("utf-8", errors="replace"), text)
                if selected is None or matches:
                    selected = item
                    if matches:
                        self.select = None
            self.listbox.show_all()
            if selected:
                self.listbox.select_row(selected)
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        self.page = 0
        self.buttons = []
        for child in self.stack.get_children():
            self.stack.remove(child)
        apps = [app for app in self.apps if query in app.get_display_name().casefold()]
        self._show_page(0)
        if apps:
            GLib.idle_add(self._add_app_page, apps, 0, generation)

    def _add_app_page(self, apps, start, generation):
        if self._closed or generation != self._refresh_generation:
            return False
        page_size = _COLUMNS * _ROWS
        grid = Gtk.Grid(column_homogeneous=True, row_homogeneous=True)
        grid.set_hexpand(True)
        grid.set_vexpand(True)
        page_buttons = []
        for index, app in enumerate(apps[start:start + page_size]):
            button = Gtk.Button()
            button.get_style_context().add_class("app-button")
            button.set_tooltip_text(app.get_display_name())
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            icon = app.get_icon()
            image = Gtk.Image.new_from_gicon(icon, Gtk.IconSize.DIALOG) if icon else Gtk.Image.new_from_icon_name("application-x-executable", Gtk.IconSize.DIALOG)
            image.set_pixel_size(64)
            box.pack_start(image, False, False, 0)
            label = Gtk.Label(label=app.get_display_name())
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(18)
            box.pack_start(label, False, False, 0)
            button.add(box)
            button.connect("clicked", self._launch, app)
            button.connect("key-press-event", self._grid_key, len(self.buttons), index)
            grid.attach(button, index % _COLUMNS, index // _COLUMNS, 1, 1)
            page_buttons.append(button)
        # Keep icons in the same slots even on a partial or filtered page.
        for index in range(len(page_buttons), page_size):
            grid.attach(Gtk.Box(), index % _COLUMNS, index // _COLUMNS, 1, 1)
        self.buttons.append(page_buttons)
        self.stack.add_named(grid, str(len(self.buttons) - 1))
        grid.show_all()
        self._show_page(self.page)
        start += page_size
        if start < len(apps):
            GLib.idle_add(self._add_app_page, apps, start, generation)
        return False

    def _show_page(self, page, focus=False, index=0):
        if not self.buttons:
            self.dots.set_text("")
            return
        self.page = max(0, min(page, len(self.buttons) - 1))
        self.stack.set_visible_child_name(str(self.page))
        self.dots.set_text("  ".join("●" if i == self.page else "○" for i in range(len(self.buttons))))
        if focus:
            self.buttons[self.page][min(index, len(self.buttons[self.page]) - 1)].grab_focus()

    def _drag_begin(self, gesture, _x, _y):
        event = gesture.get_last_event(gesture.get_current_sequence())
        target = Gtk.get_event_widget(event) if event is not None else None
        self._pressed_app = target if isinstance(target, Gtk.Button) else None
        # GtkButton claims its press before a drag can cross a threshold.
        # Claim in capture instead; a short release activates the same button.
        self._drag_active = gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _drag_update(self, _gesture, dx, dy):
        if max(abs(dx), abs(dy)) > 12:
            self._pressed_app = None

    def _drag_cancel(self, *_):
        self._pressed_app = None
        self._drag_active = False

    def _drag_end(self, _gesture, dx, dy):
        button, active = self._pressed_app, self._drag_active
        self._drag_cancel()
        if not active:
            return
        if abs(dx) > 60 and abs(dx) > abs(dy):
            self._show_page(self.page + (1 if dx < 0 else -1))
        elif button is not None and button.get_mapped() and max(abs(dx), abs(dy)) <= 12:
            button.clicked()

    def _grid_key(self, widget, event, page, index):
        key = event.keyval
        if key in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down):
            delta = {Gdk.KEY_Left: -1, Gdk.KEY_Right: 1,
                     Gdk.KEY_Up: -_COLUMNS, Gdk.KEY_Down: _COLUMNS}[key]
            index += delta
            if index < 0 and page > 0:
                page -= 1
                index += len(self.buttons[page])
            elif index >= len(self.buttons[page]) and page + 1 < len(self.buttons):
                index = 0
                page += 1
            self._show_page(page, True, max(index, 0))
            return True
        return False

    def _entry_key(self, widget, event):
        if event.keyval == Gdk.KEY_Down:
            if self.rows is None:
                self._show_page(self.page, True)
            else:
                row = self.listbox.get_selected_row()
                if row:
                    row.grab_focus()
            return True
        return False

    def _key(self, widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.window.destroy()
            return True
        if self.rows is None and event.keyval in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down):
            self._show_page(self.page + (1 if event.keyval == Gdk.KEY_Page_Down else -1),
                            not self.entry.has_focus())
            return True
        return False

    def _entry_activate(self, *_):
        if self.rows is None:
            if self.buttons:
                self.buttons[self.page][0].clicked()
        else:
            row = self.listbox.get_selected_row()
            if row:
                self._row_activated(self.listbox, row)

    def _row_activated(self, box, row):
        self.result = row.original
        self.window.destroy()

    def _launch(self, button, app):
        try:
            context = Gdk.Display.get_default().get_app_launch_context()
            context.set_timestamp(Gtk.get_current_event_time())
            if not app.launch([], context):
                raise RuntimeError("The application did not start")
        except (GLib.Error, RuntimeError) as error:
            self.error.set_text(str(error))
            self.error.show()
            return
        self.window.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NiriKat app drawer, picker and power menu")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent.parent / "config.toml")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dmenu", action="store_true", help="pick one line of input")
    mode.add_argument("--power-menu", action="store_true", help="open the power menu")
    mode.add_argument("--dismiss-notifications", action="store_true", help="dismiss the bar's current notifications")
    parser.add_argument("--compact", action="store_true", help="show a centered, non-fullscreen picker")
    parser.add_argument("--toggle", action="store_true", help="close an already open toggleable picker")
    parser.add_argument("--with-nth", type=int, choices=[2])
    parser.add_argument("--select")
    parser.add_argument("--prompt")
    args = parser.parse_args(argv)
    if not args.dmenu and (args.compact or args.toggle or args.with_nth is not None
                           or args.select is not None or args.prompt is not None):
        parser.error("--compact, --toggle, --with-nth, --select and --prompt require --dmenu")
    if args.dismiss_notifications:
        return request_dismiss_all()
    try:
        config = load_config(args.config)
    except (OSError, ValueError) as error:
        print(f"NiriKat: {error}", file=sys.stderr)
        return 1
    rows = [line.removesuffix(b"\n") for line in sys.stdin.buffer] if args.dmenu else None
    if rows == []:
        return 1
    local_picker = args.dmenu and not args.toggle
    flags = Gio.ApplicationFlags.NON_UNIQUE if local_picker else Gio.ApplicationFlags.FLAGS_NONE
    suffix = "PowerMenu" if args.power_menu else "Picker" if args.dmenu else "Launcher"
    app = Gtk.Application(application_id=f"io.github.bill88t.NiriKat.{suffix}", flags=flags)
    drawer: Drawer | None = None
    power: PowerMenu | None = None
    failed = False
    owner_id = 0
    held = False

    def release_hold():
        nonlocal held
        if held:
            held = False
            app.release()

    def close_menu():
        window = app.get_active_window()
        if window is not None:
            window.destroy()
        app.quit()
        release_hold()

    def acquired(_connection, _name):
        nonlocal drawer, power, failed
        try:
            if args.power_menu:
                power = PowerMenu(app, config)
            else:
                drawer = Drawer(app, config, rows, args.select, args.prompt, args.with_nth, compact=args.compact)
        except Exception as error:
            print(f"NiriKat: {error}", file=sys.stderr)
            failed = True
            close_menu()
        finally:
            release_hold()

    def lost(connection, _name):
        nonlocal failed
        if connection is None and held:
            print("NiriKat: session bus unavailable; cannot open menu", file=sys.stderr)
            failed = True
        close_menu()

    def activate(application):
        nonlocal owner_id, held, failed
        if owner_id:
            # Keep same-shortcut toggling, even during asynchronous startup.
            close_menu()
            return
        application.hold()
        held = True
        # All menu modes share the lease, including local stdin pickers. A
        # replacement closes the old menu without activating its selection.
        flags = (Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT | Gio.BusNameOwnerFlags.REPLACE
                 | Gio.BusNameOwnerFlags.DO_NOT_QUEUE)
        try:
            owner_id = Gio.bus_own_name(Gio.BusType.SESSION, _MENU_OWNER, flags, None, acquired, lost)
        except Exception as error:
            print(f"NiriKat: could not claim menu ownership: {error}", file=sys.stderr)
            failed = True
            close_menu()

    app.connect("activate", activate)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        status = app.run([sys.argv[0]])
    finally:
        if owner_id:
            Gio.bus_unown_name(owner_id)
        release_hold()
    if failed or status:
        return status or 1
    if power is not None and power.command is not None:
        try:
            subprocess.run(power.command, check=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"NiriKat: power action failed: {error}", file=sys.stderr)
            return 1
    if args.dmenu:
        if drawer is None or drawer.result is None:
            return 1
        sys.stdout.buffer.write(drawer.result + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
