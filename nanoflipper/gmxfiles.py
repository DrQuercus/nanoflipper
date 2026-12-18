"""Reading what GROMACS writes while it runs, without GROMACS: the progress in ``<step>.log`` and the energies in
``<step>.edr``. The server has no GROMACS (it only hands scripts to the lanes), so both readers are plain Python.

The energy file is read incrementally: a simulation of several days is followed without reading its file again
from the start at each refresh, and the series are kept as block averages of bounded length.
"""
from __future__ import annotations

import math
import re
import struct
import threading
from pathlib import Path
from typing import Any

# ------------------------------------------------------------------ <step>.log
LOG_TAIL = 96_000
_STEP_HEADER = re.compile(r"^\s+Step\s+Time\s*$")
_PERFORMANCE = re.compile(r"^Performance:\s+([0-9.eE+-]+)", re.M)


def read_log(path: Path) -> dict[str, Any]:
    """The last step GROMACS logged (``step``, ``time_ps``), whether the run finished, its final ns/day."""
    out: dict[str, Any] = {"step": None, "time_ps": None, "finished": False, "ns_per_day": None}
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(0, size - LOG_TAIL))
            text = fh.read().decode(errors="replace")
    except OSError:
        return out
    lines = text.splitlines()
    for i in range(len(lines) - 2, -1, -1):
        if _STEP_HEADER.match(lines[i]):
            fields = lines[i + 1].split()
            if len(fields) == 2:
                try:
                    out["step"], out["time_ps"] = int(fields[0]), float(fields[1])
                except ValueError:
                    continue
                break
    out["finished"] = "Finished mdrun" in text
    performance = _PERFORMANCE.findall(text)
    if performance:
        try:
            out["ns_per_day"] = float(performance[-1])
        except ValueError:
            pass
    return out


# ------------------------------------------------------------------ <step>.edr
class EdrError(Exception):
    """The file is not an energy file this reader understands."""


FILE_MAGIC = -55555
FRAME_MAGIC = -7777777
SINGLE_MARK = struct.pack(">f", -2e10)   # every frame starts with this real: it tells the precision of the file
DOUBLE_MARK = struct.pack(">d", -2e10)
MAX_TERMS = 4096
MAX_POINTS = 1500       # per series: beyond, neighbouring blocks are merged (their averages are averaged)
BLOCK_SIZES = {0: 4, 1: 4, 2: 8, 3: 8, 4: 4}   # int, float, double, int64, char: bytes per value in a data block


class _Incomplete(Exception):
    """The frame being read is not written to its end yet."""


class _Cursor:
    def __init__(self, data: bytes, pos: int = 0):
        self.data, self.pos = data, pos

    def take(self, fmt: str) -> tuple[Any, ...]:
        size = struct.calcsize(fmt)
        if self.pos + size > len(self.data):
            raise _Incomplete
        values = struct.unpack_from(fmt, self.data, self.pos)
        self.pos += size
        return values

    def skip(self, size: int) -> None:
        if size < 0 or self.pos + size > len(self.data):
            raise _Incomplete
        self.pos += size

    def string(self) -> str:
        """An XDR string: its length, then its bytes padded to a multiple of four."""
        length, = self.take(">i")
        if not 0 <= length <= 4096:
            raise EdrError("unreadable name in the energy file")
        raw = self.take(f">{length}s")[0]
        self.skip(-length % 4)
        return raw.decode("ascii", errors="replace")


class Series:
    """Block averages of the terms of one energy file, at most ``MAX_POINTS`` long, with their overall statistics."""

    def __init__(self, names: list[str]):
        self.count = len(names)
        self.block = 1                     # frames per block
        self.times: list[float] = []       # time of the last frame of each full block
        self.values: list[list[float]] = [[] for _ in names]
        self._pending = 0
        self._sums = [0.0] * self.count
        self._last_time = 0.0
        self.frames = 0
        self.total = [0.0] * self.count    # for the mean and the standard deviation over every frame
        self.total_sq = [0.0] * self.count
        self.last: list[float] = [math.nan] * self.count
        self.last_time: float | None = None
        self.last_step: int | None = None

    def add(self, time: float, step: int, energies: tuple[float, ...]) -> None:
        self.frames += 1
        self.last, self.last_time, self.last_step = list(energies), time, step
        self._pending += 1
        self._last_time = time
        sums, total, total_sq = self._sums, self.total, self.total_sq
        for i, value in enumerate(energies):
            sums[i] += value
            total[i] += value
            total_sq[i] += value * value
        if self._pending >= self.block:
            self.times.append(time)
            for i in range(self.count):
                self.values[i].append(sums[i] / self._pending)
            self._pending = 0
            self._sums = [0.0] * self.count
            if len(self.times) > 2 * MAX_POINTS:
                self._halve()

    def _halve(self) -> None:
        even = len(self.times) - len(self.times) % 2
        tail = self.times[even:]
        self.times = self.times[1:even:2] + tail
        for i, column in enumerate(self.values):
            self.values[i] = [(column[k] + column[k + 1]) / 2 for k in range(0, even, 2)] + column[even:]
        if tail:  # an odd block left over: it goes back to the pending sums, to keep every block the same size
            self.times.pop()
            for i, column in enumerate(self.values):
                self._sums[i] += column.pop() * self.block
            self._pending += self.block
        self.block *= 2

    def drop_from(self, time: float) -> None:
        """A run continued from a checkpoint writes again from that time: what was read beyond it is forgotten."""
        keep = sum(1 for t in self.times if t < time)
        self.times = self.times[:keep]
        self.values = [column[:keep] for column in self.values]
        self._pending, self._sums = 0, [0.0] * self.count


