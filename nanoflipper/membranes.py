"""Membranes of known organisms, ready to place: what was measured, and the model the builders can make of it.

Every number here was read in the article it is given with (full text from PubMed Central), and every preset says
what it leaves out. The force fields the builders use do not hold every lipid of a cell: no cardiolipin, no
lysyl-phosphatidylglycerol, no phosphatidylinositol, no glycolipid, no branched or cyclopropane chain, no plasmalogen
(Lipid21, Martini 3.0.0). A preset is therefore a *model* of a membrane, and the distance between the two is written
next to it: ``measured`` is the published composition, ``models`` what each builder places, ``approximations`` what
was replaced or left out and why. Nothing is rounded to make a composition look simpler than what was measured.

A membrane whose defining lipids cannot be built (the inner membrane of mitochondria without cardiolipin), or whose
composition was not found in a source that could be read whole (*Pseudomonas aeruginosa*, the plasma membrane of
yeast), is not offered: see ``NOT_OFFERED``.
"""
from __future__ import annotations

from typing import Any

REFERENCES: dict[str, dict[str, Any]] = {
    "romantsov2009": {
        "authors": "Romantsov T, Guan Z, Wood JM", "year": 2009, "title": "Cardiolipin and the osmotic stress responses of bacteria",
        "journal": "Biochim Biophys Acta 1788(10):2092-100", "pmid": "19539601", "doi": "10.1016/j.bbamem.2009.06.010", "kind": "review"},
    "bogdanov2020": {
        "authors": "Bogdanov M, Pyrshev K, Yesylevskyy S, et al.", "year": 2020,
        "title": "Phospholipid distribution in the cytoplasmic membrane of Gram-negative bacteria is highly asymmetric, dynamic, and "
                 "cell shape-dependent",
        "journal": "Sci Adv 6(23):eaaz6333", "pmid": "32537497", "doi": "10.1126/sciadv.aaz6333", "kind": "article"},
    "bernat2016": {
        "authors": "Bernat P, Paraszkiewicz K, Siewiera P, et al.", "year": 2016,
        "title": "Lipid composition in a strain of Bacillus subtilis, a producer of iturin A lipopeptides that are active against "
                 "uropathogenic bacteria",
        "journal": "World J Microbiol Biotechnol 32(10):157", "pmid": "27550437", "doi": "10.1007/s11274-016-2126-0", "kind": "article"},
    "willdigg2021": {
        "authors": "Willdigg JR, Helmann JD", "year": 2021,
        "title": "Mini Review: Bacterial Membrane Composition and Its Modulation in Response to Stress",
        "journal": "Front Mol Biosci 8:634438", "pmid": "34046426", "doi": "10.3389/fmolb.2021.634438", "kind": "review"},
    "kingston2011": {
        "authors": "Kingston AW, Subramanian C, Rock CO, Helmann JD", "year": 2011,
        "title": "A σW-dependent stress response in Bacillus subtilis that reduces membrane fluidity",
        "journal": "Mol Microbiol 81(1):69-79", "pmid": "21542858", "doi": "10.1111/j.1365-2958.2011.07679.x", "kind": "article"},
    "mishra2014": {
        "authors": "Mishra NN, Bayer AS, Weidenmaier C, et al.", "year": 2014,
        "title": "Phenotypic and genotypic characterization of daptomycin-resistant methicillin-resistant Staphylococcus aureus "
                 "strains: relative roles of mprF and dlt operons",
        "journal": "PLoS One 9(9):e107426", "pmid": "25226591", "doi": "10.1371/journal.pone.0107426", "kind": "article"},
    "lorent2020": {
        "authors": "Lorent JH, Levental KR, Ganesan L, et al.", "year": 2020,
        "title": "Plasma membranes are asymmetric in lipid unsaturation, packing and protein shape",
        "journal": "Nat Chem Biol 16(6):644-652", "pmid": "32367017", "doi": "10.1038/s41589-020-0529-6", "kind": "article",
        "note": "An author correction was published (Nat Chem Biol 16(6):710, doi:10.1038/s41589-020-0564-3); what it changes "
                "could not be read when this table was written: check the published article before relying on a single value."},
}

