"""The lipids the builders place, each with what it is: as the tools that place them describe them.

All-atom: the table of PACKMOL-Memgen (AmberTools), kept in ``data/amber_lipids.json`` (written by
``tools/amber_lipids.py``). What the AMBER force field Lipid21 builds is there whole: glycerophospholipids with the
head groups PA, PC, PE, PG and PS and any two of seven chains, seven sphingomyelins, cholesterol. Four more sterols
(ergosterol, sitosterol, stigmasterol, campesterol) come from Lipid_ext, a beta extension distributed with
PACKMOL-Memgen: they are marked experimental wherever they show.

Martini 3: the lipids of the parameter file the lab installed, read from that file with the description its
authors wrote for each.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

_DATA = Path(__file__).parent / "data"
HEAD_NAMES = {"PC": "phosphatidylcholine", "PE": "phosphatidylethanolamine", "PG": "phosphatidylglycerol", "PS": "phosphatidylserine",
              "PA": "phosphatidic acid", "SM": "sphingomyelin"}
EXPERIMENTAL = ("parameters from Lipid_ext, a beta extension distributed with PACKMOL-Memgen: not part of Lipid21 and not "
                "validated as Lipid21 is")


@lru_cache(maxsize=1)
def _amber_table() -> dict[str, Any]:
    return json.loads((_DATA / "amber_lipids.json").read_text())


def amber_source() -> str:
    return _amber_table()["source"]


@lru_cache(maxsize=1)
def amber() -> dict[str, dict[str, Any]]:
    """Every all-atom lipid, by name: full name, class, head group, chains, net charge, area per lipid (nm²) and
    whether its parameters are experimental."""
    out = {}
    for entry in _amber_table()["lipids"]:
        chains = "/".join(tail[1] for tail in entry["tails"])
        experimental = entry["parameters"] != "lipid21"
        if entry["class"] == "sterol":
            short = entry["full_name"]
        elif entry["class"] == "sphingomyelin":
            short = f"sphingomyelin, N-{entry['tails'][1][0]} ({entry['tails'][1][1]})"
        else:
            short = f"{chains} {entry['head']}"
        out[entry["name"]] = {
            "name": entry["name"], "full_name": entry["full_name"], "class": entry["class"], "head": entry["head"],
            "head_name": HEAD_NAMES.get(entry["head"] or "", ""), "tails": entry["tails"], "chains": chains, "short": short,
            "charge": entry["charge"], "atoms": entry["atoms"], "area_nm2": round(entry["area_ff"] / 100, 3),
            "area_exp_nm2": round(entry["area_exp"] / 100, 3) if entry["area_exp"] else None,
            "experimental": experimental, "note": EXPERIMENTAL if experimental else ""}
    return out


def amber_allowed(settings: Any) -> list[str]:
    """The all-atom lipids a scene may hold: all of them, or the ones the administrator named ([builder]
    amber_lipids); the experimental ones only where they are let in ([builder] amber_lipid_ext)."""
    table = amber()
    wanted = [name for name in (getattr(settings, "amber_lipids", None) or table) if name in table]
    if not getattr(settings, "amber_lipid_ext", True):
        wanted = [name for name in wanted if not table[name]["experimental"]]
    return wanted


def amber_catalog(settings: Any) -> dict[str, Any]:
    table = amber()
    return {"source": amber_source(), "force_field": "Lipid21 (AMBER)",
            "note": "Areas per lipid are the ones PACKMOL-Memgen packs with: from simulations with the AMBER lipid force field "
                    "(DOPC with a fifth of the lipid, 300 K). They are starting guesses, used here for the estimates only.",
            "lipids": [table[name] for name in amber_allowed(settings)]}


# ------------------------------------------------------------------ Martini 3
MARTINI_HEADS = {"PC": 0, "PE": 0, "PS": -1, "PA": -1, "PG": -1}


def read_martini(text: str) -> dict[str, dict[str, Any]]:
    """The lipids of a Martini 3 lipid file, by name, each with the title and the description its authors gave it
    and the charge the file states for it."""
    out: dict[str, dict[str, Any]] = {}
    blocks = re.split(r"(?m)^;;;;;; Martini lipid topology for ", text)[1:]
    for block in blocks:
        head_line = block.splitlines()[0]
        found = re.match(r"(.+?)\s*\(([A-Z0-9]{2,8})\)", head_line)
        if not found:
            continue
        title, name = found.group(1).strip(), found.group(2)
        described = re.search(r"(?ms)^; Description:\s*\n(.*?)^; (?:Parameterization|Reference)", block)
        text_lines = [line.lstrip("; ").strip() for line in (described.group(1) if described else "").splitlines() if line.strip(" ;")]
        charge = re.search(r"(?m)^;@INSANE .*charge=(-?\d+(?:\.\d+)?)", block)
        head = name[-2:] if name[-2:] in MARTINI_HEADS else None
        out[name] = {"name": name, "full_name": title, "short": title, "class": "glycerophospholipid" if head else "other", "head": head,
                     "head_name": HEAD_NAMES.get(head or "", ""), "tails": [], "chains": title.rsplit(" ", 1)[0] if head else "",
                     "description": " ".join(text_lines), "charge": int(float(charge.group(1))) if charge else MARTINI_HEADS.get(head or ""),
                     "atoms": None, "area_nm2": None, "area_exp_nm2": None, "experimental": False, "note": ""}
    return out


def martini_catalog(martini_dir: str, file_name: str) -> dict[str, Any]:
    """The Martini 3 lipids of the installed parameter file."""
    path = Path(martini_dir) / file_name if martini_dir else None
    try:
        text = path.read_text(errors="replace") if path else ""
    except OSError:
        text = ""
    version = re.search(r"(?m)^;;;;; Version: (\S+)", text)
    return {"source": f"{file_name}{' ' + version.group(1) if version else ''}" if text else "",
            "force_field": "Martini 3", "note": "Titles and descriptions are those the authors of the file wrote for each lipid: a "
                                                "Martini lipid stands for several atomistic lipids of close chain lengths.",
            "lipids": list(read_martini(text).values())}
