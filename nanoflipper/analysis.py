"""Analyses of a trajectory: a job that runs the GROMACS tools on a step of a simulation, and what is read of it.

The job is a script of stages, like a build: index groups found in the system itself (protein, lipid phosphates,
water, small molecules), a trajectory made whole and without water, then RMSD, fluctuations per residue, radius of
gyration, density across the bilayer, and a short film for the 3D viewer. A stage whose molecules the system does
not have (no protein, no bilayer) says so and does nothing: the same job serves every system.

Nothing here is specific to a force field: atoms are recognized by the names the common ones use.
"""
from __future__ import annotations

import math
import shlex
from pathlib import Path
from typing import Any

from nanoflipper.gmxfiles import WATER_NAMES

AMINO_ACIDS = ("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL "
               "HID HIE HIP HSD HSE HSP CYX CYM ASH GLH LYN ACE NME")
WATER = " ".join(sorted(WATER_NAMES))   # the same names as the 3D view: its films and this one hold the same atoms
PHOSPHATES = "P P31 PO4"            # the phosphorus of CHARMM and of Lipid21, the phosphate bead of Martini
FILM_FRAMES = 250                   # at most, in the film of the 3D viewer
MAX_POINTS = 2000                   # of a curve sent to the browser
STAGES = (
    ("groups", "Groups of atoms found in the system"),
    ("trajectory", "Trajectory made whole, centred, without water"),
    ("rmsd", "RMSD of the backbone after fit on the first frame"),
    ("rmsf", "Fluctuations of each residue (alpha carbons)"),
    ("gyration", "Radius of gyration of the protein"),
    ("density", "Density across the bilayer: phosphates, water, protein"),
    ("film", "Film for the 3D viewer"),
)


def stages() -> list[dict[str, str]]:
    return [{"name": name, "kind": "analysis", "title": title} for name, title in STAGES]


def film_skip(frames: int | None) -> int:
    """One frame out of how many goes in the film, for it to hold FILM_FRAMES at most."""
    return max(1, math.ceil(frames / FILM_FRAMES)) if frames else 1