# what the force fields of the builders cannot make, said once
NO_CARDIOLIPIN = ("Cardiolipin is in neither Lipid21 nor the Martini 3.0.0 lipids. Each cardiolipin is replaced by two "
                  "phosphatidylglycerols: the same two phosphates and four acyl chains (and the same charge when both phosphates "
                  "are ionized), but not one molecule, and none of what cardiolipin does to the curvature of a membrane.")
NO_LYSYL_PG = ("Lysyl-phosphatidylglycerol (cationic) is in neither force field: it is left out, so the model membrane is more "
               "negatively charged than the real one.")
SURROGATE_CHAINS = ("Palmitoyl-oleoyl (16:0/18:1) chains stand for the chains of the cell")


def _row(name: str, ratio: float, stands_for: str) -> dict[str, Any]:
    return {"name": name, "ratio": ratio, "stands_for": stands_for}


_ECOLI = [_row("POPE", 79, "PE, 79 mol%"), _row("POPG", 26, "PG, 18 mol%, and cardiolipin, 4 mol%, as two PG each (18 + 2 × 4)")]
_BSUBTILIS = [
    _row("POPG", 76, "PG, two thirds of the phospholipids (67), and cardiolipin, 3 to 6 % (4.5 taken, the middle), as two PG each "
                     "(67 + 2 × 4.5)"),
    _row("POPE", 26, "PE, 21 to 31 % (26 taken, the middle of the range)")]
_ERYTHROCYTE_OUTER = [
    _row("POPC", 22.2, "PC 16:0-18:2, 22.2 (18:2 replaced by 18:1)"),
    _row("PSM", 22.4, "SM 34:1;2, 22.4 (taken as d18:1/16:0)"),
    _row("OSM", 18.5, "SM 42:2;2, 18.5 (N-acyl 24:1 replaced by 18:1)"),
    _row("SSM", 14.4, "SM 42:1;2, 14.4 (N-acyl 24:0 replaced by 18:0)"),
    _row("PAPC", 9.7, "PC 16:0-20:4, 9.7"),
    _row("SOPC", 8.4, "PC 18:0-18:1, 8.4"),
    _row("DOPC", 2.0, "PC 18:1-18:2, 2.0 (18:2 replaced by 18:1)"),
    _row("SAPS", 1.5, "PS 18:0-20:4, 1.5"),
    _row("CHL1", 66.1, "cholesterol at 40 mol% of the leaflet (two thirds of the 99.1 of phospholipids kept)")]
_ERYTHROCYTE_INNER = [
    _row("PAPS", 33.1, "PS 16:0-20:4, 33.1"),
    _row("OAPE", 24.3, "PE 18:1-20:4, 6.9; PE O-18:1-22:4, 13.7 and PE O-18:2-20:4, 3.7 (plasmalogens as diacyl lipids, 22:4 "
                       "replaced by 20:4, 18:2 by 18:1)"),
    _row("POPC", 20.0, "PC 16:0-18:2, 13.0 (18:2 replaced by 18:1) and PC 16:0-18:1, 7.0"),
    _row("PHPE", 11.9, "PE 16:0-22:6, 11.9"),
    _row("POPE", 4.8, "PE 16:0-18:1, 4.8"),
    _row("DPPC", 2.9, "PC 16:0-16:0, 2.9"),
    _row("PSM", 2.0, "SM 34:1;2, 2.0 (taken as d18:1/16:0)"),
    _row("CHL1", 66.0, "cholesterol at 40 mol% of the leaflet (two thirds of the 99.0 of phospholipids kept)")]

