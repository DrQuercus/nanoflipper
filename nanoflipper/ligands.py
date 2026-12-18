"""Small molecules of an all-atom scene: what is read of an SDF, MOL2 or PDB file, and what antechamber is given.

A small molecule comes with all its hydrogens: nothing here guesses them (that takes the bond orders and the
protonation state, which the person who drew or docked the molecule knows). antechamber then gives it GAFF2 atom
types and AM1-BCC charges; the atom names written here are the ones the topology and the scene share.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from nanoflipper.structures import AMINO_ACIDS, RecipeError

ELEMENTS = {"H": 1.008, "C": 12.011, "N": 14.007, "O": 15.999, "F": 18.998, "P": 30.974, "S": 32.06, "Cl": 35.45, "Br": 79.904, "I": 126.904}
MAX_LIGAND_ATOMS = 250           # the charges are computed by a semi-empirical method: minutes at 50 atoms, hours beyond
SDF_CHARGES = {0: 0, 1: 3, 2: 2, 3: 1, 4: 0, 5: -1, 6: -2, 7: -3}
MOL2_BONDS = {"1": "1", "2": "2", "3": "3", "4": "ar", "ar": "ar", "am": "am", "du": "1", "un": "1", "nc": "1"}
HOW = "a small molecule is an SDF (V2000), MOL2 or PDB file with all its hydrogens, as PubChem, Avogadro, RDKit or a docking program write it"


@dataclass
class Ligand:
    atoms: list[tuple[str, str, float, float, float]]    # name given here, element, x, y, z (Å)
    bonds: list[tuple[int, int, str]]                    # atoms counted from 1, type as MOL2 writes it; none from a PDB file
    report: dict[str, Any]

    @property
    def center(self) -> tuple[float, float, float]:
        c = self.report["center_nm"]
        return c[0] * 10, c[1] * 10, c[2] * 10

    def moved(self, center: tuple[float, float, float], position_nm: Any, matrix: list[list[float]]) -> list[tuple[str, str, float, float, float]]:
        """The atoms turned about ``center`` (Å), that point then put at ``position_nm``."""
        px, py, pz = (v * 10 for v in position_nm)
        out = []
        for name, element, x, y, z in self.atoms:
            dx, dy, dz = x - center[0], y - center[1], z - center[2]
            out.append((name, element, matrix[0][0] * dx + matrix[0][1] * dy + matrix[0][2] * dz + px,
                        matrix[1][0] * dx + matrix[1][1] * dy + matrix[1][2] * dz + py,
                        matrix[2][0] * dx + matrix[2][1] * dy + matrix[2][2] * dz + pz))
        return out

    def antechamber_input(self, resname: str) -> tuple[str, str]:
        """The file antechamber reads, and its format: MOL2 with the bonds of the file, PDB when the file gave none."""
        if not self.bonds:
            return pdb_records(self.atoms, resname, 1) + "END\n", "pdb"
        lines = ["@<TRIPOS>MOLECULE", resname, f"{len(self.atoms):>5} {len(self.bonds):>5}     1     0     0", "SMALL", "NO_CHARGES", "", "@<TRIPOS>ATOM"]
        lines += [f"{i:>7} {name:<6} {x:>10.4f} {y:>10.4f} {z:>10.4f} {element:<4} 1 {resname} 0.0000"
                  for i, (name, element, x, y, z) in enumerate(self.atoms, 1)]
        lines.append("@<TRIPOS>BOND")
        lines += [f"{i:>6} {a:>5} {b:>5} {kind}" for i, (a, b, kind) in enumerate(self.bonds, 1)]
        return "\n".join(lines) + "\n", "mol2"

    def view(self) -> str:
        """PDB records of the molecule as the file has it: what the editor draws."""
        return pdb_records(self.atoms, "LIG", 1) + "END\n"


def pdb_records(atoms: list[tuple[str, str, float, float, float]], resname: str, number: int, serial: int = 0, chain: str = " ") -> str:
    lines = []
    for name, element, x, y, z in atoms:
        serial += 1
        field = name if len(name) == 4 else f" {name:<3}"
        if len(element) == 2:                      # a two-letter element starts in the first column of the name
            field = f"{name:<4}"
        lines.append(f"HETATM{serial % 100000:>5} {field} {resname:>3} {chain}{number % 10000:>4}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00          {element:>2}")
    return "\n".join(lines) + "\nTER\n"


def kind_of(text: str) -> str:
    """What a file given to a scene holds: "protein" or "ligand"."""
    if "@<TRIPOS>ATOM" in text or re.search(r"(?m)^.{33} ?V[23]000\s*$", text) or "M  END" in text:
        return "ligand"
    residues = {line[17:20].strip().upper() for line in text.splitlines() if line[:6].strip() in ("ATOM", "HETATM")}
    return "protein" if residues & AMINO_ACIDS or not residues else "ligand"


def _element(symbol: str, what: str) -> str:
    symbol = symbol.strip()
    element = symbol[:1].upper() + symbol[1:].lower()
    if element == "D":
        element = "H"
    if element not in ELEMENTS:
        raise RecipeError(f"{what}: the element {symbol or '?'} is not one GAFF2 describes ({', '.join(ELEMENTS)})")
    return element


def _sdf(text: str) -> tuple[list[tuple[str, float, float, float]], list[tuple[int, int, str]], int, str]:
    lines = text.splitlines()
    if any(line.rstrip().endswith("V3000") for line in lines[:6]):
        raise RecipeError("This SDF file is in the V3000 format: save it as V2000, or as MOL2")
    try:
        counts = lines[3]
        natoms, nbonds = int(counts[0:3]), int(counts[3:6])
        atoms, charges = [], []
        for line in lines[4:4 + natoms]:
            atoms.append((_element(line[31:34], "This SDF file"), float(line[0:10]), float(line[10:20]), float(line[20:30])))
            charges.append(SDF_CHARGES.get(int(line[36:39] or 0), 0))
        bonds = []
        for line in lines[4 + natoms:4 + natoms + nbonds]:
            a, b, order = int(line[0:3]), int(line[3:6]), line[6:9].strip()
            if not (1 <= a <= natoms and 1 <= b <= natoms and a != b) or order not in ("1", "2", "3", "4"):
                raise ValueError(line)
            bonds.append((a, b, MOL2_BONDS[order]))
    except RecipeError:
        raise
    except (IndexError, ValueError):
        raise RecipeError("This SDF file cannot be read: its counts, atoms or bonds are not where the V2000 format puts them") from None
    replaced = False
    for line in lines[4 + natoms + nbonds:]:
        if line.startswith("M  END") or line.startswith("$$$$"):
            break
        if line.startswith("M  CHG"):          # these lines, when there are some, replace the charges of the atom block
            if not replaced:
                charges, replaced = [0] * natoms, True
            fields = line.split()[3:]
            try:
                for atom, charge in zip(fields[0::2], fields[1::2]):
                    charges[int(atom) - 1] = int(charge)
            except (ValueError, IndexError):
                raise RecipeError("This SDF file cannot be read: a line of charges (M  CHG) is not as the format has it") from None
    return atoms, bonds, sum(charges), lines[0].strip()


def _mol2(text: str) -> tuple[list[tuple[str, float, float, float]], list[tuple[int, int, str]], int | None, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("@<TRIPOS>"):
            current = line[9:].strip().upper()
            if current in sections and current in ("ATOM", "BOND"):
                break                               # a second molecule: only the first one is read
            sections.setdefault(current, [])
        elif current and line.strip() and not line.startswith("#"):
            sections[current].append(line)
    try:
        atoms, numbers, partial = [], {}, 0.0
        for line in sections["ATOM"]:
            fields = line.split()
            kind = fields[5].split(".")[0]
            symbol = kind if kind[:1].upper() + kind[1:].lower() in ELEMENTS else re.sub(r"[^A-Za-z]", "", fields[1])[:2]
            if symbol[:1].upper() + symbol[1:].lower() not in ELEMENTS:       # an atom name as CA or HB2: its first letter
                symbol = symbol[:1]
            numbers[fields[0]] = len(atoms) + 1
            atoms.append((_element(symbol, "This MOL2 file"), float(fields[2]), float(fields[3]), float(fields[4])))
            partial += float(fields[8]) if len(fields) > 8 else 0.0
        bonds = [(numbers[f[1]], numbers[f[2]], MOL2_BONDS[f[3].lower()]) for f in (line.split() for line in sections.get("BOND", []))]
    except RecipeError:
        raise
    except (KeyError, IndexError, ValueError):
        raise RecipeError("This MOL2 file cannot be read: its atoms or bonds are not as the format has them") from None
    charged = any(len(line.split()) > 8 and abs(float(line.split()[8])) > 1e-4 for line in sections["ATOM"])
    title = (sections.get("MOLECULE") or [""])[0].strip()
    return atoms, bonds, round(partial) if charged else None, title


def _pdb(text: str) -> tuple[list[tuple[str, float, float, float]], list[tuple[int, int, str]], int | None, str]:
    atoms = []
    first = None
    for line in text.splitlines():
        if line[:6].strip() == "ENDMDL":
            break
        if line[:6].strip() not in ("ATOM", "HETATM") or len(line) < 54:
            continue
        key = (line[17:20], line[21], line[22:27])
        first = first or key
        if key != first or line[16] not in (" ", "A"):
            continue                                # one residue, one conformation
        symbol = line[76:78].strip() if len(line) >= 78 and line[76:78].strip() else re.sub(r"[^A-Za-z]", "", line[12:16])[:1]
        try:
            atoms.append((_element(symbol, "This PDB file"), float(line[30:38]), float(line[38:46]), float(line[46:54])))
        except RecipeError:
            raise
        except ValueError:
            raise RecipeError("This file is not a PDB file: coordinates are not where the format puts them") from None
    return atoms, [], None, (first[0].strip() if first else "")


def read_ligand(text: str) -> Ligand:
    """A small molecule from the text of its file, with a report of what it holds."""
    if "@<TRIPOS>ATOM" in text:
        atoms, bonds, charge, title = _mol2(text)
        kind = "mol2"
    elif "V2000" in text or "V3000" in text or "M  END" in text:
        atoms, bonds, charge, title = _sdf(text)
        kind = "sdf"
    else:
        atoms, bonds, charge, title = _pdb(text)
        kind = "pdb"
    if not atoms:
        raise RecipeError(f"No atom in this file: {HOW}")
    if len(atoms) > MAX_LIGAND_ATOMS:
        raise RecipeError(f"This molecule has {len(atoms)} atoms: more than the {MAX_LIGAND_ATOMS} a small molecule may have here "
                          "(its charges are computed by quantum chemistry, which takes hours beyond)")
    heavy = [a for a in atoms if a[0] != "H"]
    if not heavy:
        raise RecipeError("This molecule is made of hydrogens only")
    hydrogens = len(atoms) - len(heavy)
    carbons = sum(1 for a in atoms if a[0] == "C")
    if hydrogens == 0 and (carbons or len(heavy) > 1):
        raise RecipeError(f"This molecule has no hydrogens: {HOW}")
    counts: dict[str, int] = {}
    named = []
    for element, x, y, z in atoms:
        counts[element] = counts.get(element, 0) + 1
        named.append((f"{element}{counts[element]}", element, x, y, z))
    if any(len(name) > 4 for name, *_ in named):
        raise RecipeError("This molecule has too many atoms of one element for the names a PDB file can hold")
    points = [(x, y, z) for _, _, x, y, z in named]
    center = [sum(p[i] for p in points) / len(points) for i in range(3)]
    order = ["C", "H"] + sorted(e for e in counts if e not in ("C", "H"))
    report = {"kind": "ligand", "format": kind, "title": title[:60], "atoms": len(named), "heavy_atoms": len(heavy),
              "formula": " ".join(f"{e}{counts[e] if counts[e] > 1 else ''}" for e in order if e in counts),
              "mass": round(sum(ELEMENTS[e] * n for e, n in counts.items()), 1), "charge": charge, "bonds": len(bonds),
              "center_nm": [round(c / 10, 4) for c in center], "radius_nm": round(max(math.dist(p, center) for p in points) / 10, 3),
              "size_nm": [round((max(p[i] for p in points) - min(p[i] for p in points)) / 10, 2) for i in range(3)]}
    return Ligand(named, bonds, report)
