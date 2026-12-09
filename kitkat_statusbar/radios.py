"""NetworkManager and BlueZ readbacks and asynchronous commands."""

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

NETWORK_QUERY = ("nmcli", "-t", "-f", "WIFI-HW,WIFI,WWAN-HW,WWAN", "radio")
BLUETOOTH_QUERY = ("bluetoothctl", "show")


def network_radio_states(output: str) -> tuple[bool | None, bool | None]:
    fields = output.strip().split(":")
    if len(fields) != 4:
        return None, None
    wifi_hw, wifi, wwan_hw, wwan = fields
    wifi_state = wifi == "enabled" if wifi_hw in {"enabled", "disabled"} else None
    states = [state == "enabled" for hw, state in ((wifi_hw, wifi), (wwan_hw, wwan))
              if hw in {"enabled", "disabled"}]
    return wifi_state, not any(states) if states else None


def bluetooth_state(output: str) -> bool | None:
    for line in output.splitlines():
        if line.strip() in {"Powered: yes", "Powered: no"}:
            return line.strip() == "Powered: yes"
    return None


def run_radio(argv, complete) -> None:
    launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
    launcher.setenv("LC_ALL", "C", True)
    try:
        process = launcher.spawnv(argv)
    except GLib.Error:
        complete(None)
        return

    def expire():
        nonlocal timer
        timer = 0
        process.force_exit()
        return GLib.SOURCE_REMOVE

    def done(child, result):
        if timer:
            GLib.source_remove(timer)
        try:
            _, stdout, _ = child.communicate_utf8_finish(result)
            output = stdout if child.get_successful() else None
        except GLib.Error:
            output = None
        complete(output)

    timer = GLib.timeout_add(2000, expire)
    process.communicate_utf8_async(None, None, done)