PRESETS: list[dict[str, Any]] = [
    {
        "name": "ecoli_inner", "kind": "organism", "organism": "Escherichia coli",
        "title": "Escherichia coli, inner membrane (exponential growth)",
        "summary": "PE with a quarter of anionic lipid: the usual model of the inner membrane of a Gram-negative bacterium.",
        "measured": [
            {"reference": "romantsov2009", "where": "Table 1",
             "sample": "phospholipids of whole cells in exponential growth, MOPS medium of low osmolality",
             "unit": "mol% of phospholipids", "values": [["PE", 79], ["PG", 18], ["cardiolipin", 4]]},
            {"reference": "romantsov2009", "where": "Table 1",
             "sample": "the same in stationary phase", "unit": "mol% of phospholipids", "values": [["PE", 91], ["PG", 3], ["cardiolipin", 6]]},
            {"reference": "bogdanov2020", "where": "Results",
             "sample": "inner membrane alone, wild type in LB medium, logarithmic phase (steady-state 32P labelling)",
             "unit": "% of phospholipids",
             "values": [["PE", "61 ± 3"]]},
        ],
        "approximations": [
            NO_CARDIOLIPIN,
            f"{SURROGATE_CHAINS}: the commonest PE of the inner membrane is 16:0/16:1 (Bogdanov 2020), and palmitoleoyl (16:1), "
            "cis-vaccenoyl and cyclopropane chains are not in Lipid21.",
            "The whole-cell figures include the inner leaflet of the outer membrane; the inner membrane alone was measured "
            "poorer in PE (61 ± 3 %).",
            "Both leaflets get the same composition, whereas three quarters of the PE of the inner membrane of rod-shaped cells "
            "were found in its cytoplasmic leaflet (Bogdanov 2020).",
        ],
        "models": {"all_atom_scene": {"upper": _ECOLI, "lower": None}, "martini_membrane": {"upper": _ECOLI, "lower": None}},
    },
    {
        "name": "bsubtilis", "kind": "organism", "organism": "Bacillus subtilis",
        "title": "Bacillus subtilis, phospholipids of the membrane (approximate)",
        "summary": "Mostly anionic PG with a quarter of PE. A rough model: only the phospholipids, with chains that are not "
                   "those of the cell.",
        "measured": [
            {"reference": "bernat2016", "where": "Results",
             "sample": "strains DSM 3257 and I'1a, LB medium, 28 °C, 24 h of culture", "unit": "% of phospholipids",
             "values": [["PG", "about two thirds"], ["PE", "21-31"], ["cardiolipin", "3-6"], ["lysyl-PG", "1.1-2.5"]]},
            {"reference": "romantsov2009", "where": "Table 1", "sample": "LB medium, growth phase not reported",
             "unit": "mol% of phospholipids", "values": [["PE", 20], ["PG", 42], ["LPG", 14], ["cardiolipin", 24]]},
            {"reference": "willdigg2021", "where": "text", "sample": "lipids of the cell", "unit": "% of lipids",
             "values": [["phospholipids", "about 70"], ["neutral glucolipids", "about 30"]]},
            {"reference": "kingston2011", "where": "Table 2", "sample": "strain W168, M9 minimal medium with glucose and xylose",
             "unit": "weight % of fatty acids", "values": [["anteiso-branched", "66.0 ± 3.5"], ["iso-branched", "23.5 ± 2.9"],
                                                          ["straight", "10.5 ± 1.0"]]},
        ],
        "approximations": [
            "Only the phospholipids are modelled: the neutral glucolipids, about 30 % of the lipids of the cell, are in "
            "neither force field.",
            "Nine fatty acids in ten of the cell are branched (anteiso and iso); no branched chain is in Lipid21 or in the "
            "Martini 3.0.0 lipids. Palmitoyl-oleoyl (16:0/18:1) chains are used instead, which keeps the bilayer fluid; its "
            "thickness and its packing are not those of the cell.",
            NO_CARDIOLIPIN,
            NO_LYSYL_PG + " It was measured at 1.1 to 2.5 % of the phospholipids (Bernat 2016).",
            "The composition changes much with the strain, the medium and the age of the culture: the two sources above "
            "differ (PG two thirds or 42 %, cardiolipin 3-6 or 24 %), and over three days of culture the ratio of PG to PE of "
            "one strain went from 1.98 to 0.44 (Bernat 2016). The ratios used are the middle of the ranges measured at 24 h.",
        ],
        "models": {"all_atom_scene": {"upper": _BSUBTILIS, "lower": None}, "martini_membrane": {"upper": _BSUBTILIS, "lower": None}},
    },
    {
        "name": "erythrocyte", "kind": "organism", "organism": "Homo sapiens",
        "title": "Human erythrocyte, plasma membrane (asymmetric)",
        "summary": "A mammalian plasma membrane with its two different leaflets: sphingomyelin and PC outside, PS and PE inside, "
                   "40 mol% of cholesterol.",
        "measured": [
            {"reference": "lorent2020", "where": "Table 1", "sample": "exoplasmic leaflet, representative species",
             "unit": "mol% of the phospholipids of the leaflet",
             "values": [["PC 16:0-18:2", 22.2], ["SM 34:1;2", 22.4], ["SM 42:2;2", 18.5], ["SM 42:1;2", 14.4], ["PC 16:0-20:4", 9.7],
                        ["PC 18:0-18:1", 8.4], ["PC 18:1-18:2", 2.0], ["PS 18:0-20:4", 1.5], ["PI 18:0-22:4", 0.9]]},
            {"reference": "lorent2020", "where": "Table 1", "sample": "cytoplasmic leaflet, representative species",
             "unit": "mol% of the phospholipids of the leaflet",
             "values": [["PS 16:0-20:4", 33.1], ["PE O-18:1-22:4", 13.7], ["PC 16:0-18:2", 13.0], ["PE 16:0-22:6", 11.9],
                        ["PE 18:1-20:4", 6.9], ["PC 16:0-18:1", 7.0], ["PE 16:0-18:1", 4.8], ["PE O-18:2-20:4", 3.7],
                        ["PC 16:0-16:0", 2.9], ["SM 34:1;2", 2.0], ["PI 18:0-20:4", 1.0]]},
            {"reference": "lorent2020", "where": "Discussion", "sample": "cholesterol, whole membrane", "unit": "mol% of lipids",
             "values": [["cholesterol", "about 40"]]},
        ],
        "approximations": [
            "Cholesterol is put at 40 mol% in each leaflet, as the authors did in their own simulations: its share of the "
            "whole membrane was measured (about 40 mol%), how it divides between the leaflets was not, and is debated.",
            "The 18:2 chains are replaced by oleoyl (18:1) and the 22:4 chains by arachidonoyl (20:4): Lipid21 has seven "
            "chains (12:0, 14:0, 16:0, 18:0, 18:1, 20:4, 22:6).",
            "The sphingomyelins with a 24-carbon N-acyl chain (a third of the phospholipids of the outer leaflet) get an "
            "18-carbon one: Lipid21 has no longer saturated or mono-unsaturated chain. What such long chains do to a bilayer "
            "is not in the model.",
            "The PE plasmalogens of the inner leaflet (17.4 mol%) become ordinary diacyl PE: Lipid21 has no ether lipid.",
            "Phosphatidylinositol (0.9 and 1.0 mol%) is left out. Glycolipids and phosphoinositides were not measured.",
            "The upper leaflet (z > 0) is the exoplasmic one: turn the protein if its outer side points down.",
            "The rarest lipids are about 1 % of a leaflet: a small box holds no molecule of them (the editor counts the "
            "molecules of each kind).",
        ],
        "models": {"all_atom_scene": {"upper": _ERYTHROCYTE_OUTER, "lower": _ERYTHROCYTE_INNER},
                   "martini_membrane": {"unavailable": "The Martini 3.0.0 lipid file has neither sphingomyelin nor cholesterol."}},
    },
    {
        "name": "popc", "kind": "model", "organism": "",
        "title": "POPC (model membrane)",
        "summary": "One lipid, fluid at room temperature: the reference bilayer of most simulation studies, not the membrane of "
                   "any cell.",
        "measured": [], "approximations": [],
        "models": {"all_atom_scene": {"upper": [_row("POPC", 1, "")], "lower": None},
                   "martini_membrane": {"upper": [_row("POPC", 1, "")], "lower": None}},
    },
    {
        "name": "popc_cholesterol", "kind": "model", "organism": "",
        "title": "POPC with 30 mol% cholesterol (model membrane)",
        "summary": "A simple model of a sterol-rich, more ordered membrane: 7 POPC for 3 cholesterol in both leaflets. A "
                   "composition by definition, not a measurement.",
        "measured": [], "approximations": [],
        "models": {"all_atom_scene": {"upper": [_row("POPC", 7, ""), _row("CHL1", 3, "")], "lower": None},
                   "martini_membrane": {"unavailable": "The Martini 3.0.0 lipid file has no cholesterol."}},
    },
]

