# Contracts

## Scope

A standalone Python Wayland top bar inspired by Android 4.4.2 KitKat. No Waybar runtime, shell helper scripts, or application-specific compiled code. Python 3.11+ (stdlib `tomllib`), GTK3, PyGObject, gtk-layer-shell; optional runtime integrations must be explicit and degrade gracefully.

## Module interfaces

- `config.load_config(path) -> dict`: read TOML, merge defaults, reject invalid bar geometry, raise actionable errors.
- `metrics.NetworkRateSampler.update(download_bytes, upload_bytes, now, interface=None) -> (download_bytes_per_second, upload_bytes_per_second)`: first sample, counter reset, interface change, or non-positive elapsed time yields zero rates.
- `metrics.format_rate(download_bps, upload_bps) -> str`: compact directional IEC byte rates.
- `app.main(argv=None) -> int`: parse optional config path, initialize GTK/layer-shell surfaces, run main loop.

## User-visible contract

- Top strip: clock, tray (StatusNotifier host), battery, download/upload speed.
- Pull-down shade: full date/time, volume slider and mute, CPU/RAM, optional VRAM/governor/keyboard layout, configurable Niri controls.
- Shade supports pointer pull-down and keyboard fallback; swipe-up anywhere on the shade or the bottom handle dismisses it. The Navigation tile toggles an exclusive bottom navigation bar without changing Niri config.
- Styling, placement, refresh periods, features, controls and commands are configured by TOML.
- Missing optional hardware/services show unavailable state, not crash the bar.

## Packaging contract

- `PKGBUILD` builds a package named `kitkat-statusbar` with `arch=('any')`; package ships Python sources/config, executable launcher, desktop autostart entry, and runtime dependencies.
- GTK/layer-shell/GObject bindings are declared as runtime dependencies; do not makepkg build/install without explicit user authorization.
- Do not commit or install packages; user owns repository staging and installation.
