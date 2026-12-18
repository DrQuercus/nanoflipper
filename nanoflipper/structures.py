"""Structures of molecules: what the builders keep of a PDB file, and how a scene places molecules in space.

Two readings of a PDB file:

- ``clean_pdb`` keeps the protein as it is given (first model, standard amino acids, one conformation), for the tools
  that deal with the rest themselves (pdb2gmx, martinize2);
- ``prepare_molecule`` goes further, for the all-atom scenes built with AmberTools: hydrogens are left to tleap, a
  chain is cut where residues are missing, disulfide bridges are found, and only atoms tleap knows are kept, so that
  what tleap receives is something it accepts.

A scene places such molecules with a position and a rotation each; ``assemble`` writes them as one PDB file.
Lengths are in nanometres in what is exchanged with the outside, in ångströms in the PDB text.
"""
from __future__ import annotations

import contextlib
import io
import logging
import math
from dataclasses import dataclass
from typing import Any, NamedTuple


class RecipeError(ValueError):
    """A recipe that cannot be built; the message says what to change."""


AMINO_ACIDS = frozenset("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL "
                        "HID HIE HIP HSD HSE HSP CYX CYM ASH GLH LYN".split())
CAPS = frozenset({"ACE", "NME", "NHE"})
# residue names of other force fields and of crystals, in the names AMBER uses
AMBER_NAMES = {"HSD": "HID", "HSE": "HIE", "HSP": "HIP", "MSE": "MET"}
_BACKBONE = "N CA C O"
_SIDE_CHAINS = {
    "GLY": "", "ALA": "CB", "VAL": "CB CG1 CG2", "LEU": "CB CG CD1 CD2", "ILE": "CB CG1 CG2 CD1", "PRO": "CB CG CD",
    "PHE": "CB CG CD1 CD2 CE1 CE2 CZ", "TYR": "CB CG CD1 CD2 CE1 CE2 CZ OH", "TRP": "CB CG CD1 CD2 NE1 CE2 CE3 CZ2 CZ3 CH2",
    "SER": "CB OG", "THR": "CB OG1 CG2", "CYS": "CB SG", "MET": "CB CG SD CE", "ASN": "CB CG OD1 ND2", "GLN": "CB CG CD OE1 NE2",
    "ASP": "CB CG OD1 OD2", "GLU": "CB CG CD OE1 OE2", "LYS": "CB CG CD CE NZ", "ARG": "CB CG CD NE CZ NH1 NH2",
    "HIS": "CB CG ND1 CD2 CE1 NE2",
}
_VARIANTS = {"HID": "HIS", "HIE": "HIS", "HIP": "HIS", "CYX": "CYS", "CYM": "CYS", "ASH": "ASP", "GLH": "GLU", "LYN": "LYS"}
HEAVY_ATOMS = {name: frozenset(f"{_BACKBONE} {side} OXT".split()) for name, side in _SIDE_CHAINS.items()}
HEAVY_ATOMS.update({variant: HEAVY_ATOMS[base] for variant, base in _VARIANTS.items()})
CHARGES = {"ASP": -1, "GLU": -1, "CYM": -1, "LYS": 1, "ARG": 1, "HIP": 1}
PEPTIDE_BOND = 2.0      # Å: a carbon and the next nitrogen farther apart are not bonded, residues are missing
DISULFIDE = 2.5         # Å between two sulfurs of cysteines that are bonded
CLASH = 2.0             # Å: heavy atoms of two molecules closer than this are on top of each other
MAX_ATOMS = 400_000     # of the molecules of a scene, before water and lipids
CHAIN_IDS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


class Atom(NamedTuple):
    name: str       # as the four columns of the PDB format hold it
    resname: str
    chain: str
    resid: str      # number and insertion code
    x: float
    y: float
    z: float
    line: str       # the record it comes from

    @property
    def label(self) -> str:
        return self.name.strip()