NOT_OFFERED = [
    {"membrane": "Staphylococcus aureus",
     "why": "Its phospholipids were measured as PG 69-84 %, lysyl-PG 11-22 % and cardiolipin 5-9 % (three daptomycin-susceptible "
            "clinical isolates; Mishra 2014, Table 4), and about 70 % of its fatty acids are branched (Table 3). Without lysyl-PG "
            "and branched chains the model would be POPG alone, which is not a model of this membrane.",
     "reference": "mishra2014"},
    {"membrane": "Pseudomonas aeruginosa, inner membrane",
     "why": "No measured proportion of its lipid classes was found in an article that could be read whole."},
    {"membrane": "Saccharomyces cerevisiae, plasma membrane",
     "why": "Its inositol-containing sphingolipids are in neither force field, and its composition was only found in part."},
    {"membrane": "Mitochondria, inner membrane", "why": "Cardiolipin, the lipid that sets it apart, cannot be built."},
    {"membrane": "Endoplasmic reticulum", "why": "Only its PC and cholesterol contents were found, not the other classes."},
]


def not_offered() -> list[dict[str, Any]]:
    return [{**item, "reference": citation(item["reference"]) if item.get("reference") else None} for item in NOT_OFFERED]


def citation(key: str) -> dict[str, Any]:
    ref = REFERENCES[key]
    return {"key": key, **ref, "text": f"{ref['authors']} ({ref['year']}) {ref['title']}. {ref['journal']}.",
            "url": f"https://doi.org/{ref['doi']}", "pubmed": f"https://pubmed.ncbi.nlm.nih.gov/{ref['pmid']}/"}


