# KitKat Status Bar

A Python GTK3/layer-shell status bar for Wayland, styled after Android 4.4.2 KitKat. It keeps the Android-like black status strip and dark pull-down shade while exposing the indicators and Niri controls from the existing Waybar setup.

## Requirements

- Python 3.11+
- GTK3, PyGObject, Pycairo, gtk-layer-shell. The bar hosts the `org.kde.StatusNotifierWatcher` D-Bus service itself for application tray icons (no external tray watcher needed; if another program already owns the watcher, the bar uses that one).
- `wpctl` for PipeWire volume control
- `brightnessctl` and a supported backlight for brightness control
- Niri is only required for the default navigation buttons

The bar reads battery state and network counters from Linux sysfs/procfs. CPU and RAM display work without external commands. Missing optional services leave the related controls present but inactive or show an unavailable value.

## Run from the checkout

```sh
python -m kitkat_statusbar.app
```

Use `--config /path/to/config.toml` to select a configuration. The default is the repository's `config.toml`. The package provides `/usr/bin/kitkat-statusbar`.

## Interaction

- Drag down from the left half of the top edge for Notifications or from the right half for Quick Settings. The panel appears under your finger: the drag origin picks the left, middle or right spawn position. The panel follows touch or mouse motion, then animates open or closed on release.
- The shade dims the full output. On wide displays the panel is right-aligned unless a side swipe says otherwise. Drag up from the bottom handle, swipe up anywhere on the dimmed background or on the panel itself, or press Escape to close it. Swipes that start on a page with scrollable content keep scrolling that page instead.
- The header’s grid/list button flips between Notifications and Quick Settings; the button to its left clears all notifications and closes the shade. Swipe a notification left or right to dismiss it. Tap Volume or Brightness to show a temporary slider. The volume popup also provides mute.
- Tap Wi-Fi or Bluetooth to open its manager; hold either tile to toggle the radio. Airplane mode uses NetworkManager's `radio all` and does not change Bluetooth. The Settings tile appears only when a command is configured.
- The Navigation tile toggles a KitKat-style bottom bar holding the configured Niri action buttons. It reserves space at the bottom like the top bar does and stays up after the shade closes until you toggle it off; it does not edit Niri config.
- The network speed readout hides itself while traffic stays under `features.network_idle_bps` (1024 B/s by default).
- The bar hides itself while the focused window is fullscreen on its output and comes back when the window leaves fullscreen. Windowed (fake) fullscreen keeps the bar visible by design. Disable with `hide_in_fullscreen = false` under `[features]`. Requires a running Niri (via `$NIRI_SOCKET`; the connection is made through the compositor's IPC event stream, without polling).
- App tray icons are on the right. Incoming notifications briefly replace the unread icons on the left with a one-line ticker. Dismissible cards remain on the Notifications page until cleared or the bar exits.

## Notification daemon

The bar can own `org.freedesktop.Notifications` directly. It does not stop or replace a running daemon. To switch from Mako, disable its launch in your session and restart the bar once the notification name is free. To retain Mako instead, set `notifications = false` under `[features]`; in that mode the bar does not show Mako notifications.

## Configuration

`config.toml` is the complete default configuration. Values include the bar/shade colors and dimensions, enabled features, refresh periods, volume controls, `[[navigation.buttons]]` entries and `navigation.height`. Each navigation command is an argument array, not a shell string. Older configs can add `dismiss_animation_ms = 200` under `[notifications]` to tune the swipe and card collapse animations (the default is 200 ms).

Sizes are in GTK logical pixels; the Wayland compositor handles output scaling. Update older configs to `[bar]` `height = 32` and `font_size = 15` for the current defaults; older `navigation.height = 56` stays valid but 44 is the new default. `[shade]` sets the landscape panel dimensions, swipe thresholds, animation durations and slider timeout. `[quick_settings]` controls the optional tiles and their launch commands. `[notifications]` sets `max_icons` and `ticker_ms` (zero disables the ticker).

## Miscellaneous

The clear-notifications icon is from the [Android Open Source Project](https://android.googlesource.com/platform/frameworks/base/+/android-4.4_r1/packages/SystemUI/res/drawable-xhdpi/ic_notify_clear_normal.png), licensed under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