def _protein_atoms(text: str, accepted: frozenset[str]) -> tuple[list[Atom], dict[str, int]]:
    """The atoms of the accepted residues in the first model of a PDB file, one conformation, and what is left out
    (residue names with their count)."""
    atoms: list[Atom] = []
    removed: dict[str, int] = {}
    seen_removed: set[tuple[str, str, str]] = set()
    for line in text.splitlines():
        record = line[:6].strip()
        if record == "ENDMDL":
            break
        if record not in ("ATOM", "HETATM") or len(line) < 54:
            continue
        resname, chain, resid, altloc = line[17:20].strip().upper(), line[21], line[22:27], line[16]
        if resname == "MSE":  # selenomethionine of crystals: the methionine it stands for
            name = " SD " if line[12:16].strip().upper() in ("SE", "SED") else line[12:16]
            line = line[:12] + name + line[16:17] + "MET" + line[20:76].ljust(56) + (" S" if name == " SD " else line[76:78])
            resname = "MET"
        if resname not in accepted:
            key = (chain, resid, resname)
            if key not in seen_removed:
                seen_removed.add(key)
                removed[resname] = removed.get(resname, 0) + 1
            continue
        if altloc not in (" ", "A"):
            continue
        try:
            x, y, z = float(line[30:38]), float(line[38:46]), float(line[46:54])
        except ValueError:
            raise RecipeError("This file is not a PDB file: coordinates are not where the format puts them") from None
        atoms.append(Atom(line[12:16], resname, chain, resid, x, y, z, ("ATOM  " + line[6:16] + " " + line[17:]).rstrip()))
    return atoms, dict(sorted(removed.items()))


def _extent(points: list[tuple[float, float, float]]) -> tuple[list[float], list[float], float]:
    """Lowest and highest coordinates, and closely the largest distance between two points: the point farthest
    from any point, then the one farthest from it."""
    low = [min(p[i] for p in points) for i in range(3)]
    high = [max(p[i] for p in points) for i in range(3)]

    def farthest(origin: tuple[float, float, float]) -> tuple[float, float, float]:
        return max(points, key=lambda p: (p[0] - origin[0]) ** 2 + (p[1] - origin[1]) ** 2 + (p[2] - origin[2]) ** 2)

    end = farthest(points[0])
    return low, high, math.dist(end, farthest(end))


def _chains(atoms: list[Atom]) -> dict[str, int]:
    chains: dict[str, set[str]] = {}
    for atom in atoms:
        chains.setdefault(atom.chain, set()).add(atom.resid)
    return {(chain if chain.strip() else "-"): len(residues) for chain, residues in chains.items()}


def clean_pdb(text: str) -> tuple[str, dict[str, Any]]:
    """The protein of a PDB file, ready for pdb2gmx or martinize2: first model, standard amino acids, one
    conformation. Returns the cleaned text and what was found and left out."""
    atoms, removed = _protein_atoms(text, AMINO_ACIDS)
    if not atoms:
        raise RecipeError("No protein in this file: a PDB file with ATOM records of standard amino acids is needed")
    kept: list[str] = []
    for i, atom in enumerate(atoms):
        if i and atom.chain != atoms[i - 1].chain:
            kept.append("TER")
        kept.append(atom.line)
    low, high, diameter = _extent([(a.x, a.y, a.z) for a in atoms])
    chains = _chains(atoms)
    report = {"chains": chains, "residues": sum(chains.values()), "atoms": len(atoms),
              "size_nm": [round((high[i] - low[i]) / 10, 2) for i in range(3)], "diameter_nm": round(diameter / 10, 2),
              "removed": removed}
    return "\n".join([*kept, "TER", "END"]) + "\n", report


