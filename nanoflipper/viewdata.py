"""What the 3D view reads of a run folder, in plain Python: the server has no GROMACS.

- The topology of the system, reduced to what a viewer draws: the molecules present, their atoms (name, type,
  residue, charge, mass) and their bonds, written in the GROMACS format Mol* reads. It comes from the topology
  grompp wrote whole (``-pp``: every include and condition resolved by GROMACS itself) when a job left one; else
  from the run's own topol.top, read here with its includes, as long as they are all in the run folder.
- The coordinates of a .gro file as one frame of a DCD file: beside a topology, Mol* takes coordinates only from
  a trajectory format.
- The films of the steps (written by the job at the end of each step) and the live film of the step that runs
  (one frame per checkpoint).

The water is told apart by the names of its residues, the same names everywhere (the .gro shown without water,
the topology without water, the groups the job selects for its films): a film and the topology without water
then hold the same atoms in the same order.
"""
from __future__ import annotations

import re
import struct
import sys
import threading
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from nanoflipper.gmxfiles import WATER_NAMES

PROCESSED = "topol.processed.top"      # what grompp -pp writes in a run folder; work/ of a build
MAX_TOPOLOGY_BYTES = 400 * 1024**2      # a processed CHARMM36 topology is tens of MB: beyond this, it is not read
MAX_INCLUDES = 400
XTC_MAGIC = 1995
_SECTION = re.compile(r"^\[\s*([A-Za-z_]+)\s*\]$")
_NUMBER = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")
_PTYPES = {"A", "D", "S", "V"}
# Ions by the residue names the common force fields give them: GROMACS (and Martini 3), AMBER, CHARMM. Mol* knows
# some of them, not the AMBER ones (Na+, Cl-).
ION_NAMES = frozenset({"NA", "CL", "K", "MG", "CA", "ZN", "LI", "RB", "CS", "F", "BR", "I", "IOD", "CU", "FE", "MN", "NI", "CO", "CD",
                       "Na+", "Cl-", "K+", "Li+", "Rb+", "Cs+", "F-", "Br-", "I-", "MG2", "CA2", "ZN2", "Zn", "Mg", "Ca",
                       "SOD", "CLA", "POT", "CAL", "LIT", "RUB", "CES", "BAR", "CD2", "TMA", "BF4", "PF6", "SCN"})
# Sterols: the residues of the builders (Lipid21 and Lipid_ext through PACKMOL-Memgen, Martini 3) and of CHARMM-GUI.
# They are shown apart from the other lipids.
STEROL_NAMES = frozenset({"CHL", "CHL1", "CHOL", "CHO", "ERG", "ERGO", "CAM", "CAMP", "SIT", "SITO", "STI", "STIG", "LAN", "LANO"})
# Lipids Mol* does not know by name (it knows most of Lipid21, CHARMM and Martini): the residues of Lipid21
# (AmberTools dat/leap/lib/lipid21.lib) and of Lipid_ext (packmol_memgen/data/lipid_ext.lib) it lacks, but for
# ACT and MTH, which are also the names of small molecules.
LIPID_NAMES = frozenset({"LAL", "MY", "SA", "SPM", "2-A", "2-B", "2-C", "CLI", "DGG", "GLA", "GSG", "H2A", "H2B", "H2C", "HTA", "LOL",
                         "MGG", "P2A", "P2B", "P2C", "P2D", "P2E", "P2F", "P3-", "P3A", "P3B", "P3C", "P3D", "P3E", "P3F", "P3H",
                         "PC1", "PC2", "PE1", "PE2", "PG1", "PG2", "PH3", "PH4", "PH5", "PI3", "PI4", "PI5", "SGG", "SQ"})


def names() -> dict[str, list[str]]:
    """The residue names that tell water, ions, sterols and lipids apart, for the view to sort the molecules of a
    system (Mol* recognizes proteins and nucleic acids itself, and most lipids)."""
    from nanoflipper import lipids
    sterols = set(STEROL_NAMES) | {name for name, entry in lipids.amber().items() if entry["class"] == "sterol"}
    return {"water": sorted(WATER_NAMES), "ions": sorted(ION_NAMES), "sterols": sorted(sterols), "lipids": sorted(LIPID_NAMES - sterols)}


class TopologyError(Exception):
    """The topology cannot be read for the 3D view; the message says why, for a person."""


