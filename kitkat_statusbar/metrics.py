"""Pure formatting helpers for the KitKat-style status bar."""


class NetworkRateSampler:
    """Calculate upload/download rates from cumulative interface byte counts."""

    def __init__(self) -> None:
        self._previous: tuple[int, int, float, str | None] | None = None

    def update(
        self,
        download_bytes: int,
        upload_bytes: int,
        now: float,
        interface: str | None = None,
    ) -> tuple[float, float]:
        previous = self._previous
        self._previous = (download_bytes, upload_bytes, now, interface)
        if previous is None:
            return 0.0, 0.0

        old_down, old_up, old_time, old_interface = previous
        elapsed = now - old_time
        if elapsed <= 0 or interface != old_interface:
            return 0.0, 0.0
        down_delta, up_delta = download_bytes - old_down, upload_bytes - old_up
        if down_delta < 0 or up_delta < 0:
            return 0.0, 0.0
        return down_delta / elapsed, up_delta / elapsed


def format_rate(download_bps: float, upload_bps: float) -> str:
    """Format network throughput as compact, directional byte rates."""

    def format_one(value: float) -> str:
        value = max(0.0, value)
        units = ("B/s", "KB/s", "MB/s", "GB/s", "TB/s")
        amount = float(value)
        unit = units[0]
        for unit in units:
            if amount < 1024 or unit == units[-1]:
                break
            amount /= 1024
        return f"{amount:.2f} {unit}" if unit != "B/s" else f"{int(amount)} B/s"

    return f"↓ {format_one(download_bps)}  ↑ {format_one(upload_bps)}"