# ------------------------------------------------------------ molecules of a scene
@dataclass
class Molecule:
    """A protein as tleap will receive it: heavy atoms, in segments that are each one continuous chain."""
    segments: list[list[list[Atom]]]       # segments, each a list of residues, each a list of atoms
    report: dict[str, Any]

    @property
    def atoms(self) -> list[Atom]:
        return [atom for segment in self.segments for residue in segment for atom in residue]

    @property
    def center(self) -> tuple[float, float, float]:
        """The middle of the atoms, in Å: the point a position of the scene refers to."""
        c = self.report["center_nm"]
        return c[0] * 10, c[1] * 10, c[2] * 10

    def text(self) -> str:
        return _pdb_text([(segment, None) for segment in self.segments])


def _is_hydrogen(atom: Atom) -> bool:
    element = atom.line[76:78].strip().upper() if len(atom.line) >= 78 else ""
    if element:
        return element in ("H", "D")
    return atom.label.lstrip("0123456789")[:1] in ("H", "D")


def _atom(residue: list[Atom], label: str) -> Atom | None:
    return next((atom for atom in residue if atom.label == label), None)


def _distance(a: Atom, b: Atom) -> float:
    return math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))


def _pdb_text(segments: list[tuple[list[list[Atom]], str | None]], more: str = "") -> str:
    """PDB records of segments, a TER after each. A chain letter may be imposed on a segment; residues are then
    numbered in sequence over the file, as tleap counts them. ``more`` holds records to add before the end."""
    lines: list[str] = []
    serial = number = 0
    for residues, chain in segments:
        for residue in residues:
            number += 1
            for atom in residue:
                serial += 1
                resid = atom.resid if chain is None else f"{number % 10000:>4} "
                name = atom.name if len(atom.name) == 4 else f" {atom.label:<3}"
                element = atom.label.lstrip("0123456789")[:1]
                lines.append(f"ATOM  {serial % 100000:>5} {name} {atom.resname:>3} {atom.chain if chain is None else chain}{resid}"
                             f"   {atom.x:8.3f}{atom.y:8.3f}{atom.z:8.3f}  1.00  0.00          {element:>2}")
        lines.append("TER")
    return "\n".join(lines) + ("\n" if lines else "") + more + "END\n"


def _from_three(a: tuple[float, float, float], b: tuple[float, float, float], c: tuple[float, float, float],
                length: float, angle: float, dihedral: float) -> tuple[float, float, float]:
    """The point at ``length`` from c, making ``angle`` (degrees) with b–c and ``dihedral`` with a–b–c."""
    def minus(u, v):
        return (u[0] - v[0], u[1] - v[1], u[2] - v[2])

    def cross(u, v):
        return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])

    def unit(u):
        n = math.sqrt(u[0] ** 2 + u[1] ** 2 + u[2] ** 2) or 1.0
        return (u[0] / n, u[1] / n, u[2] / n)

    bc = unit(minus(c, b))
    n = unit(cross(minus(b, a), bc))
    m = cross(n, bc)
    theta, phi = math.radians(angle), math.radians(dihedral)
    d = (-length * math.cos(theta), length * math.sin(theta) * math.cos(phi), length * math.sin(theta) * math.sin(phi))
    return tuple(c[i] + d[0] * bc[i] + d[1] * m[i] + d[2] * n[i] for i in range(3))


