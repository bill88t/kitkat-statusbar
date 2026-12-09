"""A minimal StatusNotifierItem host for tray icons on Wayland."""

from __future__ import annotations

import os
import logging

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gio", "2.0")
gi.require_version("GObject", "2.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("DbusmenuGtk3", "0.4")
from gi.repository import DbusmenuGtk3, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk

WATCHER_NAMES = (
    "org.kde.StatusNotifierWatcher",
    "org.kde.StatusNotifierItem",
    "org.freedesktop.StatusNotifierWatcher",
)
WATCHER_PATH = "/StatusNotifierWatcher"
logger = logging.getLogger(__name__)
WATCHER_INTERFACE = "org.kde.StatusNotifierWatcher"
WATCHER_XML = """<node>
 <interface name="org.kde.StatusNotifierWatcher">
  <method name="RegisterStatusNotifierItem">
   <arg type="s" name="service" direction="in"/>
  </method>
  <method name="RegisterStatusNotifierHost">
   <arg type="s" name="service" direction="in"/>
  </method>
  <property type="as" name="RegisteredStatusNotifierItems" access="read">
   <annotation name="org.freedesktop.DBus.Property.EmitsChanged" value="false"/>
  </property>
  <property type="b" name="IsStatusNotifierHostRegistered" access="read">
   <annotation name="org.freedesktop.DBus.Property.EmitsChanged" value="false"/>
  </property>
  <property type="i" name="ProtocolVersion" access="read">
   <annotation name="org.freedesktop.DBus.Property.EmitsChanged" value="false"/>
  </property>
  <signal name="StatusNotifierItemRegistered"><arg type="s"/></signal>
  <signal name="StatusNotifierItemUnregistered"><arg type="s"/></signal>
  <signal name="StatusNotifierHostRegistered"/>
 </interface>
</node>"""


def item_address(sender: str, service: str) -> str:
    """Address of a registered item: always on the caller's own connection."""
    path = "/" + service.split("/", 1)[1] if "/" in service else "/StatusNotifierItem"
    return sender + path


class StatusNotifierWatcher(GObject.Object):
    """The StatusNotifierWatcher D-Bus service, hosted by the bar itself."""

    __gsignals__ = {
        "item-registered": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "item-unregistered": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self) -> None:
        super().__init__()
        self.connection: Gio.DBusConnection | None = None
        self.items: list[str] = []
        self.hosts: list[str] = []
        self._object_id = 0
        self._name_ids: list[int] = []
        self._signal_id = 0

    def start(self) -> bool:
        """Own the watcher names; False when another program already does."""
        logger.debug("starting StatusNotifierWatcher")
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            for name in WATCHER_NAMES:
                logger.debug("checking D-Bus name ownership: %s", name)
                result = connection.call_sync(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                    GLib.Variant("(s)", (name,)), GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 1500, None,
                )
                if result.unpack()[0]:
                    logger.debug("D-Bus name already owned: %s", name)
                    return False
            info = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).lookup_interface(WATCHER_INTERFACE)
            self.connection = connection
            self._signal_id = connection.signal_subscribe(
                None, "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus", None,
                Gio.DBusSignalFlags.NONE, self._name_owner_changed,
            )
            self._object_id = connection.register_object(WATCHER_PATH, info, self._method, self._property, None)
            logger.debug("registered watcher object %s (id=%s)", WATCHER_PATH, self._object_id)
            for name in WATCHER_NAMES:
                logger.debug("requesting watcher name %s", name)
                self._name_ids.append(
                    Gio.bus_own_name_on_connection(connection, name, Gio.BusNameOwnerFlags.NONE,
                                                   lambda *_, n=name: logger.debug("acquired D-Bus name %s", n),
                                                   lambda *_, n=name: logger.debug("lost D-Bus name %s", n))
                )
        except (GLib.Error, TypeError) as error:
            logger.debug("watcher startup failed: %s", error, exc_info=True)
            self.stop()
            return False
        return True

    def stop(self) -> None:
        if self.connection is not None and self._signal_id:
            self.connection.signal_unsubscribe(self._signal_id)
            self._signal_id = 0
        for name_id in self._name_ids:
            Gio.bus_unown_name(name_id)
        self._name_ids = []
        if self.connection is not None and self._object_id:
            self.connection.unregister_object(self._object_id)
            self._object_id = 0
        self.connection = None

    def register_host(self, name: str) -> None:
        if name in self.hosts:
            return
        self.hosts.append(name)
        self._emit("StatusNotifierHostRegistered", None)

    def _emit(self, signal: str, parameters) -> None:
        if self.connection is not None:
            self.connection.emit_signal(None, WATCHER_PATH, WATCHER_INTERFACE, signal, parameters)

    def _method(self, connection, sender, _path, _interface, method, parameters, invocation) -> bool:
        name = parameters.unpack()[0] if parameters is not None else ""
        logger.debug("watcher method %s from %s: %s", method, sender, name)
        if method == "RegisterStatusNotifierItem":
            address = item_address(sender, name)
            is_new = address not in self.items
            if is_new:
                self.items.append(address)
            invocation.return_value(None)
            logger.debug("replied to %s for %s", method, address)
            if is_new:
                GLib.idle_add(self._item_registered, address)
        elif method == "RegisterStatusNotifierHost":
            self.register_host(name)
            invocation.return_value(None)
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", f"Unknown method {method}")
        return True

    def _item_registered(self, address: str) -> bool:
        if self.connection is not None and address in self.items:
            logger.debug("announcing registered tray item %s", address)
            self._emit("StatusNotifierItemRegistered", GLib.Variant("(s)", (address,)))
            self.emit("item-registered", address)
        return GLib.SOURCE_REMOVE

    def _name_owner_changed(self, _connection, _sender, _path, _interface, _signal, parameters) -> None:
        # The bus announces every connection leaving; drop that connection's items.
        name, _old, new = parameters.unpack()
        if new:
            return
        for address in [a for a in self.items if a.startswith(name + "/")]:
            self.items.remove(address)
            self._emit("StatusNotifierItemUnregistered", GLib.Variant("(s)", (address,)))
            self.emit("item-unregistered", address)

    def _property(self, _connection, _sender, _path, _interface, name):
        if name == "RegisteredStatusNotifierItems":
            return GLib.Variant("as", self.items)
        if name == "IsStatusNotifierHostRegistered":
            return GLib.Variant("b", bool(self.hosts))
        if name == "ProtocolVersion":
            return GLib.Variant("i", 0)
        return None


