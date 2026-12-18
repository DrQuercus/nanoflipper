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

MAX_STRUCTURE_BYTES = 30 * 1024**2
AMINO_ACIDS = frozenset("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL "
                        "HID HIE HIP HSD HSE HSP CYX CYM ASH GLH LYN".split())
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


class RecipeError(ValueError):
    """A recipe that cannot be built; the message says what to change."""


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


# ------------------------------------------------------------------ structures
def clean_pdb(text: str) -> tuple[str, dict[str, Any]]:
    """The protein of a PDB file, ready for pdb2gmx or martinize2: first model, standard amino acids, one
    conformation. Returns the cleaned text and what was found and left out."""
    kept: list[str] = []
    points: list[list[float]] = []
    chains: dict[str, set[str]] = {}
    removed: dict[str, int] = {}
    seen_removed: set[tuple[str, str, str]] = set()
    low, high = [1e9] * 3, [-1e9] * 3
    last_chain = None
    for line in text.splitlines():
        record = line[:6].strip()
        if record == "ENDMDL":
            break
        if record not in ("ATOM", "HETATM") or len(line) < 54:
            continue
        resname, chain, resid, altloc = line[17:20].strip().upper(), line[21], line[22:27], line[16]
        if resname == "MSE":  # selenomethionine of crystal structures: nothing a force field knows
            resname = "MSE"
        if resname not in AMINO_ACIDS:
            key = (chain, resid, resname)
            if key not in seen_removed:
                seen_removed.add(key)
                removed[resname] = removed.get(resname, 0) + 1
            continue
        if altloc not in (" ", "A"):
            continue
        try:
            xyz = [float(line[30:38]), float(line[38:46]), float(line[46:54])]
        except ValueError:
            raise RecipeError("This file is not a PDB file: coordinates are not where the format puts them") from None
        if last_chain is not None and chain != last_chain:
            kept.append("TER")
        last_chain = chain
        kept.append(("ATOM  " + line[6:16] + " " + line[17:]).rstrip())
        chains.setdefault(chain, set()).add(resid)
        points.append(xyz)
        for i in range(3):
            low[i], high[i] = min(low[i], xyz[i]), max(high[i], xyz[i])
    if not kept:
        raise RecipeError("No protein in this file: a PDB file with ATOM records of standard amino acids is needed")
    def farthest(origin: list[float]) -> list[float]:
        return max(points, key=lambda p: sum((p[i] - origin[i]) ** 2 for i in range(3)))

    # the largest distance between two atoms, closely: the atom farthest from any atom, then the one farthest from it
    end = farthest(points[0])
    other = farthest(end)
    diameter = sum((end[i] - other[i]) ** 2 for i in range(3)) ** 0.5
    report = {"chains": {(c if c.strip() else "-"): len(r) for c, r in chains.items()},
              "residues": sum(len(r) for r in chains.values()),
              "atoms": len(points),
              "size_nm": [round((high[i] - low[i]) / 10, 2) for i in range(3)],
              "diameter_nm": round(diameter / 10, 2),
              "removed": dict(sorted(removed.items()))}
    return "\n".join([*kept, "TER", "END"]) + "\n", report


def built_summary(run_dir: Path) -> dict[str, Any] | None:
    """Number of particles and box of the system a build wrote, read from the two ends of system/system.gro."""
    path = run_dir / "system" / "system.gro"
    try:
        with open(path, "rb") as fh:
            head = fh.read(200).decode(errors="replace").splitlines()
            fh.seek(max(0, path.stat().st_size - 200))
            tail = fh.read().decode(errors="replace").splitlines()
        box = [float(v) for v in tail[-1].split()]
        return {"particles": int(head[1].split()[0]), "box_nm": [round(v, 3) for v in box[:3]]}
    except (OSError, ValueError, IndexError):
        return None


# -------------------------------------------------------------------- recipes
def _choice(recipe: dict[str, Any], key: str, choices: Any, default: str) -> str:
    value = str(recipe.get(key, default)).strip()
    if value not in choices:
        raise RecipeError(f"{key}: {value!r} is not one of {', '.join(choices)}")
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