def _leaflets(model: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    upper = [dict(row) for row in model["upper"]]
    return upper, [dict(row) for row in model["lower"]] if model.get("lower") else []


def for_builder(builder: str, allowed: list[str]) -> list[dict[str, Any]]:
    """The presets a builder can place, each with what was measured, the model, what it leaves out and its sources.
    ``allowed``: the lipids this builder places on this server."""
    out = []
    for preset in PRESETS:
        model = preset["models"].get(builder)
        if model is None:
            continue
        entry = {key: preset[key] for key in ("name", "kind", "organism", "title", "summary", "approximations")}
        keys = list(dict.fromkeys(item["reference"] for item in preset["measured"]))
        entry["measured"] = [{**item, "citation": f"{REFERENCES[item['reference']]['authors'].split(',')[0].split(' ')[0]} "
                                                  f"{REFERENCES[item['reference']]['year']}"} for item in preset["measured"]]
        entry["references"] = [citation(key) for key in keys]
        if "unavailable" in model:
            entry.update({"available": False, "reason": model["unavailable"], "lipids_upper": [], "lipids_lower": []})
        else:
            upper, lower = _leaflets(model)
            missing = sorted({row["name"] for row in upper + lower} - set(allowed))
            entry.update({"available": not missing, "lipids_upper": upper, "lipids_lower": lower, "asymmetric": bool(lower),
                          "reason": f"This server does not place {', '.join(missing)}." if missing else ""})
        out.append(entry)
    return out


def get(builder: str, name: str, allowed: list[str]) -> dict[str, Any] | None:
    return next((entry for entry in for_builder(builder, allowed) if entry["name"] == name), None)


def composition(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lipids of a leaflet as a recipe holds them."""
    return [{"name": row["name"], "ratio": float(row["ratio"])} for row in rows]


def same(preset: dict[str, Any], upper: list[dict[str, Any]], lower: list[dict[str, Any]]) -> bool:
    """Whether the two leaflets of a recipe are still those of a preset (a lower leaflet left empty is the upper one)."""
    def key(rows: list[dict[str, Any]]) -> list[tuple[str, float]]:
        return sorted((row["name"], round(float(row["ratio"]), 6)) for row in rows)
    wanted_upper = key(preset["lipids_upper"])
    wanted_lower = key(preset["lipids_lower"]) if preset["lipids_lower"] else wanted_upper
    return key(upper) == wanted_upper and (key(lower) if lower else key(upper)) == wanted_lower


def told(preset: dict[str, Any]) -> list[str]:
    """What the log of a build says of the preset its membrane comes from."""
    lines = [f"Membrane: {preset['title']}"]
    for item in preset["measured"]:
        values = ", ".join(f"{name} {value}" for name, value in item["values"])
        lines.append(f"  measured ({item['citation']}, {item['where']}; {item['sample']}; {item['unit']}): {values}")
    lines += [f"  model: {text}" for text in preset["approximations"]]
    lines += [f"  source: {ref['text']} doi:{ref['doi']}" for ref in preset["references"]]
    return lines
