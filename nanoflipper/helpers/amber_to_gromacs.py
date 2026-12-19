"""Turns an Amber system (prmtop + inpcrd, as tleap writes them) into GROMACS inputs: system.gro, topol.top and
index.ndx, in the current folder.

Run by the build job with the Python of AmberTools (it needs ParmEd, which AmberTools ships):

    python amber_to_gromacs.py system.prmtop system.inpcrd [number of disulfide bridges expected] [L01,L02]

The last argument names the residues of the small molecules of the scene (their parameters come from antechamber).

In topol.top, the restraints that the equilibration lets go step by step are added to the molecules, all under
-DPOSRES: the backbone of each protein (force constant POSRES_FC_BB), its other heavy atoms (POSRES_FC_SC), and for
each lipid a restraint along z on its phosphorus, or on its oxygen for cholesterol (POSRES_FC_LIPID), which keeps
the bilayer flat while water and lipids settle. A small molecule is held like a side chain (POSRES_FC_SC): it keeps
its place in its protein while the rest settles. The .mdp files give the constants: define = -DPOSRES
-DPOSRES_FC_BB=4000.0 …

index.ndx holds the groups the protocol couples to the thermostat: Protein (with the small molecules), Membrane,
Solvent (those that exist).
"""
import re
import sys

AMINO_ACIDS = {"ALA", "ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "GLY", "HIS", "ILE", "LEU", "LYS", "MET", "PHE", "PRO", "SER", "THR",
               "TRP", "TYR", "VAL", "HID", "HIE", "HIP", "CYX", "CYM", "ASH", "GLH", "LYN", "ACE", "NME", "NHE"}
BACKBONE = {"N", "CA", "C", "O"}
LIPID_ANCHORS = {"P31", "O1"}   # the phosphorus of the Lipid21 head groups, the hydroxyl oxygen of cholesterol
WATER_AND_IONS = {"WAT", "HOH", "Na+", "K+", "Cl-", "Mg2+", "Ca2+", "MG", "CA", "NA", "CL", "K"}
DEFAULTS = """; Restraints of the equilibration: switched on by -DPOSRES, their force constants given by the .mdp files
#ifndef POSRES_FC_BB
#define POSRES_FC_BB 1000.0
#endif
#ifndef POSRES_FC_SC
#define POSRES_FC_SC 1000.0
#endif
#ifndef POSRES_FC_LIPID
#define POSRES_FC_LIPID 1000.0
#endif

"""


def restraints(top, ligands=()):
    """The topology with the restraints added to its molecule types, and how many atoms each kind holds."""
    parts = re.split(r"(?m)^(?=\[ *moleculetype *\])", top)
    counts = {"backbone": 0, "side chains": 0, "lipids": 0, "small molecules": 0}
    solute = AMINO_ACIDS | set(ligands)
    out = [parts[0], DEFAULTS]
    for block in parts[1:]:
        tail = ""
        cut = re.search(r"(?m)^\[ *system *\]", block)
        if cut:  # the last molecule type is followed by the description of the system
            block, tail = block[:cut.start()], block[cut.start():]
        atoms = re.search(r"(?ms)^\[ *atoms *\]\n(.*?)(?=^\[|\Z)", block)
        rows = [line.split(";")[0].split() for line in (atoms.group(1) if atoms else "").splitlines()]
        rows = [row for row in rows if len(row) >= 8 and row[0].isdigit()]   # nr type resnr residue atom cgnr charge mass
        residues = {row[3] for row in rows}
        lines = []
        if residues and residues <= solute:
            for row in rows:
                if float(row[7]) <= 1.5:   # hydrogens are free
                    continue
                kind = "BB" if row[4] in BACKBONE and row[3] in AMINO_ACIDS else "SC"
                counts["small molecules" if row[3] in ligands else "backbone" if kind == "BB" else "side chains"] += 1
                lines.append(f"{row[0]:>6} 1 POSRES_FC_{kind} POSRES_FC_{kind} POSRES_FC_{kind}\n")
        elif residues and not residues & WATER_AND_IONS:
            for row in rows:
                if row[4] in LIPID_ANCHORS:
                    counts["lipids"] += 1
                    lines.append(f"{row[0]:>6} 1 0.0 0.0 POSRES_FC_LIPID\n")
        extra = "#ifdef POSRES\n[ position_restraints ]\n; atom type fx fy fz\n" + "".join(lines) + "#endif\n\n" if lines else ""
        out.append(block.rstrip("\n") + "\n\n" + extra + tail)
    return "".join(out), counts