class EdrReader:
    """One energy file, read as far as it is written; ``update()`` reads what was added since the last call."""

    def __init__(self, path: Path):
        self.path = path
        self.names: list[str] = []
        self.units: list[str] = []
        self.real = "f"
        self.offset = 0
        self.series: Series | None = None
        self._head = b""

    def _reset(self) -> None:
        self.names, self.units, self.offset, self.series, self._head = [], [], 0, None, b""

    def _read_names(self, data: bytes) -> int:
        cursor = _Cursor(data)
        magic, = cursor.take(">i")
        if magic != FILE_MAGIC:
            raise EdrError("energy file of a GROMACS older than 4.5, or not an energy file")
        version, count = cursor.take(">ii")
        if not 0 < count <= MAX_TERMS:
            raise EdrError("unreadable energy file")
        names, units = [], []
        for _ in range(count):
            names.append(cursor.string())
            units.append(cursor.string() if version >= 2 else "kJ/mol")
        self.names, self.units = names, units
        self.series = Series(names)
        return cursor.pos

    def _read_frame(self, cursor: _Cursor) -> None:
        mark = cursor.data[cursor.pos:cursor.pos + 8]
        if mark[:4] == SINGLE_MARK:
            self.real = "f"
            cursor.skip(4)
        elif mark == DOUBLE_MARK:
            self.real = "d"
            cursor.skip(8)
        elif len(mark) < 8:
            raise _Incomplete
        else:
            raise EdrError("unexpected data in the energy file")
        magic, version = cursor.take(">ii")
        if magic != FRAME_MAGIC:
            raise EdrError("unexpected data in the energy file")
        time, step, nsum = cursor.take(">dqi")
        if version >= 3:
            cursor.skip(8)       # number of steps since the previous frame
        if version >= 5:
            cursor.skip(8)       # time step
        count, _reserved, blocks = cursor.take(">iii")
        if count != len(self.names) or not 0 <= blocks <= 10_000:
            raise EdrError("unexpected data in the energy file")
        block_bytes = 0
        for _ in range(blocks):
            if version < 4:
                raise EdrError("energy file of a GROMACS older than 4.5")
            _ident, subs = cursor.take(">ii")
            if not 0 <= subs <= 10_000:
                raise EdrError("unexpected data in the energy file")
            for _ in range(subs):
                kind, number = cursor.take(">ii")
                if kind not in BLOCK_SIZES or number < 0:
                    raise EdrError("a data block of this energy file is not supported")
                block_bytes += BLOCK_SIZES[kind] * number
        cursor.skip(12)          # size of the energies, two reserved integers
        if nsum > 0:             # each term comes with its running average and sum
            values = cursor.take(f">{3 * count}{self.real}")[::3]
        else:
            values = cursor.take(f">{count}{self.real}")
        cursor.skip(block_bytes)
        assert self.series is not None
        if self.series.last_time is not None and time <= self.series.last_time:
            self.series.drop_from(time)
        self.series.add(time, step, values)

    def update(self) -> None:
        try:
            size = self.path.stat().st_size
        except OSError:
            self._reset()
            return
        with open(self.path, "rb") as fh:
            head = fh.read(64)
            if size < self.offset or head != self._head[:len(head)] or not self.names:
                self._reset()  # another file under the same name, or truncated when the run continued
                self._head = head
                fh.seek(0)
                data = fh.read(4_000_000)
                try:
                    self.offset = self._read_names(data)
                except _Incomplete:
                    self._reset()
                    return
            fh.seek(self.offset)
            while True:
                chunk = fh.read(8_000_000)
                if not chunk:
                    return
                cursor = _Cursor(chunk)
                try:
                    while cursor.pos < len(chunk):
                        start = cursor.pos
                        self._read_frame(cursor)
                        self.offset += cursor.pos - start
                except _Incomplete:
                    if cursor.pos == 0 or len(chunk) < 8_000_000:
                        return  # the last frame is still being written
                    fh.seek(self.offset)  # a frame across two chunks: read on from its start
                    continue

    def describe(self, terms: list[str] | None = None) -> dict[str, Any]:
        """The series of ``terms`` (all of them by default) and the statistics of each over every frame read."""
        series = self.series
        if series is None:
            return {"frames": 0, "block": 1, "times": [], "terms": [], "available": []}
        wanted = [i for i, name in enumerate(self.names) if terms is None or name in terms]
        out = []
        for i in wanted:
            n = series.frames
            mean = series.total[i] / n if n else None
            variance = max(0.0, series.total_sq[i] / n - mean * mean) if n and mean is not None else None
            out.append({"name": self.names[i], "unit": self.units[i], "values": [_clean(v) for v in series.values[i]],
                        "mean": _clean(mean), "sd": _clean(math.sqrt(variance)) if variance is not None else None,
                        "last": _clean(series.last[i]) if n else None})
        return {"frames": series.frames, "block": series.block, "times": list(series.times),
                "last_time": series.last_time, "last_step": series.last_step, "terms": out,
                "available": [{"name": name, "unit": unit} for name, unit in zip(self.names, self.units)]}


