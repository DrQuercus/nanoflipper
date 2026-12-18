"""Writes GROMACS energy files (.edr) for the tests, in the layout GROMACS 4.5 and later use."""
from __future__ import annotations

import struct
from pathlib import Path


def _string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack(">i", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def header(terms: list[tuple[str, str]]) -> bytes:
    """``terms``: (name, unit) pairs."""
    out = struct.pack(">iii", -55555, 5, len(terms))
    for name, unit in terms:
        out += _string(name) + _string(unit)
    return out


def frame(time: float, step: int, values: list[float], real: str = "f", sums: bool = True, blocks: bytes = b"",
          block_header: bytes = b"", nblocks: int = 0) -> bytes:
    out = struct.pack(f">{real}", -2e10) + struct.pack(">ii", -7777777, 5)
    out += struct.pack(">dqi", time, step, 10 if sums else 0)
    out += struct.pack(">qd", 10, 0.002)                   # steps since the last frame, time step
    out += struct.pack(">iii", len(values), 0, nblocks) + block_header
    out += struct.pack(">iii", len(values) * (12 if sums else 4), 0, 0)
    for value in values:
        out += struct.pack(f">{real}", value)
        if sums:
            out += struct.pack(f">{real}{real}", 0.0, value * 10)
    return out + blocks


def write(path: Path, terms: list[tuple[str, str]], frames: list[tuple[float, int, list[float]]], **options) -> None:
    path.write_bytes(header(terms) + b"".join(frame(t, step, values, **options) for t, step, values in frames))