# ------------------------------------------------------------------ the topology
def flatten(path: Path, root: Path, defines: set[str] | None = None) -> str:
    """The topology at ``path`` with its includes put in place and its conditions resolved, as grompp would with
    the defines given (none: the default of a run without ``define`` in its .mdp). Includes are looked for next to
    the file that names them, then at the top of ``root``; one outside ``root`` or missing stops the reading:
    the force field files of a GROMACS installation are not on the server."""
    root = root.resolve()
    defined = set(defines or ())
    out: list[str] = []
    count = [0]

    def read(file: Path) -> None:
        count[0] += 1
        if count[0] > MAX_INCLUDES:
            raise TopologyError(f"more than {MAX_INCLUDES} included files")
        try:
            text = file.read_text(errors="replace")
        except OSError as exc:
            raise TopologyError(f"{file.name} cannot be read ({exc.strerror})") from exc
        active = [True]       # one entry per open #if…: whether its lines count
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("#"):
                words = line[1:].split(None, 1)
                word = words[0] if words else ""
                rest = words[1].split(";", 1)[0].strip() if len(words) > 1 else ""
                if word in ("ifdef", "ifndef"):
                    test = (rest.split()[0] in defined) if rest else False
                    active.append(active[-1] and (test if word == "ifdef" else not test))
                elif word == "else":
                    if len(active) > 1:
                        active[-1] = active[-2] and not active[-1]
                elif word == "endif":
                    if len(active) > 1:
                        active.pop()
                elif not active[-1]:
                    continue
                elif word == "define" and rest:
                    defined.add(rest.split()[0])
                elif word == "undef" and rest:
                    defined.discard(rest.split()[0])
                elif word == "include":
                    name = rest.strip().strip('"').strip("<>")
                    read(_include(name, file.parent, root))
                continue
            if active[-1]:
                out.append(raw)

    read(path)
    return "\n".join(out) + "\n"


def _include(name: str, folder: Path, root: Path) -> Path:
    for base in (folder, root):
        candidate = (base / name).resolve()
        if candidate.is_file():
            if candidate != root and root not in candidate.parents:
                raise TopologyError(f"{name} is outside the run folder")
            return candidate
    raise TopologyError(f"{name} is not in the run folder (a file of the force field of the GROMACS installation, "
                        "which the server does not read)")


@dataclass
class ViewTopology:
    text: str                 # in the format Mol* reads (``top``): molecules, their atoms and bonds, [ molecules ]
    atoms: int
    water_atoms: int
    coarse: bool              # a coarse-grained model (Martini): no hydrogen, beads of tens of daltons
    molecules: list[tuple[str, int]] = field(default_factory=list)


def reduce(text: str, water: bool = True) -> ViewTopology:
    """What a viewer needs of a topology whose includes are in place (from grompp -pp or ``flatten``): the
    molecules of [ molecules ] in their order, each with its atoms on eight columns (Mol* reads eight, whatever
    the line holds: a mass or charge left to the atom type is taken from [ atomtypes ]) and its bonds, the
    constraints and the bonds of a rigid water (settles) included. Without ``water``, the molecules made only of
    water are left out."""
    types: dict[str, tuple[str, str]] = {}       # atom type: its mass and charge
    blocks: dict[str, dict[str, list]] = {}
    molecules: list[tuple[str, int]] = []
    section, current = "", ""
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip()
        if not line or line[0] in "#*":
            continue
        match = _SECTION.match(line)
        if match:
            section = match.group(1).lower()
            continue
        f = line.split()
        if section == "atomtypes":
            # name [bonded type] [atomic number] mass charge ptype c6 c12: what precedes the particle type
            at = next((i for i, word in enumerate(f) if word in _PTYPES), -1)
            if at >= 3 and _NUMBER.match(f[at - 1]) and _NUMBER.match(f[at - 2]):
                types[f[0]] = (f[at - 2], f[at - 1])
        elif section == "moleculetype":
            current = f[0]
            blocks[current] = {"atoms": [], "bonds": []}
        elif section == "atoms" and current and len(f) >= 5:
            mass, charge = types.get(f[1], ("0", "0"))
            blocks[current]["atoms"].append((f[0], f[1], f[2], f[3], f[4], f[5] if len(f) > 5 else f[0],
                                             f[6] if len(f) > 6 else charge, f[7] if len(f) > 7 else mass))
        elif section in ("bonds", "constraints") and current and len(f) >= 2:
            blocks[current]["bonds"].append((f[0], f[1]))
        elif section == "settles" and current and f[0].isdigit():
            first = int(f[0])
            blocks[current]["bonds"] += [(str(first), str(first + 1)), (str(first), str(first + 2))]
        elif section == "molecules" and len(f) >= 2:
            try:
                molecules.append((f[0], int(f[1])))
            except ValueError:
                raise TopologyError(f"[ molecules ]: {line!r} is not a name and a count") from None
    if not molecules:
        raise TopologyError("the topology has no [ molecules ]")
    missing = sorted({name for name, _ in molecules if name not in blocks})
    if missing:
        raise TopologyError(f"[ molecules ] names {', '.join(missing[:5])}, which the topology does not define")

    def is_water(name: str) -> bool:
        atoms = blocks[name]["atoms"]
        return bool(atoms) and all(atom[3].upper() in WATER_NAMES for atom in atoms)

    kept = [(name, count) for name, count in molecules if water or not is_water(name)]
    lines: list[str] = []
    entries = _numbered(blocks, kept)
    for name, atoms, bonds, _ in entries:
        lines += ["[ moleculetype ]", f"{name} 1", "[ atoms ]", *(" ".join(atom) for atom in atoms)]
        if bonds:
            lines += ["[ bonds ]", *(f"{a} {b} 1" for a, b in bonds)]
    lines += ["[ system ]", "nanoflipper 3D view", "[ molecules ]", *(f"{name} {count}" for name, _, _, count in entries)]
    atoms = sum(len(blocks[name]["atoms"]) * count for name, count in kept)
    water_atoms = sum(len(blocks[name]["atoms"]) * count for name, count in molecules if is_water(name))
    return ViewTopology(text="\n".join(lines) + "\n", atoms=atoms, water_atoms=water_atoms if water else 0,
                        coarse=_coarse(blocks, kept), molecules=kept)


