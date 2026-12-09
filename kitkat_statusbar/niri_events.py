"""Niri IPC event stream: tracks whether the focused window is fullscreen.

Connects to $NIRI_SOCKET and keeps an EventStream connection open. State is
maintained incrementally from the stream events, so there is no polling. The
compositor IPC does not expose a fullscreen flag, so fullscreen is inferred:
a fullscreen window's tile covers the whole logical size of its output.
"""

import json
import os
import socket
import threading

from gi.repository import GLib

# Only the events that affect focus, windows or workspaces are handled; the
# rest (screenshots, casts, keyboard layouts...) are ignored.
_IGNORED_EVENTS = frozenset(
    {
        "WorkspaceUrgencyChanged",
        "WorkspaceActivated",
        "WorkspaceActiveWindowChanged",
        "WindowFocusTimestampChanged",
        "WindowUrgencyChanged",
        "KeyboardLayoutsChanged",
        "KeyboardLayoutSwitched",
        "ScreenshotCaptured",
        "CastsChanged",
        "CastStartedOrChanged",
        "CastStopped",
        "TouchpadToggled",
    }
)

# Tolerance for comparing tile size against output size, in logical pixels.
_SIZE_SLACK = 1.0


class NiriFullscreenMonitor:
    """Calls back with True/False as the focused window becomes fullscreen."""

    def __init__(self, callback) -> None:
        self._callback = callback
        self._watch = 0
        self._sock = None
        self._buf = b""
        self.windows: dict[int, dict] = {}
        self.workspaces: dict[int, dict] = {}
        # Output name -> (logical width, logical height)
        self.output_sizes: dict[str, tuple[float, float]] = {}
        self._fullscreen = False
        if not self._connect():
            return
        self._watch = GLib.io_add_watch(
            self._sock.fileno(),
            GLib.PRIORITY_DEFAULT,
            GLib.IO_IN | GLib.IO_HUP,
            self._on_readable,
        )
        # Output logical sizes are not part of the event stream; they are
        # fetched once now and refreshed whenever the config reloads.
        self.refresh_outputs()
        self._resync_timer = GLib.timeout_add_seconds(5, self._resync)
        self._recompute()

    def stop(self) -> None:
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        if getattr(self, "_resync_timer", 0):
            GLib.source_remove(self._resync_timer)
            self._resync_timer = 0
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _connect(self) -> bool:
        address = os.environ.get("NIRI_SOCKET")
        if not address:
            print("kitkat: NIRI_SOCKET is not set, fullscreen hiding disabled")
            return False
        try:
            self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._sock.connect(address)
            self._sock.sendall(b'"EventStream"\n')
        except OSError as err:
            print(f"kitkat: cannot connect to niri IPC, fullscreen hiding disabled: {err}")
            self.stop()
            return False
        return True

    def _on_readable(self, _source, _condition) -> bool:
        try:
            chunk = os.read(self._sock.fileno(), 65536)
        except OSError:
            chunk = b""
        if not chunk:
            # niri went away; drop the watch silently so shutdown is quiet.
            self._watch = 0
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
            return False
        self._buf += chunk
        while True:
            line, sep, rest = self._buf.partition(b"\n")
            if not sep:
                break
            self._buf = rest
            self._handle_line(line)
        return True

    def _handle_line(self, line: bytes) -> None:
        if not line.strip():
            return
        try:
            message = json.loads(line)
        except ValueError:
            return
        if "Ok" in message or "Err" in message:
            return  # reply line before the events
        if not isinstance(message, dict) or len(message) != 1:
            return
        # One malformed or surprising event must never kill the read watch:
        # pygobject drops a source whose callback raises.
        try:
            self._apply_event(message)
        except Exception:
            import traceback

            print("kitkat: error processing niri event:")
            traceback.print_exc()

    def _apply_event(self, message: dict) -> None:
        (name, payload), = message.items()
        changed = True
        if name == "WorkspacesChanged":
            self.workspaces = {ws["id"]: ws for ws in payload["workspaces"]}
        elif name == "WindowsChanged":
            self.windows = {win["id"]: win for win in payload["windows"]}
        elif name == "WindowOpenedOrChanged":
            window = payload["window"]
            self.windows[window["id"]] = window
        elif name == "WindowClosed":
            self.windows.pop(payload["id"], None)
        elif name == "WindowFocusChanged":
            focused_id = payload["id"]
            for window_id, window in self.windows.items():
                window["is_focused"] = window_id == focused_id
        elif name == "WindowLayoutsChanged":
            # changes is a list of [window_id, layout] pairs.
            for window_id, layout in payload["changes"]:
                window = self.windows.get(window_id)
                if window is not None:
                    window["layout"] = layout
        else:
            # Unknown events are treated as no-ops; ConfigLoaded means the
            # output configuration may have changed, so sizes are refreshed.
            changed = False
        if changed or name == "ConfigLoaded":
            if name == "ConfigLoaded":
                self.refresh_outputs()
            self._recompute()

    def _resync(self, *_args) -> bool:
        """Ground-truth check: re-read the window list over a probe socket.

        Heals any missed event, dropped watch or state desync so the bar can
        never stay hidden (or shown) against the compositor's real state.
        """

        def worker() -> None:
            windows = self._fetch_windows()
            GLib.idle_add(self._apply_windows, windows)

        threading.Thread(target=worker, daemon=True).start()
        return True  # keep the timer

    def _fetch_windows(self) -> list[dict]:
        address = os.environ.get("NIRI_SOCKET")
        if not address:
            return []
        try:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.connect(address)
            probe.sendall(b'"Windows"\n')
            data = b""
            while b"\n" not in data:
                chunk = probe.recv(65536)
                if not chunk:
                    return []
                data += chunk
            probe.close()
            reply = json.loads(data.split(b"\n", 1)[0])
            return reply.get("Ok", {}).get("Windows", [])
        except (OSError, ValueError):
            return []

    def _apply_windows(self, windows) -> bool:
        if not windows:
            return False  # niri unreachable; keep the last known state
        self.windows = {win["id"]: win for win in windows}
        self._recompute()
        return False  # GLib.idle_add one-shot

    def refresh_outputs(self) -> None:
        """Fetch output logical sizes on a thread; idle_adds the update."""

        def worker() -> None:
            sizes = self._fetch_output_sizes()
            GLib.idle_add(self._apply_output_sizes, sizes)

        threading.Thread(target=worker, daemon=True).start()

    def _fetch_output_sizes(self) -> dict[str, tuple[float, float]]:
        address = os.environ.get("NIRI_SOCKET")
        if not address:
            return {}
        sizes: dict[str, tuple[float, float]] = {}
        try:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.connect(address)
            probe.sendall(b'"Outputs"\n')
            data = b""
            while b"\n" not in data:
                chunk = probe.recv(65536)
                if not chunk:
                    return sizes
                data += chunk
            probe.close()
            reply = json.loads(data.split(b"\n", 1)[0])
            outputs = reply.get("Ok", {}).get("Outputs", {})
        except (OSError, ValueError):
            return sizes
        for output in outputs.values():
            logical = output.get("logical")
            if logical:
                sizes[output["name"]] = (float(logical["width"]), float(logical["height"]))
        return sizes

    def _apply_output_sizes(self, sizes) -> bool:
        self.output_sizes = sizes
        self._recompute()
        return False  # GLib.idle_add one-shot

    def _recompute(self) -> None:
        fullscreen = False
        focused = next((w for w in self.windows.values() if w.get("is_focused")), None)
        if focused is not None:
            workspace = self.workspaces.get(focused.get("workspace_id"))
            output_name = workspace.get("output") if workspace else None
            size = self.output_sizes.get(output_name)
            layout = focused.get("layout") or {}
            tile_w, tile_h = layout.get("tile_size", (0.0, 0.0))
            if size is not None:
                width, height = size
                fullscreen = tile_w >= width - _SIZE_SLACK and tile_h >= height - _SIZE_SLACK
        if fullscreen != self._fullscreen:
            self._fullscreen = fullscreen
            GLib.idle_add(self._callback, fullscreen)
