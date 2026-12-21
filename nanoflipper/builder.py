"""Builders: from a recipe to a system ready to simulate.

A recipe is a small declarative description (which builder, which force field, how much water and salt, which
lipids…). A builder checks it, writes the protocol (.mdp files) and the bash functions of the build, one per stage.
The build itself is a job like any other: it runs on a lane, with the tools of the lab registry, and leaves a folder
``system/`` of GROMACS inputs from which a simulation is created.

Nothing typed by a person or an AI agent reaches the shell as such: every value of a recipe is checked against a
list of choices, a number range or a strict pattern before it is written in a script.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nanoflipper import ligands as ligandmod
from nanoflipper import lipids as lipidmod
from nanoflipper import membranes
from nanoflipper import structures
from nanoflipper.structures import RecipeError, clean_pdb

MAX_STRUCTURE_BYTES = 30 * 1024**2
WATER_RESIDUES = frozenset({"HOH", "WAT", "SOL", "TIP3", "H2O", "DOD"})
FORCE_FIELDS = ("amber99sb-ildn", "amber14sb", "amber19sb", "charmm27", "oplsaa")
WATER_MODELS = {"tip3p": "spc216.gro", "spce": "spc216.gro", "spc": "spc216.gro", "tip4p": "tip4p.gro", "opc": "tip4p.gro"}
BOX_TYPES = ("dodecahedron", "cubic", "octahedron")
# Common Martini 3 phospholipids (the names of martini_v3.0.0_phospholipids_v1.itp); the list of the file is used
# when the server can read it.
MARTINI_LIPIDS = ("POPC", "DOPC", "DPPC", "DLPC", "DIPC", "PAPC", "POPE", "DOPE", "DPPE", "POPS", "DOPS", "DPPS",
                  "POPG", "DOPG", "DPPG", "POPA", "DOPA")
MARTINI_FILES = ("martini_v3.0.0.itp", "martini_v3.0.0_phospholipids_v1.itp", "martini_v3.0.0_solvents_v1.itp",
                 "martini_v3.0.0_ions_v1.itp")
LIPID_RE = re.compile(r"[A-Z][A-Z0-9]{1,7}")
AMBER_FORCE_FIELDS = ("ff14SB", "ff19SB")
AMBER_WATERS = {"tip3p": "TIP3PBOX", "opc": "OPCBOX", "opc3": "OPC3BOX"}
WATER_SITES = {"tip3p": 3, "opc": 4, "opc3": 3}
THERMOSTATS = ("v-rescale", "nose-hoover")
BAROSTATS = ("c-rescale", "parrinello-rahman")
CUTOFFS = ("0.9", "1.0", "1.2")       # nm, of the direct-space interactions
PACKING = {"fast": (10, 30), "standard": (20, 100), "thorough": (50, 200)}   # loops of PACKMOL for each kind of molecule, then for all together
AMBER_CATIONS = ("Na+", "K+")
LEAFLET_NM = 2.3            # half the thickness packmol-memgen gives a bilayer
TLEAP_SHRINK = 0.92         # a box of water from tleap shrinks by this much along each axis in the first picoseconds
HYDROGEN_NM = 0.12          # how much farther the hydrogens of a protein reach than its other atoms
TLEAP_PAD = 0.7             # nm: what tleap adds to the box besides twice its buffer (hydrogens, radii of the atoms)
PROTEIN_NM3_PER_ATOM = 0.017  # volume of a protein, per atom other than hydrogen
MAX_OBJECTS = 60
MARTINI_TIME_STEPS = ("20", "10")    # fs, of the production of a Martini system
# what the recipe decides in the line of martinize2: the elastic network and the chain ends
MARTINIZE_ELASTIC_RE = re.compile(r"\s-(?:elastic|nt)(?=\s)|\s-(?:ef|el|eu)\s+\S+(?=\s)")
MAX_LIPIDS = 12       # kinds of lipid in one leaflet


@dataclass
class BuilderSettings:
    """The [builder] section of the configuration: where the tools and the Martini parameters are."""
    force_fields: list[str] = field(default_factory=lambda: list(FORCE_FIELDS))
    martini_dir: str = ""           # folder of the Martini 3 .itp files, on the storage the machines share
    registry: list[str] = field(default_factory=list)   # tools asked to the lab registry for a build, besides the lane's
    setup: str = ""                 # shell lines run before the commands of a build
    insane: str = "insane"
    martinize2: str = "martinize2"
    martinize2_options: str = "-ff martini3001 -p backbone -elastic -ef 700 -el 0.5 -eu 0.9 -cys auto -dssp -ignh"
    # AmberTools, for the all-atom scenes
    ambertools: bool = False        # the machines of the builds have AmberTools (packmol-memgen, tleap, ParmEd)
    amber_registry: list[str] = field(default_factory=list)   # tools asked to the lab registry for these builds
    amber_setup: str = ""           # shell lines run before their commands
    packmol_memgen: str = "packmol-memgen"
    packmol: str = "packmol"        # the program packmol-memgen runs: it looks for it in $AMBERHOME/bin only, so it is given
    packmol_memgen_options: str = ""
    tleap: str = "tleap"
    antechamber: str = "antechamber"
    parmchk2: str = "parmchk2"
    amber_python: str = "python3"   # a Python that has ParmEd: the one of AmberTools
    amber_lipids: list[str] = field(default_factory=list)   # the lipids a scene may hold; empty: all those of the table (nanoflipper.lipids)
    amber_lipid_ext: bool = True    # also the four sterols of Lipid_ext (beta parameters that come with PACKMOL-Memgen)
    fetch: bool = True              # the server may download structures from the PDB and from OPM



def built_summary(run_dir: Path) -> dict[str, Any] | None:
    """Number of particles and box of the system a build wrote, read from the two ends of system/system.gro."""
    path = run_dir / "system" / "system.gro"
    try:
        with open(path, "rb") as fh:
            head = fh.read(200).decode(errors="replace").splitlines()
            fh.seek(max(0, path.stat().st_size - 200))
            tail = fh.read().decode(errors="replace").splitlines()
        box = [float(v) for v in tail[-1].split()]
        out = {"particles": int(head[1].split()[0]), "box_nm": [round(v, 3) for v in box[:3]]}
        if len(box) == 9 and any(abs(v) > 1e-6 for v in box[3:]):
            # a box that is not rectangular (a truncated octahedron, a dodecahedron): what counts is how far its images are
            vectors = [(box[0], box[3], box[4]), (box[5], box[1], box[6]), (box[7], box[8], box[2])]
            out.update({"shape": "triclinic", "image_nm": round(min(sum(c * c for c in vector) ** 0.5 for vector in vectors), 3)})
        return out
    except (OSError, ValueError, IndexError):
        return None


def jobscript_remedy() -> str:
    from nanoflipper.jobscript import GMX_REMEDY

    return GMX_REMEDY


AMBER_REMEDY = ("AmberTools must be in the PATH of the build jobs: start nanoflipper in the environment that has it (conda activate…), "
                "or set [builder] amber_setup to the shell lines that make it available, or amber_registry to its name in the lab registry")
MARTINI_REMEDY = ("the Martini tools (pip install insane vermouth) must be in the PATH of the build jobs: start nanoflipper in the "
                  "environment that has them, or set [builder] setup or registry")


# -------------------------------------------------------------------- recipes
# measured on one bilayer (POPC with ergosterol 4:1, 4.5 nm, 15,886 atoms) on a shared 4-core machine: docs/GUIDE.md
PACKING_HELP = ("How many rounds PACKMOL gets to give every molecule its room. It rarely reaches a perfect packing of a "
                "bilayer: it stops at its limit, and the atoms left too close are taken apart by the minimization. More "
                "rounds leave fewer of them and take longer: on a small test bilayer, fast (10 and 30 rounds) left 48 pairs "
                "of atoms under 1 Å in 2.5 min, standard (20 and 100, the setting of PACKMOL-Memgen) 22 in 8 min, thorough "
                "(50 and 200) 3 in 17 min. The page of the build tells what was left. On a crowded bilayer (many kinds of "
                "lipid, much cholesterol) fast can leave atoms on top of each other: the build then stops at its last check "
                "and says so, and standard or thorough is the remedy.")


THERMOSTAT_HELP = ("V-rescale (stochastic velocity rescaling) gives the right distribution of kinetic energy and settles fast: "
                   "the usual choice. Nose-Hoover is deterministic, which some analyses of dynamics prefer; it oscillates when a "
                   "system is far from equilibrium, so the equilibration always uses V-rescale.")
BAROSTAT_HELP = ("C-rescale (stochastic cell rescaling) gives the right fluctuations of the volume and never oscillates: the "
                 "usual choice. Parrinello-Rahman is the older reference for production; it rings when the box is far from its "
                 "equilibrium size, so the equilibration always uses C-rescale.")
TRAJECTORY_HELP = ("How often the production writes the positions: 10 ps suits most analyses. 100 ps keeps the files of a long "
                   "run small; 1 ps is for fast motions and makes files ten times larger.")
SEED_HELP = ("-1 draws new velocities at each run: what replicas need. A number gives the same starting velocities every "
             "time; the trajectories still part afterwards, since the thermostat draws its own random numbers and the "
             "arithmetic of a parallel run is not reproducible to the last digit.")
LABELS = {
    "thermostat": {"v-rescale": "V-rescale", "nose-hoover": "Nose-Hoover"},
    "barostat": {"c-rescale": "C-rescale", "parrinello-rahman": "Parrinello-Rahman"},
    "time_step": {"2": "2 fs", "4": "4 fs (heavy hydrogens)"},
}


def _production_fields(trajectory_ps: float) -> list[dict[str, Any]]:
    """The settings of the production every all-atom builder offers, each with what it is for."""
    return [
        {"name": "thermostat", "label": "Thermostat of the production", "type": "choice", "choices": list(THERMOSTATS),
         "labels": LABELS["thermostat"], "default": "v-rescale", "group": "Protocol", "help": THERMOSTAT_HELP},
        {"name": "barostat", "label": "Barostat of the production", "type": "choice", "choices": list(BAROSTATS),
         "labels": LABELS["barostat"], "default": "c-rescale", "group": "Protocol", "help": BAROSTAT_HELP},
        {"name": "trajectory_ps", "label": "A frame of the trajectory every", "type": "number", "unit": "ps", "default": trajectory_ps,
         "min": 0.1, "max": 10000.0, "group": "Protocol", "help": TRAJECTORY_HELP},
        {"name": "seed", "label": "Seed of the starting velocities", "type": "number", "default": -1, "min": -1, "max": 2147483647,
         "group": "Protocol", "help": SEED_HELP},
    ]


def _frames(trajectory_ps: float, dt: float) -> int:
    """Steps between two frames of the trajectory: a multiple of the hundred steps at which energies are computed."""
    return max(100, round(trajectory_ps / dt / 100) * 100)


PRESET_HELP = ("The membrane of a known organism, or a usual model membrane: its lipids fill the two leaflets, which stay "
               "yours to change. Each comes with the composition that was measured, the article it was read in, and what the "
               "model replaces or leaves out, since the force fields do not hold every lipid of a cell. Left empty: the "
               "leaflets as given.")


def _preset_field(builder: str, allowed: list[str]) -> dict[str, Any]:
    known = [entry["name"] for entry in membranes.for_builder(builder, allowed) if entry["available"]]
    return {"name": "membrane_preset", "label": "Known membrane", "type": "choice", "choices": ["", *known], "default": "",
            "group": "Membrane", "help": PRESET_HELP}


def _with_preset(builder: str, recipe: dict[str, Any], allowed: list[str]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """A recipe that names a known membrane and gives no leaflet takes the lipids of that membrane."""
    name = recipe.get("membrane_preset") or ""
    if not name:
        return recipe, None
    entry = membranes.get(builder, name, allowed) if isinstance(name, str) else None
    if entry is None:
        known = ", ".join(entry["name"] for entry in membranes.for_builder(builder, allowed))
        raise RecipeError(f"membrane_preset: {name!r} is not a known membrane of this builder ({known})")
    if not entry["available"]:
        raise RecipeError(f"membrane_preset {name}: {entry['reason']}")
    if not recipe.get("lipids_upper"):
        recipe = {**recipe, "lipids_upper": membranes.composition(entry["lipids_upper"]),
                  "lipids_lower": membranes.composition(entry["lipids_lower"])}
    return recipe, entry


def _kept_preset(entry: dict[str, Any] | None, clean: dict[str, Any]) -> str:
    """The name of the preset a recipe keeps: none once its leaflets are no longer those of the preset."""
    return entry["name"] if entry and membranes.same(entry, clean["lipids_upper"], clean["lipids_lower"]) else ""


def _told_preset(builder: str, recipe: dict[str, Any], allowed: list[str]) -> str:
    """Shell lines that write in the log of a build where the composition of its membrane comes from."""
    entry = membranes.get(builder, recipe.get("membrane_preset") or "", allowed) if recipe.get("membrane_preset") else None
    return "".join(f"  echo {shlex.quote(line)}\n" for line in membranes.told(entry)) if entry else ""


def _same_number(text: str, number: float) -> bool:
    try:
        return float(text) == float(number)
    except ValueError:
        return False


def _choice(recipe: dict[str, Any], key: str, choices: Any, default: str) -> str:
    value = str(recipe.get(key, default)).strip()
    if value not in choices and isinstance(recipe.get(key), (int, float)) and not isinstance(recipe.get(key), bool):
        # a number where the choices are numbers: 1 or 1.0 for "1.0", as a recipe read back from a build has it
        value = next((choice for choice in choices if _same_number(choice, recipe[key])), value)
    if value not in choices:
        raise RecipeError(f"{key}: {value!r} is not one of {', '.join(choices)}")
    return value


def _whole(recipe: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = recipe.get(key, default)
    if isinstance(value, float) and value == int(value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RecipeError(f"{key} must be a whole number between {low} and {high}")
    return value


def _number(recipe: dict[str, Any], key: str, default: float, low: float, high: float) -> float:
    value = recipe.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise RecipeError(f"{key} must be a number between {low:g} and {high:g}")
    return float(value)


def _boolean(recipe: dict[str, Any], key: str, default: bool) -> bool:
    value = recipe.get(key, default)
    if not isinstance(value, bool):
        raise RecipeError(f"{key} must be true or false")
    return value


def mdp(options: dict[str, Any], title: str, notes: tuple[str, ...] = ()) -> str:
    lines = [f"; {title}", "; written by nanoflipper from the recipe of the build (recipe.json)", *[f"; {note}" for note in notes]]
    lines += [f"{key:<24} = {value}" for key, value in options.items()]
    return "\n".join(lines) + "\n"


def _steps(ps: float, dt: float) -> int:
    return max(1, round(ps / dt))


class Builder:
    name = ""
    title = ""
    description = ""
    structure = "required"     # the structure of a molecule: required, optional or none

    def fields(self, settings: BuilderSettings) -> list[dict[str, Any]]:
        raise NotImplementedError

    def clean(self, recipe: dict[str, Any], settings: BuilderSettings, has_structure: bool) -> dict[str, Any]:
        raise NotImplementedError

    def stages(self, recipe: dict[str, Any]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def protocol(self, recipe: dict[str, Any]) -> dict[str, str]:
        """The files of the protocol, by name: one .mdp per step of the simulation to come."""
        raise NotImplementedError

    def helper_files(self, recipe: dict[str, Any]) -> dict[str, str]:
        """Files the build itself needs, written beside the script."""
        return {}

    def prepare(self, recipe: dict[str, Any], settings: BuilderSettings, given: dict[str, str]) -> tuple[dict[str, Any], dict[str, str], Any]:
        """Checks a recipe against the structures given with it (PDB texts, by name). Returns the clean recipe, the
        files to write in the run folder, and what the molecules are, for the record."""
        text = given.get("structure", "")
        if set(given) - {"structure"}:
            raise RecipeError(f"The builder {self.name} takes one structure, not several")
        if text and self.structure == "none":
            raise RecipeError(f"The builder {self.name} takes no structure")
        cleaned, molecule = clean_pdb(text) if text else ("", None)
        clean = self.clean(recipe, settings, bool(text))
        return clean, {**({"input.pdb": cleaned} if cleaned else {}), **self.helper_files(clean)}, molecule

    def registry(self, settings: BuilderSettings) -> list[str]:
        """Tools asked to the lab registry for a build, besides those of the lane."""
        return list(settings.registry)

    def setup(self, settings: BuilderSettings) -> str:
        """Shell lines run before the commands of a build."""
        return settings.setup

    def script(self, recipe: dict[str, Any], settings: BuilderSettings, gmx: str) -> str:
        """The bash functions stage_<name>, run in the folder work/ of the run folder."""
        raise NotImplementedError

    def tools(self, settings: BuilderSettings, gmx: str, recipe: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
        """The programs a build runs: (command, what it is, what to do when it is missing). For a recipe, those it
        needs; without one, every program the builder may call."""
        return [(gmx, "GROMACS", jobscript_remedy())]

    def unknown_keys(self, recipe: dict[str, Any], settings: BuilderSettings) -> set[str]:
        return set(recipe) - {f["name"] for f in self.fields(settings)}

    def advice(self, recipe: dict[str, Any], settings: BuilderSettings) -> list[dict[str, str]]:
        """What a person should know of a clean recipe before building it: {level: "warning" or "note", text}. A
        warning is a choice that science advises against or that may spoil the build; a note is a consequence to
        keep in mind. Nothing here stops a build."""
        return []

    def preset(self, recipe: dict[str, Any], settings: BuilderSettings) -> dict[str, Any] | None:
        """The known membrane the leaflets of a clean recipe come from, with its sources, if they still are its own."""
        return None

    def describe(self, settings: BuilderSettings) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description, "structure": self.structure,
                "fields": self.fields(settings), "available": self.available(settings)[0], "unavailable_reason": self.available(settings)[1]}

    def available(self, settings: BuilderSettings) -> tuple[bool, str]:
        return True, ""


# ------------------------------------------------------- protein in water
# With heavy hydrogens the carbons of a double bond are lighter, and their bond vibrates with a period of 20 fs: five
# steps of 4 fs, where grompp warns below five. It is the one warning hydrogen mass repartitioning is known to raise
# with unsaturated lipids, and the production of a membrane at 4 fs accepts it (the line "nanoflipper: maxwarn" is
# read by nanoflipper when a simulation is created from these files).
LIPID_WARNING = ("nanoflipper: maxwarn 1",
                 "grompp warns here that a double bond of the lipid tails vibrates fast for a step of 4 fs (a period of 20 fs, once",
                 "its carbons have given mass to their hydrogens). That one warning is expected with heavy hydrogens in a membrane,",
                 "and is accepted for this step alone. For the most careful work on the lipids themselves, build with 2 fs.")
# At 4 fs the constraints of the bonds to hydrogens need more care than the defaults of GROMACS give them: with those,
# the molecules were measured 6 K hotter than at 2 fs (villin in water, the solvent at its temperature) and the
# conserved energy drifted twice as fast; with these, both are as at 2 fs, at the same speed.
ACCURATE_LINCS = {"lincs-order": 6, "lincs-iter": 2}
BOX_SHAPES = ("cube", "octahedron")  # of a scene in water alone
OCTAHEDRON = 0.7698004               # the volume of a truncated octahedron, for a cube whose side is the distance between its images
OCTAHEDRON_SHRINK = 0.965            # what the side of tleap's octahedron comes to once the water has settled (measured)
OCTAHEDRON_PROBE = 12.0              # Å around the molecules in the first box tleap is asked for, to learn its size
TIME_STEPS = ("2", "4")              # fs, of the production
HEAVY_HYDROGEN = 3.024               # Da: three times its mass, what a time step of 4 fs is used with
TIME_STEP_HELP = ("4 fs runs nearly twice the simulated time in a day. The hydrogens of the molecules are then made three times "
                  "heavier, by mass taken from the atom each is bound to (hydrogen mass repartitioning): the slower hydrogens "
                  "allow the longer step. The total mass and the equilibrium properties are the same; motions are slightly "
                  "slowed. Water is not changed, and the equilibration keeps its shorter steps.")


class ProteinInWater(Builder):
    def tools(self, settings: BuilderSettings, gmx: str, recipe: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
        return [(gmx, "GROMACS", jobscript_remedy()),
                *([("awk", "awk", "awk is needed to make the hydrogens heavy for a time step of 4 fs")] if recipe and recipe.get("time_step") == 4 else [])]

    name = "protein_in_water"
    title = "Protein in water"
    description = ("A soluble protein in a box of water with ions, all-atom. Built with GROMACS alone: hydrogens and "
                   "topology (pdb2gmx), box, solvent, ions, then a protocol of minimization, equilibration and production.")
    structure = "required"

    def fields(self, settings: BuilderSettings) -> list[dict[str, Any]]:
        return [
            {"name": "force_field", "label": "Force field", "type": "choice", "choices": list(settings.force_fields),
             "default": settings.force_fields[0], "group": "Model",
             "help": "One of the force fields of the GROMACS of the lab, as pdb2gmx names them: it gives the protein its "
                     "hydrogens and its parameters. A protein only: for ligands or lipids, use the all-atom scene."},
            {"name": "water", "label": "Water model", "type": "choice", "choices": list(WATER_MODELS), "default": "tip3p",
             "labels": {"tip3p": "TIP3P", "spce": "SPC/E", "spc": "SPC", "tip4p": "TIP4P", "opc": "OPC"},
             "group": "Model", "help": "The model the force field was made with is the safe choice (TIP3P for the AMBER and CHARMM "
                                       "families). It must be one the force field provides: pdb2gmx says so otherwise."},
            {"name": "box_type", "label": "Box", "type": "choice", "choices": list(BOX_TYPES), "default": "dodecahedron",
             "labels": {"dodecahedron": "Rhombic dodecahedron", "cubic": "Cube", "octahedron": "Truncated octahedron"},
             "group": "Box and solvent", "help": "A dodecahedron holds about 30 % less water than a cube for the same distance "
                                                 "between the protein and its images: the simulation is that much faster."},
            {"name": "box_distance", "label": "Distance to the box edge", "type": "number", "unit": "nm", "default": 1.2,
             "min": 0.8, "max": 5.0, "group": "Box and solvent",
             "help": "Water between the protein and the edge of the box. Twice this distance separates the protein from its "
                     "periodic image: it must stay above the cut-off (1.0 nm) even when the protein unfolds a little or turns."},
            {"name": "neutralize", "label": "Neutralize the system with ions", "type": "boolean", "default": True, "group": "Ions",
             "help": "Ions that cancel the net charge of the protein. PME electrostatics need a neutral box: leave it on."},
            {"name": "salt", "label": "Salt concentration", "type": "number", "unit": "mol/L", "default": 0.15, "min": 0.0,
             "max": 2.0, "group": "Ions", "help": "Added on top of the neutralizing ions. 0.15 mol/L is physiological saline."},
            {"name": "cation", "label": "Cation", "type": "choice", "choices": ["NA", "K"], "default": "NA", "group": "Ions",
             "labels": {"NA": "Na+ (sodium)", "K": "K+ (potassium)"},
             "help": "The cation of the salt, with chloride. Sodium is the main cation outside cells, potassium inside."},
            {"name": "temperature", "label": "Temperature", "type": "number", "unit": "K", "default": 300.0, "min": 200.0,
             "max": 450.0, "group": "Protocol", "help": "What the thermostat keeps. 300 K is 27 °C, 310.15 K body temperature."},
            {"name": "pressure", "label": "Pressure", "type": "number", "unit": "bar", "default": 1.0, "min": 0.1, "max": 1000.0,
             "group": "Protocol", "help": "What the barostat keeps, the same in every direction. 1 bar is the atmosphere."},
            {"name": "equilibration_ps", "label": "Each equilibration (NVT, then NPT)", "type": "number", "unit": "ps",
             "default": 100.0, "min": 1.0, "max": 100000.0, "group": "Protocol",
             "help": "After the minimization, the water settles around the protein held in place: first at constant volume "
                     "(the temperature), then at constant pressure (the density). 100 ps each is the usual minimum."},
            {"name": "production_ns", "label": "Production", "type": "number", "unit": "ns", "default": 100.0, "min": 0.001,
             "max": 1e6, "group": "Protocol",
             "help": "The length of the last step, without restraints: what is analysed. It can be changed when the simulation "
                     "is created, and extended once it is over."},
            {"name": "time_step", "label": "Time step of the production", "type": "choice", "choices": list(TIME_STEPS), "unit": "fs",
             "labels": LABELS["time_step"], "default": "2", "group": "Protocol", "help": TIME_STEP_HELP},
            *_production_fields(10.0),
        ]

    def clean(self, recipe: dict[str, Any], settings: BuilderSettings, has_structure: bool) -> dict[str, Any]:
        if not has_structure:
            raise RecipeError("This builder needs the structure of the protein (a PDB file)")
        return {"force_field": _choice(recipe, "force_field", settings.force_fields, settings.force_fields[0]),
                "water": _choice(recipe, "water", WATER_MODELS, "tip3p"),
                "box_type": _choice(recipe, "box_type", BOX_TYPES, "dodecahedron"),
                "box_distance": _number(recipe, "box_distance", 1.2, 0.8, 5.0),
                "neutralize": _boolean(recipe, "neutralize", True),
                "salt": _number(recipe, "salt", 0.15, 0.0, 2.0),
                "cation": _choice(recipe, "cation", ("NA", "K"), "NA"),
                "temperature": _number(recipe, "temperature", 300.0, 200.0, 450.0),
                "pressure": _number(recipe, "pressure", 1.0, 0.1, 1000.0),
                "equilibration_ps": _number(recipe, "equilibration_ps", 100.0, 1.0, 100000.0),
                "production_ns": _number(recipe, "production_ns", 100.0, 0.001, 1e6),
                "time_step": int(_choice(recipe, "time_step", TIME_STEPS, "2")),
                "thermostat": _choice(recipe, "thermostat", THERMOSTATS, "v-rescale"),
                "barostat": _choice(recipe, "barostat", BAROSTATS, "c-rescale"),
                "trajectory_ps": _number(recipe, "trajectory_ps", 10.0, 0.1, 10000.0),
                "seed": _whole(recipe, "seed", -1, -1, 2147483647)}

    def stages(self, recipe: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"name": "topology", "title": "Hydrogens and topology (pdb2gmx)"},
                {"name": "box", "title": f"Box: {recipe['box_type']}, {recipe['box_distance']:g} nm around the protein"},
                {"name": "solvate", "title": f"Water ({recipe['water']})"},
                {"name": "ions", "title": "Ions" if recipe["neutralize"] or recipe["salt"] else "No ion asked"},
                {"name": "index", "title": "Index groups"},
                {"name": "check", "title": "Check of the system against its topology (grompp)"}]

    def _common(self, recipe: dict[str, Any]) -> dict[str, Any]:
        charmm = recipe["force_field"].startswith("charmm")
        cutoff = 1.2 if charmm else 1.0
        options: dict[str, Any] = {"cutoff-scheme": "Verlet", "nstlist": 20, "pbc": "xyz", "coulombtype": "PME",
                                   "rcoulomb": cutoff, "vdwtype": "cut-off", "rvdw": cutoff}
        if charmm:
            options.update({"vdw-modifier": "force-switch", "rvdw-switch": 1.0, "DispCorr": "no"})
        else:
            options["DispCorr"] = "EnerPres"
        return options

    def protocol(self, recipe: dict[str, Any]) -> dict[str, str]:
        t, p, dt = f"{recipe['temperature']:g}", f"{recipe['pressure']:g}", 0.002
        heavy = recipe.get("time_step") == 4
        common = self._common(recipe)
        md = {"integrator": "md", "dt": dt, "constraints": "h-bonds", "constraint-algorithm": "lincs",
              "tcoupl": "v-rescale", "tc-grps": "Protein non-Protein", "tau-t": "1.0 1.0", "ref-t": f"{t} {t}",
              "nstcomm": 100, "nstcalcenergy": 100, "nstenergy": 5000, "nstlog": 5000, "nstxout-compressed": 5000}
        barostat = {"pcoupl": "c-rescale", "pcoupltype": "isotropic", "tau-p": 2.0, "ref-p": p, "compressibility": "4.5e-5"}
        equil = _steps(recipe["equilibration_ps"], dt)
        # what the production alone may take: the deterministic thermostat, the older barostat, its own pace of frames
        chosen: dict[str, Any] = {"nstxout-compressed": _frames(recipe.get("trajectory_ps", 10.0), 0.004 if heavy else dt)}
        if recipe.get("thermostat") == "nose-hoover":
            chosen["tcoupl"] = "nose-hoover"
        if recipe.get("barostat") == "parrinello-rahman":
            chosen.update({"pcoupl": "Parrinello-Rahman", "tau-p": 5.0})
        return {
            "step1_minimization.mdp": mdp({"integrator": "steep", "emtol": 1000.0, "emstep": 0.01, "nsteps": 50000,
                                           "nstenergy": 500, "nstlog": 500, **common}, "Energy minimization"),
            "step2_nvt.mdp": mdp({"define": "-DPOSRES", **md, "nsteps": equil, "gen-vel": "yes", "gen-temp": t,
                                  "gen-seed": int(recipe.get("seed", -1)),
                                  "pcoupl": "no", **common}, "Equilibration at constant volume, the protein restrained"),
            "step3_npt.mdp": mdp({"define": "-DPOSRES", **md, "nsteps": equil, "continuation": "yes", "gen-vel": "no",
                                  **barostat, "refcoord-scaling": "com", **common},
                                 "Equilibration at constant pressure, the protein restrained"),
            "step4_production.mdp": mdp(
                {**md, **({"dt": 0.004, **ACCURATE_LINCS, "nstenergy": 2500, "nstlog": 2500} if heavy else {}),
                 "nsteps": _steps(recipe["production_ns"] * 1000, 0.004 if heavy else dt), "continuation": "yes",
                 "gen-vel": "no", **barostat, **chosen, **common},
                "Production" + (f", 4 fs: the hydrogens of the protein weigh {HEAVY_HYDROGEN:g} Da in this topology" if heavy else "")),
        }

    def helper_files(self, recipe: dict[str, Any]) -> dict[str, str]:
        # plain cut-off: grompp is only asked for a run file genion can read, and PME would warn of the net charge
        files = {"ions.mdp": mdp({"integrator": "steep", "nsteps": 0, "coulombtype": "cut-off", "rcoulomb": 1.0, "rvdw": 1.0},
                                 "Only to let genion place the ions")}
        if recipe.get("time_step") == 4:
            files["heavy_hydrogens.awk"] = (_HELPERS / "heavy_hydrogens.awk").read_text()
        return files

    def script(self, recipe: dict[str, Any], settings: BuilderSettings, gmx: str) -> str:
        q = shlex.quote
        ions = ["-pname", recipe["cation"], "-nname", "CL"]
        if recipe["neutralize"]:
            ions.append("-neutral")
        if recipe["salt"] > 0:
            ions += ["-conc", f"{recipe['salt']:g}"]
        fast = recipe.get("time_step") == 4
        # 4 fs: the hydrogens of the protein made heavy in what pdb2gmx wrote (one file, or one per chain), each taking
        # its mass from the atom it is bound to; water is not in these files and stays as its model has it
        heavy = (f"""
  for top in topol.top ./topol_*.itp; do
    if [ -f "$top" ]; then awk -v heavy={HEAVY_HYDROGEN:g} -f ../heavy_hydrogens.awk "$top" "$top" > heavy.tmp; mv heavy.tmp "$top"; fi
  done""" if fast else "")
        # and grompp is asked for the production too: what it has to say of the longer step is said at the build
        check_fast = ("""
  (cd ../system && nf_gmx grompp -f step4_production.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check_production.tpr -po ../work/check_production.mdp)""" if fast else "")
        place_ions = (f"nf_gmx grompp -f ../ions.mdp -c solvated.gro -p topol.top -o ions.tpr\n"
                      f"  echo SOL | nf_gmx genion -s ions.tpr -o system.gro -p topol.top {' '.join(q(a) for a in ions)}"
                      if recipe["neutralize"] or recipe["salt"] > 0 else "cp solvated.gro system.gro")
        return f"""stage_topology() {{
  nf_gmx pdb2gmx -f ../input.pdb -o processed.gro -p topol.top -i posre.itp -ff {q(recipe['force_field'])} -water {q(recipe['water'])} -ignh{heavy}
}}
stage_box() {{
  nf_gmx editconf -f processed.gro -o boxed.gro -c -d {recipe['box_distance']:g} -bt {q(recipe['box_type'])}
}}
stage_solvate() {{
  nf_gmx solvate -cp boxed.gro -cs {q(WATER_MODELS[recipe['water']])} -o solvated.gro -p topol.top
}}
stage_ions() {{
  {place_ions}
}}
stage_index() {{
  echo q | nf_gmx make_ndx -f system.gro -o index.ndx
}}
stage_check() {{
  cp system.gro topol.top index.ndx ../system/
  cp ./*.itp ../system/ 2>/dev/null || true
  (cd ../system && nf_gmx grompp -f step1_minimization.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check.tpr -po ../work/check.mdp -pp ../work/topol.processed.top){check_fast}
}}
"""


# -------------------------------------------------------- Martini membrane
class MartiniMembrane(Builder):
    name = "martini_membrane"
    title = "Martini 3 membrane"
    description = ("A lipid bilayer in water with ions, coarse-grained (Martini 3), with or without a protein in it. "
                   "The protein is coarse-grained by martinize2, the bilayer and the solvent are built by insane; the "
                   "protocol raises the time step from 2 to 20 fs.")
    structure = "optional"

    def tools(self, settings: BuilderSettings, gmx: str, recipe: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
        return [(settings.insane, "insane, which builds the bilayer", MARTINI_REMEDY),
                (settings.martinize2, "martinize2, which coarse-grains the protein", MARTINI_REMEDY),
                (gmx, "GROMACS", jobscript_remedy())]

    def lipids(self, settings: BuilderSettings) -> list[str]:
        """The phospholipids of the Martini file when the server can read it, else the common ones."""
        path = Path(settings.martini_dir) / MARTINI_FILES[1] if settings.martini_dir else None
        try:
            text = path.read_text(errors="replace") if path else ""
        except OSError:
            text = ""
        names = re.findall(r"\[\s*moleculetype\s*\][^\[]*?\n\s*([A-Z][A-Z0-9]{1,7})\s+\d", text)
        return names or list(MARTINI_LIPIDS)

    def available(self, settings: BuilderSettings) -> tuple[bool, str]:
        if not settings.martini_dir:
            return False, "The administrator has not said where the Martini 3 files are ([builder] martini_dir)."
        return True, ""

    def fields(self, settings: BuilderSettings) -> list[dict[str, Any]]:
        lipids = self.lipids(settings)
        return [
            _preset_field(self.name, lipids),
            {"name": "lipids_upper", "label": "Upper leaflet", "type": "lipids", "choices": lipids,
             "default": [{"name": "POPC", "ratio": 1}], "group": "Membrane",
             "help": "The lipids of the leaflet at the top of the box, each with its share (ratios, not percentages)."},
            {"name": "lipids_lower", "label": "Lower leaflet", "type": "lipids", "choices": lipids, "default": [],
             "group": "Membrane", "help": "Left empty: the same as the upper leaflet."},
            {"name": "area_per_lipid", "label": "Area per lipid of the starting grid", "type": "number", "unit": "nm²", "default": 0.6,
             "min": 0.4, "max": 1.0, "group": "Membrane",
             "help": "insane places the lipids on a grid with this area each (its option -a, 0.6 by default). It sets how many "
                     "lipids the box holds; the bilayer then finds its own area while it equilibrates. Lower it for lipids "
                     "that pack tighter, when the box shrinks much at the start."},
            {"name": "box_x", "label": "Box, x", "type": "number", "unit": "nm", "default": 10.0, "min": 4.0, "max": 100.0,
             "group": "Box and solvent", "help": "The width of the bilayer. A protein needs a few nanometres of lipids all around it."},
            {"name": "box_y", "label": "Box, y", "type": "number", "unit": "nm", "default": 10.0, "min": 4.0, "max": 100.0,
             "group": "Box and solvent", "help": "The other side of the bilayer; the box is rectangular."},
            {"name": "box_z", "label": "Box, z (membrane and water)", "type": "number", "unit": "nm", "default": 10.0, "min": 6.0,
             "max": 100.0, "group": "Box and solvent",
             "help": "The bilayer is about 4 nm thick: the rest is water, above and below. A protein that reaches out of the "
                     "membrane must stay more than the cut-off (1.1 nm) away from its image across the water."},
            {"name": "salt", "label": "Salt concentration (NaCl)", "type": "number", "unit": "mol/L", "default": 0.15, "min": 0.0,
             "max": 2.0, "group": "Box and solvent", "help": "The system is neutralized whatever the concentration."},
            {"name": "orient", "label": "Let insane orient the protein in the membrane", "type": "boolean", "default": False,
             "group": "Protein", "help": "Leave it off for a structure already oriented along z (from OPM, for example)."},
            {"name": "protein_shift", "label": "Shift of the protein along z", "type": "number", "unit": "nm", "default": 0.0,
             "min": -10.0, "max": 10.0, "group": "Protein",
             "help": "Moves the protein up or down through the bilayer (the option -dm of insane), when its middle is not "
                     "the middle of its membrane part."},
            {"name": "elastic_network", "label": "Elastic network on the protein", "type": "boolean", "default": True, "group": "Protein",
             "help": "Harmonic bonds between backbone beads that are close in the structure (martinize2 -elastic). Martini does "
                     "not hold the fold of a protein by itself: without them the structure drifts. Turn it off only for "
                     "peptides or disordered chains."},
            {"name": "elastic_force", "label": "Force constant of the elastic bonds", "type": "number", "unit": "kJ/mol/nm²",
             "default": 700.0, "min": 100.0, "max": 5000.0, "group": "Protein",
             "help": "700 is the default of martinize2. Higher holds the structure closer to its starting shape, lower lets "
                     "it breathe more."},
            {"name": "elastic_lower", "label": "Elastic bonds from", "type": "number", "unit": "nm", "default": 0.5, "min": 0.0,
             "max": 0.9, "group": "Protein", "help": "No elastic bond between beads closer than this (martinize2 -el)."},
            {"name": "elastic_upper", "label": "Elastic bonds up to", "type": "number", "unit": "nm", "default": 0.9, "min": 0.5,
             "max": 1.5, "group": "Protein",
             "help": "No elastic bond between beads farther apart than this (martinize2 -eu, 0.9 by default). A longer reach "
                     "ties domains together that should perhaps move."},
            {"name": "neutral_termini", "label": "Neutral chain ends", "type": "boolean", "default": False, "group": "Protein",
             "help": "The ends of each chain are charged by default; this makes them neutral (martinize2 -nt), as for a "
                     "fragment cut out of a longer protein."},
            {"name": "temperature", "label": "Temperature", "type": "number", "unit": "K", "default": 310.0, "min": 250.0,
             "max": 400.0, "group": "Protocol", "help": "What the thermostat keeps. 310 K is body temperature."},
            {"name": "pressure", "label": "Pressure", "type": "number", "unit": "bar", "default": 1.0, "min": 0.1, "max": 1000.0,
             "group": "Protocol",
             "help": "Coupled apart in the plane of the membrane and along its normal (semi-isotropic), so the area per lipid "
                     "is free."},
            {"name": "production_ns", "label": "Production", "type": "number", "unit": "ns", "default": 1000.0, "min": 0.001,
             "max": 1e7, "group": "Protocol",
             "help": "The length of the last step, without restraints. Coarse-grained time is not real time: motions are "
                     "smoother and faster than in an all-atom model."},
            {"name": "time_step", "label": "Time step of the production", "type": "choice", "choices": list(MARTINI_TIME_STEPS),
             "unit": "fs", "labels": {"20": "20 fs", "10": "10 fs"}, "default": "20", "group": "Protocol",
             "help": "20 fs is the usual step of Martini 3. 10 fs is the fallback when a run stops on a constraint (LINCS) "
                     "error, at half the speed."},
            {"name": "trajectory_ps", "label": "A frame of the trajectory every", "type": "number", "unit": "ps", "default": 100.0,
             "min": 1.0, "max": 100000.0, "group": "Protocol",
             "help": "In the production. 100 ps suits most analyses of a coarse-grained run; 1000 ps keeps long runs small."},
            {"name": "seed", "label": "Seed of the starting velocities", "type": "number", "default": -1, "min": -1,
             "max": 2147483647, "group": "Protocol", "help": SEED_HELP},
        ]

    def _leaflet(self, recipe: dict[str, Any], key: str, allowed: list[str], required: bool) -> list[dict[str, Any]]:
        value = recipe.get(key) or []
        if not isinstance(value, list) or len(value) > MAX_LIPIDS:
            raise RecipeError(f"{key} is a list of at most {MAX_LIPIDS} lipids, each with its name and its ratio")
        out, seen = [], set()
        for item in value:
            name = str((item or {}).get("name", "")).strip().upper() if isinstance(item, dict) else ""
            ratio = item.get("ratio", 1) if isinstance(item, dict) else None
            if not LIPID_RE.fullmatch(name) or name not in allowed:
                raise RecipeError(f"{key}: {name or item!r} is not a lipid of the Martini 3 files ({', '.join(allowed[:12])}…)")
            if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1000:
                raise RecipeError(f"{key}: the ratio of {name} must be a positive number")
            if name in seen:
                raise RecipeError(f"{key}: {name} is given twice")
            seen.add(name)
            out.append({"name": name, "ratio": float(ratio)})
        if required and not out:
            raise RecipeError(f"{key}: give at least one lipid")
        return out

    def clean(self, recipe: dict[str, Any], settings: BuilderSettings, has_structure: bool) -> dict[str, Any]:
        ok, reason = self.available(settings)
        if not ok:
            raise RecipeError(reason)
        allowed = self.lipids(settings)
        recipe, preset = _with_preset(self.name, recipe, allowed)
        if recipe.get("lipids_upper") is None:      # the default of the field, as for every other
            recipe = {**recipe, "lipids_upper": [{"name": "POPC", "ratio": 1}]}
        upper = self._leaflet(recipe, "lipids_upper", allowed, True)
        lower = self._leaflet(recipe, "lipids_lower", allowed, False) or upper
        lower_bound, upper_bound = _number(recipe, "elastic_lower", 0.5, 0.0, 0.9), _number(recipe, "elastic_upper", 0.9, 0.5, 1.5)
        if lower_bound >= upper_bound:
            raise RecipeError("elastic_lower must be under elastic_upper: the elastic bonds join beads between the two distances")
        return {"membrane_preset": _kept_preset(preset, {"lipids_upper": upper, "lipids_lower": lower}),
                "lipids_upper": upper, "lipids_lower": lower,
                "area_per_lipid": _number(recipe, "area_per_lipid", 0.6, 0.4, 1.0),
                "elastic_network": _boolean(recipe, "elastic_network", True),
                "elastic_force": _number(recipe, "elastic_force", 700.0, 100.0, 5000.0),
                "elastic_lower": lower_bound, "elastic_upper": upper_bound,
                "neutral_termini": _boolean(recipe, "neutral_termini", False),
                "time_step": int(_choice(recipe, "time_step", MARTINI_TIME_STEPS, "20")),
                "trajectory_ps": _number(recipe, "trajectory_ps", 100.0, 1.0, 100000.0),
                "seed": _whole(recipe, "seed", -1, -1, 2147483647),
                "box_x": _number(recipe, "box_x", 10.0, 4.0, 100.0), "box_y": _number(recipe, "box_y", 10.0, 4.0, 100.0),
                "box_z": _number(recipe, "box_z", 10.0, 6.0, 100.0), "salt": _number(recipe, "salt", 0.15, 0.0, 2.0),
                "orient": _boolean(recipe, "orient", False), "protein_shift": _number(recipe, "protein_shift", 0.0, -10.0, 10.0),
                "temperature": _number(recipe, "temperature", 310.0, 250.0, 400.0),
                "pressure": _number(recipe, "pressure", 1.0, 0.1, 1000.0),
                "production_ns": _number(recipe, "production_ns", 1000.0, 0.001, 1e7), "protein": has_structure}

    def unknown_keys(self, recipe: dict[str, Any], settings: BuilderSettings) -> set[str]:
        return super().unknown_keys(recipe, settings) - {"protein"}

    def preset(self, recipe: dict[str, Any], settings: BuilderSettings) -> dict[str, Any] | None:
        name = recipe.get("membrane_preset")
        return membranes.get(self.name, name, self.lipids(settings)) if name else None

    def advice(self, recipe: dict[str, Any], settings: BuilderSettings) -> list[dict[str, str]]:
        out = []
        entry = self.preset(recipe, settings)
        if entry and entry["approximations"]:
            out.append({"level": "note", "text": f"The membrane is the model \"{entry['title']}\": read what it replaces or "
                                                 "leaves out before drawing conclusions from it."})
        return out

    def stages(self, recipe: dict[str, Any]) -> list[dict[str, Any]]:
        composition = " : ".join(f"{lipid['name']} {lipid['ratio']:g}" for lipid in recipe["lipids_upper"])
        out = [{"name": "protein", "title": "Coarse-grained protein (martinize2)"}] if recipe["protein"] else []
        return out + [{"name": "membrane", "title": f"Bilayer, water and ions (insane): {composition}"},
                      {"name": "topology", "title": "Topology with the Martini 3 files"},
                      {"name": "index", "title": "Index groups: membrane, solvent" + (", protein" if recipe["protein"] else "")},
                      {"name": "check", "title": "Check of the system against its topology (grompp)"}]

    def protocol(self, recipe: dict[str, Any]) -> dict[str, str]:
        t, p = f"{recipe['temperature']:g}", f"{recipe['pressure']:g}"
        groups = ["Protein", "Membrane", "Solvent"] if recipe["protein"] else ["Membrane", "Solvent"]
        n = len(groups)
        common = {"cutoff-scheme": "Verlet", "nstlist": 20, "pbc": "xyz", "coulombtype": "reaction-field", "rcoulomb": 1.1,
                  "epsilon-r": 15, "epsilon-rf": 0, "vdw-type": "cutoff", "vdw-modifier": "Potential-shift-verlet", "rvdw": 1.1}
        restrained = {"define": "-DPOSRES", "refcoord-scaling": "com"} if recipe["protein"] else {}

        def run(dt: float, ps: float, tau_p: float, first: bool = False, free: bool = False) -> dict[str, Any]:
            options: dict[str, Any] = {} if free else dict(restrained)
            options.update({"integrator": "md", "dt": dt, "nsteps": _steps(ps, dt), "tcoupl": "v-rescale",
                            "tc-grps": " ".join(groups), "tau-t": " ".join(["1.0"] * n), "ref-t": " ".join([t] * n),
                            "pcoupl": "c-rescale", "pcoupltype": "semiisotropic", "tau-p": tau_p, "ref-p": f"{p} {p}",
                            "compressibility": "3e-4 3e-4", "nstcomm": 100, "nstcalcenergy": 100,
                            "nstenergy": 5000, "nstlog": 5000, "nstxout-compressed": 5000})
            options.update({"gen-vel": "yes", "gen-temp": t, "gen-seed": int(recipe.get("seed", -1))} if first
                           else {"continuation": "yes", "gen-vel": "no"})
            if free:        # the production writes its frames at the pace asked
                options["nstxout-compressed"] = _frames(recipe.get("trajectory_ps", 100.0), dt)
            return {**options, **common}

        step = recipe.get("time_step", 20) / 1000
        minimization = {"integrator": "steep", "emtol": 100.0, "emstep": 0.01, "nsteps": 10000, "nstenergy": 500, "nstlog": 500, **common}
        if recipe["protein"]:
            minimization = {"define": "-DFLEXIBLE", **minimization}
        return {
            "step1_minimization.mdp": mdp(minimization, "Energy minimization"),
            "step2_equilibration.mdp": mdp(run(0.002, 10, 4.0, first=True), "Equilibration, time step 2 fs"),
            "step3_equilibration.mdp": mdp(run(0.005, 50, 4.0), "Equilibration, time step 5 fs"),
            "step4_equilibration.mdp": mdp(run(0.010, 200, 4.0), "Equilibration, time step 10 fs"),
            "step5_equilibration.mdp": mdp(run(0.020, 1000, 4.0), "Equilibration, time step 20 fs"),
            "step6_production.mdp": mdp(run(step, recipe["production_ns"] * 1000, 12.0, free=True), "Production"),
        }

    def _martinize_options(self, recipe: dict[str, Any], settings: BuilderSettings) -> str:
        """The options of martinize2: those of the administrator, with the elastic network and the chain ends the
        recipe asks for in place of the ones the administrator's line may hold."""
        base = " ".join(MARTINIZE_ELASTIC_RE.sub(" ", f" {settings.martinize2_options} ").split())
        if recipe.get("elastic_network", True):
            base += (f" -elastic -ef {recipe.get('elastic_force', 700.0):g} -el {recipe.get('elastic_lower', 0.5):g} "
                     f"-eu {recipe.get('elastic_upper', 0.9):g}")
        return base + (" -nt" if recipe.get("neutral_termini") else "")

    def script(self, recipe: dict[str, Any], settings: BuilderSettings, gmx: str) -> str:
        q = shlex.quote
        upper = " ".join(f"-u {lipid['name']}:{lipid['ratio']:g}" for lipid in recipe["lipids_upper"])
        lower = " ".join(f"-l {lipid['name']}:{lipid['ratio']:g}" for lipid in recipe["lipids_lower"])
        lipids = sorted({lipid["name"] for lipid in recipe["lipids_upper"] + recipe["lipids_lower"]})
        solute = ""
        if recipe["protein"]:
            solute = f" -f protein_cg.pdb -dm {recipe['protein_shift']:g} " + ("-orient" if recipe["orient"] else "-center")
        names = " ".join(lipids)
        select = f'"System" all; "Membrane" resname {names}; "Solvent" resname W NA CL'
        if recipe["protein"]:
            select += f'; "Protein" not resname {names} W NA CL'
        includes = "".join(f'  printf \'#include "%s"\\n\' {q(name)}\n' for name in MARTINI_FILES)
        copies = " ".join(q(f"{settings.martini_dir.rstrip('/')}/{name}") for name in MARTINI_FILES)
        protein_stage = f"""stage_protein() {{
  {settings.martinize2} -f ../input.pdb -x protein_cg.pdb -o protein.top {self._martinize_options(recipe, settings)}
}}
""" if recipe["protein"] else ""
        protein_includes = "  awk '/^#include/ && !/martini\\.itp/' protein.top\n" if recipe["protein"] else ""
        protein_molecules = "  awk '/^\\[ *molecules *\\]/{p=1; next} p && NF && $1 !~ /^;/' protein.top\n" if recipe["protein"] else ""
        return protein_stage + f"""stage_membrane() {{
{_told_preset(self.name, recipe, self.lipids(settings))}  {settings.insane} -o membrane.gro -p insane.top -pbc rectangular -x {recipe['box_x']:g} -y {recipe['box_y']:g} -z {recipe['box_z']:g} -a {recipe.get('area_per_lipid', 0.6):g} {upper} {lower} -sol W -salt {recipe['salt']:g}{solute}
}}
stage_topology() {{
  # the ions of insane take the names Martini 3 gives them, and the topology includes the Martini 3 files
  sed 's/NA+/NA /g; s/CL-/CL /g' membrane.gro > system.gro
  {{
{includes}{protein_includes}  printf '\\n[ system ]\\nBuilt by nanoflipper\\n\\n[ molecules ]\\n'
{protein_molecules}  awk '/^\\[ *molecules *\\]/{{p=1; next}} p && NF && $1 !~ /^;/ && $1 != "Protein"' insane.top | sed 's/^NA+ /NA  /; s/^CL- /CL  /'
  }} > topol.top
  cp {copies} .
}}
stage_index() {{
  nf_gmx select -s system.gro -on index.ndx -select {q(select)}
}}
stage_check() {{
  cp system.gro topol.top index.ndx ../system/
  cp ./*.itp ../system/
  (cd ../system && nf_gmx grompp -f step1_minimization.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check.tpr -po ../work/check.mdp -pp ../work/topol.processed.top)
}}
"""


# ---------------------------------------------------------- all-atom scene
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
_HELPERS = Path(__file__).parent / "helpers"
# How the restraints are let go, stage after stage (kJ/mol/nm²): backbone, side chains, lipid heads along z.
# The scheme CHARMM-GUI made usual for membranes.
_RELEASE_MEMBRANE = ((4000, 2000, 1000), (2000, 1000, 400), (1000, 500, 400), (500, 200, 200), (200, 50, 40), (50, 0, 0))
_RELEASE_WATER = ((4000, 2000, 0), (1000, 500, 0), (200, 50, 0))


class AllAtomScene(Builder):
    name = "all_atom_scene"
    title = "All-atom scene"
    description = ("Proteins and small molecules placed freely in space, with or without a lipid bilayer, in water with ions, "
                   "all-atom: AMBER ff14SB or ff19SB for the proteins, Lipid21 for the lipids, GAFF2 with AM1-BCC charges for the "
                   "small molecules. Built with AmberTools (antechamber, packmol-memgen, tleap), then converted to GROMACS with a "
                   "protocol that lets the restraints go step by step.")
    structure = "scene"

    def available(self, settings: BuilderSettings) -> tuple[bool, str]:
        if not settings.ambertools:
            return False, "The administrator has not declared AmberTools on the machines ([builder] ambertools = true)."
        return True, ""

    def registry(self, settings: BuilderSettings) -> list[str]:
        return list(dict.fromkeys([*settings.registry, *settings.amber_registry]))

    def tools(self, settings: BuilderSettings, gmx: str, recipe: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
        membrane = recipe is None or recipe.get("membrane")
        small = recipe is None or (recipe.get("scene") or {}).get("ligands")
        out = [(settings.tleap, "tleap, of AmberTools", AMBER_REMEDY)]
        if membrane:
            out.append((settings.packmol_memgen, "packmol-memgen, of AmberTools, which packs the bilayer", AMBER_REMEDY))
            out.append((settings.packmol, "packmol, of AmberTools, which packmol-memgen runs to place the lipids and the water",
                        AMBER_REMEDY + "; or set [builder] packmol to its path"))
        if small:
            out += [(settings.antechamber, "antechamber, of AmberTools, which parameterizes the small molecules", AMBER_REMEDY),
                    (settings.parmchk2, "parmchk2, of AmberTools", AMBER_REMEDY),
                    ("sqm", "sqm, of AmberTools, which computes the charges of the small molecules", AMBER_REMEDY)]
        out += [(settings.amber_python, "the Python of AmberTools", AMBER_REMEDY + "; [builder] amber_python names that Python"),
                (gmx, "GROMACS", jobscript_remedy())]
        return out

    def setup(self, settings: BuilderSettings) -> str:
        return "\n".join(part for part in (settings.setup, settings.amber_setup) if part.strip())

    def fields(self, settings: BuilderSettings) -> list[dict[str, Any]]:
        lipids = lipidmod.amber_allowed(settings)
        return [
            {"name": "objects", "label": "Molecules", "type": "objects", "default": [], "group": "Molecules",
             "help": "Each object places one of the structures given with the recipe: {structure, name, position [x, y, z] in nm, "
                     "rotation [x, y, z, w] (a quaternion) or rotation_deg [about x, then y, then z]}. The position is where the "
                     "middle of the molecule goes; left out, the molecule stays where its file puts it. The bilayer is the plane "
                     "z = 0, its normal along z. A structure is a protein (PDB) or a small molecule with all its hydrogens (SDF, "
                     "MOL2 or PDB). An object may instead be {structure, name, attached_to: the name of another object}: its file "
                     "is in the coordinates of the file of that object, which it follows (a ligand in its protein)."},
            {"name": "ligand_charges", "label": "Net charge of the small molecules", "type": "charges", "default": {}, "group": "Molecules",
             "help": "By the name of their structure, as {\"ligand\": -1}. Left out: the charge the file gives (the formal charges "
                     "of an SDF file), else 0. A wrong charge makes antechamber fail."},
            {"name": "membrane", "label": "A lipid bilayer in the plane z = 0", "type": "boolean", "default": True, "group": "Membrane",
             "help": "A bilayer of lipids across the box, water above and below. Without it the molecules are in water alone."},
            _preset_field(self.name, lipids),
            {"name": "lipids_upper", "label": "Upper leaflet", "type": "lipids", "choices": lipids,
             "default": [{"name": "POPC", "ratio": 1}], "group": "Membrane",
             "help": "The lipids of the leaflet at z > 0, each with its share (ratios, not percentages)."},
            {"name": "lipids_lower", "label": "Lower leaflet", "type": "lipids", "choices": lipids, "default": [],
             "group": "Membrane", "help": "Left empty: the same as the upper leaflet."},
            {"name": "box_margin", "label": "Around the molecules, in x and y", "type": "number", "unit": "nm", "default": 1.5,
             "min": 1.0, "max": 10.0, "group": "Box and solvent",
             "help": "With a bilayer, the width of the ring of lipids around the proteins: the box is square in x and y, wide enough "
                     "for them to turn. In water alone the box is a cube."},
            {"name": "water_thickness", "label": "Water above and below, in z", "type": "number", "unit": "nm", "default": 1.75,
             "min": 1.0, "max": 10.0, "group": "Box and solvent",
             "help": "Water between the molecules (or the bilayer) and the top and the bottom of the box. Twice this distance "
                     "separates a molecule from its periodic image along z: keep it well above the cut-off."},
            {"name": "box_shape", "label": "Shape of the box, in water alone", "type": "choice", "choices": list(BOX_SHAPES),
             "labels": {"cube": "Cube", "octahedron": "Truncated octahedron"}, "default": "cube", "group": "Box and solvent",
             "help": "A truncated octahedron keeps the molecules as far from their periodic images as the cube does, with a "
                     "quarter less water: the simulation is that much faster. tleap turns the whole scene to fit it: the "
                     "molecules keep their arrangement, not their orientation in space. Not with a bilayer, nor with a box "
                     "whose size is given."},
            {"name": "box_x", "label": "Box, x", "type": "number", "unit": "nm", "default": 0.0, "min": 0.0, "max": 100.0,
             "group": "Box and solvent", "help": "0: from the distance around the molecules. A bilayer alone needs a size."},
            {"name": "box_y", "label": "Box, y", "type": "number", "unit": "nm", "default": 0.0, "min": 0.0, "max": 100.0,
             "group": "Box and solvent", "help": "0: from the distance around the molecules. Given together with x."},
            {"name": "force_field", "label": "Force field of the proteins", "type": "choice", "choices": list(AMBER_FORCE_FIELDS),
             "default": "ff14SB", "group": "Model",
             "help": "ff14SB is the long-standing AMBER protein force field, made and tested with TIP3P water. ff19SB is its successor, "
                     "with backbone terms refitted for each amino acid; its authors recommend it with OPC water, not with TIP3P. "
                     "Lipids are Lipid21 and small molecules GAFF2 with either."},
            {"name": "water", "label": "Water model", "type": "choice", "choices": list(AMBER_WATERS), "default": "tip3p",
             "labels": {"tip3p": "TIP3P", "opc": "OPC (4 sites)", "opc3": "OPC3"}, "group": "Model",
             "help": "TIP3P: three sites, the model ff14SB and Lipid21 were made with; its water diffuses more than twice as fast as "
                     "real water. OPC: four sites, much closer to real water and the partner of ff19SB; one more site per molecule "
                     "to compute, so slower. OPC3: the three-site version of OPC, at the cost of TIP3P. The ions take the "
                     "parameters made for the water chosen (Li and Merz, 12-6 set)."},
            {"name": "cutoff", "label": "Cut-off of the direct interactions", "type": "choice", "choices": list(CUTOFFS), "unit": "nm",
             "labels": {"0.9": "0.9 nm", "1.0": "1.0 nm", "1.2": "1.2 nm"}, "default": "1.0", "group": "Model",
             "help": "Beyond it, electrostatics go to PME and van der Waals to a correction of the energy and of the pressure. "
                     "Lipid21 was validated with 1.0 nm (Dickson et al. 2022): keep it for membranes. 0.9 nm is common with the AMBER force fields for "
                     "proteins in water and a little faster; 1.2 nm costs more and is not what these force fields were made with."},
            {"name": "salt", "label": "Salt concentration", "type": "number", "unit": "mol/L", "default": 0.15, "min": 0.0,
             "max": 2.0, "group": "Ions", "help": "The system is neutralized whatever the concentration."},
            {"name": "cation", "label": "Cation", "type": "choice", "choices": list(AMBER_CATIONS), "default": "Na+", "group": "Ions",
             "labels": {"Na+": "Na+ (sodium)", "K+": "K+ (potassium)"},
             "help": "The cation that neutralizes the system and makes the salt, with chloride. Sodium is the main cation "
                     "outside cells, potassium inside."},
            {"name": "temperature", "label": "Temperature", "type": "number", "unit": "K", "default": 303.15, "min": 250.0,
             "max": 400.0, "group": "Protocol",
             "help": "What the thermostat keeps: 303.15 K (30 °C) is where most lipids of Lipid21 were validated, 310.15 K is "
                     "body temperature. A saturated lipid below its melting temperature makes a gel: Lipid21 was validated at "
                     "323 K for DPPC and at 333 K for DSPC."},
            {"name": "pressure", "label": "Pressure", "type": "number", "unit": "bar", "default": 1.0, "min": 0.1, "max": 1000.0,
             "group": "Protocol",
             "help": "What the barostat keeps: 1 bar is the atmosphere. With a bilayer the pressure is coupled apart in the "
                     "plane of the membrane and along its normal (semi-isotropic), so the area per lipid is free."},
            {"name": "equilibration_ps", "label": "Each of the last equilibration stages", "type": "number", "unit": "ps",
             "default": 500.0, "min": 4.0, "max": 100000.0, "group": "Protocol",
             "help": "The first stages, at 1 fs, last a quarter of it."},
            {"name": "production_ns", "label": "Production", "type": "number", "unit": "ns", "default": 100.0, "min": 0.001,
             "max": 1e6, "group": "Protocol",
             "help": "The length of the last step, without restraints: what is analysed. It can be changed when the simulation is "
                     "created, and extended once it is over."},
            *_production_fields(10.0),
            {"name": "packing", "label": "Effort of the packing of the bilayer", "type": "choice", "choices": list(PACKING),
             "labels": {"fast": "Fast", "standard": "Standard", "thorough": "Thorough"}, "default": "standard", "group": "Membrane",
             "help": PACKING_HELP},
            {"name": "time_step", "label": "Time step of the production", "type": "choice", "choices": list(TIME_STEPS), "unit": "fs",
             "labels": LABELS["time_step"], "default": "2", "group": "Protocol",
             "help": TIME_STEP_HELP + " With a bilayer, GROMACS warns that the double bonds of the lipid tails vibrate fast for "
                     "4 fs; the production accepts that warning, as is common practice. Keep 2 fs for the most careful work on "
                     "the lipids themselves."},
        ]

    def unknown_keys(self, recipe: dict[str, Any], settings: BuilderSettings) -> set[str]:
        return super().unknown_keys(recipe, settings) - {"scene"}

    # ---- the recipe
    def _leaflet(self, recipe: dict[str, Any], key: str, allowed: list[str], required: bool) -> list[dict[str, Any]]:
        value = recipe.get(key) or []
        if not isinstance(value, list) or len(value) > MAX_LIPIDS:
            raise RecipeError(f"{key} is a list of at most {MAX_LIPIDS} lipids, each with its name and its ratio")
        out, seen = [], set()
        for item in value:
            name = str((item or {}).get("name", "")).strip().upper() if isinstance(item, dict) else ""
            ratio = item.get("ratio", 1) if isinstance(item, dict) else None
            if not LIPID_RE.fullmatch(name) or name not in allowed:
                raise RecipeError(f"{key}: {name or item!r} is not a lipid this builder places ({', '.join(allowed[:12])}…)")
            if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1000:
                raise RecipeError(f"{key}: the ratio of {name} must be a positive number")
            if name in seen:
                raise RecipeError(f"{key}: {name} is given twice")
            seen.add(name)
            out.append({"name": name, "ratio": float(ratio)})
        if required and not out:
            raise RecipeError(f"{key}: give at least one lipid")
        return out

    def _objects(self, recipe: dict[str, Any], molecules: dict[str, Any]) -> list[dict[str, Any]]:
        value = recipe.get("objects") or []
        if not isinstance(value, list) or len(value) > MAX_OBJECTS:
            raise RecipeError(f"objects is a list of at most {MAX_OBJECTS} placed molecules")
        out: list[dict[str, Any]] = []
        names: set[str] = set()
        for index, item in enumerate(value, 1):
            what = f"objects[{index}]"
            if not isinstance(item, dict):
                raise RecipeError(f"{what} is an object: {{structure, name, position, rotation}}")
            unknown = set(item) - {"structure", "name", "position", "rotation", "rotation_deg", "attached_to"}
            if unknown:
                raise RecipeError(f"{what}: unknown key(s) {', '.join(sorted(unknown))} "
                                  "(keys: structure, name, position, rotation, rotation_deg, attached_to)")
            key = str(item.get("structure") or "")
            if key not in molecules:
                raise RecipeError(f"{what}: structure {key!r} is not one of the structures given with the recipe "
                                  f"({', '.join(molecules) or 'none was given'})")
            name = " ".join(str(item.get("name") or key).split())[:60]
            if not name or any(ord(c) < 32 for c in name):
                raise RecipeError(f"{what}: name is a short text")
            base, n = name, 1
            while name in names:    # two objects of the same name could not be told apart in a message
                n += 1
                name = f"{base} ({n})"
            names.add(name)
            if item.get("attached_to") is not None:
                if any(item.get(k) is not None for k in ("position", "rotation", "rotation_deg")):
                    raise RecipeError(f"{what}: an attached object has no position or rotation of its own: it follows {item['attached_to']!r}")
                out.append({"structure": key, "name": name, "attached_to": " ".join(str(item["attached_to"]).split())})
                continue
            position = item.get("position")
            if position is None:
                position = molecules[key].report["center_nm"]
            if (not isinstance(position, (list, tuple)) or len(position) != 3
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not abs(v) <= 500 for v in position)):
                raise RecipeError(f"{what}: position is [x, y, z] in nanometres")
            if item.get("rotation") is not None and item.get("rotation_deg") is not None:
                raise RecipeError(f"{what}: give rotation or rotation_deg, not both")
            if item.get("rotation_deg") is not None:
                rotation = structures.quaternion_from_degrees(item["rotation_deg"], f"{what}: rotation_deg")
            elif item.get("rotation") is not None:
                rotation = structures.quaternion(item["rotation"], f"{what}: rotation")
            else:
                rotation = (0.0, 0.0, 0.0, 1.0)
            out.append({"structure": key, "name": name, "position": [round(float(v), 4) for v in position],
                        "rotation": [round(v, 6) for v in rotation]})
        unused = set(molecules) - {item["structure"] for item in out}
        if unused:
            raise RecipeError(f"No object places the structure(s) {', '.join(sorted(unused))}")
        # an attached object is where its own file puts it, in the frame of the file of the object it follows
        free = {item["name"]: item for item in out if "attached_to" not in item}
        for item in out:
            if "attached_to" not in item:
                continue
            parent = free.get(item["attached_to"])
            if parent is None:
                raise RecipeError(f"{item['name']}: attached_to names {item['attached_to']!r}, which is not an object with a position of "
                                  f"its own ({', '.join(free) or 'there is none'})")
            matrix = structures.rotation_matrix(tuple(parent["rotation"]))
            own, other = molecules[item["structure"]].report["center_nm"], molecules[parent["structure"]].report["center_nm"]
            delta = [own[i] - other[i] for i in range(3)]
            item["position"] = [round(parent["position"][i] + sum(matrix[i][j] * delta[j] for j in range(3)), 4) for i in range(3)]
            item["rotation"] = list(parent["rotation"])
        return out

    def prepare(self, recipe: dict[str, Any], settings: BuilderSettings, given: dict[str, str]) -> tuple[dict[str, Any], dict[str, str], Any]:
        ok, reason = self.available(settings)
        if not ok:
            raise RecipeError(reason)
        molecules: dict[str, Any] = {}           # proteins and small molecules, by the name of their structure
        for name, text in given.items():
            if not _NAME_RE.fullmatch(name):
                raise RecipeError(f"Structure name {name!r}: letters, digits, '.', '_' and '-', at most 40 characters")
            try:
                molecules[name] = ligandmod.read_ligand(text) if ligandmod.kind_of(text) == "ligand" else structures.prepare_molecule(text)
            except RecipeError as exc:
                raise RecipeError(f"Structure {name}: {exc}") from None
        allowed = lipidmod.amber_allowed(settings)
        membrane = _boolean(recipe, "membrane", True)
        preset = None
        if membrane:
            recipe, preset = _with_preset(self.name, recipe, allowed)
        if membrane and recipe.get("lipids_upper") is None:
            recipe = {**recipe, "lipids_upper": [{"name": "POPC", "ratio": 1}]}
        upper = self._leaflet(recipe, "lipids_upper", allowed, membrane) if membrane else []
        lower = (self._leaflet(recipe, "lipids_lower", allowed, False) or upper) if membrane else []
        clean: dict[str, Any] = {
            "objects": self._objects(recipe, molecules), "membrane": membrane,
            "membrane_preset": _kept_preset(preset, {"lipids_upper": upper, "lipids_lower": lower}),
            "lipids_upper": upper, "lipids_lower": lower,
            "box_margin": _number(recipe, "box_margin", 1.5, 1.0, 10.0),
            "water_thickness": _number(recipe, "water_thickness", 1.75, 1.0, 10.0),
            "box_x": _number(recipe, "box_x", 0.0, 0.0, 100.0), "box_y": _number(recipe, "box_y", 0.0, 0.0, 100.0),
            "box_shape": _choice(recipe, "box_shape", BOX_SHAPES, "cube"),
            "force_field": _choice(recipe, "force_field", AMBER_FORCE_FIELDS, "ff14SB"),
            "water": _choice(recipe, "water", AMBER_WATERS, "tip3p"),
            "salt": _number(recipe, "salt", 0.15, 0.0, 2.0), "cation": _choice(recipe, "cation", AMBER_CATIONS, "Na+"),
            "temperature": _number(recipe, "temperature", 303.15, 250.0, 400.0),
            "pressure": _number(recipe, "pressure", 1.0, 0.1, 1000.0),
            "equilibration_ps": _number(recipe, "equilibration_ps", 500.0, 4.0, 100000.0),
            "production_ns": _number(recipe, "production_ns", 100.0, 0.001, 1e6),
            "time_step": int(_choice(recipe, "time_step", TIME_STEPS, "2")),
            "thermostat": _choice(recipe, "thermostat", THERMOSTATS, "v-rescale"),
            "barostat": _choice(recipe, "barostat", BAROSTATS, "c-rescale"),
            "cutoff": float(_choice(recipe, "cutoff", CUTOFFS, "1.0")),
            "trajectory_ps": _number(recipe, "trajectory_ps", 10.0, 0.1, 10000.0),
            "seed": _whole(recipe, "seed", -1, -1, 2147483647),
            "packing": _choice(recipe, "packing", PACKING, "standard"),
        }
        if not clean["objects"] and not membrane:
            raise RecipeError("An empty scene: place at least one molecule, or ask for a bilayer")
        if clean["box_shape"] == "octahedron":
            if membrane:
                raise RecipeError("box_shape: an octahedron is for molecules in water alone; a bilayer needs its rectangular box")
            if clean["box_x"] > 0 or clean["box_y"] > 0:
                raise RecipeError("box_shape: the size of an octahedron follows the molecules; leave box_x and box_y at 0")
        small = {name: molecule for name, molecule in molecules.items() if isinstance(molecule, ligandmod.Ligand)}
        charges = self._charges(recipe, small)
        clean["ligand_charges"] = charges
        used = list(dict.fromkeys(item["structure"] for item in clean["objects"] if item["structure"] in small))
        if len(used) > 99:
            raise RecipeError("A scene holds at most 99 different small molecules")
        resnames = {name: f"L{index:02d}" for index, name in enumerate(used, 1)}
        placed, moved = [], []
        for item in clean["objects"]:
            molecule = molecules[item["structure"]]
            if item["structure"] in small:
                matrix = structures.rotation_matrix(tuple(item["rotation"]))
                moved.append((item["name"], resnames[item["structure"]], molecule.moved(molecule.center, item["position"], matrix),
                              charges[item["structure"]]))
            else:
                placed.append((item["name"], structures.place(molecule, item["position"], tuple(item["rotation"]))))
        solute, summary = structures.assemble(placed, moved)
        clean["scene"] = self._measure(clean, summary)
        table = lipidmod.amber()
        beta = sorted({lipid["name"] for key in ("lipids_upper", "lipids_lower") for lipid in clean[key] if table[lipid["name"]]["experimental"]})
        if beta:    # their parameters are loaded apart, and what they are is said wherever the scene is described
            clean["scene"]["lipid_ext"] = beta
        clean["scene"]["ligands"] = [{"structure": name, "resname": resnames[name], "charge": charges[name],
                                      "input": small[name].antechamber_input(resnames[name])[1], "format": small[name].report["format"],
                                      "atoms": small[name].report["atoms"]} for name in used]
        files = {f"input/{name}.{molecule.report['format'] if name in small else 'pdb'}": (given[name] if name in small else molecule.text())
                 for name, molecule in molecules.items()}
        for entry in clean["scene"]["ligands"]:
            files[f"ligands/{entry['resname']}.{entry['input']}"] = small[entry["structure"]].antechamber_input(entry["resname"])[0]
        if solute:
            files["solute.pdb"] = solute
        files.update(self.helper_files(clean))
        report = {"structures": {name: molecule.report for name, molecule in molecules.items()}, **clean["scene"]}
        return clean, files, report

    def _charges(self, recipe: dict[str, Any], small: dict[str, Any]) -> dict[str, int]:
        """The net charge of each small molecule: what the recipe says, else what its file gives, else none."""
        given = recipe.get("ligand_charges") or {}
        if not isinstance(given, dict):
            raise RecipeError("ligand_charges is an object: the net charge of small molecules, by the name of their structure")
        for name, charge in given.items():
            if name not in small:
                raise RecipeError(f"ligand_charges: {name!r} is not a small molecule of this scene ({', '.join(small) or 'it has none'})")
            if isinstance(charge, bool) or not isinstance(charge, int) or not -12 <= charge <= 12:
                raise RecipeError(f"ligand_charges: the charge of {name} is a whole number between -12 and 12")
        return {name: int(given[name]) if name in given else int(molecule.report["charge"] or 0) for name, molecule in small.items()}

    def _measure(self, recipe: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
        """The box the scene will have, closely, and what the build needs to know of the molecules."""
        scene: dict[str, Any] = {"atoms": summary["atoms"], "residues": summary["residues"], "segments": summary["segments"],
                                 "bonds": summary["bonds"], "charge": summary.get("charge", 0), "small_atoms": summary.get("small_atoms", 0)}
        margin, water = recipe["box_margin"], recipe["water_thickness"]
        fixed = recipe["box_x"] > 0 or recipe["box_y"] > 0
        if fixed and not (recipe["box_x"] >= 3.0 and recipe["box_y"] >= 3.0):
            raise RecipeError("box_x and box_y go together: both 0 (the box follows the molecules) or both at least 3 nm")
        if "low_nm" not in summary:
            if not fixed:
                raise RecipeError("A bilayer alone needs a size: give box_x and box_y")
            box = [recipe["box_x"], recipe["box_y"], 2 * (LEAFLET_NM + water)]
            return {**scene, "box_nm": [round(v, 2) for v in box], "fixed": True}
        low, high = summary["low_nm"], summary["high_nm"]
        scene.update({"low_nm": low, "high_nm": high})
        if recipe["membrane"]:
            z = (max(high[2], LEAFLET_NM) + water) - (min(low[2], -LEAFLET_NM) - water)
            side = 2 * (summary["radius_xy_nm"] + HYDROGEN_NM + margin)     # as packmol-memgen measures the molecules, hydrogens included
            box = [recipe["box_x"], recipe["box_y"], z] if fixed else [side, side, z]
        else:
            # in water molecules turn every way: a cube, wide enough for their longest side
            around = [high[i] - low[i] + 2 * (margin if i < 2 else water) for i in range(3)]
            box = [recipe["box_x"], recipe["box_y"], around[2]] if fixed else [max(around)] * 3
            if recipe.get("box_shape") == "octahedron":
                # the same distance between a molecule and its images as in that cube, in three quarters of its volume
                side = max(around)
                solute = (summary["atoms"] + summary.get("small_atoms", 0) / 2) * PROTEIN_NM3_PER_ATOM
                scene.update({"box_nm": [round(side, 2)] * 3, "box_shape": "octahedron", "fixed": False,
                              "salt_pairs": max(0, round(recipe["salt"] * 0.6022 * (OCTAHEDRON * side ** 3 - solute))),
                              # what tleap is asked, in Å: its box starts larger and shrinks to this one as the water settles
                              "image_distance": round(side / OCTAHEDRON_SHRINK * 10, 2)})
                return scene
        for i, axis in enumerate("xy"):
            least = high[i] - low[i] + 2 * 1.0
            if fixed and box[i] < least:
                raise RecipeError(f"box_{axis}: the molecules span {high[i] - low[i]:.1f} nm along {axis}; with 1 nm around them "
                                  f"the box needs at least {least:.1f} nm")
        scene.update({"box_nm": [round(v, 2) for v in box], "fixed": fixed})
        if not recipe["membrane"]:
            # ions of the salt, from the volume of water the box holds once equilibrated (tleap neutralizes by itself)
            volume = box[0] * box[1] * box[2] - (summary["atoms"] + summary.get("small_atoms", 0) / 2) * PROTEIN_NM3_PER_ATOM
            scene["salt_pairs"] = max(0, round(recipe["salt"] * 0.6022 * volume))
            # what tleap is asked, in Å: its box starts larger and shrinks to this one as the water settles
            scene["buffer"] = [round(max(8.0, (box[i] / TLEAP_SHRINK - (high[i] - low[i]) - TLEAP_PAD) / 2 * 10), 2) for i in range(3)]
        return scene

    def clean(self, recipe: dict[str, Any], settings: BuilderSettings, has_structure: bool) -> dict[str, Any]:
        return self.prepare(recipe, settings, {})[0]

    # ---- the build
    def _composition(self, recipe: dict[str, Any]) -> str:
        return " : ".join(f"{lipid['name']} {lipid['ratio']:g}" for lipid in recipe["lipids_upper"])

    def preset(self, recipe: dict[str, Any], settings: BuilderSettings) -> dict[str, Any] | None:
        name = recipe.get("membrane_preset")
        return membranes.get(self.name, name, lipidmod.amber_allowed(settings)) if name else None

    def advice(self, recipe: dict[str, Any], settings: BuilderSettings) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        warn = lambda text: out.append({"level": "warning", "text": text})      # noqa: E731
        note = lambda text: out.append({"level": "note", "text": text})         # noqa: E731
        scene, membrane = recipe["scene"], recipe["membrane"]
        if recipe["force_field"] == "ff19SB" and recipe["water"] == "tip3p":
            warn("ff19SB with TIP3P water: of the water models they tested, the authors of ff19SB recommend OPC, and report "
                 "that TIP3P favours overly compact structures (Tian et al. 2020, doi:10.1021/acs.jctc.9b00591). Choose OPC, "
                 "or ff14SB with TIP3P.")
        if scene.get("lipid_ext"):
            warn(f"{', '.join(scene['lipid_ext'])}: {lipidmod.EXPERIMENTAL}. Check the behaviour of the sterol before "
                 "relying on it.")
        if membrane:
            table = lipidmod.amber()
            area = scene["box_nm"][0] * scene["box_nm"][1]
            for key, side in (("lipids_upper", "upper"), ("lipids_lower", "lower")):
                lipids = recipe[key]
                total = sum(lipid["ratio"] for lipid in lipids)
                mean = sum(lipid["ratio"] * table[lipid["name"]]["area_nm2"] for lipid in lipids) / total
                few = [f"{lipid['name']} ({area / mean * lipid['ratio'] / total:.1f})" for lipid in lipids
                       if area / mean * lipid["ratio"] / total < 0.5]
                if few:
                    warn(f"The {side} leaflet has room for about {area / mean:.0f} lipids: at their ratio, {', '.join(few)} "
                         "come to less than half a molecule, and PACKMOL-Memgen then places none. Give the box more room, or "
                         "take them off the leaflet.")
                if key == "lipids_upper" and recipe["lipids_lower"] == lipids:
                    break
            entry = self.preset(recipe, settings)
            if entry and entry["approximations"]:
                note(f"The membrane is the model \"{entry['title']}\": read what it replaces or leaves out before drawing "
                     "conclusions from it.")
            if recipe["water"] != "tip3p":
                warn(f"A bilayer in {recipe['water'].upper()} water: Lipid21 was validated in TIP3P water, the only model its "
                     "article names (Dickson et al. 2022, doi:10.1021/acs.jctc.1c01217). In another water the area per lipid "
                     "and the order of the chains are not those its authors published: check them (Analyse) before trusting "
                     "the bilayer.")
            if recipe["cutoff"] != 1.0:
                warn(f"A bilayer with a cut-off of {recipe['cutoff']:g} nm: Lipid21 was validated with a real-space cut-off of "
                     "1.0 nm (Dickson et al. 2022). The area per lipid depends on it.")
            if recipe.get("time_step") == 4:
                note("4 fs with a bilayer: GROMACS warns that the double bonds of the lipid tails vibrate fast for this step, "
                     "and the production accepts that one warning. The authors of Lipid21 ran their own 1 µs simulations this "
                     "way (hydrogen mass repartitioning, 4 fs). Keep 2 fs for the most careful work on the lipids themselves.")
        least = min(scene["box_nm"]) if scene.get("box_shape") != "octahedron" else scene["box_nm"][0]
        if least < 2 * recipe["cutoff"] + 0.5:
            warn(f"The box is {least:g} nm in its shortest direction: GROMACS needs more than twice the cut-off "
                 f"({2 * recipe['cutoff']:g} nm) all along the run, and the box shrinks a little while it equilibrates. "
                 "Give it more room.")
        if recipe["water_thickness"] > 4.0:
            note(f"{recipe['water_thickness']:g} nm of water above and below: PACKMOL-Memgen uses 1.75 nm by default, and the "
                 "water makes most of the atoms of the system (see the estimate). Keep a thick layer only for what reaches far "
                 "out of the molecules, or for a study of the water itself.")
        if recipe["seed"] != -1:
            note("The seed of the velocities is fixed: replicas of this system would all start with the same velocities. "
                 "Leave -1 for replicas.")
        if scene.get("box_shape") == "octahedron":
            note("Truncated octahedron: tleap turns the whole scene to fit it. The molecules keep their arrangement, not "
                 "their orientation in space.")
        return out

    def stages(self, recipe: dict[str, Any]) -> list[dict[str, Any]]:
        model = (f"{recipe['force_field']}, {'Lipid21, ' if recipe['membrane'] else ''}{'GAFF2, ' if recipe['scene'].get('ligands') else ''}"
                 f"{recipe['water'].upper()}")
        molecules = bool(recipe["objects"])
        out = []
        if recipe["scene"].get("ligands"):
            out.append({"name": "ligands", "title": "Parameters of the small molecules: GAFF2, AM1-BCC charges (antechamber)"})
        if recipe["membrane"]:
            if molecules:
                out.append({"name": "molecules", "title": "Hydrogens of the molecules (tleap)"})
            out.append({"name": "membrane", "title": f"Bilayer and water (packmol-memgen): {self._composition(recipe)}"})
            out.append({"name": "topology", "title": f"Ions and topology: {model} (tleap)"})
        else:
            out.append({"name": "topology", "title": f"Hydrogens, water, ions and topology: {model} (tleap)"})
        return out + [{"name": "convert", "title": "Conversion to GROMACS, restraints and index groups"},
                      {"name": "check", "title": "Checks: the system against its topology (grompp), then its forces computed once"}]

    def _leap(self, recipe: dict[str, Any]) -> dict[str, str]:
        """The inputs of tleap: one that gives the molecules their hydrogens before the packing, one for the topology."""
        scene = recipe["scene"]
        sources = [f"source leaprc.protein.{recipe['force_field']}", "source leaprc.lipid21",
                   *(["source leaprc.lipid_ext"] if scene.get("lipid_ext") else []), f"source leaprc.water.{recipe['water']}"]
        if scene.get("ligands"):       # what antechamber and parmchk2 wrote in the stage before
            sources.append("source leaprc.gaff2")
            for entry in scene["ligands"]:
                sources += [f"{entry['resname']} = loadmol2 {entry['resname']}.gaff.mol2", f"loadamberparams {entry['resname']}.frcmod"]
        bonds = [f"bond sys.{i}.SG sys.{j}.SG" for i, j in scene["bonds"]]
        anion, cation = "Cl-", recipe["cation"]
        neutralize = [f"addionsrand sys {cation} 0", f"addionsrand sys {anion} 0"]
        save = ["saveamberparm sys system.prmtop system.inpcrd", "quit"]
        if recipe["membrane"]:
            # the salt: its commands are written by the job, which counts the water molecules of the packed system
            salt = ["source salt.in"] if recipe["salt"] > 0 else []
            files = {"leap.in": "\n".join([*sources, "sys = loadpdb packed.pdb", *bonds, "setBox sys vdw", *neutralize, *salt, *save]) + "\n"}
            if recipe["objects"]:
                # before the packing there is no lipid: only what the molecules need (the folder of Lipid_ext is not known yet)
                alone = [line for line in sources if line != "source leaprc.lipid_ext"]
                files["leap_molecules.in"] = "\n".join([*alone, "sys = loadpdb ../solute.pdb", *bonds, "savepdb sys molecules.pdb", "quit"]) + "\n"
            return files
        # one kind after the other, so that the ions of a kind follow each other in the topology
        salt = [f"addionsrand sys {ion} {scene['salt_pairs']}" for ion in (cation, anion)] if scene["salt_pairs"] else []
        if scene.get("box_shape") == "octahedron":
            # tleap sizes an octahedron from a distance around the molecules: a first box tells what distance gives the size wanted
            load = [*sources, "sys = loadpdb ../solute.pdb", *bonds]
            box = AMBER_WATERS[recipe["water"]]
            return {"leap_probe.in": "\n".join([*load, f"solvateoct sys {box} {OCTAHEDRON_PROBE:g}",
                                                "saveamberparm sys probe.prmtop probe.inpcrd", "quit"]) + "\n",
                    "leap_template.in": "\n".join([*load, f"solvateoct sys {box} @BUFFER@", *neutralize, *salt, *save]) + "\n"}
        buffer = " ".join(f"{v:g}" for v in scene["buffer"])
        return {"leap.in": "\n".join([*sources, "sys = loadpdb ../solute.pdb", *bonds,
                                      f"solvatebox sys {AMBER_WATERS[recipe['water']]} {{ {buffer} }}", *neutralize, *salt, *save]) + "\n"}

    def helper_files(self, recipe: dict[str, Any]) -> dict[str, str]:
        helpers = (["amber_to_gromacs.py"] + (["amber_salt.py"] if recipe["membrane"] and recipe["salt"] > 0 else [])
                   + (["packing_contacts.py"] if recipe["membrane"] else [])
                   + (["amber_lipid_ext.py"] if recipe["scene"].get("lipid_ext") else [])
                   + (["amber_charges.py"] if recipe["scene"].get("ligands") else [])
                   + (["amber_octahedron.py"] if recipe["scene"].get("box_shape") == "octahedron" else []))
        # the minimization of the protocol, asked for no step: what the check of the build runs to see the forces once
        probe = re.sub(r"(?m)^nsteps\s*=.*$", "nsteps                   = 0", self.protocol(recipe)["step1_minimization.mdp"])
        return {**self._leap(recipe), "probe.mdp": probe, **{name: (_HELPERS / name).read_text() for name in helpers}}

    def protocol(self, recipe: dict[str, Any]) -> dict[str, str]:
        t, p = f"{recipe['temperature']:g}", f"{recipe['pressure']:g}"
        membrane = recipe["membrane"]
        groups = [name for name, there in (("Protein", bool(recipe["objects"])), ("Membrane", membrane), ("Solvent", True)) if there]
        n = len(groups)
        cut = recipe.get("cutoff", 1.0)
        common = {"cutoff-scheme": "Verlet", "nstlist": 20, "pbc": "xyz", "coulombtype": "PME", "rcoulomb": cut,
                  "vdwtype": "cut-off", "rvdw": cut, "DispCorr": "EnerPres"}
        barostat = ({"pcoupl": "c-rescale", "pcoupltype": "semiisotropic", "tau-p": 5.0, "ref-p": f"{p} {p}",
                     "compressibility": "4.5e-5 4.5e-5"} if membrane else
                    {"pcoupl": "c-rescale", "pcoupltype": "isotropic", "tau-p": 2.0, "ref-p": p, "compressibility": "4.5e-5"})
        # the production may take the deterministic thermostat and the older barostat; the equilibration never does
        chosen: dict[str, Any] = {}
        if recipe.get("thermostat") == "nose-hoover":
            chosen["tcoupl"] = "nose-hoover"
        if recipe.get("barostat") == "parrinello-rahman":
            chosen.update({"pcoupl": "Parrinello-Rahman", "tau-p": 5.0})
        seed = int(recipe.get("seed", -1))

        def held(release: tuple[int, int, int]) -> dict[str, Any]:
            if not any(release):
                return {}
            return {"define": f"-DPOSRES -DPOSRES_FC_BB={release[0]:.1f} -DPOSRES_FC_SC={release[1]:.1f} -DPOSRES_FC_LIPID={release[2]:.1f}"}

        def run(dt: float, ps: float, release: tuple[int, int, int], constant_volume: bool = False, first: bool = False,
                production: bool = False) -> dict[str, Any]:
            every = 2500 if dt > 0.003 else 5000        # what is written keeps its pace of 10 ps at 2 and at 4 fs
            options: dict[str, Any] = {**held(release), "integrator": "md", "dt": dt, "nsteps": _steps(ps, dt),
                                       "constraints": "h-bonds", "constraint-algorithm": "lincs",
                                       **(ACCURATE_LINCS if dt > 0.003 else {}), "tcoupl": "v-rescale",
                                       "tc-grps": " ".join(groups), "tau-t": " ".join(["1.0"] * n), "ref-t": " ".join([t] * n)}
            options.update({"pcoupl": "no"} if constant_volume else {**barostat, **({"refcoord-scaling": "com"} if any(release) else {})})
            options.update({"gen-vel": "yes", "gen-temp": t, "gen-seed": seed} if first else {"continuation": "yes", "gen-vel": "no"})
            frames = every
            if production:
                options.update(chosen)
                # a frame every trajectory_ps, on a multiple of the hundred steps at which energies are computed
                frames = max(100, round(recipe.get("trajectory_ps", 10.0) / dt / 100) * 100)
            options.update({"nstcomm": 100, "comm-mode": "linear", "nstcalcenergy": 100, "nstenergy": every, "nstlog": every,
                            "nstxout-compressed": frames})
            return {**options, **common}

        release = _RELEASE_MEMBRANE if membrane else _RELEASE_WATER
        long, short = recipe["equilibration_ps"], recipe["equilibration_ps"] / 4
        # the first stages at constant volume and 1 fs, while what the packing left too close moves apart
        plan = ([(0.001, short, True), (0.001, short, True), (0.001, short, False), (0.002, long, False), (0.002, long, False),
                 (0.002, long, False)] if membrane else [(0.001, short, True), (0.002, long, False), (0.002, long, False)])
        files = {"step1_minimization.mdp": mdp({**held(release[0]), "integrator": "steep", "emtol": 1000.0, "emstep": 0.01,
                                                "nsteps": 10000, "nstenergy": 500, "nstlog": 500, **common}, "Energy minimization")}
        for index, ((dt, ps, constant_volume), fc) in enumerate(zip(plan, release)):
            what = (f"Equilibration {index + 1} of {len(plan)}: {'constant volume' if constant_volume else 'constant pressure'}, "
                    f"{dt * 1000:g} fs, restraints {fc[0]} (backbone), {fc[1]} (side chains)" + (f", {fc[2]} (lipids)" if membrane else ""))
            files[f"step{index + 2}_equilibration.mdp"] = mdp(run(dt, ps, fc, constant_volume, first=index == 0), what)
        heavy = recipe.get("time_step") == 4
        files[f"step{len(plan) + 2}_production.mdp"] = mdp(
            run(0.004 if heavy else 0.002, recipe["production_ns"] * 1000, (0, 0, 0), production=True),
            "Production" + (f", 4 fs: the hydrogens of the molecules weigh {HEAVY_HYDROGEN:g} Da in this topology" if heavy else ""),
            LIPID_WARNING if heavy and membrane else ())
        return files

    def script(self, recipe: dict[str, Any], settings: BuilderSettings, gmx: str) -> str:
        scene = recipe["scene"]
        fast = recipe.get("time_step") == 4
        heavy = f" --hydrogen-mass {HEAVY_HYDROGEN:g}" if fast else ""
        # 4 fs: grompp is asked for the production too, with the one warning a membrane is known to raise there
        production = f"step{(6 if recipe['membrane'] else 3) + 2}_production.mdp"
        check_fast = (f"""
  (cd ../system && nf_gmx grompp -f {production} -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check_production.tpr -po ../work/check_production.mdp -maxwarn {1 if recipe['membrane'] else 0})""" if fast else "")
        stages = []
        if scene.get("ligands"):
            lines = []
            for entry in scene["ligands"]:
                res, name = entry["resname"], entry["structure"]
                lines += [f"  {settings.antechamber} -i ../ligands/{res}.{entry['input']} -fi {entry['input']} -o {res}.gaff.mol2 -fo mol2 -c bcc "
                          f"-nc {entry['charge']:d} -at gaff2 -rn {res} -an n -s 2 -pf y",
                          f"  if [ ! -s {res}.gaff.mol2 ]; then nf_fail \"antechamber gave no parameters for {name}: its messages in the log say why "
                          f"(often a net charge that is not the one of the molecule, or missing hydrogens)\"; fi",
                          f"  {settings.amber_python} ../amber_charges.py {res}.gaff.mol2 {entry['charge']:d}",
                          f"  {settings.parmchk2} -i {res}.gaff.mol2 -f mol2 -o {res}.frcmod -s gaff2",
                          f"  if [ ! -s {res}.frcmod ]; then nf_fail \"parmchk2 gave no parameters for {name}: its messages are in the log\"; fi"]
            stages.append("stage_ligands() {\n" + "\n".join(lines) + "\n}\n")
        if recipe["membrane"]:
            def leaflet(key: str, what: str) -> str:
                return ":".join((lipid["name"] if what == "name" else f"{lipid['ratio']:g}") for lipid in recipe[key])

            # packmol-memgen reads the lower leaflet first
            options = ["--lipids", f"{leaflet('lipids_lower', 'name')}//{leaflet('lipids_upper', 'name')}",
                       "--ratio", f"{leaflet('lipids_lower', 'ratio')}//{leaflet('lipids_upper', 'ratio')}",
                       "--dist_wat", f"{recipe['water_thickness'] * 10:g}"]
            if scene["fixed"]:
                box = scene["box_nm"]
                options += ["--dims", f"{box[0] * 10:g}", f"{box[1] * 10:g}", f"{box[2] * 10:g}" if recipe["objects"] else "0"]
            else:
                options += ["--dist", f"{recipe['box_margin'] * 10:g}"]
            options.append("--nocounter")     # no ion from the packing: tleap neutralizes and adds the salt
            loops, loops_all = PACKING[recipe.get("packing", "standard")]
            options += ["--nloop", str(loops), "--nloop_all", str(loops_all)]
            if recipe["objects"]:
                options = ["--pdb", "molecules.pdb", "--preoriented", "--notprotonate", "--nottrim", *options]
                stages.append(f"""stage_molecules() {{
  {settings.tleap} -f ../leap_molecules.in
  if [ ! -s molecules.pdb ]; then nf_fail "tleap could not read the molecules: its messages in the log say which residue or atom it refuses"; fi
}}
""")
            options += ["--fflip", "lipid21", "--overwrite", "--noprogress", "--output", "packed.pdb"]
            stages.append(f"""stage_membrane() {{
{_told_preset(self.name, recipe, lipidmod.amber_allowed(settings))}  # the number of threads is an option of the versions of 2026 and later only: the tool is asked what it knows
  NF_PACKMOL_CPUS=()
  {settings.packmol_memgen} --help > packmol-memgen.help 2>&1 || true
  if grep -q -e "--cpus" packmol-memgen.help; then NF_PACKMOL_CPUS=(--cpus "$NF_THREADS"); fi
  # packmol-memgen looks for packmol in its own folder and in $AMBERHOME/bin, never in the PATH: it is given the one there is
  NF_PACKMOL=
  type -P {shlex.quote(settings.packmol)} > packmol.where 2> /dev/null || true
  read -r NF_PACKMOL < packmol.where || true
  if [ -z "$NF_PACKMOL" ]; then nf_fail "packmol, which packmol-memgen runs to place the lipids and the water, was not found on $HOSTNAME: it comes with AmberTools (in the same bin folder as tleap); set [builder] packmol to its path if it is elsewhere"; fi
  echo "packmol: $NF_PACKMOL"
  {settings.packmol_memgen} {' '.join(shlex.quote(option) for option in options)} --packmol "$NF_PACKMOL" ${{NF_PACKMOL_CPUS[@]+"${{NF_PACKMOL_CPUS[@]}}"}} {settings.packmol_memgen_options}
  if [ ! -s packed.pdb ] && grep -q "Packmol path" packmol-memgen.log 2> /dev/null; then
    nf_fail "packmol-memgen did not run packmol (it says: Packmol path not found) and wrote no system: the packmol it was given ($NF_PACKMOL) does not run on $HOSTNAME"
  fi
  if [ ! -s packed.pdb ]; then nf_fail "packmol-memgen wrote no system: its messages in the log and in work/packmol.log say why (a box too small for the molecules and their lipids is the usual cause)"; fi
  if grep -q "ENDED WITHOUT PERFECT PACKING" packmol.log 2> /dev/null; then
    # PACKMOL-Memgen goes on with the best point PACKMOL reached: how far it is from a clean packing is measured and told
    NF_PACKING="some atoms of neighbouring molecules start closer than the 2 Å asked"
    if {settings.amber_python} ../packing_contacts.py packed.pdb > packing.txt 2> /dev/null; then read -r NF_PACKING < packing.txt; fi
    nf_warn "PACKMOL stopped at its limit of rounds before every molecule had its room, as it often does for a bilayer: $NF_PACKING. The minimization and the restrained equilibration take them apart; if they fail, build again with more packing effort"
  fi
}}
""")
        salt = (f"  {settings.amber_python} ../amber_salt.py packed.pdb {recipe['salt']:g} {shlex.quote(recipe['cation'])} Cl- > salt.in\n"
                "  cat salt.in\n" if recipe["membrane"] and recipe["salt"] > 0 else "")
        if scene.get("box_shape") == "octahedron":
            salt = (f"  rm -f probe.prmtop probe.inpcrd leap.in\n  {settings.tleap} -f ../leap_probe.in > probe.log\n"
                    "  if [ ! -s probe.inpcrd ]; then cat probe.log; nf_fail \"tleap could not build a first box around the molecules: its messages in the log say why\"; fi\n"
                    f"  {settings.amber_python} ../amber_octahedron.py probe.inpcrd {OCTAHEDRON_PROBE:g} {scene['image_distance']:g} < ../leap_template.in > leap.in\n")
        leap = "leap.in" if scene.get("box_shape") == "octahedron" else "../leap.in"
        if scene.get("lipid_ext"):
            # sterols other than cholesterol: their parameters are in the folder of PACKMOL-Memgen, which its Python knows
            names = ", ".join(scene["lipid_ext"])
            salt = (f"  echo \"{names}: experimental parameters (Lipid_ext, a beta extension that comes with PACKMOL-Memgen, not part of Lipid21)\"\n"
                    f"  if ! {settings.amber_python} ../amber_lipid_ext.py > lipid_ext.dir; then nf_fail \"The parameters of {names} (Lipid_ext) were not found: "
                    f"they come with PACKMOL-Memgen, so the Python of the builds must be the one of AmberTools ([builder] amber_python)\"; fi\n"
                    "  read -r NF_LIPID_EXT < lipid_ext.dir\n") + salt
            leap = f'-I "$NF_LIPID_EXT" -f {leap}'
        else:
            leap = f"-f {leap}"
        stages.append(f"""stage_topology() {{
  rm -f system.prmtop system.inpcrd
{salt}  {settings.tleap} {leap}
  if [ ! -s system.prmtop ] || [ ! -s system.inpcrd ]; then nf_fail "tleap wrote no topology: its lines that start with FATAL in the log (and in work/leap.log) name the residue or the atom it refuses"; fi
}}
stage_convert() {{
  if ! {settings.amber_python} -c "import parmed" > /dev/null 2>&1; then nf_fail "The Python of the builds ({settings.amber_python}) has no ParmEd: set [builder] amber_python to the Python of AmberTools (the one tleap comes with)"; fi
  {settings.amber_python} ../amber_to_gromacs.py system.prmtop system.inpcrd {len(scene['bonds'])} {','.join(entry['resname'] for entry in scene.get('ligands', []))}{heavy}
}}
stage_check() {{
  cp system.gro topol.top index.ndx ../system/
  (cd ../system && nf_gmx grompp -f step1_minimization.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check.tpr -po ../work/check.mdp -pp ../work/topol.processed.top){check_fast}
  # can a minimization start from this system? Its forces are computed once: an infinite one means atoms on top of each other
  (cd ../system && nf_gmx grompp -f ../probe.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/probe.tpr -po ../work/probe.out.mdp)
  nf_gmx mdrun -s probe.tpr -deffnm probe -nb cpu      # on the CPU: a build takes no GPU, and needs none for this
  grep "^Maximum force" probe.log || true
  if grep -q "^Maximum force *= *[-+]*\\(inf\\|nan\\)" probe.log; then
    nf_fail "Atoms are on top of each other in the system that was built: GROMACS finds an infinite force, and no minimization can start from it. {'The packing of the bilayer left them so: build again with the packing effort on standard or thorough' if recipe['membrane'] else 'Move the molecules apart in the scene and build again'}"
  fi
}}
""")
        return "".join(stages)


BUILDERS: dict[str, Builder] = {builder.name: builder for builder in (AllAtomScene(), ProteinInWater(), MartiniMembrane())}


def get(name: Any) -> Builder:
    builder = BUILDERS.get(str(name or ""))
    if builder is None:
        raise RecipeError(f"Unknown builder {name!r}. Builders: {', '.join(BUILDERS)}")
    return builder
