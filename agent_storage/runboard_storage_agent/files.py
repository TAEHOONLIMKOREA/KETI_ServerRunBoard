"""/proc·/sys 의 작은 파일 읽기. 없거나 못 읽는 파일은 None 이고 예외를 던지지 않는다."""

from __future__ import annotations


def read_text(path: str) -> str | None:
    """작은 파일(/proc, /sys)을 읽어 앞뒤 공백을 뗀다. 없거나 못 읽으면 None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def read_int(path: str) -> int | None:
    text = read_text(path)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None
