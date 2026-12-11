# Contracts

## Scope

An Android 4.4.2 KitKat-inspired Wayland bar and launcher for Niri. No Waybar, Mako or Fuzzel runtime dependency. Python 3.11+ (stdlib `tomllib`), GTK3, PyGObject, gtk-layer-shell; optional runtime integrations must be explicit and degrade gracefully.

## Module interfaces

- `config.load_config(path) -> dict`: read TOML, merge defaults, reject invalid bar geometry, raise actionable errors.
- `metrics.NetworkRateSampler.update(download_bytes, upload_bytes, now, interface=None) -> (download_bytes_per_second, upload_bytes_per_second)`: first sample, counter reset, interface change, or non-positive elapsed time yields zero rates.
- `metrics.format_rate(download_bps, upload_bps) -> str`: compact directional IEC byte rates.
- `app.main(argv=None) -> int`: parse optional config path, initialize GTK/layer-shell surfaces, run main loop.
- `launcher.main(argv=None) -> int`: open or close the fullscreen app drawer, or pick one line from stdin with `--dmenu`. The launcher runs independently of the bar.

## User-visible contract

- Top strip: clock, tray (StatusNotifier host), battery, download/upload speed.
- Pull-down shade: full date/time, volume slider and mute, CPU/RAM, optional VRAM/governor/keyboard layout, configurable Niri controls.
- Shade supports pointer pull-down and keyboard fallback; swipe-up anywhere on the shade or the bottom handle dismisses it. The Navigation tile toggles an exclusive bottom navigation bar without changing Niri config.
- Styling, placement, refresh periods, features, controls and commands are configured by TOML.
- Missing optional hardware/services show unavailable state, not crash the bar.
- The drawer shows installed visible apps in searchable horizontal pages. It takes keyboard focus only while open, does not reserve screen space, and closes on selection or cancellation. The picker returns original input rather than executing it.

## Packaging contract

- `PKGBUILD` builds the `nirikat` package with `arch=('any')`; it ships `nirikat-bar` and `nirikat-launcher`, Python sources, and the existing `/etc/kitkat-statusbar/config.toml`. `kitkat-statusbar` remains an alias for the bar. The sample desktop entry is not installed into autostart.
- GTK/layer-shell/GObject bindings are declared as runtime dependencies; do not makepkg build/install without explicit user authorization.
- Do not commit or install packages; user owns repository staging and installation.
