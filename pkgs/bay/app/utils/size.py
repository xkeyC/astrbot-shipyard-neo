"""Byte sizes written the way Docker writes them ("512m", "20g")."""

from __future__ import annotations

_MULTIPLIERS = {
    "k": 1024,
    "m": 1024**2,
    "g": 1024**3,
    "t": 1024**4,
}


def parse_size(value: str) -> int:
    """Parse a size such as "20g", "20G", "20GiB" or "512m" into bytes.

    Units are binary (1g = 1024**3), as in Docker's --memory. A bare number is
    bytes.

    Raises:
        ValueError: If the value is not a size.
    """
    text = value.strip().lower()
    for suffix in ("ib", "b"):
        if text.endswith(suffix) and text[: -len(suffix)][-1:] in _MULTIPLIERS:
            text = text[: -len(suffix)]
            break
    multiplier = 1
    if text[-1:] in _MULTIPLIERS:
        multiplier = _MULTIPLIERS[text[-1]]
        text = text[:-1]
    try:
        number = float(text)
    except ValueError:
        raise ValueError(f"not a size: {value!r}") from None
    if number < 0:
        raise ValueError(f"size must not be negative: {value!r}")
    return int(number * multiplier)


def format_size(num_bytes: int) -> str:
    """Format bytes for people: "15.2 GiB", "830 MiB"."""
    size = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            break
        size /= 1024
    else:  # pragma: no cover - loop always breaks
        unit = "GiB"
    if unit == "B":
        return f"{int(size)} B"
    return f"{size:.1f} {unit}" if size < 100 else f"{size:.0f} {unit}"