def exact_charges(top, tolerance=1e-3):
    """The topology with the total charge of each molecule type brought to a whole number, and what was changed.

    The charges of an AMBER topology come back from its file with rounding in their last digits: each lipid is a
    whole charge to within a millionth of an electron, and a few hundred lipids add up to more than the 0.0001 e
    beyond which grompp refuses a system as charged under PME. The remainder of each molecule type, as its charges
    are written, is taken from its atom of largest charge: a change of about a millionth of an electron on one atom.
    A molecule type whose total is farther than ``tolerance`` from a whole number is left as it is: that is not
    rounding, and grompp says so."""
    from decimal import Decimal

    parts = re.split(r"(?m)^(?=\[ *moleculetype *\])", top)
    changed = []
    for index, block in enumerate(parts):
        if index == 0:
            continue
        atoms = re.search(r"(?ms)^\[ *atoms *\]\n(.*?)(?=^\[|\Z)", block)
        if not atoms:
            continue
        lines = atoms.group(1).split("\n")
        rows = []       # (line number, the text before the charge, the charge, the text after it)
        for number, line in enumerate(lines):
            found = re.match(r"(\s*\d+\s+\S+\s+\d+\s+\S+\s+\S+\s+\d+\s+)([-+]?\d+\.\d+)(\s.*|$)", line)
            if found:
                rows.append((number, found.group(1), Decimal(found.group(2)), found.group(3)))
        if not rows:
            continue
        total = sum(row[2] for row in rows)
        remainder = total - total.to_integral_value()
        if remainder == 0 or abs(remainder) > Decimal(str(tolerance)):
            continue
        number, before, charge, after = max(rows, key=lambda row: abs(row[2]))
        digits = max(8, -charge.as_tuple().exponent)
        lines[number] = f"{before}{charge - remainder:.{digits}f}{after}"
        name = re.search(r"(?m)^\[ *moleculetype *\]\n(?:;.*\n)*\s*(\S+)", block)
        changed.append((name.group(1) if name else "?", float(remainder)))
        parts[index] = block[:atoms.start(1)] + "\n".join(lines) + block[atoms.end(1):]
    return "".join(parts), changed


def groups(residue_names, ligands=()):
    """Index groups from the residue name of each atom, in order: the whole system, then the groups that exist."""
    found = {"System": list(range(1, len(residue_names) + 1)), "Protein": [], "Membrane": [], "Solvent": []}
    solute = AMINO_ACIDS | set(ligands)
    for number, name in enumerate(residue_names, 1):
        found["Protein" if name in solute else "Solvent" if name in WATER_AND_IONS else "Membrane"].append(number)
    return {name: numbers for name, numbers in found.items() if numbers}


def index_text(found):
    out = []
    for name, numbers in found.items():
        out.append(f"[ {name} ]\n")
        out.extend(" ".join(str(n) for n in numbers[i:i + 15]) + "\n" for i in range(0, len(numbers), 15))
    return "".join(out)


def main():
    import parmed

    args = sys.argv[1:]
    heavy = None
    if "--hydrogen-mass" in args:      # for a time step of 4 fs: each hydrogen made heavier, by what its neighbour gives up
        at = args.index("--hydrogen-mass")
        heavy = float(args[at + 1])
        del args[at:at + 2]
    prmtop, inpcrd = args[:2]
    expected_bridges = int(args[2]) if len(args) > 2 else None
    ligands = tuple(name for name in (args[3].split(",") if len(args) > 3 else []) if name)
    system = parmed.load_file(prmtop, inpcrd)
    if heavy:
        from parmed.tools import HMassRepartition

        before = sum(atom.mass for atom in system.atoms)
        HMassRepartition(system, heavy).execute()      # water is left as it is: it is rigid
        if abs(sum(atom.mass for atom in system.atoms) - before) > 1e-3 * before:
            sys.exit("Repartitioning the masses of the hydrogens changed the mass of the system: the topology is not kept")
    bridges = sum(1 for bond in system.bonds if bond.atom1.name == "SG" and bond.atom2.name == "SG")
    if expected_bridges is not None and bridges != expected_bridges:
        sys.exit(f"The topology holds {bridges} disulfide bridge(s) where the scene has {expected_bridges}: "
                 "tleap did not bond the cysteines as expected (see work/leap.log)")
    charge = sum(atom.charge for atom in system.atoms)
    system.save("system.gro", overwrite=True)
    system.save("topol.raw.top", overwrite=True)
    with open("topol.raw.top") as source:
        top, counts = restraints(source.read(), ligands)
    top, rounded = exact_charges(top)
    with open("topol.top", "w") as target:
        target.write(top)
    found = groups([atom.residue.name for atom in system.atoms], ligands)
    with open("index.ndx", "w") as target:
        target.write(index_text(found))
    box = ", ".join(f"{length / 10:.2f}" for length in system.box[:3]) if system.box is not None else "none"
    print(f"{len(system.atoms)} atoms, {len(system.residues)} residues, box {box} nm, net charge {charge:+.3f}")
    if rounded:
        print(f"charges: the total of {len(rounded)} molecule type(s) was off a whole number by the rounding of the AMBER file "
              f"(at most {max(abs(off) for _, off in rounded):.1e} e each): the remainder was taken from one atom of each")
    print("groups: " + ", ".join(f"{name} {len(numbers)}" for name, numbers in found.items()))
    print(f"disulfide bridges: {bridges}; restraints under -DPOSRES: {counts['backbone']} backbone atoms, "
          f"{counts['side chains']} side-chain atoms, {counts['small molecules']} atoms of small molecules, {counts['lipids']} kind(s) of lipid")
    if heavy:
        light = min(atom.mass for atom in system.atoms if atom.element != 1)
        print(f"hydrogen masses repartitioned: {heavy:g} Da for the hydrogens of the molecules (water unchanged), "
              f"the lightest other atom weighs {light:.2f} Da; the total mass is the same")
    if abs(charge) > 0.01:
        print("WARNING: the system is not neutral: grompp will say so")


if __name__ == "__main__":
    main()
