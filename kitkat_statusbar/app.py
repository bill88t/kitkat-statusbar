"""NiriKat's GTK3/Wayland status bar and pull-down shade."""

from __future__ import annotations

import argparse
from datetime import datetime
import getpass
import logging
import json
import os
import pwd
import math
import re
from pathlib import Path
import signal
import subprocess
import time

import gi
from setproctitle import setproctitle

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_foreign("cairo")
import cairo
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, GtkLayerShell, Pango

from .config import load_config
from .metrics import NetworkRateSampler, format_rate
from .interactions import is_pull_down, is_pull_up, should_sync_volume_readback
from .niri_events import NiriFullscreenMonitor
from .notifications import Notification, NotificationDaemon, notification_gicons
from .radios import BLUETOOTH_QUERY, NETWORK_QUERY, bluetooth_state, network_radio_states, run_radio
from .ticker import NotificationTicker
from .tray import StatusNotifierTray


def _run(argv: list[str], timeout: float = 1.0) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _brightness() -> int | None:
    info = _run(["brightnessctl", "--class=backlight", "--machine-readable"])
    match = re.search(r"^.+,backlight,\d+,(\d+)%,\d+$", info, re.MULTILINE)
    return int(match.group(1)) if match else None


def _network_bytes() -> tuple[str | None, int, int]:
    try:
        with Path("/proc/net/route").open(encoding="ascii") as route_file:
            routes = [line.split() for line in route_file.readlines()[1:]]
        default = next((row[0] for row in routes if row[1] == "00000000" and int(row[3], 16) & 1), None)
        with Path("/proc/net/dev").open(encoding="ascii") as dev_file:
            for line in dev_file.readlines()[2:]:
                name, counters = line.split(":", 1)
                if name.strip() == default:
                    values = [int(value) for value in counters.split()]
                    return default, values[0], values[8]
    except (OSError, ValueError, StopIteration):
        pass
    return None, 0, 0


def _battery_state() -> tuple[int, bool] | None:
    for supply in sorted(Path("/sys/class/power_supply").glob("*/")):
        try:
            kind = (supply / "type").read_text(encoding="ascii").strip()
            if kind != "Battery":
                continue
            present = supply / "present"
            if present.is_file() and present.read_text(encoding="ascii").strip() == "0":
                continue
            capacity = int((supply / "capacity").read_text(encoding="ascii"))
            status = (supply / "status").read_text(encoding="ascii").strip()
            return max(0, min(100, capacity)), status == "Charging"
        except (OSError, ValueError):
            continue
    return None


def _battery_pixbuf(level: int, charging: bool) -> GdkPixbuf.Pixbuf:
    width, height = 8, 12
    fill = (level * 10 + 50) // 100
    bolt = {(4, 3), (3, 4), (4, 4), (2, 5), (3, 5), (4, 5), (5, 5),
            (4, 6), (5, 6), (3, 7), (4, 7), (3, 8)}
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            if charging and (x, y) in bolt:
                pixels.extend((20, 20, 20, 255))
            elif (y == 0 and 2 <= x <= 5) or y == 1 or y >= height - fill:
                pixels.extend((255, 255, 255, 255))
            elif y >= 2:
                pixels.extend((255, 255, 255, 86))
            else:
                pixels.extend((0, 0, 0, 0))
    return GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(bytes(pixels)), GdkPixbuf.Colorspace.RGB, True, 8, width, height, width * 4,
    )


def _memory_text() -> str:
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            name, value = line.split(":", 1)
            if name in {"MemTotal", "MemAvailable"}:
                values[name] = int(value.split()[0])
        total, available = values["MemTotal"], values["MemAvailable"]
        return f"RAM  {(total - available) * 100 // total}%  ({(total - available) // 1024}/{total // 1024} MB)"
    except (OSError, ValueError, KeyError, ZeroDivisionError):
        return "RAM  unavailable"