def script(spec: dict[str, Any]) -> str:
    """The bash functions stage_<name> of an analysis, run in the folder work/ of its run folder. Results go to
    ../results/. ``spec`` gives the run folder of the simulation, the step, and the small molecules it is known
    to hold."""
    q = shlex.quote
    step = spec["step"]
    ligands = " ".join(spec.get("ligands") or [])
    protein = f"resname {AMINO_ACIDS}"
    dry_groups = [("Protein", protein), ("Backbone", f"({protein}) and name N CA C BB"), ("CAlpha", f"({protein}) and name CA BB"),
                  ("Phosphates", f"name {PHOSPHATES} and not {protein}")]
    full_groups = [("System", "all"), ("Water", f"resname {WATER}"), ("NoWater", f"not resname {WATER}"), ("Protein", protein),
                   ("Phosphates", f"name {PHOSPHATES} and not {protein}")]
    if ligands:
        dry_groups.append(("Ligands", f"resname {ligands}"))

    def groups(items: list[tuple[str, str]], tpr: str, index: str) -> str:
        return "\n".join(f"  nf_group {name} {q(selection)} {tpr} {index}" for name, selection in items)

    return f"""NF_TPR={q(spec['parent_dir'] + '/' + step + '.tpr')}
NF_XTC={q(spec['parent_dir'] + '/' + step + '.' + spec.get('trajectory', 'xtc'))}
# nf_group NAME SELECTION TPR INDEX: adds the group to the index when the system has such atoms (gmx select
# refuses a selection that matches nothing: that is how a missing kind of molecule is found out)
nf_group() {{
  if nf_gmx select -s "$3" -on one.ndx -select "\\"$1\\" $2" > select.log 2>&1; then cat one.ndx >> "$4"; fi
  rm -f one.ndx
}}
nf_has() {{ grep -q "^\\[ $1 \\]" "$2"; }}
stage_groups() {{
  rm -f analysis.ndx
{groups(full_groups, '"$NF_TPR"', 'analysis.ndx')}
  if ! nf_has System analysis.ndx; then cat select.log; echo "the run file of the step could not be read: $NF_TPR"; exit 1; fi
  # how many atoms each group holds: what is counted per lipid needs the number of phosphates
  awk '/^\\[/{{ if (name != "") print name "\\t" count; name = $2; count = 0; next }} {{ count += NF }} END {{ if (name != "") print name "\\t" count }}' analysis.ndx > ../results/groups.tsv
  cat ../results/groups.tsv
}}
stage_trajectory() {{
  # molecules whole and gathered around the middle of the box: its shape then shows, whatever it is (compact)
  local center=System
  if nf_has Protein analysis.ndx; then center=Protein; elif nf_has Phosphates analysis.ndx; then center=Phosphates; fi
  printf '%s\\nNoWater\\n' "$center" | nf_gmx trjconv -s "$NF_TPR" -f "$NF_XTC" -o whole.xtc -pbc mol -ur compact -center -n analysis.ndx
  echo NoWater | nf_gmx convert-tpr -s "$NF_TPR" -n analysis.ndx -o dry.tpr
  rm -f dry.ndx
{groups(dry_groups, 'dry.tpr', 'dry.ndx')}
}}
stage_rmsd() {{
  if ! nf_has Backbone dry.ndx; then echo "no protein in this system: no RMSD"; return 0; fi
  printf 'Backbone\\nBackbone\\n' | nf_gmx rms -s dry.tpr -f whole.xtc -n dry.ndx -o ../results/rmsd.xvg -tu ns
  if nf_has Ligands dry.ndx; then
    printf 'Backbone\\nLigands\\n' | nf_gmx rms -s dry.tpr -f whole.xtc -n dry.ndx -o ../results/rmsd_ligands.xvg -tu ns
  fi
}}
stage_rmsf() {{
  if ! nf_has CAlpha dry.ndx; then echo "no protein in this system: no fluctuations per residue"; return 0; fi
  echo CAlpha | nf_gmx rmsf -s dry.tpr -f whole.xtc -n dry.ndx -o ../results/rmsf.xvg -res
}}
stage_gyration() {{
  if ! nf_has Protein dry.ndx; then echo "no protein in this system: no radius of gyration"; return 0; fi
  echo Protein | nf_gmx gyrate -s dry.tpr -f whole.xtc -n dry.ndx -o ../results/gyration.xvg -tu ns
}}
stage_density() {{
  if ! nf_has Phosphates analysis.ndx; then echo "no lipid phosphate in this system: no density across a bilayer"; return 0; fi
  if nf_has Protein analysis.ndx; then
    printf 'Phosphates\\nPhosphates\\nWater\\nProtein\\n' | nf_gmx density -s "$NF_TPR" -f "$NF_XTC" -n analysis.ndx -center -d Z -sl 120 -ng 3 -o ../results/density.xvg
  else
    printf 'Phosphates\\nPhosphates\\nWater\\n' | nf_gmx density -s "$NF_TPR" -f "$NF_XTC" -n analysis.ndx -center -d Z -sl 120 -ng 2 -o ../results/density.xvg
  fi
}}
stage_film() {{
  echo System | nf_gmx trjconv -s dry.tpr -f whole.xtc -o ../results/film.xtc -skip {int(spec.get('skip') or 1)}
  echo System | nf_gmx trjconv -s dry.tpr -f whole.xtc -o ../results/film.gro -dump 0
  rm -f whole.xtc          # as large as the trajectory itself, and made again in a moment
}}
"""


