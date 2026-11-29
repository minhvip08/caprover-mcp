"""Turn CapRover log payloads into plain text lines."""

from __future__ import annotations

import re
from collections.abc import Iterable

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
REDACTED = "[REDACTED]"
TIMESTAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z ")
MIN_SECRET_LENGTH = 6


def decode_hex(hex_logs: str) -> bytes:
    try:
        return bytes.fromhex(hex_logs.strip())
    except ValueError:
        # Not hex (older CapRover ignores ?encoding): treat as text already.
        return hex_logs.encode("utf-8", "replace")


def demux_docker_stream(raw: bytes) -> bytes:
    """Strip Docker's 8-byte stream headers (non-TTY services); return raw unchanged otherwise.

    Frame: [stream 0|1|2][0][0][0][uint32 big-endian size][payload].
    """
    out = bytearray()
    pos = 0
    while pos < len(raw):
        header = raw[pos : pos + 8]
        if len(header) < 8 or header[0] not in (0, 1, 2) or header[1:4] != b"\x00\x00\x00":
            return raw
        size = int.from_bytes(header[4:8], "big")
        end = pos + 8 + size
        if end > len(raw):
            return raw
        out += raw[pos + 8 : end]
        pos = end
    return bytes(out)


def runtime_log_text(hex_logs: str) -> str:
    text = demux_docker_stream(decode_hex(hex_logs)).decode("utf-8", "replace")
    return ANSI_RE.sub("", text)


def sort_by_timestamp(lines: list[str]) -> list[str]:
    """Order `docker service logs --timestamps` output by time.

    Logs of a service's tasks come back one task after another, not interleaved by time. Lines
    without a timestamp stay attached to the line before them.
    """
    groups: list[tuple[str, int, list[str]]] = []
    for line in lines:
        match = TIMESTAMP_RE.match(line)
        if match or not groups:
            key = ""
            if match:
                key = match.group(1) + "." + (match.group(2) or "").ljust(9, "0")
            groups.append((key, len(groups), [line]))
        else:
            groups[-1][2].append(line)
    if not any(key for key, _, _ in groups):
        return lines
    groups.sort(key=lambda g: (g[0], g[1]))
    return [line for _, _, block in groups for line in block]


def select_lines(
    lines: Iterable[str],
    *,
    tail: int,
    contains: str | None = None,
    ignore_case: bool = True,
) -> list[str]:
    result = [line.rstrip("\r") for line in lines]
    while result and not result[-1].strip():
        result.pop()
    if contains:
        needle = contains.lower() if ignore_case else contains
        result = [line for line in result if needle in (line.lower() if ignore_case else line)]
    return result[-tail:] if tail > 0 else []


def redact(lines: list[str], secrets: Iterable[str]) -> list[str]:
    values = sorted(
        {s for s in secrets if isinstance(s, str) and len(s) >= MIN_SECRET_LENGTH},
        key=len,
        reverse=True,
    )
    if not values:
        return lines
    pattern = re.compile("|".join(re.escape(v) for v in values))
    return [pattern.sub(REDACTED, line) for line in lines]