def _resnr(atom: tuple) -> int | None:
    try:
        return int(atom[2])
    except ValueError:
        return None


def _numbered(blocks: dict[str, dict[str, list]], kept: list[tuple[str, int]]) -> list[tuple[str, list, list, int]]:
    """The molecules as Mol* is to read them, one moleculetype for each line of [ molecules ]. Mol* starts a new
    residue only where the residue number changes, and numbers the copies of a one-residue molecule from its
    number up (a molecule of several residues keeps its numbers in every copy): an ion after an ion, both
    numbered 1, would make one residue of two. The one-residue molecules (lipids, sterols, ions, water: the
    viewer shows them by their rank, not their number) are renumbered so that a block never starts with the
    number the one before it ends with; a molecule of several residues, a protein, keeps the numbers of its
    topology."""
    used = set(blocks)
    seen: dict[str, int] = {}
    entries: list[tuple[str, list, list, int]] = []
    for name, count in kept:
        seen[name] = seen.get(name, 0) + 1
        label = name
        if seen[name] > 1:                      # a moleculetype named twice in [ molecules ]: one copy each time
            n = seen[name]
            while f"{name}_{n}" in used:
                n += 1
            label = f"{name}_{n}"
            used.add(label)
        entries.append((label, list(blocks[name]["atoms"]), blocks[name]["bonds"], count))
    numbers = [{_resnr(atom) for atom in atoms} for _, atoms, _, _ in entries]
    last = None
    for i, (label, atoms, bonds, count) in enumerate(entries):
        if not atoms or not count:
            continue
        if len(numbers[i]) > 1 or None in numbers[i]:
            last = _resnr(atoms[-1])
            continue
        after = next((j for j in range(i + 1, len(entries)) if entries[j][1] and entries[j][3]), None)
        fixed = after is not None and (len(numbers[after]) > 1 or None in numbers[after])
        first = _resnr(entries[after][1][0]) if fixed else None
        start = 1
        while start == last or (first is not None and start + count - 1 == first):
            start += 1
        entries[i] = (label, [atom[:2] + (str(start),) + atom[3:] for atom in atoms], bonds, count)
        last = start + count - 1
    return entries


