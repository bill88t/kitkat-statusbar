"""Compact KitKat power panel that returns an argv instead of running it."""

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, Gtk, GtkLayerShell


_ACTIONS = (
    ("Monitor off", "video-display-symbolic", ("niri", "msg", "action", "power-off-monitors"), None),
    ("Suspend", "night-light-symbolic", ("systemctl", "suspend"), None),
    ("Log out", "system-log-out-symbolic", ("niri", "msg", "action", "quit", "-s"), "Log out?"),
    ("Reboot", "system-reboot-symbolic", ("systemctl", "reboot"), "Reboot?"),
    ("Power off", "system-shutdown-symbolic", ("systemctl", "poweroff"), "Power off?"),
    ("Firmware setup", "preferences-system-symbolic", ("systemctl", "reboot", "--firmware-setup"), "Enter setup?"),
)


class PowerMenu:
    """Show a power menu; ``command`` is set only when an action is accepted."""

    def __init__(self, application, config):
        self.command: tuple[str, ...] | None = None
        self._pending = None
        self.window = Gtk.ApplicationWindow(application=application)
        self.window.set_title("NiriKat Power Menu")
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.window.connect("destroy", lambda *_: application.quit())
        self.window.connect("key-press-event", self._key)
        if GtkLayerShell.is_supported():
            GtkLayerShell.init_for_window(self.window)
            GtkLayerShell.set_layer(self.window, GtkLayerShell.Layer.OVERLAY)
            # With no anchors, layer-shell centers the natural-size panel.
            GtkLayerShell.set_exclusive_zone(self.window, -1)
            GtkLayerShell.set_keyboard_mode(self.window, GtkLayerShell.KeyboardMode.EXCLUSIVE)

        bar = config["bar"]
        font = str(bar.get("font", "Roboto")).replace("\\", "\\\\").replace('"', '\\"')
        foreground = str(bar.get("foreground", "#f5f5f5"))
        accent = str(bar.get("accent", "#33b5e5"))
        css = ('.power-menu { background: #262626; border: 1px solid #191919; font-family: "%s"; } '
               '.power-menu label { color: %s; font-size: 14px; } '
               '.power-menu .power-panel { padding: 4px 8px; } '
               '.power-menu button { color: %s; background: none; box-shadow: none; border: 0; '
               'border-radius: 0; -gtk-outline-radius: 0; min-height: 28px; padding: 6px 12px; } '
               '.power-menu button:hover { background: #353535; } '
               '.power-menu button:focus { outline: 1px solid %s; outline-offset: -1px; } '
               '.power-menu separator { background: #3e3e3e; min-height: 1px; }' %
               (font, foreground, foreground, accent))
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode())
        Gtk.StyleContext.add_provider_for_screen(self.window.get_screen(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window.get_style_context().add_class("power-menu")

        self.stack = Gtk.Stack()
        self.stack.get_style_context().add_class("power-panel")
        self.window.add(self.stack)

        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        menu.set_size_request(300, -1)
        for label, icon, command, prompt in _ACTIONS:
            button = self._row(label, icon)
            button.connect("clicked", self._choose, command, prompt)
            menu.pack_start(button, False, False, 0)
            menu.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
        self.close = self._row("Close", "window-close-symbolic")
        self.close.connect("clicked", lambda *_: self.window.destroy())
        menu.pack_start(self.close, False, False, 0)
        self.stack.add_named(menu, "menu")

        confirm = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.prompt = Gtk.Label()
        confirm.pack_start(self.prompt, False, False, 0)
        buttons = Gtk.Box(spacing=6, homogeneous=True)
        self.cancel = Gtk.Button(label="Cancel")
        self.cancel.connect("clicked", self._cancel_confirmation)
        buttons.pack_start(self.cancel, True, True, 0)
        accept = Gtk.Button(label="Confirm")
        accept.connect("clicked", self._confirm)
        buttons.pack_start(accept, True, True, 0)
        confirm.pack_start(buttons, False, False, 0)
        self.stack.add_named(confirm, "confirm")
        self.stack.set_visible_child_name("menu")
        self.window.show_all()
        self.close.grab_focus()

    @staticmethod
    def _row(text: str, icon: str) -> Gtk.Button:
        button = Gtk.Button()
        row = Gtk.Box(spacing=12)
        image = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU)
        image.set_pixel_size(18)
        row.pack_start(image, False, False, 0)
        row.pack_start(Gtk.Label(label=text, xalign=0), True, True, 0)
        button.add(row)
        return button

    def _choose(self, _button, command, prompt):
        if self.command is not None or self._pending is not None:
            return
        if prompt is None:
            self.command = command
            self.window.destroy()
            return
        self._pending = command
        self.prompt.set_text(prompt)
        self.stack.set_visible_child_name("confirm")
        self.cancel.grab_focus()

    def _confirm(self, _button):
        if self._pending is None or self.command is not None:
            return
        self.command = self._pending
        self._pending = None
        self.window.destroy()

    def _cancel_confirmation(self, *_):
        self._pending = None
        self.stack.set_visible_child_name("menu")
        self.close.grab_focus()

    def _key(self, _window, event):
        if event.keyval != Gdk.KEY_Escape:
            return False
        if self._pending is not None:
            self._cancel_confirmation()
        else:
            self.window.destroy()
        return True
