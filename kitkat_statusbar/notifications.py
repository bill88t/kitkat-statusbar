"""In-session freedesktop notification service; never replaces another owner."""

from dataclasses import dataclass
from datetime import datetime
from html import unescape
from itertools import count
import logging
import re
import sys

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
BUS = "org.freedesktop.DBus"
XML = f"""<node><interface name='{NAME}'>
  <method name='GetCapabilities'><arg type='as' direction='out'/></method>
  <method name='Notify'>
    <arg type='s' direction='in'/><arg type='u' direction='in'/><arg type='s' direction='in'/>
    <arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='as' direction='in'/>
    <arg type='a{{sv}}' direction='in'/><arg type='i' direction='in'/><arg type='u' direction='out'/>
  </method>
  <method name='CloseNotification'><arg type='u' direction='in'/></method>
  <method name='GetServerInformation'>
    <arg type='s' direction='out'/><arg type='s' direction='out'/>
    <arg type='s' direction='out'/><arg type='s' direction='out'/>
  </method>
  <signal name='NotificationClosed'><arg type='u'/><arg type='u'/></signal>
  <signal name='ActionInvoked'><arg type='u'/><arg type='s'/></signal>
</interface></node>"""


@dataclass(frozen=True)
class Notification:
    id: int
    app: str
    icon: str
    summary: str
    body: str
    image: str
    actions: tuple[tuple[str, str], ...]
    received: datetime


class NotificationDaemon:
    def __init__(self, changed):
        self.changed = changed
        self.items: dict[int, Notification] = {}
        self.ids = count(1)
        self.bus = None
        self.registration = 0
        self.available = False
        self.node = Gio.DBusNodeInfo.new_for_xml(XML)
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            result = self._bus_call("RequestName", GLib.Variant("(su)", (NAME, 4)))
            if result.unpack() != (1,):
                print(f"kitkat-statusbar: {NAME} already owned; built-in notifications disabled", file=sys.stderr)
                return
            self.available = True
            self.registration = self.bus.register_object(PATH, self.node.interfaces[0], self._call, None, None)
            logging.getLogger(__name__).debug("registered notification object %s (id=%s)", PATH, self.registration)
        except GLib.Error as error:
            self.close()
            print(f"kitkat-statusbar: notification service unavailable: {error.message}", file=sys.stderr)

    def _bus_call(self, method, parameters):
        return self.bus.call_sync(BUS, "/org/freedesktop/DBus", BUS, method, parameters,
                                  None, Gio.DBusCallFlags.NONE, 1500, None)

    def _call(self, _bus, _sender, _path, _interface, method, parameters, invocation):
        match method:
            case "GetCapabilities":
                invocation.return_value(GLib.Variant("(as)", (["actions", "body", "persistence"],)))
            case "GetServerInformation":
                invocation.return_value(GLib.Variant("(ssss)", ("KitKat Status Bar", "KitKat Status Bar", "0.1", "1.2")))
            case "Notify":
                app, replaces, icon, summary, body, actions, hints, _timeout = parameters.unpack()
                identifier = replaces if replaces in self.items else next(self.ids)
                image = hints.get("image-path", hints.get("image_path", ""))
                self.items[identifier] = Notification(
                    identifier, app[:256], icon[:1024], summary[:1024],
                    unescape(re.sub(r"</?(?:b|i|u|a)(?:\s[^>]*)?>", "", body))[:8192],
                    image[:1024] if isinstance(image, str) else "",
                    tuple(zip(actions[::2], actions[1::2]))[:8], datetime.now(),
                )
                invocation.return_value(GLib.Variant("(u)", (identifier,)))
                # Reply first, rebuild later - returning inside dispatch
                # lets the sender's next call hang until relayout ends.
                GLib.idle_add(self._deferred_changed, identifier)
            case "CloseNotification":
                invocation.return_value(None)
                GLib.idle_add(self._deferred_dismiss, parameters.unpack()[0])

    def _deferred_dismiss(self, identifier):
        self.dismiss(identifier, reason=3)
        return GLib.SOURCE_REMOVE

    def _deferred_changed(self, identifier):
        self.changed(identifier)
        return GLib.SOURCE_REMOVE

    def _signal(self, name, parameters):
        if self.available:
            self.bus.emit_signal(None, PATH, NAME, name, parameters)

    def dismiss(self, identifier: int, reason: int = 2) -> None:
        if self.items.pop(identifier, None) is not None:
            self._signal("NotificationClosed", GLib.Variant("(uu)", (identifier, reason)))
            self.changed(None)

    def invoke(self, identifier: int, action: str) -> None:
        item = self.items.get(identifier)
        if item and any(key == action for key, _ in item.actions):
            self._signal("ActionInvoked", GLib.Variant("(us)", (identifier, action)))
            self.dismiss(identifier)

    def close(self) -> None:
        if self.registration:
            self.bus.unregister_object(self.registration)
            self.registration = 0
        if self.available:
            self.available = False
            try:
                self._bus_call("ReleaseName", GLib.Variant("(s)", (NAME,)))
            except GLib.Error:
                pass
        self.items.clear()