def _cap(segments: list[list[list[Atom]]]) -> int:
    """Closes the ends that missing residues left open inside a chain with the neutral groups ACE and NME, placed
    where the next residue would start. The true ends of a chain are left as they are. Returns how many were added."""
    added = 0

    def xyz(atom: Atom) -> tuple[float, float, float]:
        return (atom.x, atom.y, atom.z)

    def new(model: Atom, name: str, resname: str, at: tuple[float, float, float], shift: int) -> Atom:
        number = model.resid[:4].strip()
        resid = f"{int(number) + shift:>4} " if number.lstrip("-").isdigit() else model.resid
        return Atom(f" {name:<3}", resname, model.chain, resid, at[0], at[1], at[2], "")

    for index, segment in enumerate(segments):
        before = segments[index - 1] if index else None
        after = segments[index + 1] if index + 1 < len(segments) else None
        first, last = segment[0], segment[-1]
        if before and before[-1][0].chain == first[0].chain and first[0].resname not in CAPS:
            n, ca, c = (_atom(first, name) for name in ("N", "CA", "C"))
            carbon = _from_three(xyz(c), xyz(ca), xyz(n), 1.335, 121.9, -60.0)
            oxygen = _from_three(xyz(ca), xyz(n), carbon, 1.229, 122.9, 0.0)
            methyl = _from_three(xyz(ca), xyz(n), carbon, 1.522, 116.6, 180.0)
            segment.insert(0, [new(n, "CH3", "ACE", methyl, -1), new(n, "C", "ACE", carbon, -1), new(n, "O", "ACE", oxygen, -1)])
            added += 1
        if after and after[0][0].chain == last[0].chain and last[0].resname not in CAPS:
            n, ca, c, o = (_atom(last, name) for name in ("N", "CA", "C", "O"))
            # opposite the oxygen, as the nitrogen of a next residue would be
            opposite = _dihedral(xyz(n), xyz(ca), xyz(c), xyz(o)) + 180.0 if o is not None else 180.0
            nitrogen = _from_three(xyz(n), xyz(ca), xyz(c), 1.335, 116.6, opposite)
            methyl = _from_three(xyz(ca), xyz(c), nitrogen, 1.449, 121.9, 180.0)
            segment.append([new(c, "N", "NME", nitrogen, 1), new(c, "C", "NME", methyl, 1)])
            added += 1
    return added


def _dihedral(a, b, c, d) -> float:
    def minus(u, v):
        return (u[0] - v[0], u[1] - v[1], u[2] - v[2])

    def cross(u, v):
        return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])

    def dot(u, v):
        return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]

    b1, b2, b3 = minus(b, a), minus(c, b), minus(d, c)
    n1, n2 = cross(b1, b2), cross(b2, b3)
    length = math.sqrt(dot(b2, b2)) or 1.0
    return math.degrees(math.atan2(dot(cross(n1, n2), b2) / length, dot(n1, n2)))


PROTONATED_ABOVE = {"ASP": "ASH", "GLU": "GLH", "HIS": "HIP"}     # the state of a residue whose pKa is above the pH
DEPROTONATED_BELOW = {"LYS": "LYN", "CYS": "CYM"}                 # and of one whose pKa is below it
UNUSUAL = frozenset({"ASH", "GLH", "HIP", "LYN", "CYM"})


def _protonate(segments: list[list[list[Atom]]], ph: float) -> list[dict[str, Any]]:
    """Names each residue that takes or gives a proton by its state at this pH, from the pKa PROPKA estimates in the
    structure. A histidine left neutral stays as the file names it (HIS is read as HIE by tleap). Returns the
    residues PROPKA looked at whose state is not the usual one, with their pKa."""
    try:
        import propka.run
    except ImportError:
        raise RecipeError("PROPKA is not installed on the server (pip install propka): the names of the residues decide their state") from None
    logging.getLogger("propka").setLevel(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):     # it comments every residue it finds incomplete
            found = propka.run.single("molecule.pdb", optargs=["--quiet"], stream=io.StringIO(_pdb_text([(segment, None) for segment in segments])),
                                      write_pka=False)
        groups = [group for group in found.conformations["AVR"].groups if group.titratable]
    except Exception as exc:      # PROPKA gives up on some structures: say so, do not guess
        raise RecipeError(f"PROPKA could not estimate the pKa of this structure ({type(exc).__name__}: {exc})") from None
    residues = {(residue[0].chain, residue[0].resid.strip()): residue for segment in segments for residue in segment}
    changes = []
    for group in groups:
        key = (group.atom.chain_id, f"{group.atom.res_num}{(getattr(group.atom, 'icode', '') or '').strip()}")
        residue = residues.get(key)
        kind = group.residue_type.strip()
        if residue is None or residue[0].resname != kind:
            continue
        name = None
        if kind in PROTONATED_ABOVE and group.pka_value > ph:
            name = PROTONATED_ABOVE[kind]
        elif kind in DEPROTONATED_BELOW and group.pka_value < ph:
            name = DEPROTONATED_BELOW[kind]
        if name:
            residue[:] = [atom._replace(resname=name) for atom in residue]
            changes.append({"residue": f"{key[0].strip() or '-'} {key[1]}", "from": kind, "to": name, "pka": round(group.pka_value, 1)})
    return changes