class KitKatBar:
    def __init__(self, config: dict) -> None:
        self.config = config
        logging.getLogger(__name__).debug("constructing status bar; features=%s", config.get("features", {}))
        self.sampler = NetworkRateSampler()
        self.previous_cpu: tuple[int, int] | None = None
        self.shown = False
        self.nav_shown = False
        self.volume_adjusting = False
        self.popup_timer = 0
        self.active_popup = None
        self.ticker_id = None
        self.notification_layout_timer = 0
        self._relayout_passes = 0
        self._input_sources = {}
        self._guarded_controls = set()
        self._custom_tiles = []
        self._swipe_resets = {}
        self.audio_muted = False

        self.bar = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        visual = self.bar.get_screen().get_rgba_visual()
        if visual is not None:
            self.bar.set_visual(visual)
        self.bar.set_decorated(False)
        self.bar.set_resizable(False)
        self.bar.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.bar.set_keep_above(True)
        self.bar.set_skip_taskbar_hint(True)
        self.bar.set_skip_pager_hint(True)
        self.bar.set_name("kitkat-status-bar")
        self._layer(self.bar, GtkLayerShell.Layer.OVERLAY, exclusive=True)
        self.bar.set_size_request(-1, config["bar"]["height"])

        self.row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.row.set_margin_start(4)
        self.row.set_margin_end(4)
        self.bar.add(self.row)
        self.notification_strip = Gtk.Stack(hhomogeneous=False)
        self.notification_icons = Gtk.Box(spacing=4)
        ticker = Gtk.Box(spacing=4)
        self.ticker_icon = Gtk.Box()
        options = config["notifications"]
        self.ticker = NotificationTicker(options["ticker_ms"], options["ticker_animation_ms"], self._stop_ticker)
        ticker.pack_start(self.ticker_icon, False, False, 0)
        ticker.pack_start(self.ticker, True, True, 0)
        self.notification_strip.add_named(self.notification_icons, "icons")
        self.notification_strip.add_named(ticker, "ticker")
        self.row.pack_start(self.notification_strip, True, True, 0)
        self.network_label = self._label("↓ 0 B/s  ↑ 0 B/s")
        self.battery_icon = Gtk.Image()
        self.battery_readout = None
        self.clock_label = self._label("")
        self.row.pack_end(self.clock_label, False, False, 0)
        self.row.pack_end(self.battery_icon, False, False, 0)
        if config["features"]["tray"]:
            # Tray sits to the left of the battery, framed
            # by separators; the separators hide while the tray is empty.
            tray = StatusNotifierTray()
            self.tray = tray
            tray_group = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            self.tray_separators = []
            for first in (True, False):
                separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
                separator.get_style_context().add_class("kitkat-separator")
                self.tray_separators.append(separator)
                tray_group.pack_start(separator, False, False, 0)
                if first:
                    tray_group.pack_start(tray, False, False, 0)
            tray.connect("add", lambda *_: self._update_tray_separators())
            tray.connect("remove", lambda *_: self._update_tray_separators())
            self._update_tray_separators()
            self.row.pack_end(tray_group, False, False, 0)
        self.language_label = None
        self._language_pending = False
        if config["features"].get("keyboard_layout", True) and os.environ.get("NIRI_SOCKET"):
            self.language_label = self._label("")
            self.language_label.set_no_show_all(True)
            self.row.pack_end(self.language_label, False, False, 0)
            self.bar.connect("destroy", self._close_language)
        self.row.pack_end(self.network_label, False, False, 0)
        self.shade_progress = 0.0
        self.slide_timer = 0
        self.flip_timer = 0
        self.panel_height = 1
        self._panel_position = None
        self._panel_side = "right"
        self._pulling = False
        self._blank_pulling = False
        self._radio_polled_at = 0.0
        self._radio_state: dict[str, bool | None] = dict(wifi=None, bluetooth=None, airplane=None)
        self._radio_pending = set()
        self._radio_holds = []
        self.drag = self._edge_drag(False)
        self.touch_drag = self._edge_drag(True)

        self.shade = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.shade.set_decorated(False)
        self.shade.set_resizable(False)
        self.shade.set_keep_above(True)
        self.shade.set_skip_taskbar_hint(True)
        self.shade.set_name("kitkat-notification-shade")
        self._layer(self.shade, GtkLayerShell.Layer.OVERLAY, exclusive=False)
        GtkLayerShell.set_anchor(self.shade, GtkLayerShell.Edge.BOTTOM, True)
        self.shade.connect("key-press-event", self._shade_key)
        self._build_shade()
        self._build_navbar()
        self.shade.connect("hide", self._stop_animations)
        self.shade.connect("destroy", self._stop_animations)
        self.bar.connect("destroy", lambda _bar: self.navbar.destroy())
        Gdk.Screen.get_default().connect("monitors-changed", self._monitors_changed)
        self.notification_daemon = (
            NotificationDaemon(self._notifications_changed) if config["features"]["notifications"] else None
        )
        self.bar.connect("destroy", self._close_notifications)
        self.fs_hidden = False
        self._bar_output_name = None
        self.fs_monitor = NiriFullscreenMonitor(
            self._set_fullscreen_hidden, self._set_empty_workspace, self._bar_output,
        )
        self.bar.connect("map-event", self._bar_mapped)
        self.bar.connect("destroy", self._stop_fullscreen_monitor)
        self._apply_style()

        self.bar.show_all()
        self.shade.hide()
        self._refresh()
        logging.getLogger(__name__).debug("initial status refresh returned; installing refresh timer")
        refresh_id = GLib.timeout_add(config.get("refresh", {}).get("status_ms", 1000), self._refresh)
        self.bar.connect("destroy", lambda _bar: GLib.source_remove(refresh_id))

    def _update_tray_separators(self) -> None:
        for separator in getattr(self, "tray_separators", []):
            separator.set_visible(self.tray.get_children() != [])

    def _refresh_language(self) -> None:
        if self.language_label is not None and not self._language_pending:
            self._language_pending = True
            run_radio(("niri", "msg", "--json", "keyboard-layouts"), self._language_readback)

    def _language_readback(self, output: str | None) -> None:
        self._language_pending = False
        if self.language_label is None:
            return
        label = ""
        if output:
            try:
                layouts = json.loads(output)
                name = layouts["names"][layouts["current_idx"]]
                if "English" in name:
                    label = "EN"
                elif "Greek" in name:
                    label = "GR"
            except (ValueError, KeyError, TypeError, IndexError):
                pass
        self.language_label.set_text(label)
        self.language_label.set_visible(bool(label))
        self.network_label.set_margin_end(3 if label else 0)

    def _close_language(self, _bar: Gtk.Window) -> None:
        self.language_label = None

    @staticmethod
    def _layer(window: Gtk.Window, layer: GtkLayerShell.Layer, exclusive: bool) -> None:
        GtkLayerShell.init_for_window(window)
        GtkLayerShell.set_layer(window, layer)
        GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.LEFT, True)
        GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.ON_DEMAND if not exclusive else GtkLayerShell.KeyboardMode.NONE)
        if exclusive:
            GtkLayerShell.auto_exclusive_zone_enable(window)
        else:
            GtkLayerShell.set_exclusive_zone(window, -1)

    @staticmethod
    def _label(text: str, css_class: str = "") -> Gtk.Label:
        label = Gtk.Label(label=text)
        label.set_xalign(0)
        if css_class:
            label.get_style_context().add_class(css_class)
        return label

    def _build_shade(self) -> None:
        self.shade_scene = Gtk.Overlay()
        self.shade.add(self.shade_scene)
        self.shade_scrim = Gtk.EventBox()
        self.shade_scrim.get_style_context().add_class("shade-scrim")
        self.shade_scene.add(self.shade_scrim)
        self.shade_layout = Gtk.Layout()
        self.shade_scene.add_overlay(self.shade_layout)
        self.shade_scene.connect("size-allocate", lambda *_: self._place_panel())
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        panel.get_style_context().add_class("shade-panel")
        self.shade_panel = panel
        self.shade_layout.put(panel, 0, 0)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.get_style_context().add_class("shade-header")
        panel.pack_start(header, False, False, 0)
        self.time_label = self._label("", "shade-time")
        self.date_label = self._label("", "shade-date")
        header.pack_start(self.time_label, False, False, 0)
        header.pack_start(self.date_label, False, False, 0)
        self.mode_button = Gtk.Button()
        self.mode_icon = Gtk.DrawingArea()
        self.mode_icon.set_size_request(34, 30)
        self.mode_icon.connect("draw", self._draw_mode_icon)
        self.mode_button.add(self.mode_icon)
        self._connect_action(self.mode_button, "clicked", self._flip_page)
        header.pack_end(self.mode_button, False, False, 0)
        self.clear_button = Gtk.Button()
        self.clear_button.set_no_show_all(True)
        clear_path = Path(__file__).parent / "assets" / "ic_notify_clear_normal.png"
        clear_pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(clear_path), 32, 32, True)
        self.clear_button.add(Gtk.Image.new_from_pixbuf(clear_pixbuf))
        self.clear_button.get_child().show()
        self.clear_button.set_tooltip_text("Clear all notifications")
        self.clear_button.set_sensitive(False)
        self._connect_action(self.clear_button, "clicked", self._clear_notifications)
        header.pack_end(self.clear_button, False, False, 0)

        page_frame = Gtk.Overlay()
        panel.pack_start(page_frame, True, True, 0)
        self.pages = Gtk.Stack()
        # The page flip (_flip_page) squeezes the Stack itself; a native Stack
        # transition would render the pages offscreen and glitch here.
        self.pages.set_transition_type(Gtk.StackTransitionType.NONE)
        self.flip_scale = 1.0
        self.flip_active = False
        self.flip_target = "settings"
        self.flip_rect = None
        page_frame.connect("size-allocate", self._refit_page)
        page_frame.add(self.pages)
        settings_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        settings = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        settings_scroll.add(settings)
        self.pages.add_named(settings_scroll, "settings")
        tiles = Gtk.Grid(column_spacing=2, row_spacing=2, column_homogeneous=True, row_homogeneous=True)
        tiles.set_border_width(6)
        self.tiles = tiles
        settings.pack_start(tiles, False, False, 0)
        self.volume_tile = Gtk.Button(label="Volume\n—")
        self.brightness_tile = Gtk.Button(label="Brightness\n—")
        self.cpu_tile = self._label("CPU")
        self.ram_tile = self._label("RAM")
        self.vram_tile = self._label("VRAM")
        self.nav_toggle = Gtk.ToggleButton(label="Navigation\nOff")
        user = getpass.getuser()
        try:
            user = pwd.getpwnam(user).pw_gecos.partition(",")[0] or user
        except KeyError:
            pass
        self.owner_tile = self._label(user)
        self.battery_tile = self._label("Battery\n—")
        self.wifi_tile = Gtk.Button(label="Wi-Fi\n—")
        self.bluetooth_tile = Gtk.Button(label="Bluetooth\n—")
        self.airplane_tile = Gtk.Button(label="Airplane mode\n—")
        self.settings_tile = Gtk.Button(label="Settings")
        options = self.config.get("quick_settings", {})
        settings_command = options.get("settings_command", [])
        if settings_command:
            self._connect_action(self.settings_tile, "clicked", self._run_action, settings_command)
        self._radio_button(self.wifi_tile, "wifi", options.get("wifi_command", ["nm-connection-editor"]))
        self._radio_button(self.bluetooth_tile, "bluetooth", options.get("bluetooth_command", ["blueman-manager"]))
        self._connect_action(self.airplane_tile, "clicked", lambda _button: self._toggle_radio("airplane"))
        for tile in (self.wifi_tile, self.bluetooth_tile, self.airplane_tile):
            tile.set_sensitive(False)

        standard = {
            "owner": (self.owner_tile, "avatar-default-symbolic"),
            "brightness": (self.brightness_tile, "display-brightness-symbolic"),
            "settings": (self.settings_tile, "preferences-system-symbolic"),
            "wifi": (self.wifi_tile, "network-wireless-symbolic"),
            "battery": (self.battery_tile, "battery-good-symbolic"),
            "volume": (self.volume_tile, "audio-volume-high-symbolic"),

            "airplane": (self.airplane_tile, "airplane-mode-symbolic"),
            "bluetooth": (self.bluetooth_tile, "bluetooth-symbolic"),
            "navigation": (self.nav_toggle, "view-grid-symbolic"),
            "cpu": (self.cpu_tile, "utilities-system-monitor-symbolic"),
            "memory": (self.ram_tile, "drive-harddisk-symbolic"),
            "vram": (self.vram_tile, "video-display-symbolic"),
        }
        self.settings_tile.set_sensitive(bool(settings_command))
        custom = {item["name"]: item for item in options["custom"]}
        widgets = []
        for name in options["tiles"]:
            if name.startswith("custom/"):
                item = custom[name[7:]]
                button = Gtk.Button(label=item.get("label", item["name"]))
                state = dict(options=item, button=button, polled=0.0, pending=False, action_pending=False, generation=0)
                self._custom_tiles.append(state)
                self._connect_action(button, "clicked", self._custom_action, state)
                button.set_sensitive(bool(item.get("command")))
                widgets.append((button, item.get("icon", "applications-system-symbolic")))
            else:
                widgets.append(standard[name])
        for index, (tile, icon_name) in enumerate(widgets):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
            content.set_valign(Gtk.Align.CENTER)
            icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.DIALOG)
            icon.set_pixel_size(29)
            icon.get_style_context().add_class("tile-icon")
            content.pack_start(icon, False, False, 0)
            tile.tile_icon = icon
            if tile is self.battery_tile:
                self.tile_battery_icon = icon
            if isinstance(tile, Gtk.Button):
                label = self._label(tile.get_label())
                tile.remove(tile.get_child())
                tile.add(content)
                tile.caption = label
                cell = tile
            else:
                label = tile
                cell = Gtk.EventBox()
                cell.add(content)
            label.set_xalign(0.5)
            label.set_justify(Gtk.Justification.CENTER)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_lines(2)
            content.pack_start(label, False, False, 0)
            cell.get_style_context().add_class("tile")
            cell.set_hexpand(True)
            tiles.attach(cell, index % 3, index // 3, 1, 1)

        self.audio_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.audio_row.pack_start(self._label("VOL"), False, False, 0)
        self.mute_button = Gtk.Button(label="MUTE")
        self._connect_action(self.mute_button, "clicked", self._toggle_mute)
        self.audio_row.pack_start(self.mute_button, False, False, 0)
        self.volume_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1.5, 0.01)
        self._guard_control(self.volume_scale)
        step = max(1, int(self.config.get("audio", {}).get("volume_step", 5))) / 100
        self.volume_scale.set_increments(step, step * 5)
        self.volume_scale.set_draw_value(False)
        self.volume_write = self.volume_scale.connect("value-changed", self._set_volume)
        self.volume_scale.connect("button-press-event", self._volume_press)
        self.volume_scale.connect("button-release-event", self._volume_release)
        self.volume_scale.set_size_request(200, -1)
        self.audio_row.pack_start(self.volume_scale, True, True, 0)
        self.volume_popover = self._slider_popup(self.volume_tile, self.audio_row)
        self.brightness_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        self._guard_control(self.brightness_scale)
        self.brightness_scale.set_draw_value(False)
        self.brightness_scale.set_size_request(260, -1)
        self.brightness_write = self.brightness_scale.connect("value-changed", self._set_brightness)
        self.brightness_popover = self._slider_popup(self.brightness_tile, self.brightness_scale)
        self._connect_action(self.nav_toggle, "clicked", self._toggle_navigation)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.notification_cards = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.notification_cards.set_valign(Gtk.Align.START)
        self.notification_cards.set_border_width(6)
        scroll.add(self.notification_cards)
        self.pages.add_named(scroll, "notifications")
        handle = Gtk.EventBox()
        grip = Gtk.DrawingArea()
        grip.set_size_request(120, 20)
        grip.connect("draw", self._draw_grip)
        handle.add(grip)
        handle.set_margin_top(4)
        handle.set_margin_bottom(4)
        panel.pack_end(handle, False, False, 0)
        self.shade_drag = Gtk.GestureDrag.new(handle)
        self.shade_drag.connect("drag-begin", self._shade_drag_begin)
        self.shade_drag.connect("drag-update", self._shade_drag_update)
        self.shade_drag.connect("drag-end", self._shade_drag_end)
        self.shade_drag.connect("cancel", self._shade_drag_cancel)
        self.blank_drag = Gtk.GestureDrag.new(self.shade)
        self.blank_drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.blank_drag.connect("drag-begin", self._blank_begin)
        self.blank_drag.connect("drag-update", self._blank_update)
        self.blank_drag.connect("drag-end", self._blank_end)
        self.blank_drag.connect("cancel", self._blank_cancel)

    def _begin_input(self, owner, expire) -> None:
        self._end_input(owner)
        duration = self.config["shade"]["interaction_timeout_ms"]
        owner.input_deadline = time.monotonic() + duration / 1000

        def timeout():
            self._input_sources.pop(owner, None)
            owner.input_deadline = 0.0
            expire()
            return GLib.SOURCE_REMOVE

        self._input_sources[owner] = (GLib.timeout_add(duration, timeout), timeout)

    def _input_valid(self, owner) -> bool:
        if time.monotonic() < getattr(owner, "input_deadline", 0.0):
            return True
        source = self._input_sources.get(owner)
        if source is not None:
            GLib.source_remove(source[0])
            source[1]()
        return False

    def _end_input(self, owner) -> None:
        source = self._input_sources.pop(owner, None)
        if source is not None:
            GLib.source_remove(source[0])
        owner.input_deadline = 0.0

    def _expire_drag(self, gesture) -> None:
        # Invalidate first: reset() can synchronously emit cancel/end signals.
        gesture.allowed = False
        self._pull_gesture = None
        self._pulling = self._blank_pulling = self._blank_allowed = False
        gesture.reset()
        self._dismiss_slider()
        self.volume_adjusting = False
        self._stop_animations(self.shade)
        self._set_shade_progress(0)
        self.shown = False
        self.shade.hide()

    def _guard_control(self, widget) -> None:
        if widget in self._guarded_controls:
            return
        self._guarded_controls.add(widget)
        press = Gtk.GestureMultiPress.new(widget)
        press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        press.set_button(0)
        widget.input_press = press

        def expire():
            # Insensitivity makes GTK cancel its own button/range grabs too;
            # clearing our flags alone would leave the native press alive.
            sensitive = widget.get_sensitive()
            widget.set_sensitive(False)
            press.reset()
            hold = getattr(widget, "input_hold", None)
            if hold is not None:
                hold.did_hold = False
                hold.reset()
            widget.unset_state_flags(Gtk.StateFlags.ACTIVE | Gtk.StateFlags.PRELIGHT)
            if widget is getattr(self, "volume_scale", None):
                self.volume_adjusting = False
            if widget is getattr(self, "nav_toggle", None):
                widget.set_active(self.nav_shown)
            widget.set_sensitive(sensitive)

        def pressed(*_args):
            self._begin_input(widget, expire)
            if widget is getattr(self, "volume_scale", None):
                self.volume_adjusting = True

        def released(*_args):
            if widget is getattr(self, "volume_scale", None):
                self._volume_release(widget, None)

        press.connect("pressed", pressed)
        press.connect("released", released)

        def key(_widget, _event):
            self._begin_input(widget, expire)
            return False

        widget.connect("key-press-event", key)
        widget.connect("scroll-event", key)

        def destroy(_widget):
            self._end_input(widget)
            self._guarded_controls.discard(widget)

        widget.connect("destroy", destroy)

    def _connect_action(self, widget, signal_name, callback, *args) -> None:
        self._guard_control(widget)

        def action(control, *signal_args):
            # No deadline means an accessibility/programmatic activation.
            # An expired pointer/key sequence keeps its zero deadline until
            # a genuinely new press, so a late release cannot run an action.
            if hasattr(control, "input_deadline") and not self._input_valid(control):
                if control is getattr(self, "nav_toggle", None):
                    control.set_active(self.nav_shown)
                return
            callback(control, *signal_args, *args)

        widget.connect(signal_name, action)

    def _reset_inputs(self) -> None:
        for owner in list(self._input_sources):
            self._end_input(owner)
        self._pull_gesture = None
        self._pulling = self._blank_pulling = self._blank_allowed = False
        self.volume_adjusting = False
        for gesture in (self.drag, self.touch_drag, self.shade_drag, self.blank_drag):
            gesture.allowed = False
            gesture.reset()
        for reset in list(self._swipe_resets.values()):
            reset()
        for widget in self._guarded_controls:
            widget.input_deadline = 0.0
            sensitive = widget.get_sensitive()
            widget.set_sensitive(False)
            widget.input_press.reset()
            widget.unset_state_flags(Gtk.StateFlags.ACTIVE | Gtk.StateFlags.PRELIGHT)
            widget.set_sensitive(sensitive)
        for hold in self._radio_holds:
            hold.did_hold = False
            hold.reset()

    def _refresh_custom_tiles(self, force: bool = False) -> None:
        for state in self._custom_tiles:
            item = state["options"]
            if not item.get("exec") or state["pending"]:
                continue
            if not force and time.monotonic() - state["polled"] < item.get("interval", 2):
                continue
            state["polled"] = time.monotonic()
            state["pending"] = True
            state["generation"] += 1
            generation = state["generation"]
            deadline = time.monotonic() + self.config["shade"]["interaction_timeout_ms"] / 1000

            def done(output, state=state, generation=generation, deadline=deadline):
                if state["generation"] != generation:
                    return
                state["pending"] = False
                if time.monotonic() >= deadline:
                    return
                item, button = state["options"], state["button"]
                label = item.get("label", item["name"])
                try:
                    data = json.loads(output) if output is not None and item.get("return_type") == "json" else {"text": output}
                    if not isinstance(data, dict):
                        raise ValueError("expected a JSON object")
                    text = data.get("text")
                    value = str(text).strip().splitlines()[0] if text is not None and str(text).strip() else "Unavailable"
                    value = item.get("text_map", {}).get(value, value)
                    self._caption(button, label.splitlines()[0] + "\n" + value)
                    button.set_tooltip_text(str(data.get("tooltip", item.get("tooltip", ""))))
                    style = button.get_style_context()
                    (style.add_class if data.get("active", False) else style.remove_class)("tile-on")
                    button.tile_icon.set_from_icon_name(data.get("icon", item.get("icon", "applications-system-symbolic")), Gtk.IconSize.DIALOG)
                except (ValueError, TypeError, GLib.Error):
                    self._caption(button, label + "\nUnavailable")

            run_radio([str(Path(part).expanduser()) if index == 0 else part
                       for index, part in enumerate(item["exec"])], done)

    def _custom_action(self, button, state) -> None:
        command = state["options"].get("command", [])
        if not command or state["action_pending"]:
            return
        state["pending"] = True
        state["action_pending"] = True
        state["generation"] += 1
        generation = state["generation"]
        deadline = time.monotonic() + self.config["shade"]["interaction_timeout_ms"] / 1000

        def done(output):
            if state["generation"] != generation:
                return
            state["pending"] = False
            state["action_pending"] = False
            if time.monotonic() >= deadline:
                return
            button.set_tooltip_text(None if output is not None else "Command failed")
            self._refresh_custom_tiles(force=True)

        run_radio([str(Path(part).expanduser()) if index == 0 else part
                   for index, part in enumerate(command)], done)

    def _slider_popup(self, tile: Gtk.Button, control: Gtk.Widget) -> Gtk.Popover:
        popup = Gtk.Popover.new(tile)
        popup.set_position(Gtk.PositionType.BOTTOM)
        popup.get_style_context().add_class("slider-popup")
        popup.add(control)
        control.show_all()
        self._connect_action(tile, "clicked", self._show_slider, popup)
        return popup

    @staticmethod
    def _caption(tile: Gtk.Button, text: str) -> None:
        if hasattr(tile, "caption"):
            tile.caption.set_text(text)
            tile.get_accessible().set_name(text.replace("\n", ": "))

    def _radio_button(self, button: Gtk.Button, name: str, open_command: list[str]) -> None:
        self._guard_control(button)
        button.set_tooltip_text("Tap to open settings; hold to toggle")
        hold = Gtk.GestureLongPress.new(button)
        hold.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def tap(widget):
            if not getattr(hold, "did_hold", False) and open_command:
                self._run_action(widget, open_command)

        def pressed(gesture, _x, _y):
            if not self._input_valid(button):
                return
            gesture.did_hold = True
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._toggle_radio(name)

        hold.connect("begin", lambda gesture, _seq: setattr(gesture, "did_hold", False))
        hold.connect("pressed", pressed)
        def ended(gesture, _seq):
            deadline = getattr(button, "input_deadline", 0.0)

            def clear():
                if getattr(button, "input_deadline", 0.0) == deadline:
                    gesture.did_hold = False
                return GLib.SOURCE_REMOVE

            GLib.idle_add(clear)

        hold.connect("end", ended)
        button.input_hold = hold
        self._connect_action(button, "clicked", tap)
        self._radio_holds.append(hold)

    def _refresh_radios(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._radio_polled_at < 2.5:
            return
        self._radio_polled_at = time.monotonic()
        options = self.config.get("quick_settings", {})

        def network(output):
            self._radio_pending.discard("network")
            wifi, airplane = network_radio_states(output or "")
            self._set_radio_state("wifi", self.wifi_tile, "Wi-Fi", wifi)
            self._set_radio_state("airplane", self.airplane_tile, "Airplane mode", airplane)

        def bluetooth(output):
            self._radio_pending.discard("bluetooth-query")
            self._set_radio_state("bluetooth", self.bluetooth_tile, "Bluetooth", bluetooth_state(output or ""))

        if {"wifi", "airplane"}.intersection(options["tiles"]) and "network" not in self._radio_pending:
            self._radio_pending.add("network")
            run_radio(NETWORK_QUERY, network)
        if "bluetooth" in options["tiles"] and "bluetooth-query" not in self._radio_pending:
            self._radio_pending.add("bluetooth-query")
            run_radio(BLUETOOTH_QUERY, bluetooth)

    def _set_radio_state(self, name: str, tile: Gtk.Button, label: str, enabled: bool | None) -> None:
        self._radio_state[name] = enabled
        tile.set_sensitive(enabled is not None)
        self._caption(tile, f"{label}\n" + ("On" if enabled else "Off" if enabled is False else "Unavailable"))
        style = tile.get_style_context()
        (style.add_class if enabled else style.remove_class)("tile-on")

    def _toggle_radio(self, name: str) -> None:
        current = self._radio_state[name]
        token = f"toggle-{name}"
        if current is None or token in self._radio_pending:
            return
        command = {
            "wifi": ("nmcli", "radio", "wifi"),
            "bluetooth": ("bluetoothctl", "power"),
            "airplane": ("nmcli", "radio", "all"),
        }[name]
        desired = current if name == "airplane" else not current
        self._radio_pending.add(token)

        def done(output):
            self._radio_pending.discard(token)
            if output is None:
                getattr(self, f"{name}_tile").set_tooltip_text("Could not change radio state")
            self._refresh_radios(force=True)

        run_radio((*command, "on" if desired else "off"), done)

    def _notification_image(self, item: Notification, size: int, *, prefer_image: bool = False) -> Gtk.Image:
        theme = Gtk.IconTheme.get_default()
        scale = self.bar.get_scale_factor()
        lookup_flags = Gtk.IconLookupFlags.FORCE_SIZE | Gtk.IconLookupFlags.USE_BUILTIN
        for icon in notification_gicons(item, prefer_image=prefer_image):
            if isinstance(icon, Gio.FileIcon):
                path = icon.get_file().get_path()
                try:
                    if path is not None and Path(path).is_file():
                        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
                        return Gtk.Image.new_from_pixbuf(pixbuf)
                except (GLib.Error, OSError):
                    continue
            elif theme.lookup_by_gicon_for_scale(icon, size, scale, lookup_flags) is not None:
                image = Gtk.Image.new_from_gicon(icon, Gtk.IconSize.MENU)
                image.set_pixel_size(size)
                return image
        image = Gtk.Image.new_from_icon_name("dialog-information-symbolic", Gtk.IconSize.MENU)
        image.set_pixel_size(size)
        return image

    def _clear_notifications(self, _button: Gtk.Button) -> None:
        daemon = self.notification_daemon
        if daemon is not None:
            self._hide_shade()
            daemon.dismiss_all()

    @staticmethod
    def _notification_revealed(row: Gtk.Revealer, _property) -> None:
        if row.closing and not row.get_child_revealed():
            row.destroy()

    def _notification_swipe(self, target: Gtk.EventBox, card: Gtk.Widget, identifier: int) -> None:
        gesture = Gtk.GestureDrag.new(target)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.allowed = False
        gesture.claimed = False
        gesture.animation = 0
        gesture.dismissing = False

        def set_offset(dx: float) -> None:
            # Translate the card by moving the EventBox's native window: this
            # never touches GTK allocations, so the list keeps its layout.
            window = target.get_window()
            if window is None:
                return
            allocation = target.get_allocation()
            window.move(allocation.x + round(dx), allocation.y)

        def current_offset() -> float:
            window = target.get_window()
            if window is None:
                return 0.0
            position_x, _position_y = window.get_position()
            return position_x - target.get_allocation().x

        def animate(end_x: float, dismiss: bool) -> None:
            if gesture.animation:
                GLib.source_remove(gesture.animation)
                gesture.animation = 0
            gesture.dismissing = dismiss
            start_x = current_offset()
            start = time.monotonic()
            duration = max(0, self.config.get("notifications", {}).get("dismiss_animation_ms", 200)) / 1000

            def step():
                if dismiss and not self._input_valid(gesture):
                    return GLib.SOURCE_REMOVE
                progress = min(1.0, (time.monotonic() - start) / duration) if duration else 1.0
                set_offset(start_x + (end_x - start_x) * (1 - (1 - progress) ** 3))
                if progress < 1:
                    return GLib.SOURCE_CONTINUE
                gesture.animation = 0
                if dismiss and self.notification_daemon is not None:
                    card.set_opacity(0)
                    set_offset(0)
                    def commit():
                        daemon = self.notification_daemon
                        if daemon is not None and gesture.dismissing and self._input_valid(gesture) and self.shown:
                            daemon.dismiss(identifier)
                        self._end_input(gesture)
                        return GLib.SOURCE_REMOVE

                    GLib.idle_add(commit)
                else:
                    self._end_input(gesture)
                return GLib.SOURCE_REMOVE

            if duration:
                gesture.animation = GLib.timeout_add(16, step)
            else:
                step()

        def begin(drag, _x, _y):
            logging.getLogger(__name__).debug("notification %s swipe begin", identifier)
            if drag.dismissing:
                drag.allowed = False
                drag.set_state(Gtk.EventSequenceState.DENIED)
                return
            if drag.animation:
                GLib.source_remove(drag.animation)
                drag.animation = 0
            drag.start_offset = current_offset()
            drag.allowed = True
            drag.claimed = False
            self._begin_input(drag, reset)

        def update(drag, x, y):
            if not drag.allowed or not self._input_valid(drag):
                return
            if drag.claimed:
                set_offset(drag.start_offset + x)
                return
            threshold = self.config.get("shade", {}).get("swipe_threshold", 12)
            if abs(x) > threshold and abs(x) > abs(y):
                drag.claimed = True
                drag.set_state(Gtk.EventSequenceState.CLAIMED)
                set_offset(drag.start_offset + x)
            elif abs(y) > threshold and abs(y) > abs(x):
                drag.allowed = False
                drag.set_state(Gtk.EventSequenceState.DENIED)

        def end(drag, x, _y):
            daemon = self.notification_daemon
            logging.getLogger(__name__).debug("notification %s swipe end x=%.1f allowed=%s claimed=%s", identifier, x, drag.allowed, drag.claimed)
            if drag.allowed and self._input_valid(drag) and drag.claimed:
                distance = drag.start_offset + x
                commit = daemon is not None and abs(distance) >= self.config.get("shade", {}).get("commit_distance", 36)
                end_x = math.copysign(target.get_allocated_width(), distance) if commit else 0
                animate(end_x, commit)
            drag.allowed = False
            drag.claimed = False

        def cancel(drag, _sequence):
            self._end_input(drag)
            if drag.allowed and drag.claimed:
                animate(0, False)
            drag.allowed = False
            drag.claimed = False

        def reset():
            gesture.allowed = gesture.claimed = False
            self._end_input(gesture)
            if gesture.animation:
                GLib.source_remove(gesture.animation)
                gesture.animation = 0
            gesture.dismissing = False
            set_offset(0)
            card.set_opacity(1)
            gesture.reset()

        def destroy(_widget):
            self._end_input(gesture)
            self._swipe_resets.pop(gesture, None)
            if gesture.animation:
                GLib.source_remove(gesture.animation)
                gesture.animation = 0

        target.connect("destroy", destroy)
        self._swipe_resets[gesture] = reset
        gesture.connect("drag-begin", begin)
        gesture.connect("drag-update", update)
        gesture.connect("drag-end", end)
        gesture.connect("cancel", cancel)
        target.swipe_gesture = gesture

    def _relayout_notification_rows(self) -> bool:
        if not self.shown:
            self.notification_layout_timer = 0
            return GLib.SOURCE_REMOVE
        # The panel is manually allocated inside Gtk.Layout, so queued child
        # resizes otherwise do not reflow the list during the reveal animation.
        self.shade_panel.size_allocate(self.shade_panel.get_allocation())
        self._relayout_passes += 1
        settling = any(row.closing for row in self.notification_cards.get_children())
        if settling or self._relayout_passes < 12:
            return GLib.SOURCE_CONTINUE
        self.notification_layout_timer = 0
        # A row inserted while the collapse ran was allocated against the
        # stale list rect; queue a fresh pass so it takes real space.
        self.shade_panel.queue_resize()
        return GLib.SOURCE_REMOVE

    def _log_notification_layout(self, label: str) -> bool:
        rows = [(row.notification.id, row.get_allocation().y, row.get_allocated_height(),
                 row.closing, row.get_mapped()) for row in self.notification_cards.get_children()]
        logging.getLogger(__name__).debug("notification layout %s: %s", label, rows)
        return GLib.SOURCE_REMOVE

    def _notifications_changed(self, identifier: int | None) -> None:
        daemon = self.notification_daemon
        if daemon is None:
            return
        self.clear_button.set_sensitive(bool(daemon.items))
        for child in self.notification_icons.get_children():
            child.destroy()
        items = list(reversed(daemon.items.values()))
        cards = {card.notification.id: card for card in self.notification_cards.get_children()
                 if not card.closing}
        for identifier_, card in list(cards.items()):
            if daemon.items.get(identifier_) != card.notification:
                if identifier_ not in daemon.items and self.shown and card.get_mapped():
                    card.closing = True
                    if logging.getLogger(__name__).isEnabledFor(logging.DEBUG):
                        self._log_notification_layout("before dismiss")
                        GLib.timeout_add(100, self._log_notification_layout, "100ms after dismiss")
                        GLib.timeout_add(400, self._log_notification_layout, "400ms after dismiss")
                    card.set_sensitive(False)
                    card.set_reveal_child(False)
                    if not self.notification_layout_timer:
                        self.notification_layout_timer = GLib.timeout_add(16, self._relayout_notification_rows)
                    if card.get_parent() is not None and not card.get_child_revealed():
                        card.destroy()
                else:
                    card.destroy()
                del cards[identifier_]
        options = self.config.get("notifications", {})
        limit = options.get("max_icons", 8)
        for item in items[:limit]:
            icon = self._notification_image(item, 16)
            icon.set_tooltip_text(item.summary or item.app)
            self.notification_icons.pack_start(icon, False, False, 0)
        if len(items) > limit:
            self.notification_icons.pack_start(self._label(f"+{len(items) - limit}"), False, False, 0)

        for index, item in enumerate(items):
            if item.id in cards:
                continue
            row = Gtk.Revealer()
            row.notification = item
            row.closing = False
            row.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
            row.set_transition_duration(max(0, self.config.get("notifications", {}).get("dismiss_animation_ms", 200)))
            row.connect("notify::child-revealed", self._notification_revealed)
            card = Gtk.Box(spacing=8)
            card.set_margin_bottom(3)
            touch_area = Gtk.EventBox()
            # A native window lets the swipe translate the card by moving the
            # window itself, leaving GTK allocations - and the list reflow -
            # untouched.
            touch_area.set_visible_window(True)
            row.add(touch_area)
            touch_area.add(card)
            card.get_style_context().add_class("shade-row")
            card.pack_start(self._notification_image(item, 36, prefer_image=True), False, False, 0)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            title = self._label(item.summary or item.app, "notification-title")
            title.set_ellipsize(Pango.EllipsizeMode.END)
            text.pack_start(title, False, False, 0)
            if item.body:
                body = self._label(item.body, "notification-body")
                body.set_line_wrap(True)
                body.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                body.set_max_width_chars(72)
                text.pack_start(body, False, False, 0)
            if item.actions:
                actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE)
                for key, label in item.actions:
                    button = Gtk.Button(label=label[:64] or item.app)
                    self._connect_action(button, "clicked", lambda _button, i=item.id, k=key: daemon.invoke(i, k))
                    actions.add(button)
                text.pack_start(actions, False, False, 0)
            card.pack_start(text, True, True, 0)
            dismiss = Gtk.Button(label="×")
            dismiss.set_tooltip_text("Dismiss notification")
            dismiss.set_valign(Gtk.Align.START)
            self._connect_action(dismiss, "clicked", lambda _button, i=item.id: daemon.dismiss(i))
            card.pack_end(dismiss, False, False, 0)
            stamp = self._label(item.received.strftime("%H:%M"), "notification-body")
            stamp.set_valign(Gtk.Align.START)
            card.pack_end(stamp, False, False, 0)
            self._notification_swipe(touch_area, card, item.id)
            self.notification_cards.pack_start(row, False, False, 0)
            self.notification_cards.reorder_child(row, index)
            row.set_reveal_child(True)
        self.notification_icons.show_all()
        self.notification_cards.show_all()
        self._relayout_passes = 0
        if self.shown and not self.notification_layout_timer:
            # Rows added while the relayout timer is idle never see an
            # allocation pass: the panel sits in a Gtk.Layout, which blocks
            # resize propagation. Give the list one or more fresh passes.
            self.notification_layout_timer = GLib.timeout_add(16, self._relayout_notification_rows)

        item = daemon.items.get(identifier) if identifier is not None else None
        if item is not None and not self.shown and self.bar.get_mapped() and self.ticker.hold_ms > 0:
            self.ticker_id = item.id
            for child in self.ticker_icon.get_children():
                child.destroy()
            self.ticker_icon.add(self._notification_image(item, 16))
            self.ticker_icon.show_all()
            message = "\n".join(part for part in (item.summary or item.app, item.body) if part)
            self.notification_strip.set_visible_child_name("ticker")
            if not self.ticker.play(message):
                self._stop_ticker()
        elif self.ticker_id is not None and self.ticker_id not in daemon.items:
            self._stop_ticker()

    def _stop_ticker(self) -> None:
        self.ticker.stop()
        self.ticker_id = None
        self.notification_strip.set_visible_child_name("icons")

    def _close_notifications(self, _bar: Gtk.Window) -> None:
        self.ticker.stop()
        if self.notification_daemon is not None:
            self.notification_daemon.close()

    def _show_slider(self, _tile: Gtk.Button, popup: Gtk.Popover) -> None:
        self._dismiss_slider()
        self._refresh()
        if not _tile.get_sensitive():
            return
        self.active_popup = popup
        popup.popup()
        self._reset_slider_timer()

    def _reset_slider_timer(self) -> None:
        if self.popup_timer:
            GLib.source_remove(self.popup_timer)
        interval = self.config.get("shade", {}).get("slider_timeout_ms", 3500)
        self.popup_timer = GLib.timeout_add(interval, self._slider_timeout)

    def _slider_timeout(self) -> bool:
        self.popup_timer = 0
        self._dismiss_slider()
        return GLib.SOURCE_REMOVE

    def _dismiss_slider(self) -> None:
        self.volume_adjusting = False
        if self.popup_timer:
            GLib.source_remove(self.popup_timer)
            self.popup_timer = 0
        if self.active_popup is not None:
            popup, self.active_popup = self.active_popup, None
            popup.hide()

    def _set_brightness(self, scale: Gtk.Scale) -> None:
        if self.active_popup is not self.brightness_popover:
            return
        if hasattr(scale, "input_deadline") and not self._input_valid(scale):
            return
        value = round(scale.get_value())
        output = _run(["brightnessctl", "--class=backlight", "--machine-readable", "set", f"{value}%"])
        self._caption(self.brightness_tile, f"Brightness\n{value}%" if output else "Brightness\nUnavailable")
        self.brightness_tile.set_tooltip_text(None if output else "Could not set the backlight")
        self._reset_slider_timer()

    def _build_navbar(self) -> None:
        options = self.config.get("navigation", {})
        self.navbar = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        visual = self.navbar.get_screen().get_rgba_visual()
        if visual is not None:
            self.navbar.set_visual(visual)
        self.navbar.set_decorated(False)
        self.navbar.set_resizable(False)
        self.navbar.set_skip_taskbar_hint(True)
        self.navbar.set_skip_pager_hint(True)
        self.navbar.set_name("kitkat-nav-bar")
        GtkLayerShell.init_for_window(self.navbar)
        GtkLayerShell.set_layer(self.navbar, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self.navbar, GtkLayerShell.KeyboardMode.NONE)
        for edge in (GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self.navbar, edge, True)
        # Fractional output scaling can leave the logical bottom edge a
        # physical pixel short. Bleed one logical pixel past that edge.
        # The compositor subtracts the bottom margin from the auto zone,
        # keeping the reserved height and the buttons in their original place.
        edge_bleed = 1
        GtkLayerShell.set_margin(self.navbar, GtkLayerShell.Edge.BOTTOM, -edge_bleed)
        GtkLayerShell.auto_exclusive_zone_enable(self.navbar)
        self.navbar_row = Gtk.Box()
        self.navbar_row.set_margin_bottom(edge_bleed)
        self.navbar.add(self.navbar_row)
        self.navbar.set_size_request(-1, options.get("height", 44) + edge_bleed)
        self._populate_navigation()

    def _populate_navigation(self) -> None:
        for child in self.navbar_row.get_children():
            self.navbar_row.remove(child)
        options = self.config["navigation"]
        items = []
        if menu_command := options["menu_command"]:
            items.append({"label": "○", "command": menu_command, "tooltip": "Open menu"})
        items.extend(options.get("buttons", []))
        for item in items:
            command = item.get("command", [])
            if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
                continue
            button = Gtk.Button(label=str(item.get("label", "?")))
            button.set_tooltip_text(str(item.get("tooltip", " ".join(command))))
            command = [os.path.expanduser(command[0]), *command[1:]]
            button.set_property("focus-on-click", False)
            button.tap_started = 0.0
            button.tap_timer = 0
            button.connect("draw", self._draw_nav_tap)
            button.connect("destroy", self._stop_nav_tap)

            def clicked(button, command=command):
                self._animate_nav_tap(button)
                self._run_action(button, command)
                button.set_state_flags(Gtk.StateFlags.NORMAL, True)

            self._connect_action(button, "clicked", clicked)
            self.navbar_row.pack_start(button, True, True, 0)
        self.navbar_row.show_all()

    def _animate_nav_tap(self, button) -> None:
        self._stop_nav_tap(button)
        button.tap_started = time.monotonic()
        duration = self.config["navigation"]["tap_animation_ms"] / 1000

        def tick():
            button.queue_draw()
            if time.monotonic() - button.tap_started >= duration:
                button.tap_started = 0.0
                button.tap_timer = 0
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        button.tap_timer = GLib.timeout_add(16, tick)
        button.queue_draw()

    def _stop_nav_tap(self, button) -> None:
        if button.tap_timer:
            GLib.source_remove(button.tap_timer)
            button.tap_timer = 0
        button.tap_started = 0.0

    def _draw_nav_tap(self, button, cr) -> bool:
        if button.tap_started:
            duration = self.config["navigation"]["tap_animation_ms"] / 1000
            progress = min(1.0, (time.monotonic() - button.tap_started) / duration)
            width, height = button.get_allocated_width(), button.get_allocated_height()
            radius = width * (0.25 + 0.25 * progress)
            cr.save()
            cr.set_source_rgba(1, 1, 1, 0.3 * (1 - progress))
            cr.arc(width / 2, height / 2, radius, 0, 2 * math.pi)
            cr.fill()
            cr.restore()
        return False

    def _apply_style(self) -> None:
        bar = self.config.get("bar", {})
        shade = self.config.get("shade", {})
        css = f"""
        window#kitkat-status-bar {{ background: {bar.get('background', '#000000')}; color: {bar.get('foreground', '#f5f5f5')}; }}
        window#kitkat-status-bar.empty-workspace {{ background: alpha({bar.get('background', '#000000')}, {bar.get('empty_opacity', 0.5)}); }}
        window#kitkat-notification-shade, #kitkat-notification-shade layout {{ background: transparent; color: #f5f5f5; }}
        #kitkat-notification-shade .shade-scrim {{ background: rgba(0, 0, 0, 0.62); }}
        #kitkat-notification-shade .shade-panel {{ background: {shade.get('background', '#121212')}; }}
        #kitkat-status-bar label, #kitkat-status-bar .ticker-text {{ color: {bar.get('foreground', '#f5f5f5')}; font-family: {bar.get('font', 'Roboto')}, sans-serif; font-size: {bar.get('font_size', 11)}px; }}
        #kitkat-status-bar button, #kitkat-notification-shade .shade-header button {{
            background: none; box-shadow: none; border: 0; border-radius: 0;
            padding: 0; margin: 0; min-height: 0; min-width: 16px; color: #fff;
        }}
        #kitkat-status-bar button:hover, #kitkat-notification-shade .shade-header button:hover {{ background: #303030; }}
        #kitkat-status-bar .kitkat-separator {{ background: transparent; color: transparent; margin: 0 3px; min-height: 8px; }}
        #kitkat-notification-shade label {{ color: #f5f5f5; font-family: {bar.get('font', 'Roboto')}, sans-serif; font-size: 12px; }}
        #kitkat-notification-shade .shade-header {{ background: #080808; padding: 5px 8px 5px 12px; border-bottom: 1px solid #353535; }}
        #kitkat-notification-shade .shade-time {{ font-size: 31px; font-weight: 300; }}
        #kitkat-notification-shade .shade-date {{ font-size: 11px; color: #cecece; }}
        #kitkat-notification-shade .tile {{ background: #181818; border: 0; border-radius: 0; box-shadow: none; min-height: 110px; padding: 6px; }}
        #kitkat-notification-shade .tile label {{ font-size: 11px; }}
        #kitkat-notification-shade .tile .tile-icon {{ color: #bfbfbf; }}
        #kitkat-notification-shade .tile-on .tile-icon, #kitkat-notification-shade .tile:checked .tile-icon {{ color: {bar.get('accent', '#33b5e5')}; }}
        #kitkat-notification-shade button.tile:hover, #kitkat-notification-shade button.tile:checked {{ background: #2a2a2a; }}
        popover.slider-popup {{ background: #3b3b3b; color: #fff; padding: 8px; border: 1px solid #222; border-radius: 2px; }}
        popover.slider-popup scale trough {{ background: #6a6a6a; min-height: 3px; }}
        popover.slider-popup scale highlight {{ background: {bar.get('accent', '#33b5e5')}; }}
        #kitkat-notification-shade .shade-row {{ background: #202020; padding: 6px 8px; }}
        #kitkat-notification-shade .notification-title {{ font-weight: bold; }}
        #kitkat-notification-shade .notification-body {{ color: #bcbcbc; }}
        #kitkat-notification-shade button {{ background: #282828; color: #f5f5f5; border: 1px solid #424242; border-radius: 0; padding: 2px 6px; min-height: 20px; }}
        #kitkat-notification-shade button:checked {{ background: #404040; }}
        #kitkat-notification-shade scale trough {{ background: #50565e; min-height: 3px; }}
        #kitkat-notification-shade scale highlight {{ background: {bar.get('accent', '#33b5e5')}; }}
        """
        # KitKat-style bottom navigation bar
        css += f"""
        #kitkat-nav-bar {{ background: #000; }}
        #kitkat-nav-bar.empty-workspace {{ background: alpha(#000, {bar.get('empty_opacity', 0.5)}); }}
        #kitkat-nav-bar label {{ color: #f5f5f5; font-family: {bar.get('font', 'Roboto')}, sans-serif; font-size: 15px; }}
        #kitkat-nav-bar button {{ background: none; border: 0; box-shadow: none; border-radius: 0; min-width: 40px; padding: 3px 8px; }}
        #kitkat-nav-bar button:focus, #kitkat-nav-bar button:active, #kitkat-nav-bar button:checked, #kitkat-nav-bar button:hover {{ background: none; box-shadow: none; }}
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _refresh(self) -> bool:
        logger = logging.getLogger(__name__)
        logger.debug("status refresh started (shade_shown=%s)", self.shown)
        now = datetime.now()
        self.clock_label.set_text(now.strftime("%H:%M"))
        self._refresh_language()
        self.time_label.set_text(now.strftime("%H:%M"))
        self.date_label.set_text(now.strftime("%A\n%d %B %Y").upper())
        interface, down, up = _network_bytes()
        rates = self.sampler.update(down, up, time.monotonic(), interface)
        features = self.config.get("features", {})
        selected = self.config["quick_settings"]["tiles"]
        self.network_label.set_visible(features.get("network_speed", True))
        if features.get("network_speed", True):
            idle_limit = features.get("network_idle_bps", 1024)
            self.network_label.set_visible(max(rates) >= idle_limit)
            self.network_label.set_text(format_rate(*rates))
        battery = _battery_state() if features.get("battery", True) or "battery" in selected else None
        self.battery_icon.set_visible(battery is not None and features.get("battery", True))
        if battery is not None and battery != self.battery_readout:
            level, charging = battery
            glyph = _battery_pixbuf(level, charging)
            self.battery_icon.set_from_pixbuf(glyph.scale_simple(10, 15, GdkPixbuf.InterpType.BILINEAR))
            self.battery_icon.set_tooltip_text(f"{level}%" + (" · Charging" if charging else ""))
            self.battery_readout = battery
        self.battery_tile.set_text(f"Battery\n{battery[0]}%" if battery else "Battery\nUnavailable")
        if hasattr(self, "tile_battery_icon"):
            level = battery[0] if battery else 0
            name = "full" if level >= 95 else "good" if level >= 50 else "low" if level >= 15 else "empty"
            suffix = "-charging" if battery and battery[1] else ""
            self.tile_battery_icon.set_from_icon_name(f"battery-{name}{suffix}-symbolic", Gtk.IconSize.DIALOG)

        if "cpu" in selected:
            self.cpu_tile.set_text(f"CPU\n{self._cpu_percent()}%")
        if "memory" in selected:
            self.ram_tile.set_text(_memory_text().replace("RAM  ", "RAM\n", 1))
        if "vram" in selected:
            self.vram_tile.set_text(self._vram_text().replace("VRAM ", "VRAM\n", 1))
        if not self.shown:
            return True
        if self.pages.get_visible_child_name() == "settings":
            self._refresh_radios()
            self._refresh_custom_tiles()
        if "volume" in selected:
            self._refresh_audio()
        brightness = _brightness() if "brightness" in selected else None
        self.brightness_tile.set_sensitive(brightness is not None)
        if brightness is not None and not self.brightness_popover.get_visible():
            with self.brightness_scale.handler_block(self.brightness_write):
                self.brightness_scale.set_value(brightness)
            self._caption(self.brightness_tile, f"Brightness\n{brightness}%")
        return True

    def _cpu_percent(self) -> int:
        try:
            values = [int(value) for value in Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()[1:]]
            idle = values[3] + values[4]
            total = sum(values)
            previous = self.previous_cpu
            self.previous_cpu = (total, idle)
            if previous is None:
                return 0
            dt, di = total - previous[0], idle - previous[1]
            return round(100 * (dt - di) / dt) if dt > 0 else 0
        except (OSError, ValueError, IndexError):
            return 0

    @staticmethod
    def _vram_text() -> str:
        for card in Path("/sys/class/drm").glob("card[0-9]/device"):
            try:
                used = int((card / "mem_info_vram_used").read_text(encoding="ascii"))
                total = int((card / "mem_info_vram_total").read_text(encoding="ascii"))
                if total:
                    return f"VRAM {used * 100 // total}%"
            except (OSError, ValueError):
                continue
        return "VRAM n/a"

    @staticmethod
    def _audio_state() -> tuple[float, bool] | None:
        output = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        match = re.search(r"Volume:\s*([0-9.]+)", output)
        return (min(1.5, float(match.group(1))), "[MUTED]" in output) if match else None

    def _refresh_audio(self) -> None:
        state = self._audio_state()
        for tile in (self.volume_tile, self.mute_button):
            tile.set_sensitive(state is not None)
        if state is None:
            self._caption(self.volume_tile, "Volume\nUnavailable")

            return
        volume, self.audio_muted = state
        if should_sync_volume_readback(volume, self.volume_adjusting):
            with self.volume_scale.handler_block(self.volume_write):
                self.volume_scale.set_value(volume)
        self._caption(self.volume_tile, "Volume\nMuted" if self.audio_muted else f"Volume\n{volume:.0%}")

        self.mute_button.set_label("UNMUTE" if self.audio_muted else "MUTE")

        if hasattr(self.volume_tile, "tile_icon"):
            self.volume_tile.tile_icon.set_from_icon_name(
                "audio-volume-muted-symbolic" if self.audio_muted else "audio-volume-high-symbolic", Gtk.IconSize.DIALOG)

    def _volume_press(self, _scale: Gtk.Scale, _event: Gdk.EventButton) -> bool:
        self.volume_adjusting = self._input_valid(_scale)
        return False

    def _volume_release(self, _scale: Gtk.Scale, _event: Gdk.EventButton) -> bool:
        GLib.idle_add(self._clear_volume_adjusting, getattr(_scale, "input_deadline", 0.0))
        return False

    def _clear_volume_adjusting(self, deadline: float) -> bool:
        if getattr(self.volume_scale, "input_deadline", 0.0) == deadline:
            self.volume_adjusting = False
        return GLib.SOURCE_REMOVE

    def _set_volume(self, scale: Gtk.Scale) -> None:
        if self.active_popup is not self.volume_popover:
            return
        if hasattr(scale, "input_deadline") and not self._input_valid(scale):
            return
        value = f"{scale.get_value():.2f}"
        _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", value])
        self._caption(self.volume_tile, "Volume\nMuted" if self.audio_muted else f"Volume\n{scale.get_value():.0%}")
        self._reset_slider_timer()

    def _toggle_mute(self, _button: Gtk.Button) -> None:
        _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        self._refresh_audio()
        if self.active_popup is not None:
            self._reset_slider_timer()

    @staticmethod
    def _run_action(_button: Gtk.Button, command: list[str]) -> None:
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass

    def _toggle_navigation(self, button: Gtk.ToggleButton) -> None:
        self.nav_shown = button.get_active()
        self.navbar.set_visible(self.nav_shown)
        self._caption(button, "Navigation\nOn" if self.nav_shown else "Navigation\nOff")

    def _edge_drag(self, touch_only: bool) -> Gtk.GestureDrag:
        gesture = Gtk.GestureDrag.new(self.bar)
        gesture.set_touch_only(touch_only)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect("drag-begin", self._drag_begin)
        gesture.connect("drag-update", self._drag_update)
        gesture.connect("drag-end", self._drag_end)
        gesture.connect("cancel", self._drag_cancel)
        return gesture

    def _drag_begin(self, gesture: Gtk.GestureDrag, x: float, _y: float) -> None:
        gesture.allowed = False
        self._end_input(gesture)
        event = gesture.get_last_event(gesture.get_last_updated_sequence())
        if gesture is self.drag and event and event.type == Gdk.EventType.TOUCH_BEGIN:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        if self.shown:
            return
        previous = getattr(self, "_pull_gesture", None)
        if previous is not None and previous is not gesture:
            previous.allowed = False
            self._end_input(previous)
            previous.reset()
        gesture.allowed = True
        self._begin_input(gesture, lambda: self._expire_drag(gesture))
        self._pull_gesture = gesture
        self._pull_page = "settings" if x >= self.bar.get_allocated_width() / 2 else "notifications"
        width = self.bar.get_allocated_width()
        self._pending_side = "left" if x < width / 3 else "center" if x < 2 * width / 3 else "right"

    def _drag_update(self, gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        if (getattr(self, "_pull_gesture", None) is not gesture
                or not gesture.allowed or not self._input_valid(gesture)):
            return
        threshold = self.config.get("shade", {}).get("swipe_threshold", 12)
        if not self._pulling:
            if self.shown or offset_y <= abs(offset_x) or not is_pull_down(offset_y, threshold):
                return
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._pulling = True
            self._show_shade(self._pull_page, animate=False, side=self._pending_side)
        self._set_shade_progress(offset_y / self.panel_height)

    def _drag_end(self, gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        if getattr(self, "_pull_gesture", None) is not gesture:
            return
        valid = gesture.allowed and self._input_valid(gesture)
        pulling = self._pulling
        gesture.allowed = False
        self._pull_gesture = None
        self._pulling = False
        if valid and pulling:
            self._slide_to(1 if y >= self.config.get("shade", {}).get("commit_distance", 36) else 0)
        else:
            self._end_input(gesture)

    def _drag_cancel(self, gesture: Gtk.GestureDrag, _sequence) -> None:
        if getattr(self, "_pull_gesture", None) is gesture:
            pulling = self._pulling
            gesture.allowed = False
            self._end_input(gesture)
            self._pull_gesture = None
            self._pulling = False
            if pulling:
                self._hide_shade()

    def _place_panel(self) -> None:
        display = self.bar.get_display()
        if self.shade.get_mapped():
            # The shade surface always spans the current output, so its
            # allocation is fresher than GDK's cached monitor geometry after
            # an output rotation.
            allocation = self.shade.get_allocation()
            geom_w, geom_h = max(1, allocation.width), max(1, allocation.height)
        else:
            window = self.bar.get_window()
            monitor = display.get_monitor_at_window(window) if window is not None else None
            candidates = [monitor, display.get_primary_monitor(), display.get_monitor(0)]
            geom = next(
                (candidate.get_geometry() for candidate in candidates
                 if candidate is not None and (geom := candidate.get_geometry()).width >= 100 and geom.height >= 100),
                None,
            )
            if geom is None:
                return
            geom_w, geom_h = geom.width, geom.height
        options = self.config.get("shade", {})
        landscape = geom_w > geom_h
        width = min(geom_w, options.get("panel_width", 438)) if landscape else geom_w
        self.panel_height = min(geom_h, options.get("panel_height", 620)) if landscape else geom_h
        side = self._panel_side
        if landscape and geom_w > width + 24:
            x = {"left": 12, "center": (geom_w - width) // 2, "right": geom_w - width - 12}[side]
        else:
            x = 0
        size = (width, self.panel_height)
        if self.shade_panel.get_size_request() != size:
            self.shade_panel.set_size_request(*size)
        # Gtk.Layout never re-honours a changed size request on its child, so
        # allocate the panel rect explicitly every time it changes.
        y = round((self.shade_progress - 1) * self.panel_height)
        position = (x, y, width, self.panel_height)
        if position != self._panel_position:
            self._panel_position = position
            self.shade_layout.move(self.shade_panel, x, y)
            rect = Gdk.Rectangle()
            rect.x, rect.y, rect.width, rect.height = x, y, width, self.panel_height
            self.shade_panel.size_allocate(rect)

    def _monitors_changed(self, *_args) -> None:
        if self.fs_monitor is not None:
            self.fs_monitor.refresh_outputs()
        if self.shade.get_mapped():
            self.shade_layout.queue_resize()
            self._place_panel()

    def _bar_output(self, geometries):
        window = self.bar.get_window()
        monitor = self.bar.get_display().get_monitor_at_window(window) if window is not None else None
        if monitor is not None:
            geometry = monitor.get_geometry()
            rect = (geometry.x, geometry.y, geometry.width, geometry.height)
            matches = [name for name, value in geometries.items()
                       if all(abs(a - b) <= 1 for a, b in zip(value, rect))]
            exact = next((name for name in matches if geometries[name] == rect), None)
            self._bar_output_name = exact if exact is not None else matches[0] if len(matches) == 1 else None
            logging.getLogger(__name__).debug("empty-workspace: bar monitor geometry=%s matched=%s", rect, self._bar_output_name)
        return self._bar_output_name

    def _bar_mapped(self, *_args):
        if self.fs_monitor is not None:
            self.fs_monitor._recompute()
        return False

    def _set_empty_workspace(self, empty: bool) -> None:
        logging.getLogger(__name__).debug("empty-workspace: applying translucent background=%s", empty)
        for window in (self.bar, self.navbar):
            context = window.get_style_context()
            if empty:
                context.add_class("empty-workspace")
            else:
                context.remove_class("empty-workspace")

    def _set_fullscreen_hidden(self, fullscreen: bool) -> None:
        if not self.config["features"].get("hide_in_fullscreen", True):
            return
        if fullscreen == self.fs_hidden:
            return
        self.fs_hidden = fullscreen
        if fullscreen:
            self._stop_ticker()
            self.bar.hide()
        else:
            self.bar.show_all()

    def _stop_fullscreen_monitor(self, _bar: Gtk.Window) -> None:
        if self.fs_monitor is not None:
            self.fs_monitor.stop()
            self.fs_monitor = None

    def _set_shade_progress(self, progress: float) -> None:
        self.shade_progress = min(1.0, max(0.0, progress))
        self.shade_scrim.set_opacity(self.shade_progress)
        self._place_panel()

    def _slide_to(self, target: int) -> None:
        if self.slide_timer:
            GLib.source_remove(self.slide_timer)
            self.slide_timer = 0
        start = self.shade_progress
        duration = self.config.get("shade", {}).get("animation_ms", 230) / 1000
        started = time.monotonic()
        leases = [gesture for gesture in (self.drag, self.touch_drag, self.shade_drag, self.blank_drag)
                  if gesture in self._input_sources]

        def finish() -> None:
            if any(not self._input_valid(gesture) for gesture in leases):
                return
            self._set_shade_progress(target)
            self.slide_timer = 0
            # Keep the original five-second lease until the shade actually
            # reaches an endpoint, not merely until the finger is released.
            for gesture in (self.drag, self.touch_drag, self.shade_drag, self.blank_drag):
                self._end_input(gesture)
                gesture.allowed = False
            self._pull_gesture = None
            self._pulling = self._blank_pulling = self._blank_allowed = False
            if not target:
                self.shown = False
                self.shade.hide()

        def step() -> bool:
            if any(not self._input_valid(gesture) for gesture in leases):
                return GLib.SOURCE_REMOVE
            t = (time.monotonic() - started) / duration
            if t >= 1:
                finish()
                return GLib.SOURCE_REMOVE
            self._set_shade_progress(start + (target - start) * (1 - (1 - t) ** 3))
            return GLib.SOURCE_CONTINUE

        if duration <= 0 or start == target:
            finish()
        else:
            self.slide_timer = GLib.timeout_add(16, step)

    def _set_page(self, name: str) -> None:
        self.pages.set_visible_child_name(name)
        is_settings = name == "settings"
        self.clear_button.set_visible(not is_settings)
        self.mode_icon.queue_draw()
        self.mode_button.set_tooltip_text("Notifications" if is_settings else "Quick Settings")
        if is_settings:
            self._refresh_radios()

    @staticmethod
    def _draw_grip(widget: Gtk.DrawingArea, ctx: cairo.Context) -> bool:
        width, height = widget.get_allocated_width(), widget.get_allocated_height()
        pill_w, pill_h = min(84, max(20, width - 24)), 4
        x, y = (width - pill_w) / 2, (height - pill_h) / 2
        radius = pill_h / 2
        ctx.set_source_rgb(0.62, 0.62, 0.62)
        ctx.new_sub_path()
        ctx.arc(x + radius, y + radius, radius, math.pi, 1.5 * math.pi)
        ctx.arc(x + pill_w - radius, y + radius, radius, 1.5 * math.pi, 2 * math.pi)
        ctx.arc(x + pill_w - radius, y + pill_h - radius, radius, 0, 0.5 * math.pi)
        ctx.arc(x + radius, y + pill_h - radius, radius, 0.5 * math.pi, math.pi)
        ctx.close_path()
        ctx.fill()
        return False

    def _draw_mode_icon(self, widget: Gtk.DrawingArea, ctx: cairo.Context) -> bool:
        ctx.translate((widget.get_allocated_width() - 22) / 2, (widget.get_allocated_height() - 16) / 2)
        ctx.set_source_rgb(0.94, 0.94, 0.94)
        for row in range(3):
            y = row * 6
            ctx.rectangle(0, y, 4, 4)
            if self.pages.get_visible_child_name() == "settings":
                ctx.rectangle(6, y, 16, 4)
            else:
                for x in (6, 12, 18):
                    ctx.rectangle(x, y, 4, 4)
        ctx.fill()
        return False

    def _flip_page(self, _button: Gtk.Button) -> None:
        if self.flip_timer:
            return
        self._dismiss_slider()
        target = "notifications" if self.pages.get_visible_child_name() == "settings" else "settings"
        duration = self.config.get("shade", {}).get("flip_ms", 290) / 1000
        full = self.pages.get_allocation()
        if duration <= 0 or full.width <= 1:
            self._set_page(target)
            return
        self.flip_active = True
        self.flip_target = target
        start = time.monotonic()

        def step() -> bool:
            progress = (time.monotonic() - start) / duration
            if progress >= 1:
                self._stop_flip()
                return GLib.SOURCE_REMOVE
            if progress >= 0.5 and self.pages.get_visible_child_name() != target:
                self._set_page(target)
            # Flat two-card fold: the page squeezes to a vertical line at the
            # center, and the other page expands back out from it.
            self.flip_scale = abs(math.cos(math.pi * progress))
            width = max(1, int(full.width * self.flip_scale))
            rect = Gdk.Rectangle()
            rect.x, rect.y = full.x + (full.width - width) // 2, full.y
            rect.width, rect.height = width, full.height
            self.flip_rect = rect
            self.pages.size_allocate(rect)
            return GLib.SOURCE_CONTINUE

        self.flip_timer = GLib.timeout_add(16, step)

    def _refit_page(self, *_args) -> None:
        # Any relayout (a label updating, the panel moving) re-allocates the
        # page to full width; keep the squeeze while a flip is running.
        if self.flip_active and self.flip_rect is not None:
            self.pages.size_allocate(self.flip_rect)

    def _stop_flip(self) -> None:
        if self.flip_timer:
            GLib.source_remove(self.flip_timer)
            self.flip_timer = 0
        if self.flip_active:
            self.flip_active = False
            self.flip_scale = 1.0
            self.flip_rect = None
            if self.pages.get_visible_child_name() != self.flip_target:
                self._set_page(self.flip_target)
            self.pages.size_allocate(self.pages.get_parent().get_allocation())
            self.pages.queue_draw()

    def _stop_animations(self, _widget: Gtk.Widget) -> None:
        self._reset_inputs()
        self._dismiss_slider()
        if self.slide_timer:
            GLib.source_remove(self.slide_timer)
            self.slide_timer = 0
        self._stop_flip()
        if self.notification_layout_timer:
            GLib.source_remove(self.notification_layout_timer)
            self.notification_layout_timer = 0
        for row in self.notification_cards.get_children():
            if row.closing:
                row.destroy()

    def _show_shade(self, page: str = "notifications", animate: bool = True, side: str | None = None) -> None:
        self.shown = True
        self._stop_ticker()
        if side is not None and side != self._panel_side:
            self._panel_side = side
            self._panel_position = None
        self._set_shade_progress(0)
        self.shade.show_all()
        self._set_page(page)
        GLib.idle_add(self._refresh_shade_once)
        if animate:
            self._slide_to(1)

    def _refresh_shade_once(self) -> bool:
        if self.shown:
            self._refresh()
        return GLib.SOURCE_REMOVE

    def _hide_shade(self) -> None:
        self._dismiss_slider()
        self.volume_adjusting = False
        self._slide_to(0)

    def _shade_drag_begin(self, gesture, _x, _y) -> None:
        gesture.allowed = self.shown and not self._pulling
        if gesture.allowed:
            self._begin_input(gesture, lambda: self._expire_drag(gesture))

    def _shade_drag_update(self, gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        if not getattr(gesture, "allowed", False) or not self._input_valid(gesture):
            return
        threshold = self.config.get("shade", {}).get("swipe_threshold", 12)
        if -offset_y > abs(offset_x) and is_pull_up(offset_y, threshold):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._set_shade_progress(1 + offset_y / self.panel_height)

    def _shade_drag_end(self, gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        valid = getattr(gesture, "allowed", False) and self._input_valid(gesture)
        gesture.allowed = False
        if valid and self.shade_progress < 1:
            self._finish_shade_drag(y)
        else:
            self._end_input(gesture)

    def _shade_drag_cancel(self, gesture, *_args) -> None:
        valid = getattr(gesture, "allowed", False)
        gesture.allowed = False
        self._end_input(gesture)
        if valid and self.shown and self.shade_progress < 1:
            self._slide_to(1)

    def _finish_shade_drag(self, y: float) -> None:
        if self.shade_progress < 1:
            if -y >= self.config.get("shade", {}).get("commit_distance", 36):
                self._hide_shade()
            else:
                self._slide_to(1)

    def _page_can_scroll(self, page) -> bool:
        if not isinstance(page, Gtk.ScrolledWindow):
            return False
        adjustment = page.get_vadjustment()
        return adjustment.get_upper() - adjustment.get_page_size() > 4

    def _blank_begin(self, gesture: Gtk.GestureDrag, x: float, y: float) -> None:
        self._end_input(gesture)
        self._blank_pulling = False
        position = self._panel_position
        width, height = self.shade_panel.get_size_request()
        inside = (
            self.shown
            and position is not None
            and width > 1
            and position[0] <= x < position[0] + width
            and position[1] <= y < position[1] + height
        )
        if inside:
            # A swipe that starts on the panel closes it too, unless it lands
            # on a page that still has scrollable content beneath the finger.
            self._blank_allowed = not self._page_can_scroll(self.pages.get_visible_child())
        else:
            self._blank_allowed = self.shown and position is not None and width > 1
        if not self._blank_allowed:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
        else:
            self._begin_input(gesture, lambda: self._expire_drag(gesture))

    def _blank_update(self, gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        if (not self.shown or not getattr(self, "_blank_allowed", False)
                or not self._input_valid(gesture)):
            return
        threshold = self.config.get("shade", {}).get("swipe_threshold", 12)
        if not self._blank_pulling:
            if -offset_y <= abs(offset_x) or not is_pull_up(offset_y, threshold):
                return
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._blank_pulling = True
        self._set_shade_progress(1 + offset_y / self.panel_height)

    def _blank_end(self, gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        valid = self._blank_allowed and self._input_valid(gesture)
        pulling = self._blank_pulling
        self._blank_allowed = self._blank_pulling = False
        if valid and pulling:
            self._finish_shade_drag(y)
        else:
            self._end_input(gesture)

    def _blank_cancel(self, gesture, *_args) -> None:
        pulling = self._blank_pulling
        self._end_input(gesture)
        self._blank_allowed = self._blank_pulling = False
        if pulling:
            if self.shade_progress < 1:
                self._slide_to(1)

    def _shade_key(self, _window: Gtk.Window, event: Gdk.EventKey) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self._hide_shade()
            return True
        return False

def main(argv: list[str] | None = None) -> int:
    # Rename both the kernel comm and argv shown by process monitors.
    setproctitle("nirikat-bar")
    # Let the kernel terminate immediately, bypassing PyGObject's SIGINT fallback.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    parser = argparse.ArgumentParser(description="NiriKat status bar")
    default_config = Path("/etc/kitkat-statusbar/config.toml")
    if not default_config.is_file():
        default_config = Path(__file__).resolve().parent.parent / "config.toml"
    parser.add_argument("-d", "--debug", action="store_true", help="print detailed internal diagnostics")
    parser.add_argument("--config", type=Path, default=default_config)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.CRITICAL,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger(__name__).debug("starting; config=%s", args.config)
    try:
        config = load_config(args.config)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    Gtk.init(None)
    logging.getLogger(__name__).debug("GTK initialized; creating bar")
    bar = KitKatBar(config)
    logging.getLogger(__name__).debug("bar constructed; entering Gtk.main")

    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
