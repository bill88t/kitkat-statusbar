"""TOML configuration loading and basic validation."""

from pathlib import Path
import tomllib

DEFAULT_CONFIG = {
    "bar": {"height": 32, "font": "Roboto", "font_size": 15},
    "features": {
        "tray": True,
        "battery": True,
        "network_speed": True,
        "network_idle_bps": 1024,
        "cpu": True,
        "memory": True,
        "volume": True,
        "brightness": True,
        "notifications": True,
        "hide_in_fullscreen": True,
    },
    "navigation": {"buttons": [], "height": 44},
    "notifications": {"dismiss_animation_ms": 200},
}


def load_config(path: str | Path) -> dict:
    """Load TOML settings, filling omitted tables with safe defaults."""
    with Path(path).open("rb") as config_file:
        supplied = tomllib.load(config_file)

    config = {
        **DEFAULT_CONFIG,
        **supplied,
        "bar": {**DEFAULT_CONFIG["bar"], **supplied.get("bar", {})},
        "features": {**DEFAULT_CONFIG["features"], **supplied.get("features", {})},
        "notifications": {**DEFAULT_CONFIG["notifications"], **supplied.get("notifications", {})},
        "navigation": {
            **DEFAULT_CONFIG["navigation"],
            **supplied.get("navigation", {}),
        },
    }

    height = config["bar"]["height"]
    if not isinstance(height, int) or isinstance(height, bool) or height <= 0:
        raise ValueError("bar.height must be a positive integer")
    return config