def mdp(options: dict[str, Any], title: str) -> str:
    lines = [f"; {title}", "; written by nanoflipper from the recipe of the build (recipe.json)"]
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

    def script(self, recipe: dict[str, Any], settings: BuilderSettings, gmx: str) -> str:
        """The bash functions stage_<name>, run in the folder work/ of the run folder."""
        raise NotImplementedError

    def unknown_keys(self, recipe: dict[str, Any], settings: BuilderSettings) -> set[str]:
        return set(recipe) - {f["name"] for f in self.fields(settings)}

    def describe(self, settings: BuilderSettings) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description, "structure": self.structure,
                "fields": self.fields(settings), "available": self.available(settings)[0], "unavailable_reason": self.available(settings)[1]}

    def available(self, settings: BuilderSettings) -> tuple[bool, str]:
        return True, ""


# ------------------------------------------------------- protein in water
class ProteinInWater(Builder):
    name = "protein_in_water"
    title = "Protein in water"
    description = ("A soluble protein in a box of water with ions, all-atom. Built with GROMACS alone: hydrogens and "
                   "topology (pdb2gmx), box, solvent, ions, then a protocol of minimization, equilibration and production.")
    structure = "required"

    def fields(self, settings: BuilderSettings) -> list[dict[str, Any]]:
        return [
            {"name": "force_field", "label": "Force field", "type": "choice", "choices": list(settings.force_fields),
             "default": settings.force_fields[0], "group": "Model"},
            {"name": "water", "label": "Water model", "type": "choice", "choices": list(WATER_MODELS), "default": "tip3p",
             "group": "Model", "help": "It must be one the force field provides: pdb2gmx says so otherwise."},
            {"name": "box_type", "label": "Box", "type": "choice", "choices": list(BOX_TYPES), "default": "dodecahedron",
             "group": "Box and solvent", "help": "A dodecahedron holds about 30 % less water than a cube for the same distance."},
            {"name": "box_distance", "label": "Distance to the box edge", "type": "number", "unit": "nm", "default": 1.2,
             "min": 0.8, "max": 5.0, "group": "Box and solvent"},
            {"name": "neutralize", "label": "Neutralize the system with ions", "type": "boolean", "default": True, "group": "Ions"},
            {"name": "salt", "label": "Salt concentration", "type": "number", "unit": "mol/L", "default": 0.15, "min": 0.0,
             "max": 2.0, "group": "Ions"},
            {"name": "cation", "label": "Cation", "type": "choice", "choices": ["NA", "K"], "default": "NA", "group": "Ions"},
            {"name": "temperature", "label": "Temperature", "type": "number", "unit": "K", "default": 300.0, "min": 200.0,
             "max": 450.0, "group": "Protocol"},
            {"name": "pressure", "label": "Pressure", "type": "number", "unit": "bar", "default": 1.0, "min": 0.1, "max": 1000.0,
             "group": "Protocol"},
            {"name": "equilibration_ps", "label": "Each equilibration (NVT, then NPT)", "type": "number", "unit": "ps",
             "default": 100.0, "min": 1.0, "max": 100000.0, "group": "Protocol"},
            {"name": "production_ns", "label": "Production", "type": "number", "unit": "ns", "default": 100.0, "min": 0.001,
             "max": 1e6, "group": "Protocol"},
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
                "production_ns": _number(recipe, "production_ns", 100.0, 0.001, 1e6)}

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
        common = self._common(recipe)
        md = {"integrator": "md", "dt": dt, "constraints": "h-bonds", "constraint-algorithm": "lincs",
              "tcoupl": "v-rescale", "tc-grps": "Protein non-Protein", "tau-t": "1.0 1.0", "ref-t": f"{t} {t}",
              "nstcomm": 100, "nstcalcenergy": 100, "nstenergy": 5000, "nstlog": 5000, "nstxout-compressed": 5000}
        barostat = {"pcoupl": "c-rescale", "pcoupltype": "isotropic", "tau-p": 2.0, "ref-p": p, "compressibility": "4.5e-5"}
        equil = _steps(recipe["equilibration_ps"], dt)
        return {
            "step1_minimization.mdp": mdp({"integrator": "steep", "emtol": 1000.0, "emstep": 0.01, "nsteps": 50000,
                                           "nstenergy": 500, "nstlog": 500, **common}, "Energy minimization"),
            "step2_nvt.mdp": mdp({"define": "-DPOSRES", **md, "nsteps": equil, "gen-vel": "yes", "gen-temp": t, "gen-seed": -1,
                                  "pcoupl": "no", **common}, "Equilibration at constant volume, the protein restrained"),
            "step3_npt.mdp": mdp({"define": "-DPOSRES", **md, "nsteps": equil, "continuation": "yes", "gen-vel": "no",
                                  **barostat, "refcoord-scaling": "com", **common},
                                 "Equilibration at constant pressure, the protein restrained"),
            "step4_production.mdp": mdp({**md, "nsteps": _steps(recipe["production_ns"] * 1000, dt), "continuation": "yes",
                                         "gen-vel": "no", **barostat, **common}, "Production"),
        }

    def helper_files(self, recipe: dict[str, Any]) -> dict[str, str]:
        # plain cut-off: grompp is only asked for a run file genion can read, and PME would warn of the net charge
        return {"ions.mdp": mdp({"integrator": "steep", "nsteps": 0, "coulombtype": "cut-off", "rcoulomb": 1.0, "rvdw": 1.0},
                                "Only to let genion place the ions")}

    def script(self, recipe: dict[str, Any], settings: BuilderSettings, gmx: str) -> str:
        q = shlex.quote
        ions = ["-pname", recipe["cation"], "-nname", "CL"]
        if recipe["neutralize"]:
            ions.append("-neutral")
        if recipe["salt"] > 0:
            ions += ["-conc", f"{recipe['salt']:g}"]
        place_ions = (f"nf_gmx grompp -f ../ions.mdp -c solvated.gro -p topol.top -o ions.tpr\n"
                      f"  echo SOL | nf_gmx genion -s ions.tpr -o system.gro -p topol.top {' '.join(q(a) for a in ions)}"
                      if recipe["neutralize"] or recipe["salt"] > 0 else "cp solvated.gro system.gro")
        return f"""stage_topology() {{
  nf_gmx pdb2gmx -f ../input.pdb -o processed.gro -p topol.top -i posre.itp -ff {q(recipe['force_field'])} -water {q(recipe['water'])} -ignh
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
  (cd ../system && nf_gmx grompp -f step1_minimization.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check.tpr -po ../work/check.mdp)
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
            {"name": "lipids_upper", "label": "Upper leaflet", "type": "lipids", "choices": lipids,
             "default": [{"name": "POPC", "ratio": 1}], "group": "Membrane"},
            {"name": "lipids_lower", "label": "Lower leaflet", "type": "lipids", "choices": lipids, "default": [],
             "group": "Membrane", "help": "Left empty: the same as the upper leaflet."},
            {"name": "box_x", "label": "Box, x", "type": "number", "unit": "nm", "default": 10.0, "min": 4.0, "max": 100.0, "group": "Box and solvent"},
            {"name": "box_y", "label": "Box, y", "type": "number", "unit": "nm", "default": 10.0, "min": 4.0, "max": 100.0, "group": "Box and solvent"},
            {"name": "box_z", "label": "Box, z (membrane and water)", "type": "number", "unit": "nm", "default": 10.0, "min": 6.0,
             "max": 100.0, "group": "Box and solvent"},
            {"name": "salt", "label": "Salt concentration (NaCl)", "type": "number", "unit": "mol/L", "default": 0.15, "min": 0.0,
             "max": 2.0, "group": "Box and solvent", "help": "The system is neutralized whatever the concentration."},
            {"name": "orient", "label": "Let insane orient the protein in the membrane", "type": "boolean", "default": False,
             "group": "Protein", "help": "Leave it off for a structure already oriented along z (from OPM, for example)."},
            {"name": "protein_shift", "label": "Shift of the protein along z", "type": "number", "unit": "nm", "default": 0.0,
             "min": -10.0, "max": 10.0, "group": "Protein"},
            {"name": "temperature", "label": "Temperature", "type": "number", "unit": "K", "default": 310.0, "min": 250.0,
             "max": 400.0, "group": "Protocol"},
            {"name": "pressure", "label": "Pressure", "type": "number", "unit": "bar", "default": 1.0, "min": 0.1, "max": 1000.0,
             "group": "Protocol"},
            {"name": "production_ns", "label": "Production", "type": "number", "unit": "ns", "default": 1000.0, "min": 0.001,
             "max": 1e7, "group": "Protocol"},
        ]

    def _leaflet(self, recipe: dict[str, Any], key: str, allowed: list[str], required: bool) -> list[dict[str, Any]]:
        value = recipe.get(key) or []
        if not isinstance(value, list) or len(value) > 8:
            raise RecipeError(f"{key} is a list of at most 8 lipids, each with its name and its ratio")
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
        upper = self._leaflet(recipe, "lipids_upper", allowed, True)
        return {"lipids_upper": upper, "lipids_lower": self._leaflet(recipe, "lipids_lower", allowed, False) or upper,
                "box_x": _number(recipe, "box_x", 10.0, 4.0, 100.0), "box_y": _number(recipe, "box_y", 10.0, 4.0, 100.0),
                "box_z": _number(recipe, "box_z", 10.0, 6.0, 100.0), "salt": _number(recipe, "salt", 0.15, 0.0, 2.0),
                "orient": _boolean(recipe, "orient", False), "protein_shift": _number(recipe, "protein_shift", 0.0, -10.0, 10.0),
                "temperature": _number(recipe, "temperature", 310.0, 250.0, 400.0),
                "pressure": _number(recipe, "pressure", 1.0, 0.1, 1000.0),
                "production_ns": _number(recipe, "production_ns", 1000.0, 0.001, 1e7), "protein": has_structure}

    def unknown_keys(self, recipe: dict[str, Any], settings: BuilderSettings) -> set[str]:
        return super().unknown_keys(recipe, settings) - {"protein"}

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
            options.update({"gen-vel": "yes", "gen-temp": t, "gen-seed": -1} if first else {"continuation": "yes", "gen-vel": "no"})
            return {**options, **common}

        minimization = {"integrator": "steep", "emtol": 100.0, "emstep": 0.01, "nsteps": 10000, "nstenergy": 500, "nstlog": 500, **common}
        if recipe["protein"]:
            minimization = {"define": "-DFLEXIBLE", **minimization}
        return {
            "step1_minimization.mdp": mdp(minimization, "Energy minimization"),
            "step2_equilibration.mdp": mdp(run(0.002, 10, 4.0, first=True), "Equilibration, time step 2 fs"),
            "step3_equilibration.mdp": mdp(run(0.005, 50, 4.0), "Equilibration, time step 5 fs"),
            "step4_equilibration.mdp": mdp(run(0.010, 200, 4.0), "Equilibration, time step 10 fs"),
            "step5_equilibration.mdp": mdp(run(0.020, 1000, 4.0), "Equilibration, time step 20 fs"),
            "step6_production.mdp": mdp(run(0.020, recipe["production_ns"] * 1000, 12.0, free=True), "Production"),
        }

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
  {settings.martinize2} -f ../input.pdb -x protein_cg.pdb -o protein.top {settings.martinize2_options}
}}
""" if recipe["protein"] else ""
        protein_includes = "  awk '/^#include/ && !/martini\\.itp/' protein.top\n" if recipe["protein"] else ""
        protein_molecules = "  awk '/^\\[ *molecules *\\]/{p=1; next} p && NF && $1 !~ /^;/' protein.top\n" if recipe["protein"] else ""
        return protein_stage + f"""stage_membrane() {{
  {settings.insane} -o membrane.gro -p insane.top -pbc rectangular -x {recipe['box_x']:g} -y {recipe['box_y']:g} -z {recipe['box_z']:g} {upper} {lower} -sol W -salt {recipe['salt']:g}{solute}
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
  (cd ../system && nf_gmx grompp -f step1_minimization.mdp -c system.gro -r system.gro -p topol.top -n index.ndx -o ../work/check.tpr -po ../work/check.mdp)
}}
"""


BUILDERS: dict[str, Builder] = {builder.name: builder for builder in (ProteinInWater(), MartiniMembrane())}


def get(name: Any) -> Builder:
    builder = BUILDERS.get(str(name or ""))
    if builder is None:
        raise RecipeError(f"Unknown builder {name!r}. Builders: {', '.join(BUILDERS)}")
    return builder