def split_item_address(address: str) -> tuple[str, str]:
    if not address:
        raise ValueError("empty StatusNotifierItem address")
    if "/" not in address:
        return address, "/StatusNotifierItem"
    bus_name, object_path = address.split("/", 1)
    if not bus_name or not object_path:
        raise ValueError(f"malformed StatusNotifierItem address: {address!r}")
    return bus_name, "/" + object_path


class StatusNotifierTray(Gtk.Box):
    """Display named SNI icons and forward primary/context activations."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.connection = None
        self.watcher = None
        self.watcher_service = None
        self.properties = None
        self.items: dict[str, Gtk.Widget] = {}
        self._pending: dict[str, Gio.Cancellable] = {}
        self._connect()

    def _connect(self) -> None:
        host_name = f"org.kde.StatusNotifierHost-{os.getpid()}-KitKatStatusBar"
        try:
            self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            self.connection = None
            return
        # The bar is its own watcher unless another program already owns it.
        self.watcher_service = StatusNotifierWatcher()
        if self.watcher_service.start():
            self.watcher_service.connect("item-registered", lambda _watcher, address: self._add_item(address))
            self.watcher_service.connect("item-unregistered", lambda _watcher, address: self._remove_item(address))
            self.watcher_service.register_host(host_name)
            return
        try:
            self.watcher = Gio.DBusProxy.new_sync(
                self.connection,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                None,
            )
            self.watcher.connect("g-signal", self._on_watcher_signal)
            logger.debug("connected to external watcher signals")
            self.properties = Gio.DBusProxy.new_sync(
                self.connection,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.freedesktop.DBus.Properties",
                None,
            )
            host_name = f"org.kde.StatusNotifierHost-{os.getpid()}-KitKatStatusBar"
            logger.debug("requesting external host name %s", host_name)
            self.connection.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "RequestName",
                GLib.Variant("(su)", (host_name, 0)),
                GLib.VariantType.new("(u)"),
                Gio.DBusCallFlags.NONE,
                1500,
                None,
            )
            logger.debug("registering external tray host with watcher")
            self.watcher.call_sync(
                "RegisterStatusNotifierHost",
                GLib.Variant("(s)", (host_name,)),
                Gio.DBusCallFlags.NONE,
                1500,
                None,
            )
            self._load_registered()
        except (GLib.Error, TypeError):
            self.connection = None
            self.watcher = None

    def _load_registered(self) -> None:
        if self.watcher is None:
            return
        if self.properties is None:
            return
        try:
            result = self.properties.call_sync(
                "Get",
                GLib.Variant("(ss)", ("org.kde.StatusNotifierWatcher", "RegisteredStatusNotifierItems")),
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            value = result.unpack()[0]
            addresses = value.unpack() if isinstance(value, GLib.Variant) else value
            for address in addresses:
                self._add_item(address)
        except (GLib.Error, AttributeError, TypeError):
            return

    def _on_watcher_signal(self, _proxy, _sender: str, signal: str, parameters) -> None:
        values = parameters.unpack()
        if signal == "StatusNotifierItemRegistered" and values:
            self._add_item(values[0])
        elif signal == "StatusNotifierItemUnregistered" and values:
            self._remove_item(values[0])

    def _add_item(self, address: str) -> None:
        logger.debug("adding tray item %s", address)
        if address in self.items or address in self._pending or self.connection is None:
            logger.debug("skipping tray item %s (already present or pending, or no connection)", address)
            return
        try:
            bus_name, object_path = split_item_address(address)
        except ValueError as error:
            logger.debug("invalid tray item address %s: %s", address, error)
            return
        cancellable = Gio.Cancellable.new()
        self._pending[address] = cancellable
        logger.debug("creating SNI proxy asynchronously for %s at %s", bus_name, object_path)
        Gio.DBusProxy.new(
            self.connection, Gio.DBusProxyFlags.NONE, None, bus_name, object_path,
            "org.kde.StatusNotifierItem", cancellable, self._item_proxy_ready, (address, cancellable),
        )

    def _item_proxy_ready(self, _source, result, data) -> None:
        address, cancellable = data
        try:
            proxy = Gio.DBusProxy.new_finish(result)
        except GLib.Error as error:
            if self._pending.get(address) is cancellable:
                self._pending.pop(address)
                logger.debug("SNI proxy creation failed for %s: %s", address, error, exc_info=True)
            return
        if self._pending.get(address) is not cancellable:
            logger.debug("discarding stale SNI proxy for %s", address)
            return
        self._pending.pop(address)
        logger.debug("created SNI proxy for %s", address)

        image = Gtk.Image()
        button = Gtk.Button()
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.add(image)
        button.tray_image = image
        button.tray_proxy = proxy
        button.tray_refresh_serial = 0
        proxy.connect("g-signal", self._item_signal, address)
        proxy.connect("g-properties-changed", self._item_properties_changed, address)
        theme = Gtk.IconTheme.get_default()
        theme_handler = theme.connect("changed", self._theme_changed, address)
        button.connect("destroy", lambda _button: theme.disconnect(theme_handler))
        self._menu_for_item(button, proxy)
        button.connect("clicked", self._activate, proxy, "Activate")
        button.connect("button-press-event", self._tray_button_press, proxy)
        self.pack_start(button, False, False, 0)
        self.items[address] = button
        self._render_item(button, proxy)
        logger.debug("packed tray item widget %s; showing it", address)
        button.show_all()
        logger.debug("tray item widget ready: %s", address)

    def _item_signal(self, proxy, _sender, signal, _parameters, address: str) -> None:
        if signal not in {"NewIcon", "NewToolTip", "NewTitle", "NewStatus", "NewAttentionIcon", "NewMenu"}:
            return
        button = self.items.get(address)
        if button is None or button.tray_proxy is not proxy or self.connection is None:
            return
        # SNI signals do not carry the new properties and need not be accompanied
        # by PropertiesChanged. Fetch them without blocking the GTK main loop.
        button.tray_refresh_serial += 1
        serial = button.tray_refresh_serial
        self.connection.call(
            proxy.get_name(), proxy.get_object_path(), "org.freedesktop.DBus.Properties", "GetAll",
            GLib.Variant("(s)", ("org.kde.StatusNotifierItem",)), GLib.VariantType.new("(a{sv})"),
            Gio.DBusCallFlags.NONE, 1500, None, self._item_refresh_done, (address, proxy, serial),
        )

    def _item_refresh_done(self, connection, result, data) -> None:
        address, proxy, serial = data
        try:
            properties = connection.call_finish(result).get_child_value(0)
        except GLib.Error as error:
            logger.debug("could not refresh tray item %s: %s", address, error)
            return
        button = self.items.get(address)
        if button is None or button.tray_proxy is not proxy or button.tray_refresh_serial != serial:
            return
        for name in ("IconName", "IconPixmap", "IconThemePath", "ToolTip", "Title", "Status",
                     "AttentionIconName", "AttentionIconPixmap", "Menu", "ItemIsMenu"):
            proxy.set_cached_property(name, properties.lookup_value(name, None))
        self._render_item(button, proxy)

    def _item_properties_changed(self, proxy, _changed, _invalidated, address: str) -> None:
        button = self.items.get(address)
        if button is not None and button.tray_proxy is proxy:
            self._render_item(button, proxy)
            # Refetch invalidated properties too, and supersede any older reply.
            self._item_signal(proxy, None, "NewIcon", None, address)

    def _theme_changed(self, _theme, address: str) -> None:
        button = self.items.get(address)
        if button is not None:
            self._render_item(button, button.tray_proxy)

    @staticmethod
    def _render_item(button: Gtk.Button, proxy: Gio.DBusProxy) -> None:
        def prop(name, default=None):
            value = proxy.get_cached_property(name)
            return value.unpack() if value is not None else default

        title = prop("Title", "")
        tooltip = prop("ToolTip")
        if tooltip and len(tooltip) == 4:
            text = "\n".join(part for part in tooltip[2:4] if part)
        else:
            text = ""
        button.set_tooltip_text(text or title or None)

        attention = prop("Status") == "NeedsAttention"
        prefix = "AttentionIcon" if attention else "Icon"
        name = prop(prefix + "Name", "")
        pixmaps = prop(prefix + "Pixmap", [])
        if attention and not name and not pixmaps:
            name, pixmaps = prop("IconName", ""), prop("IconPixmap", [])
        image = button.tray_image
        theme = Gtk.IconTheme.get_default()
        if name and theme.has_icon(name):
            image.set_from_icon_name(name, Gtk.IconSize.MENU)
            return
        if name and os.path.isabs(name):
            try:
                image.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(name, 16, 16, True))
                return
            except GLib.Error:
                pass
        path = prop("IconThemePath", "")
        if name and path:
            item_theme = Gtk.IconTheme.new()
            item_theme.set_search_path([path] + list(theme.get_search_path()))
            settings = Gtk.Settings.get_default()
            if settings is not None:
                item_theme.set_custom_theme(settings.get_property("gtk-icon-theme-name"))
            try:
                image.set_from_pixbuf(item_theme.load_icon(name, 16, Gtk.IconLookupFlags.FORCE_SIZE))
                return
            except GLib.Error:
                pass
        valid = [(w, h, data) for w, h, data in pixmaps
                 if 0 < w <= 1024 and 0 < h <= 1024 and len(data) == w * h * 4]
        if valid:
            width, height, data = min(valid, key=lambda p: abs(max(p[0], p[1]) - 16))
            argb = bytes(data)
            rgba = bytearray(len(argb))
            rgba[0::4], rgba[1::4], rgba[2::4], rgba[3::4] = argb[1::4], argb[2::4], argb[3::4], argb[0::4]
            pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(bytes(rgba)), GdkPixbuf.Colorspace.RGB, True, 8, width, height, width * 4,
            )
            image.set_from_pixbuf(pixbuf.scale_simple(16, 16, GdkPixbuf.InterpType.BILINEAR))
            return
        image.set_from_icon_name("application-x-executable", Gtk.IconSize.MENU)

    @staticmethod
    def _activate(_button: Gtk.Button, proxy: Gio.DBusProxy, method: str) -> None:
        try:
            proxy.call(method, GLib.Variant("(ii)", (0, 0)), Gio.DBusCallFlags.NONE, 1000, None, None, None)
        except GLib.Error:
            pass

    @staticmethod
    def _menu_for_item(button: Gtk.Button, proxy: Gio.DBusProxy):
        value = proxy.get_cached_property("Menu")
        path = value.get_string() if value is not None else "/"
        current = getattr(button, "tray_menu", None)
        if current is not None and button.tray_menu_path != path:
            current.destroy()
            button.tray_menu = None
            current = None
        if current is None and path != "/":
            current = DbusmenuGtk3.Menu.new(proxy.get_name(), path)
            current.attach_to_widget(button, None)
            button.tray_menu = current
            button.tray_menu_path = path
        return current

    def _tray_button_press(self, button: Gtk.Button, event: Gdk.EventButton, proxy: Gio.DBusProxy) -> bool:
        menu = self._menu_for_item(button, proxy)
        item_is_menu = proxy.get_cached_property("ItemIsMenu")
        primary_menu = item_is_menu is None or item_is_menu.get_boolean()
        if menu is not None and (event.button == 3 or (event.button == 1 and primary_menu)):
            menu.popup_at_widget(button, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, event)
            return True
        if event.button == 3:
            self._activate(button, proxy, "ContextMenu")
            return True
        return False

    def _remove_item(self, address: str) -> None:
        cancellable = self._pending.pop(address, None)
        if cancellable is not None:
            cancellable.cancel()
        button = self.items.pop(address, None)
        if button is not None:
            button.destroy()
