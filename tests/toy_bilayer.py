"""A toy coarse-grained bilayer in water, for the tests with a real GROMACS: no force-field file to download.

Three-bead lipids (one head H, two tails T) and water beads W, with Lennard-Jones levels in the spirit of Martini 2.
It is not a published force field and says nothing about lipids: it only makes GROMACS go through what a membrane
simulation uses (an index file with Membrane / Solvent groups, two thermostat groups, semi-isotropic pressure
coupling, a chain of steps continued from checkpoints).

    python tests/toy_bilayer.py FOLDER [production steps]
"""
from __future__ import annotations

import sys
from pathlib import Path

BOX = (4.0, 4.0, 6.0)
GRID = 6            # lipids per side of a leaflet (about 0.44 nm2 each: the box keeps its size)
WATER_GRID = 8      # water beads per side of a layer
TOPOLOGY = """\
; Toy coarse-grained bilayer for the tests of nanoflipper: not a published force field.
[ defaults ]
; nbfunc comb-rule gen-pairs fudgeLJ fudgeQQ
1 2 no 1.0 1.0

[ atomtypes ]
; name mass charge ptype sigma(nm) epsilon(kJ/mol)
H 72.0 0.0 A 0.47 5.0
T 72.0 0.0 A 0.47 3.5
W 72.0 0.0 A 0.47 5.0

[ nonbond_params ]
; i j func sigma epsilon
H T 1 0.47 2.0
H W 1 0.47 5.0
T W 1 0.47 2.0

[ moleculetype ]
LIP 1

[ atoms ]
1 H 1 LIP PO4 1 0.0
2 T 1 LIP T1 2 0.0
3 T 1 LIP T2 3 0.0

[ bonds ]
1 2 1 0.47 1250
2 3 1 0.47 1250

[ angles ]
1 2 3 2 180.0 25.0

[ moleculetype ]
W 1

[ atoms ]
1 W 1 W W 1 0.0

[ system ]
Toy bilayer in water

[ molecules ]
LIP {lipids}
W {waters}
"""
COMMON = """\
cutoff-scheme = Verlet
coulombtype = reaction-field
rcoulomb = 1.1
epsilon_r = 15
vdwtype = cut-off
vdw-modifier = potential-shift
rvdw = 1.1
pbc = xyz
"""
THERMOSTAT = """\
tcoupl = v-rescale
tc-grps = Membrane Solvent
tau_t = 1.0 1.0
ref_t = 310 310
nstxout-compressed = 1000
nstenergy = 1000
nstlog = 1000
"""


def write(folder: Path, production_steps: int = 5000) -> Path:
    """Write conf.gro, topol.top, index.ndx and three steps (minimization, NVT, NPT) in ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    centre = BOX[2] / 2
    atoms: list[tuple[int, str, str, float, float, float]] = []
    residue = 0
    for sign in (1, -1):  # upper then lower leaflet: tails towards the centre, head towards the water
        for i in range(GRID):
            for j in range(GRID):
                residue += 1
                x, y = (i + 0.5) * BOX[0] / GRID, (j + 0.5) * BOX[1] / GRID
                for name, distance in (("PO4", 1.15), ("T1", 0.70), ("T2", 0.25)):  # the head is named as a phosphate bead
                    atoms.append((residue, "LIP", name, x, y, centre + sign * distance))
    lipids = residue
    for z in (0.25, 0.75, 1.25, BOX[2] - 1.25, BOX[2] - 0.75, BOX[2] - 0.25):
        for i in range(WATER_GRID):
            for j in range(WATER_GRID):
                residue += 1
                atoms.append((residue, "W", "W", (i + 0.5) * BOX[0] / WATER_GRID, (j + 0.5) * BOX[1] / WATER_GRID, z))
    lines = ["Toy bilayer in water", f"{len(atoms):5d}"]
    for number, (res, resname, name, x, y, z) in enumerate(atoms, 1):
        lines.append(f"{res % 100000:5d}{resname:<5}{name:>5}{number % 100000:5d}{x:8.3f}{y:8.3f}{z:8.3f}")
    lines.append(f"{BOX[0]:10.5f}{BOX[1]:10.5f}{BOX[2]:10.5f}")
    (folder / "conf.gro").write_text("\n".join(lines) + "\n")
    (folder / "topol.top").write_text(TOPOLOGY.format(lipids=lipids, waters=residue - lipids))

    def group(name: str, numbers: list[int]) -> str:
        rows = [" ".join(str(n) for n in numbers[k:k + 15]) for k in range(0, len(numbers), 15)]
        return f"[ {name} ]\n" + "\n".join(rows) + "\n"

    everything = list(range(1, len(atoms) + 1))
    (folder / "index.ndx").write_text(group("System", everything) + group("Membrane", everything[:lipids * 3])
                                      + group("Solvent", everything[lipids * 3:]))
    (folder / "step1_em.mdp").write_text("integrator = steep\nnsteps = 500\nemtol = 100\n" + COMMON)
    (folder / "step2_nvt.mdp").write_text("integrator = md\ndt = 0.02\nnsteps = 1000\ngen_vel = yes\ngen_temp = 310\n"
                                          "gen_seed = 2026\n" + THERMOSTAT + COMMON)
    (folder / "step3_npt.mdp").write_text(
        f"integrator = md\ndt = 0.02\nnsteps = {production_steps}\ncontinuation = yes\ngen_vel = no\n"
        "pcoupl = c-rescale\npcoupltype = semiisotropic\ntau_p = 12.0\ncompressibility = 3e-4 3e-4\nref_p = 1.0 1.0\n"
        + THERMOSTAT + COMMON)
    return folder


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(write(Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 5000))
