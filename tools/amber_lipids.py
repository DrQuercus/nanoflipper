"""Writes nanoflipper/data/amber_lipids.json from the table of lipids of PACKMOL-Memgen (AmberTools).

    python tools/amber_lipids.py /path/to/packmol_memgen/data/memgen.parm "PACKMOL-Memgen 2026.3.25"

The table is the one packmol-memgen packs bilayers from: for each lipid its net charge and two areas per lipid, one
from simulations with the AMBER lipid force field (APL_FF) and one from experiments where there is one (APL_EXP).
The first block of the table is what the Lipid21 force field builds (head groups PA, PC, PE, PG, PS, sphingomyelins,
cholesterol); from the "extended" block only the four sterols are taken, and marked: their parameters (Lipid_ext)
are a beta extension by the authors of PACKMOL-Memgen, not part of Lipid21. The phosphatidylinositols of that block
are left out: their head group takes parameters with another scaling of the 1-4 interactions, and ParmEd refuses to
write such a topology for GROMACS ("mixed 1-4 scaling"; tried with POPI and AmberTools 26).
"""
import json
import re
import sys
import tarfile
from pathlib import Path

TAILS = {"L": ("lauroyl", "12:0"), "M": ("myristoyl", "14:0"), "P": ("palmitoyl", "16:0"), "S": ("stearoyl", "18:0"),
         "O": ("oleoyl", "18:1"), "A": ("arachidonoyl", "20:4"), "H": ("docosahexaenoyl", "22:6")}
HEADS = {"PA": "phosphatidic acid", "PC": "phosphatidylcholine", "PE": "phosphatidylethanolamine", "PG": "phosphatidylglycerol",
         "PS": "phosphatidylserine", "PI": "phosphatidylinositol"}
STEROLS = {"CHL1": "cholesterol", "ERG": "ergosterol", "SIT": "sitosterol", "STI": "stigmasterol", "CAM": "campesterol"}


def number(text):
    return float(text) if re.fullmatch(r"-?\d+(\.\d+)?", text) else None


def describe(name):
    """Class, head group and tails of a lipid, from the way PACKMOL-Memgen names it."""
    if name in STEROLS:
        return {"class": "sterol", "head": None, "tails": []}
    if name.endswith("SM") and len(name) == 3 and name[0] in TAILS:
        return {"class": "sphingomyelin", "head": "SM", "tails": [["sphingosine", "18:1"], list(TAILS[name[0]])]}
    if len(name) == 4 and name[2:] in HEADS:
        first, second = name[0], name[1]
        if first == "D" and second in TAILS:
            first = second
        if first in TAILS and second in TAILS:
            return {"class": "glycerophospholipid", "head": name[2:], "tails": [list(TAILS[first]), list(TAILS[second])]}
    return None


def main():
    path, version = Path(sys.argv[1]), sys.argv[2]
    lipids, block = [], "lipid21"
    for line in path.read_text().splitlines():
        if line.startswith("#SIRAH"):
            block = "sirah"
        elif line.startswith("#EXTENDED"):
            block = "lipid_ext"
        if line.startswith("#") or not line.strip() or block == "sirah":
            continue
        fields = line.split()
        if len(fields) < 13:
            continue
        name = fields[0]
        what = describe(name)
        if what is None or what["head"] == "PI" or (block == "lipid_ext" and what["class"] != "sterol"):
            continue
        charge = number(fields[6])
        lipids.append({"name": name, "full_name": " ".join(fields[12:]).replace("phopsho", "phospho"), **what,
                       "charge": int(charge) if charge is not None else None,
                       "area_ff": number(fields[3]), "area_exp": number(fields[4]), "parameters": block})
    names = [lipid["name"] for lipid in lipids]
    assert len(names) == len(set(names)), "a lipid is listed twice"
    # the atoms of each lipid, hydrogens included, counted in the template the tool packs (pdbs.tar.gz, next to the table)
    with tarfile.open(path.with_name("pdbs.tar.gz")) as archive:
        for lipid in lipids:
            member = archive.extractfile(f"{lipid['name']}.pdb")
            lipid["atoms"] = sum(1 for line in member.read().decode().splitlines() if line.startswith(("ATOM", "HETATM")))
            assert lipid["atoms"] > 20, lipid["name"]
    out = {"source": f"{version}, memgen.parm",
           "note": "areas per lipid in square angstroms: area_ff from simulations with the AMBER lipid force field (DOPC:X 4:1, 300 K), "
                   "area_exp from experiments where the table has one; the table itself warns that they are initial guesses",
           "lipids": sorted(lipids, key=lambda lipid: (lipid["parameters"], lipid["class"], lipid["name"]))}
    target = Path(__file__).resolve().parent.parent / "nanoflipper" / "data" / "amber_lipids.json"
    target.write_text(json.dumps(out, indent=1) + "\n")
    by = {}
    for lipid in lipids:
        by[(lipid["parameters"], lipid["class"])] = by.get((lipid["parameters"], lipid["class"]), 0) + 1
    print(f"{len(lipids)} lipids written to {target}: {by}")


if __name__ == "__main__":
    main()