def prepare_molecule(text: str, caps: bool = False, ph: float | None = None) -> Molecule:
    """The protein of a PDB file as an all-atom scene uses it, and a report of what was found and done. With
    ``caps``, the ends left by missing residues are closed with ACE and NME; with ``ph``, residues are named by the
    state PROPKA gives them at that pH."""
    atoms, removed = _protein_atoms(text, AMINO_ACIDS | CAPS)
    if not atoms:
        raise RecipeError("No protein in this file: a PDB file with ATOM records of standard amino acids is needed")
    hydrogens = unknown = 0
    residues: list[list[Atom]] = []
    last = None
    for atom in atoms:
        if _is_hydrogen(atom):
            hydrogens += 1
            continue
        resname, label = AMBER_NAMES.get(atom.resname, atom.resname), atom.label
        # names of the CHARMM force field that mean the same atoms
        label = {"OT1": "O", "OT2": "OXT", "O1": "O", "O2": "OXT"}.get(label, label) if resname not in CAPS else label
        if resname == "ILE" and label == "CD":
            label = "CD1"
        if resname in HEAVY_ATOMS and label not in HEAVY_ATOMS[resname]:
            unknown += 1
            continue
        if (atom.chain, atom.resid) != last:
            residues.append([])
            last = (atom.chain, atom.resid)
        if label != atom.label or resname != atom.resname:
            atom = atom._replace(name=f" {label:<3}" if len(label) < 4 else label, resname=resname)
        if _atom(residues[-1], label) is None:   # a second record of the same atom is one conformation too many
            residues[-1].append(atom)
    # a residue without its backbone cannot be completed where it was: it is left out, the chain is cut there
    complete = [r for r in residues if r[0].resname in CAPS or all(_atom(r, name) for name in ("N", "CA", "C"))]
    incomplete = len(residues) - len(complete)
    if not complete:
        raise RecipeError("No complete residue in this file: each amino acid needs at least its backbone atoms N, CA and C "
                          "(a file with only alpha carbons cannot be built in all-atom)")
    segments: list[list[list[Atom]]] = [[]]
    gaps: list[dict[str, str]] = []
    for residue in complete:
        previous = segments[-1][-1] if segments[-1] else None
        if previous is not None:
            carbon, nitrogen = _atom(previous, "C"), _atom(residue, "N")
            bonded = carbon is not None and nitrogen is not None and _distance(carbon, nitrogen) <= PEPTIDE_BOND
            if previous[0].chain != residue[0].chain:
                segments.append([])
            elif not bonded:
                gaps.append({"chain": residue[0].chain.strip() or "-", "after": previous[0].resid.strip(), "before": residue[0].resid.strip()})
                segments.append([])
        segments[-1].append(residue)
    # the terminal oxygen belongs to the end of a chain only
    for segment in segments:
        for residue in segment[:-1]:
            extra = _atom(residue, "OXT")
            if extra is not None:
                residue.remove(extra)
                unknown += 1
    bridges = _disulfides(segments)
    capped = _cap(segments) if caps else 0
    estimated = _protonate(segments, float(ph)) if ph is not None else None
    kept = [atom for segment in segments for residue in segment for atom in residue]
    points = [(a.x, a.y, a.z) for a in kept]
    low, high, diameter = _extent(points)
    center = [sum(p[i] for p in points) / len(points) for i in range(3)]
    radius = max(math.dist(p, center) for p in points)
    chains = _chains(kept)
    report = {"kind": "protein", "chains": chains, "residues": sum(chains.values()), "atoms": len(kept),
              "size_nm": [round((high[i] - low[i]) / 10, 2) for i in range(3)], "diameter_nm": round(diameter / 10, 2),
              "removed": removed, "center_nm": [round(c / 10, 4) for c in center], "radius_nm": round(radius / 10, 3),
              "segments": len(segments), "gaps": gaps, "disulfides": bridges, "hydrogens_removed": hydrogens,
              "atoms_removed": unknown, "residues_removed": incomplete,
              "caps": sum(1 for segment in segments for residue in (segment[0], segment[-1]) if residue[0].resname in CAPS),
              # the residues whose name gives them a state that is not the usual one near pH 7
              "protonation": [{"residue": f"{residue[0].chain.strip() or '-'} {residue[0].resid.strip()}", "state": residue[0].resname}
                              for segment in segments for residue in segment if residue[0].resname in UNUSUAL],
              "charge": sum(CHARGES.get(residue[0].resname, 0) for segment in segments for residue in segment)}
    if capped:
        report["caps_added"] = capped
    if estimated is not None:
        report["pka"] = {"ph": float(ph), "changes": estimated}
    return Molecule(segments, report)


