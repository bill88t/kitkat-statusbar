# NiriKat

A KitKat-inspired desktop shell for Niri, built with Python, GTK3 and layer-shell. The status bar provides the pull-down shade, Quick Settings, navigation buttons and a notification daemon. The app drawer and script picker run separately, on demand.

## Requirements

- Python 3.11+
- GTK3, PyGObject, Pycairo, gtk-layer-shell. The bar hosts the `org.kde.StatusNotifierWatcher` D-Bus service itself for application tray icons (no external tray watcher needed; if another program already owns the watcher, the bar uses that one).
- `wpctl` for PipeWire volume control
- `brightnessctl` and a supported backlight for brightness control
- Niri is required for the default navigation buttons, the keyboard layout indicator and fullscreen hiding.

The bar reads battery state and network counters from Linux sysfs/procfs. CPU and RAM display work without external commands. Missing optional services leave the related controls present but inactive or show an unavailable value.

## Commands

| Installed command | From the checkout | Purpose |
| --- | --- | --- |
| `nirikat-bar` | `python -m kitkat_statusbar.app` | Status bar, shade, navigation bar and notification daemon |
| `nirikat-launcher` | `python -m kitkat_statusbar.launcher` | Fullscreen application drawer |
| `nirikat-launcher --dmenu` | `python -m kitkat_statusbar.launcher --dmenu` | Pick a line of text from stdin |
| `nirikat-launcher --power-menu` | `python -m kitkat_statusbar.launcher --power-menu` | Open the power menu |
| `nirikat-launcher --dismiss-notifications` | `python -m kitkat_statusbar.launcher --dismiss-notifications` | Dismiss notifications currently held by the bar |

Both commands accept `--config /path/to/config.toml`. The `nirikat` package replaces `kitkat-statusbar` and retains `/etc/kitkat-statusbar/config.toml` as the system config path and `kitkat-statusbar` as a compatibility command. Back up any changes to the system TOML before switching packages; if pacman leaves a `.pacsave`, recover those changes from it.

## App drawer and picker

