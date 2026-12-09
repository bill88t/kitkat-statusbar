"""Pure interaction thresholds shared by the UI and tests."""


def is_pull_down(offset_y: float, threshold: float = 32.0) -> bool:
    return offset_y >= threshold


def is_pull_up(offset_y: float, threshold: float = 32.0) -> bool:
    return offset_y <= -threshold


def should_sync_volume_readback(volume: float | None, user_adjusting: bool) -> bool:
    return volume is not None and not user_adjusting