def _disulfides(segments: list[list[list[Atom]]]) -> list[list[str]]:
    """Names the cysteines whose sulfurs are bonded CYX, the others CYS; returns the bridges, for the report."""
    cysteines = [(residue, _atom(residue, "SG")) for segment in segments for residue in segment
                 if residue[0].resname in ("CYS", "CYX", "CYM")]
    cysteines = [(residue, sulfur) for residue, sulfur in cysteines if sulfur is not None]
    pairs = sorted((_distance(a[1], b[1]), i, j) for i, a in enumerate(cysteines) for j, b in enumerate(cysteines[:i])
                   if abs(a[1].x - b[1].x) <= DISULFIDE and _distance(a[1], b[1]) <= DISULFIDE)
    bonded: set[int] = set()
    bridges: list[list[str]] = []
    for _, i, j in pairs:
        if i in bonded or j in bonded:
            continue
        bonded.update((i, j))
        bridges.append([f"{cysteines[k][0][0].chain.strip() or '-'} {cysteines[k][0][0].resid.strip()}" for k in (j, i)])
    for index, (residue, _) in enumerate(cysteines):
        name = "CYX" if index in bonded else ("CYS" if residue[0].resname == "CYX" else residue[0].resname)
        residue[:] = [atom._replace(resname=name) for atom in residue]
    return bridges


# ------------------------------------------------------------ public databases
SOURCES = {
    "rcsb": ("the Protein Data Bank", "https://files.rcsb.org/download/{code}.pdb"),
    # OPM gives membrane proteins oriented: the bilayer in the plane z = 0
    "opm": ("OPM (Orientations of Proteins in Membranes)", "https://opm-assets.storage.googleapis.com/pdb/{code}.pdb"),
}
MAX_DOWNLOAD = 30 * 1024**2


def fetch(source: Any, code: Any, opener: Any = None) -> str:
    """The PDB file of an entry of a public database, by its four-character code."""
    import urllib.error
    import urllib.request

    source = str(source or "").strip().lower()
    code = str(code or "").strip().lower()
    if source not in SOURCES:
        raise RecipeError(f"source is one of {', '.join(SOURCES)}")
    if len(code) != 4 or not code[0].isdigit() or not code.isalnum() or not code.isascii():
        raise RecipeError("id is a PDB code: a digit followed by three letters or digits, as 1vii")
    name, template = SOURCES[source]
    url = template.format(code=code.upper() if source == "rcsb" else code)
    try:
        with (opener or urllib.request.urlopen)(urllib.request.Request(url, headers={"User-Agent": "nanoflipper"}), timeout=30) as response:
            data = response.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            raise RecipeError(f"{code.upper()} is not in {name}" + (": OPM holds membrane proteins only" if source == "opm" else "")) from None
        raise RecipeError(f"{name} answered with an error ({exc.code}) for {code.upper()}") from None
    except (OSError, ValueError) as exc:
        raise RecipeError(f"The server could not reach {name} ({getattr(exc, 'reason', exc)}): download the file "
                          "yourself and give it instead") from None
    if len(data) > MAX_DOWNLOAD:
        raise RecipeError(f"{code.upper()} is larger than {MAX_DOWNLOAD // 1024**2} MB")
    return data.decode(errors="replace")