def _coarse(blocks: dict[str, dict[str, list]], kept: list[tuple[str, int]]) -> bool:
    """A coarse-grained model has no hydrogen and particles of tens of daltons (Martini: 72, 54 and 36 for its
    regular, small and tiny beads); an all-atom or united-atom one has hydrogens, of 1 dalton (4 with
    repartitioned masses: still far below a bead)."""
    masses = []
    for name, _ in kept:
        for atom in blocks[name]["atoms"]:
            try:
                masses.append(float(atom[7]))
            except ValueError:
                continue
    known = [mass for mass in masses if mass > 0]
    if not known:
        return False
    if any(mass < 6 for mass in known):
        return False
    known.sort()
    return known[len(known) // 2] >= 25


class _Cache:
    """The last few things read, by file, time of change and options: a topology of tens of MB is read once."""

    def __init__(self, size: int = 6):
        self.size, self.items, self.lock = size, {}, threading.Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.items:
                value = self.items.pop(key)
                self.items[key] = value
                return value
        value = make()
        with self.lock:
            self.items[key] = value
            while len(self.items) > self.size:
                self.items.pop(next(iter(self.items)))
        return value


_topologies = _Cache()
_frames = _Cache(4)


def _stamp(path: Path) -> tuple[str, int, int]:
    stat = path.stat()
    return str(path), stat.st_mtime_ns, stat.st_size


def find_topology(folders: list[Path], given: list[str], root: Path) -> tuple[Path, str] | None:
    """The topology to show a system with: the one grompp wrote whole in one of ``folders`` (or their work/),
    else the first of ``given`` (relative to ``root``) that exists. Returns the file and where it comes from:
    "grompp" or "topology"."""
    for folder in folders:
        for candidate in (folder / PROCESSED, folder / "work" / PROCESSED):
            if candidate.is_file():
                return candidate, "grompp"
    for name in given:
        if name:
            candidate = (root / name)
            if candidate.is_file():
                return candidate, "topology"
    return None


def read_topology(path: Path, source: str, root: Path, water: bool) -> ViewTopology:
    """The reduced topology of ``path`` (cached by file, time and size)."""
    if path.stat().st_size > MAX_TOPOLOGY_BYTES:
        raise TopologyError(f"{path.name} is larger than {MAX_TOPOLOGY_BYTES // 1024**2} MB")

    def make() -> ViewTopology:
        text = path.read_text(errors="replace") if source == "grompp" else flatten(path, root)
        return reduce(text, water)

    return _topologies.get((*_stamp(path), source, str(root), water), make)


# ------------------------------------------------------------------ coordinates
def gro_atoms(path: Path) -> int | None:
    """The number of atoms a .gro file announces on its second line."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(400).decode(errors="replace").splitlines()
        return int(head[1].split()[0])
    except (OSError, ValueError, IndexError):
        return None


def xtc_atoms(path: Path) -> int | None:
    """The number of atoms of an .xtc trajectory, read in the head of its first frame."""
    try:
        with open(path, "rb") as fh:
            magic, natoms = struct.unpack(">ii", fh.read(8))
    except (OSError, struct.error):
        return None
    return natoms if magic == XTC_MAGIC else None


def read_gro(path: Path, water: bool = True) -> tuple[array, array, array]:
    """The coordinates of the first frame of a .gro file, in ångström (what DCD holds), without the water when
    asked. The width of the fields is read from the file: GROMACS can write more decimals than three."""
    with open(path, errors="replace") as fh:
        fh.readline()
        count = int(fh.readline().split()[0])
        xs, ys, zs = array("f"), array("f"), array("f")
        width = 8
        for i in range(count):
            line = fh.readline()
            if not line:
                raise ValueError(f"{path.name} ends after {i} of its {count} atoms")
            if i == 0:
                first = line.find(".", 20)
                second = line.find(".", first + 1)
                if first > 0 and second > first:
                    width = second - first
            if not water and line[5:10].strip().upper() in WATER_NAMES:
                continue
            xs.append(float(line[20:20 + width]) * 10)
            ys.append(float(line[20 + width:20 + 2 * width]) * 10)
            zs.append(float(line[20 + 2 * width:20 + 3 * width]) * 10)
    return xs, ys, zs


def dcd(xs: array, ys: array, zs: array) -> bytes:
    """One frame as a DCD file (CHARMM flavour, little-endian), without unit cell: the reader of Mol* 5.13 reads
    the cell at the wrong offsets, and the view needs none."""
    n = len(xs)
    head = struct.pack("<i4s9if10ii", 84, b"CORD", 1, 0, 1, 0, 0, 0, 0, 0, 0, 0.0, *([0] * 9), 24, 84)
    title = b"nanoflipper: one frame for the 3D view".ljust(80)
    parts = [head, struct.pack("<ii", 84, 1), title, struct.pack("<i", 84), struct.pack("<iii", 4, n, 4)]
    for values in (xs, ys, zs):
        if sys.byteorder != "little":
            values = array("f", values)
            values.byteswap()
        parts += [struct.pack("<i", 4 * n), values.tobytes(), struct.pack("<i", 4 * n)]
    return b"".join(parts)


def gro_frame(path: Path, water: bool) -> tuple[bytes, int]:
    """A .gro file as one DCD frame, and its number of atoms (cached by file, time and size)."""
    def make() -> tuple[bytes, int]:
        xs, ys, zs = read_gro(path, water)
        return dcd(xs, ys, zs), len(xs)

    return _frames.get((*_stamp(path), water), make)