def _clean(value: float | None) -> float | None:
    """JSON has no NaN nor infinity."""
    if value is None or math.isnan(value) or math.isinf(value):
        return None
    return float(f"{value:.7g}")


class EdrCache:
    """The readers of the energy files being looked at, a few at a time."""

    def __init__(self, limit: int = 48):
        self.limit = limit
        self._readers: dict[str, EdrReader] = {}
        self._lock = threading.Lock()

    def read(self, path: Path, terms: list[str] | None = None) -> dict[str, Any]:
        key = str(path)
        with self._lock:
            reader = self._readers.pop(key, None) or EdrReader(path)
            self._readers[key] = reader          # most recently used last
            while len(self._readers) > self.limit:
                self._readers.pop(next(iter(self._readers)))
            try:
                reader.update()
            except EdrError as exc:
                return {"frames": 0, "block": 1, "times": [], "terms": [], "available": [], "error": str(exc)}
            return reader.describe(terms)


# ---------------------------------------------------------------------- .mdp
def mdp_value(text: str, keys: tuple[str, ...]) -> str:
    """The value of the first of these options an .mdp text sets (dashes and underscores are the same there)."""
    wanted = {key.replace("_", "-").lower() for key in keys}
    for line in text.splitlines():
        name, found, value = line.split(";", 1)[0].partition("=")
        if found and name.strip().replace("_", "-").lower() in wanted:
            return value.strip()
    return ""


def set_mdp_option(text: str, key: str, value: str) -> str:
    """The text of a .mdp file with ``key = value`` (the line is replaced where it stands, or added at the end)."""
    wanted = key.lower().replace("-", "_")
    lines, done = [], False
    for line in text.splitlines():
        name = line.split(";", 1)[0].partition("=")[0].strip().lower().replace("-", "_")
        if name == wanted and "=" in line.split(";", 1)[0]:
            if not done:
                lines.append(f"{key:<24} = {value}")
                done = True
            continue  # a second definition would only make grompp warn
        lines.append(line)
    if not done:
        lines.append(f"{key:<24} = {value}")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------ structures to show
WATER_NAMES = frozenset({"SOL", "HOH", "WAT", "H2O", "TIP3", "TIP3P", "TIP4", "TIP4P", "TIP5", "SPC", "SPCE", "OPC",
                         "W", "PW", "SW", "TW", "WF"})   # all-atom models, then the Martini waters


def without_water(text: str, suffix: str) -> str:
    """A .gro or .pdb file without its water molecules: most of the atoms of a solvated system, and what hides the
    rest in a 3D view. Anything unexpected in the file leaves it as it is."""
    lines = text.splitlines()
    if suffix == ".gro":
        if len(lines) < 3:
            return text
        try:
            count = int(lines[1].split()[0])
        except (ValueError, IndexError):
            return text
        if count != len(lines) - 3:
            return text  # several frames, or a broken file
        kept = [line for line in lines[2:-1] if line[5:10].strip().upper() not in WATER_NAMES]
        return "\n".join([lines[0], f"{len(kept):5d}", *kept, lines[-1]]) + "\n"
    kept = [line for line in lines
            if not (line.startswith(("ATOM", "HETATM")) and line[17:21].strip().upper() in WATER_NAMES)]
    return "\n".join(kept) + "\n"