# -------------------------------------------------------------- placing molecules
def quaternion(value: Any, what: str = "rotation") -> tuple[float, float, float, float]:
    """A rotation given as a quaternion [x, y, z, w], of any length but zero: the same one, of length one."""
    if (not isinstance(value, (list, tuple)) or len(value) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
        raise RecipeError(f"{what} is a quaternion: four numbers [x, y, z, w]")
    length = math.sqrt(sum(v * v for v in value))
    if length < 1e-6:
        raise RecipeError(f"{what}: a quaternion of length zero is no rotation")
    x, y, z, w = (v / length for v in value)
    return (x, y, z, w) if w >= 0 else (-x, -y, -z, -w)


def quaternion_from_degrees(value: Any, what: str = "rotation_deg") -> tuple[float, float, float, float]:
    """The rotation that turns about the x axis of the scene, then about its y axis, then about its z axis."""
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
        raise RecipeError(f"{what} is three angles in degrees: about x, then about y, then about z")
    (sx, cx), (sy, cy), (sz, cz) = ((math.sin(math.radians(v) / 2), math.cos(math.radians(v) / 2)) for v in value)
    return quaternion([sx * cy * cz - cx * sy * sz, cx * sy * cz + sx * cy * sz, cx * cy * sz - sx * sy * cz, cx * cy * cz + sx * sy * sz])


def rotation_matrix(q: tuple[float, float, float, float]) -> list[list[float]]:
    x, y, z, w = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def place(molecule: Molecule, position_nm: Any, rotation: tuple[float, float, float, float]) -> list[list[list[Atom]]]:
    """The segments of a molecule turned about its middle, its middle then put at ``position_nm``."""
    r = rotation_matrix(rotation)
    cx, cy, cz = molecule.center
    px, py, pz = (v * 10 for v in position_nm)
    out = []
    for segment in molecule.segments:
        residues = []
        for residue in segment:
            moved = []
            for atom in residue:
                dx, dy, dz = atom.x - cx, atom.y - cy, atom.z - cz
                moved.append(atom._replace(x=r[0][0] * dx + r[0][1] * dy + r[0][2] * dz + px,
                                           y=r[1][0] * dx + r[1][1] * dy + r[1][2] * dz + py,
                                           z=r[2][0] * dx + r[2][1] * dy + r[2][2] * dz + pz))
            residues.append(moved)
        out.append(residues)
    return out


def _clashes(first: list[Atom], second: list[Atom]) -> int:
    """How many atoms of ``second`` are closer than CLASH to an atom of ``first``."""
    cell = CLASH
    grid: dict[tuple[int, int, int], list[Atom]] = {}
    for atom in first:
        grid.setdefault((int(atom.x // cell), int(atom.y // cell), int(atom.z // cell)), []).append(atom)
    count = 0
    limit = CLASH * CLASH
    for atom in second:
        i, j, k = int(atom.x // cell), int(atom.y // cell), int(atom.z // cell)
        found = False
        for a in (i - 1, i, i + 1):
            for b in (j - 1, j, j + 1):
                for c in (k - 1, k, k + 1):
                    for other in grid.get((a, b, c), ()):
                        if (atom.x - other.x) ** 2 + (atom.y - other.y) ** 2 + (atom.z - other.z) ** 2 < limit:
                            found = True
                            break
                    if found:
                        break
                if found:
                    break
            if found:
                break
        count += found
    return count


def assemble(placed: list[tuple[str, list[list[list[Atom]]]]],
             small: list[tuple[str, str, list[tuple[str, str, float, float, float]], int]] | None = None) -> tuple[str, dict[str, Any]]:
    """One PDB file of the molecules of a scene, and what the whole measures. ``placed`` gives the proteins, each by
    its name and its placed segments; ``small`` the small molecules, each by its name, the residue name of its
    parameters, its placed atoms (name, element, x, y, z) and its charge. Residues are numbered in sequence, as tleap
    counts them: the proteins first, then each small molecule as one residue; ``bonds`` gives the disulfide bridges
    with these numbers."""
    small = small or []
    spheres = []
    for name, segments in placed:
        atoms = [atom for segment in segments for residue in segment for atom in residue]
        spheres.append((name, atoms))
    for name, resname, moved, _ in small:      # their hydrogens are left out of the test: proteins come without theirs
        spheres.append((name, [Atom(f" {label:<3}", resname, " ", "", x, y, z, "") for label, element, x, y, z in moved if element != "H"]))
    spheres = [(name, atoms, center, max(math.dist((a.x, a.y, a.z), center) for a in atoms))
               for name, atoms in spheres for center in [[sum(getattr(a, axis) for a in atoms) / len(atoms) for axis in "xyz"]]]
    for i, (name, atoms, center, radius) in enumerate(spheres):
        for other, other_atoms, other_center, other_radius in spheres[:i]:
            if math.dist(center, other_center) > radius + other_radius + CLASH:
                continue
            clashes = _clashes(other_atoms, atoms)
            if clashes:
                raise RecipeError(f"{other} and {name} are on top of each other ({clashes} atoms of {name} closer than "
                                  f"{CLASH / 10:g} nm to {other}): move them apart")
    chained = []
    for _, segments in placed:
        for segment in segments:
            chained.append((segment, CHAIN_IDS[len(chained) % len(CHAIN_IDS)]))
    every = [atom for _, segments in placed for segment in segments for residue in segment for atom in residue]
    if len(every) > MAX_ATOMS:
        raise RecipeError(f"The molecules of the scene hold {len(every):,} atoms without their hydrogens: more than {MAX_ATOMS:,}")
    # disulfide bridges, by the number tleap gives the residues
    sulfurs = []
    number = 0
    for segment, _ in chained:
        for residue in segment:
            number += 1
            if residue[0].resname == "CYX":
                sulfur = _atom(residue, "SG")
                if sulfur is not None:
                    sulfurs.append((number, sulfur))
    bonds, bonded = [], set()
    for d, i, j in sorted((_distance(a[1], b[1]), a[0], b[0]) for k, a in enumerate(sulfurs) for b in sulfurs[:k]
                          if _distance(a[1], b[1]) <= DISULFIDE):
        if i not in bonded and j not in bonded:
            bonded.update((i, j))
            bonds.append([min(i, j), max(i, j)])
    summary: dict[str, Any] = {"atoms": len(every), "residues": number, "segments": len(chained), "bonds": sorted(bonds)}
    records = ""
    serial = len(every)
    if small:
        from nanoflipper.ligands import pdb_records

        for _, resname, moved, _ in small:
            number += 1
            records += pdb_records(moved, resname, number, serial)
            serial += len(moved)
        summary["small_atoms"] = serial - len(every)
    points = [(a.x, a.y, a.z) for a in every] + [(x, y, z) for _, _, moved, _ in small for _, _, x, y, z in moved]
    if points:
        low = [min(p[i] for p in points) for i in range(3)]
        high = [max(p[i] for p in points) for i in range(3)]
        mean_x, mean_y = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
        summary.update({"low_nm": [round(v / 10, 3) for v in low], "high_nm": [round(v / 10, 3) for v in high],
                        "radius_xy_nm": round(max(math.hypot(p[0] - mean_x, p[1] - mean_y) for p in points) / 10, 3),
                        "charge": sum(CHARGES.get(residue[0].resname, 0) for segment, _ in chained for residue in segment)
                        + sum(charge for *_, charge in small)})
    return (_pdb_text(chained, records) if points else ""), summary