# ------------------------------------------------------------------ results
def read_xvg(path: Path) -> dict[str, Any] | None:
    """The columns of an .xvg file of GROMACS, with the labels of its axes and the legends of its curves."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    labels = {"x": "", "y": ""}
    legends: dict[int, str] = {}
    rows: list[list[float]] = []
    for line in text.splitlines():
        if line.startswith("@"):
            words = line.split(None, 3)
            if len(words) >= 4 and words[1] in ("xaxis", "yaxis") and words[2] == "label":
                labels[words[1][0]] = words[3].strip().strip('"')
            elif len(words) >= 4 and words[1][:1] == "s" and words[1][1:].isdigit() and words[2] == "legend":
                legends[int(words[1][1:])] = words[3].strip().strip('"')
        elif line and not line.startswith("#"):
            try:
                rows.append([float(value) for value in line.split()])
            except ValueError:
                continue
    if not rows:
        return None
    width = min(len(row) for row in rows)
    stride = max(1, math.ceil(len(rows) / MAX_POINTS))
    kept = rows[::stride]
    return {"xlabel": labels["x"], "ylabel": labels["y"], "legends": [legends.get(i, "") for i in range(width - 1)],
            "x": [row[0] for row in kept], "columns": [[row[i] for row in kept] for i in range(1, width)], "points": len(rows)}


def _summary(values: list[float]) -> dict[str, float]:
    """Mean over the whole and over the second half, where a run that has settled is read."""
    half = values[len(values) // 2:] or values
    return {"mean": round(sum(values) / len(values), 4), "mean_second_half": round(sum(half) / len(half), 4),
            "first": round(values[0], 4), "last": round(values[-1], 4), "max": round(max(values), 4)}


def thickness(z: list[float], density: list[float]) -> float | None:
    """The distance between the two layers of phosphates of a bilayer: the peaks of their density on each side of
    its middle."""
    below = [(d, x) for x, d in zip(z, density) if x < 0]
    above = [(d, x) for x, d in zip(z, density) if x > 0]
    if not below or not above or max(below)[0] <= 0 or max(above)[0] <= 0:
        return None
    return round(max(above)[1] - max(below)[1], 3)


def results(run_dir: Path) -> dict[str, Any]:
    """What an analysis wrote, by kind: curves ready to draw, with the numbers that sum them up."""
    folder = run_dir / "results"
    out: dict[str, Any] = {}
    sizes = {}
    try:
        for line in (folder / "groups.tsv").read_text().splitlines():
            name, _, count = line.partition("\t")
            sizes[name] = int(count)
    except (OSError, ValueError):
        pass
    if sizes:
        out["groups"] = sizes
    for name, title, unit in (("rmsd", "RMSD of the backbone", "nm"), ("rmsd_ligands", "RMSD of the small molecules, the protein fitted", "nm"),
                              ("gyration", "Radius of gyration", "nm")):
        data = read_xvg(folder / f"{name}.xvg")
        if data:
            out[name] = {"title": title, "x": data["x"], "y": data["columns"][0], "xunit": "ns", "unit": unit, **_summary(data["columns"][0])}
    data = read_xvg(folder / "rmsf.xvg")
    if data:
        values = data["columns"][0]
        out["rmsf"] = {"title": "Fluctuation of each residue", "x": data["x"], "y": values, "xunit": "residue", "unit": "nm",
                       "mean": round(sum(values) / len(values), 4), "max": round(max(values), 4), "max_at": int(data["x"][values.index(max(values))])}
    data = read_xvg(folder / "density.xvg")
    if data:
        names = data["legends"] or ["Phosphates", "Water", "Protein"][:len(data["columns"])]
        out["density"] = {"title": "Density across the bilayer", "x": data["x"], "series": dict(zip(names, data["columns"])), "xunit": "nm",
                          "unit": "kg/m³", "thickness_nm": thickness(data["x"], data["columns"][0])}
    if (folder / "film.gro").is_file() and (folder / "film.xtc").is_file():
        out["film"] = {"structure": "results/film.gro", "trajectory": "results/film.xtc", "size": (folder / "film.xtc").stat().st_size}
    return out