The drawer follows the [Nexus 5 KitKat launcher](https://www.androidpolice.com/2013/11/16/getting-to-know-android-4-4-kitkat-edition-android-gets-cleaner-brighter-more-useful): large icons and labels on translucent, horizontally paged screens with page dots. Type to filter the apps, or browse by touch. Escape or another invocation closes the drawer. It doesn't reserve screen space or run inside the bar process.

To switch your Niri app launcher, replace the existing binding inside `binds`:

```kdl
Mod+D { spawn "nirikat-launcher"; }
```

The picker takes one entry per line and prints the original selected line to stdout. Escape cancels without printing. `--prompt` sets the search prompt, `--select` preselects a matching entry, and `--with-nth 2` displays only the second tab-delimited field without changing the returned line. For example:

```sh
cliphist list | nirikat-launcher --dmenu --with-nth 2 | cliphist decode | wl-copy
```

The picker doesn't execute the chosen text. Opening any NiriKat menu closes the one already open without accepting its selection. Add `--compact` for a centered, scrollable panel instead of fullscreen, and `--toggle` to make repeating the picker shortcut close it without opening a new picker.

## Power menu

`nirikat-launcher --power-menu` opens a compact, centered panel with Monitor off, Suspend, Log out, Reboot, Power off, and Firmware setup. Log out, Reboot, Power off, and Firmware setup ask for confirmation. Cancel and Escape do not run a command. Session and monitor controls use Niri; the remaining power controls use `systemctl`.

## Interaction

- Drag down from the left half of the top edge for Notifications or from the right half for Quick Settings. The panel appears under your finger: the drag origin picks the left, middle or right spawn position. The panel follows touch or mouse motion, then animates open or closed on release.
- The shade dims the full output. On wide displays the panel is right-aligned unless a side swipe says otherwise. Drag up from the bottom handle, swipe up anywhere on the dimmed background or on the panel itself, or press Escape to close it. Swipes that start on a page with scrollable content keep scrolling that page instead.
- The header’s grid/list button flips between Notifications and Quick Settings; the button to its left clears all notifications and closes the shade. Swipe a notification left or right to dismiss it. Tap Volume or Brightness to show a temporary slider. The volume popup also provides mute.
- Tap Wi-Fi or Bluetooth to open its manager; hold either tile to toggle the radio. Airplane mode uses NetworkManager's `radio all` and does not change Bluetooth. The Settings tile appears only when a command is configured.
- The Navigation tile toggles a KitKat-style bottom bar. The first button (`○`) opens Quick Actions via `~/git/dotfiles/special_fuzzel`, the same script as Win+S in the dotfiles. Set `navigation.menu_command` to a different argument array to open another menu, or to `[]` to hide the button. The rest are the configured Niri action buttons. The bar reserves space at the bottom and stays up after the shade closes until you toggle it off.
- The network speed readout hides itself while traffic stays under `features.network_idle_bps` (1024 B/s by default).
- The active Niri keyboard layout is shown between the network readout and the tray: `EN` for English and `GR` for Greek. Other layouts are hidden. Like the Waybar readout, this is display-only. Disable with `keyboard_layout = false` under `[features]`.
- The bar hides itself while the focused window is fullscreen on its output and comes back when the window leaves fullscreen. Windowed (fake) fullscreen keeps the bar visible by design. Disable with `hide_in_fullscreen = false` under `[features]`. Requires a running Niri (via `$NIRI_SOCKET`; the connection is made through the compositor's IPC event stream, without polling).
- When the active workspace on the status bar's output has no windows, the status and navigation bar backgrounds become translucent while icons and text remain opaque. Set `[bar]` `empty_opacity` (0–1, default `0.5`) to adjust both; existing configurations use the default automatically.
- Navigation buttons show a brief expanding circle when activated. Set `[navigation]` `tap_animation_ms` to adjust its duration (default 300 ms; existing configurations use the default).
- App tray icons are on the right. Incoming notifications briefly replace the unread icons on the left with a ticker. The title and body slide upwards one line at a time (up to five displayed lines), and a newer notification interrupts the current ticker. Dismissible cards remain on the Notifications page until cleared or the bar exits.

## Notification daemon

The bar can own `org.freedesktop.Notifications` directly. It does not stop or replace a running daemon. To switch from Mako, disable its launch in your session and restart the bar once the notification name is free. To retain Mako instead, set `notifications = false` under `[features]`; in that mode the bar does not show Mako notifications.

The bar tries the supplied app icon, the sender's desktop entry, and the installed app name before falling back to the generic notification icon. Notification cards still give a supplied content image priority.

`nirikat-launcher --dismiss-notifications` asks the existing bar to dismiss the notifications it is currently holding. It opens no window and exits `2` if the NiriKat notification daemon is unavailable, so scripts can fall back to another daemon. New arrivals are not dismissed.

## Configuration

`config.toml` is the complete default configuration. Values include the bar/shade colors and dimensions, enabled features, refresh periods, volume controls, `[[navigation.buttons]]` entries and `navigation.height`. Each navigation command is an argument array, not a shell string. Older configs can add `dismiss_animation_ms = 200` under `[notifications]` to tune the swipe and card collapse animations (the default is 200 ms).

Sizes are in GTK logical pixels; the Wayland compositor handles output scaling. Update older configs to `[bar]` `height = 32` and `font_size = 15` for the current defaults; older `navigation.height = 56` stays valid but 44 is the new default. `[shade]` sets the landscape panel dimensions, swipe thresholds, animation durations and slider timeout. Under `[notifications]`, `max_icons` limits unread icons and `ticker_ms` is the hold time **per line** (zero disables the ticker). Older configs can add `ticker_animation_ms = 180` to tune the slide duration (zero disables the animation).

### Quick Settings layout

`quick_settings.tiles` is the layout, read left-to-right, top-to-bottom. It accepts **1–12 real tiles**, arranged in three columns and up to four rows. Only listed tiles are created; there is no empty tile or placeholder padding. Reorder entries or replace any entry with another standard tile or `custom/<name>`. A tile can appear only once.

Standard names: `owner`, `brightness`, `settings`, `wifi`, `battery`, `volume`, `airplane`, `bluetooth`, `navigation`, `cpu`, `memory`, `vram`. Selecting a tile enables its readout independently of the old feature/visibility flags; those flags no longer choose the tile layout. The Settings tile needs `quick_settings.settings_command` to be clickable. Missing services leave their controls unavailable without removing a position.

The shipped layout includes a read-only Governor tile using the user's Waybar script: `~/git/dotfiles/waybar/govfetch.sh`, every two seconds. Its B/C/P output is mapped to Powersave/Conservative/Performance. No governor changes are made. The script must exist on the machine.

```toml
[quick_settings]
tiles = [
    "owner", "brightness", "custom/governor",
    "wifi", "battery", "volume",
    "airplane", "bluetooth", "navigation",
    "cpu", "memory",
]

[[quick_settings.custom]]
name = "governor"
label = "Governor"
icon = "power-profile-balanced-symbolic"
exec = ["~/git/dotfiles/waybar/govfetch.sh"]
interval = 2
text_map = { B = "Powersave", C = "Conservative", P = "Performance" }
# command = ["program", "argument"] # optional tap action
# return_type = "json"              # default: "text"
```

Commands are argument arrays, never implicitly evaluated by a shell. `~` in the executable path is expanded. `exec` reads state; `command` runs on tap and triggers a new readback when it completes. Without a command the tile is read-only. Readbacks run while Quick Settings is visible, at the configured interval rounded to the status refresh cadence. Commands/readbacks use the existing asynchronous helper with a two-second process timeout; taps are not queued while an action is already running. A failed readback displays Unavailable.

Text readback uses the first nonempty output line beneath the label. Optional `text_map` replaces exact output values with display strings. With `return_type = "json"`, return an object containing `text` and optional `tooltip`, `icon`, and `active` (boolean, highlights the tile). Labels/readouts stay within two lines so custom output cannot grow the grid.

Migration: replace the old `owner`, `wifi`, `bluetooth`, and `airplane` booleans under `[quick_settings]` with a `tiles` list of 1–12 entries. Keep the manager commands. Add the custom governor table above, or replace its slot with another tile. Configs without a layout inherit the shipped layout.

### Interaction expiry and mute

`shade.interaction_timeout_ms = 5000` sets the maximum lifetime of a press/drag (may be reduced, not increased beyond five seconds). Movement does not extend it. Expired button releases, long presses, slider input, and notification swipes cannot execute their old action. An unfinished shade drag is closed and its state cleared when its deadline expires, including if its settling animation has not reached open/closed yet. A normally completed opening does **not** auto-close after five seconds. Hiding the shade clears outstanding input state and popups.

Muting stays in the existing Volume popup. The Volume tile reports Muted and uses the muted icon when appropriate; the popup button changes between MUTE and UNMUTE. State is read back immediately after toggling and during the normal refresh, so external mute changes are reflected too.

## Miscellaneous

The clear-notifications icon is from the [Android Open Source Project](https://android.googlesource.com/platform/frameworks/base/+/android-4.4_r1/packages/SystemUI/res/drawable-xhdpi/ic_notify_clear_normal.png), licensed under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
