"""The scene editor in a real browser (Chromium driven by Playwright), against a server whose builds use the fake
tools; and the search for the orientation of a protein in a bilayer, run by node on proteins made for the test.

Skipped without Playwright, or without three.js in NANOFLIPPER_VIEWER_DIR (nanoflipper fetch-viewer --dest …).
NANOFLIPPER_CHROMIUM gives the browser to use when it is not the one Playwright installs.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

import pytest

from conftest import make_config
from nanoflipper import ligands, structures
from test_viewdata import MARTINI_TOP, gro

VILLIN = Path(__file__).parent / "data" / "1vii.pdb"
WEB = Path(structures.__file__).parent / "web" / "js"
VIEWER = os.environ.get("NANOFLIPPER_VIEWER_DIR", "")
GL = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]   # WebGL without a graphics card


# ------------------------------------------------- proteins made for the test
def helix(residues: list[str], start: tuple[float, float, float], up: bool, facing: float, chain: str, first: int, serial: int) -> list[str]:
    """An ideal alpha helix along z, as PDB records with N, CA, C, O and CB: 1.5 Å and 100 degrees per residue."""
    lines = []
    for i, name in enumerate(residues):
        angle = math.radians(facing + 100 * i)
        z = start[2] + (1 if up else -1) * 1.5 * i
        for atom, radius, turn, rise in (("N", 1.6, -0.5, -0.9), ("CA", 2.3, 0.0, 0.0), ("C", 1.7, 0.45, 1.0), ("O", 2.0, 0.5, 2.2), ("CB", 3.3, 0.25, -0.4)):
            if atom == "CB" and name == "GLY":
                continue
            x = start[0] + radius * math.cos(angle + turn)
            y = start[1] + radius * math.sin(angle + turn)
            serial += 1
            lines.append(f"ATOM  {serial:>5}  {atom:<3} {name:>3} {chain}{first + i:>4}    {x:8.3f}{y:8.3f}{z + (1 if up else -1) * rise:8.3f}  1.00  0.00           {atom[0]}")
    return lines


def bundle(membrane: bool) -> str:
    """Seven helices in a ring. For a membrane protein, their middle is leucine and valine all around and their
    ends are charged; for a soluble one, charged and polar residues are everywhere outside."""
    lines: list[str] = []
    for k in range(7):
        middle = (["LEU", "VAL", "ILE", "PHE", "ALA", "LEU"] * 4)[:20] if membrane else (["LYS", "GLU", "SER", "ASP", "GLN", "ARG", "LEU"] * 3)[:20]
        residues = ["LYS", "ASP", "ARG"] + middle + ["GLU", "LYS", "ASN"]
        angle = 2 * math.pi * k / 7
        lines += helix(residues, (10 * math.cos(angle), 10 * math.sin(angle), -19.5 if k % 2 == 0 else 19.5), k % 2 == 0, 40 * k, "ABCDEFG"[k], 1,
                       len(lines))
        lines.append("TER")
    return "\n".join(lines) + "\nEND\n"


def orientation(text: str, tmp_path: Path) -> dict | None:
    """What the editor finds for a molecule: the search of scene3d.js, run by node."""
    molecule = structures.prepare_molecule(text)
    module = tmp_path / "scene3d.mjs"
    shutil.copy(WEB / "scene3d.js", module)
    (tmp_path / "molecule.json").write_text(json.dumps({"text": molecule.text(), "center": molecule.report["center_nm"]}))
    script = ("import { readFileSync } from 'node:fs';\n"
              f"import {{ parseMolecule, findMembraneOrientation }} from '{module.as_posix()}';\n"
              f"const given = JSON.parse(readFileSync('{(tmp_path / 'molecule.json').as_posix()}', 'utf8'));\n"
              "const molecule = parseMolecule(given.text, given.center);\n"
              "console.log(JSON.stringify({ found: findMembraneOrientation(molecule), residues: molecule.residues.length, radius: molecule.radius }));\n")
    done = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_orientation_of_a_membrane_protein_is_found_whatever_the_way_its_file_has_it(tmp_path):
    protein = bundle(membrane=True)
    straight = orientation(protein, tmp_path)
    assert straight["residues"] == 7 * 26 and straight["found"] is not None
    normal, offset = straight["found"]["normal"], straight["found"]["offset"]
    assert abs(normal[2]) > math.cos(math.radians(8)) and abs(offset) < 0.35       # the axis of the bundle, its middle
    # the same protein turned and moved: the same belt, seen in the frame of the file
    molecule = structures.prepare_molecule(protein)
    turn = structures.quaternion_from_degrees([63, -41, 128])
    moved = structures.place(molecule, [3.1, -2.2, 4.4], turn)
    turned = orientation(structures._pdb_text([(segment, None) for segment in moved]), tmp_path)
    axis = [row[2] for row in structures.rotation_matrix(turn)]                      # where the turn sends z
    found = turned["found"]["normal"]
    assert abs(sum(a * b for a, b in zip(axis, found))) > math.cos(math.radians(8)) and abs(turned["found"]["offset"]) < 0.35
    assert turned["found"]["score"] == pytest.approx(straight["found"]["score"], rel=0.1)
    # a protein with nothing hydrophobic to bury has no place in a bilayer
    assert orientation(bundle(membrane=False), tmp_path)["found"] is None
    assert orientation(VILLIN.read_text(), tmp_path)["found"] is None


# ------------------------------------------------------------------ browser
def browser_reason() -> str:
    import importlib.util

    if importlib.util.find_spec("playwright") is None:
        return "needs the Python package playwright"
    if not VIEWER or not (Path(VIEWER) / "three" / "three.module.js").is_file():
        return "needs three.js: nanoflipper fetch-viewer --dest DIR, then NANOFLIPPER_VIEWER_DIR=DIR"
    return ""


@pytest.fixture
def server(request, tmp_path, fakes, monkeypatch):
    """A nanoflipper server on a free port, its builds run by the fake tools; yields its address."""
    import uvicorn

    more = request.node.get_closest_marker("builder_settings")

    from nanoflipper.server.app import create_app

    monkeypatch.setenv("FAKE_GMX_SLEEP", "0.05")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = make_config(tmp_path, builder={"ambertools": True, "amber_python": "amber-python", **(more.kwargs if more else {})},
                         server={"viewer_dir": VIEWER, "host": "127.0.0.1", "port": port})
    config.scheduler_interval = 0.2
    app = create_app(config)
    app.state.manager.create_project("Scenes", owner="")
    runner = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    for _ in range(100):
        if runner.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    runner.should_exit = True
    thread.join(timeout=10)
    manager = app.state.manager
    for sim in manager.db.list_simulations(statuses=("launched", "running")):
        manager.lanes[sim["lane"]].kill(sim)


@pytest.fixture
def page(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=GL, executable_path=os.environ.get("NANOFLIPPER_CHROMIUM") or None)
        page = browser.new_page(viewport={"width": 1500, "height": 950})
        page.errors = []
        page.on("console", lambda message: page.errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: page.errors.append(str(error)))
        page.set_default_timeout(20000)
        page.goto(f"{server}/#/projects/P1/scene")
        page.wait_for_selector(".scene-canvas canvas")
        yield page
        browser.close()


def numbers(page) -> list[float]:
    """Position (nm) then rotation (degrees) of the selected molecule, as the panel shows them."""
    return [float(value) for value in page.eval_on_selector_all(".scene-numbers input", "els => els.map(e => e.value)")]


def objects(page) -> int:
    return page.locator(".scene-objects li button.scene-object").count()


browser = pytest.mark.skipif(bool(browser_reason()), reason=browser_reason() or "browser")


@browser
def test_molecules_are_added_moved_and_turned_in_the_editor(page):
    assert "No molecule" in page.text_content(".scene-status") and "bilayer" in page.text_content(".scene-status")
    page.set_input_files("input[type=file]", str(VILLIN))
    page.wait_for_selector(".scene-objects li.on")
    assert objects(page) == 1 and "36 residues" in page.text_content(".scene-objects")
    x, y, z = numbers(page)[:3]
    assert (x, y) == (0, 0) and z > 2.3 + 1.0                       # a soluble protein is put in the water, above the bilayer
    # with the keyboard, in the scene
    page.locator(".scene-canvas").focus()
    for _ in range(3):
        page.keyboard.press("ArrowRight")
    page.keyboard.press("PageUp")
    assert numbers(page)[:3] == [pytest.approx(0.3), 0, pytest.approx(z + 0.1)]
    # by its numbers
    page.fill('.scene-numbers input[aria-label="Position along y, in nm"]', "1.5")
    page.fill('.scene-numbers input[aria-label="Rotation about z, in degrees"]', "90")
    assert numbers(page) == [pytest.approx(0.3), 1.5, pytest.approx(z + 0.1), 0, 0, 90]
    # with the mouse: the red arrow of the handles moves it along x
    page.wait_for_timeout(500)
    handle = page.evaluate("""() => {
      const canvas = document.querySelector('.scene-canvas canvas');
      const copy = document.createElement('canvas');
      copy.width = canvas.width; copy.height = canvas.height;
      const context = copy.getContext('2d');
      context.drawImage(canvas, 0, 0);
      const data = context.getImageData(0, 0, copy.width, copy.height).data;
      let sx = 0, sy = 0, n = 0;
      for (let y = 0; y < copy.height; y += 1) for (let x = 0; x < copy.width; x += 1) {
        const i = 4 * (y * copy.width + x);
        if (data[i] > 230 && data[i + 1] < 40 && data[i + 2] < 40) { sx += x; sy += y; n += 1; }
      }
      const rect = canvas.getBoundingClientRect();
      return n ? [rect.left + (sx / n) * rect.width / copy.width, rect.top + (sy / n) * rect.height / copy.height] : null;
    }""")
    assert handle, "the handles of the selected molecule are not drawn"
    page.mouse.move(*handle)
    page.mouse.down()
    page.mouse.move(handle[0] + 40, handle[1], steps=5)
    page.mouse.move(handle[0] + 80, handle[1], steps=5)
    page.mouse.up()
    page.wait_for_timeout(500)
    dragged = numbers(page)
    assert dragged[0] > 0.8 and dragged[1:3] == [1.5, pytest.approx(z + 0.1)]       # along x only
    # undo, redo
    page.click('button:has-text("Undo")')
    assert numbers(page)[0] == pytest.approx(0.3)
    page.click('button:has-text("Redo")')
    assert numbers(page)[0] == pytest.approx(dragged[0])
    # a copy, put on top of the original: said before any build; removed with the keyboard
    page.click('.scene-objects li.on button[title^="Duplicate"]')
    page.wait_for_function("document.querySelectorAll('.scene-objects li button.scene-object').length === 2")
    page.fill('.scene-numbers input[aria-label="Position along x, in nm"]', str(dragged[0]))
    page.wait_for_selector(".scene-panel .alert.warn")
    assert "on top of each other" in page.text_content(".scene-panel .alert.warn")
    page.locator(".scene-canvas").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("document.querySelectorAll('.scene-objects li button.scene-object').length === 1")
    page.wait_for_function("document.querySelectorAll('.scene-panel .alert.warn').length === 0")
    assert page.errors == []


@browser
def test_the_scene_of_the_editor_is_built_and_opened_again(page, server):
    page.set_input_files("input[type=file]", str(VILLIN))
    page.wait_for_selector(".scene-objects li.on")
    with_bilayer = page.text_content(".scene-status")
    # a lipid is found by searching among those the builder places, each with what it is
    page.click('.scene-panel button:has-text("Add a lipid") >> nth=0')
    page.fill('.lipid-editor[data-field="lipids_upper"] input[type="search"]', "cholesterol")
    assert page.text_content('.lipid-editor[data-field="lipids_upper"] .lipid-result[data-lipid="CHL1"]').startswith("CHL1cholesterol")
    page.click('.lipid-editor[data-field="lipids_upper"] .lipid-result[data-lipid="CHL1"]')
    assert "CHL1" in page.text_content(".scene-legend >> nth=-1")
    page.uncheck("#s-membrane")
    page.wait_for_function("!document.querySelector('.scene-status').textContent.includes('bilayer')")
    page.check("#s-membrane")
    assert page.text_content(".scene-status").split(" · about")[0] == with_bilayer.split(" · about")[0]     # the same box, other lipids in it
    page.fill('.scene-numbers input[aria-label="Position along z, in nm"]', "5")
    page.click('summary:has-text("Protocol")')
    page.fill("#s-production_ns", "2")
    page.fill("#s-title", "Villin over a bilayer")
    page.click('button:has-text("Build")')
    page.wait_for_function("/#\\/projects\\/P1\\/S\\d+$/.test(location.hash)")
    page.wait_for_selector(".chip.completed", timeout=60000)
    assert "Villin over a bilayer" in page.text_content(".page-head")
    import httpx

    build = httpx.get(f"{server}/api/projects/P1/simulations/S1").json()
    recipe = build["spec"]["recipe"]
    assert [step["name"] for step in build["steps"]] == ["molecules", "membrane", "topology", "convert", "check"]
    assert recipe["objects"][0]["position"] == [0, 0, 5] and recipe["production_ns"] == 2
    assert [lipid["name"] for lipid in recipe["lipids_upper"]] == ["POPC", "CHL1"]
    # back in the editor, with the scene of the build
    page.click('a:has-text("Edit a copy of the scene")')
    page.wait_for_selector(".scene-canvas canvas")
    page.wait_for_function("document.querySelectorAll('.scene-objects li button.scene-object').length === 1")
    assert page.input_value("#s-title") == "Villin over a bilayer" and page.is_checked("#s-membrane")
    page.click(".scene-object")
    assert numbers(page)[:3] == [0, 0, 5]
    assert page.errors == []


@browser
def test_a_small_molecule_follows_the_protein_whose_file_holds_it(page, server):
    import httpx

    page.uncheck("#s-membrane")
    page.set_input_files("input[type=file]", str(VILLIN))
    page.wait_for_selector(".scene-objects li.on")
    # benzamidine, written in the coordinates of the file of the protein: 1.95 nm from its middle along x
    ligand = ligands.read_ligand((Path(__file__).parent / "data" / "benzamidine.sdf").read_text())
    middle = structures.prepare_molecule(VILLIN.read_text()).center
    shift = [middle[i] + (19.5, 2.0, 1.0)[i] - ligand.center[i] for i in range(3)]
    moved = [(name, element, x + shift[0], y + shift[1], z + shift[2]) for name, element, x, y, z in ligand.atoms]
    page.set_input_files("input[type=file]", files=[{"name": "ben.pdb", "mimeType": "chemical/x-pdb",
                                                    "buffer": (ligands.pdb_records(moved, "BEN", 1) + "END\n").encode()}])
    page.wait_for_function("document.querySelectorAll('.scene-objects li button.scene-object').length === 2")
    page.wait_for_selector(".scene-objects li.attached")
    assert "follows it" in page.text_content(".toast") and "C7H9N2" in page.text_content(".scene-objects li.attached")
    # moving and turning the protein takes its ligand along
    page.click(".scene-objects li:not(.attached) .scene-object")
    page.fill('.scene-numbers input[aria-label="Position along x, in nm"]', "2")
    page.fill('.scene-numbers input[aria-label="Rotation about z, in degrees"]', "90")
    page.click(".scene-objects li.attached .scene-object")
    assert numbers(page)[:3] == [pytest.approx(2 - 0.2, abs=0.01), pytest.approx(1.95, abs=0.01), pytest.approx(0.1, abs=0.01)]
    assert page.is_disabled('.scene-numbers input[aria-label="Position along x, in nm"]')          # it has no place of its own
    assert page.input_value("#s-charge") == "0"                                                    # a PDB file gives no charge
    page.fill("#s-charge", "1")
    page.fill("#s-title", "Villin and its ligand")
    page.click('button:has-text("Build")')
    page.wait_for_function("/#\\/projects\\/P1\\/S\\d+$/.test(location.hash)")
    page.wait_for_selector(".chip.completed", timeout=60000)
    build = httpx.get(f"{server}/api/projects/P1/simulations/S1").json()
    recipe = build["spec"]["recipe"]
    assert [step["name"] for step in build["steps"]] == ["ligands", "topology", "convert", "check"]
    assert recipe["objects"][1]["attached_to"] == "1vii" and recipe["ligand_charges"] == {"ben": 1}
    assert recipe["objects"][1]["position"] == pytest.approx([1.8, 1.95, 0.1], abs=0.01)
    # the page of the build tells the recipe in words: the charge of the small molecule, the builder by its title
    facts = page.text_content(".page dl.kv")
    assert "ligand charges: ben +1" in facts and "[object Object]" not in facts and "All-atom scene" in facts
    # set free, it keeps its place and takes a position of its own
    page.click('a:has-text("Edit a copy of the scene")')
    page.wait_for_selector(".scene-objects li.attached")
    page.click(".scene-objects li.attached .scene-object")
    page.select_option("#s-attach", "")
    page.wait_for_function("document.querySelectorAll('.scene-objects li.attached').length === 0")
    assert not page.is_disabled('.scene-numbers input[aria-label="Position along x, in nm"]')
    assert numbers(page)[:3] == [pytest.approx(1.8, abs=0.01), pytest.approx(1.95, abs=0.01), pytest.approx(0.1, abs=0.01)]
    assert page.errors == []


@browser
def test_the_states_of_a_protein_are_set_by_pka_from_its_panel(page):
    page.set_input_files("input[type=file]", str(VILLIN))
    page.wait_for_selector(".scene-objects li.on")
    before = numbers(page)
    assert "charge +2" in page.text_content(".scene-panel")
    page.fill('input[aria-label="pH"]', "1.5")
    page.click('button:has-text("States by pKa")')
    page.wait_for_selector(".toast.ok")
    assert "becomes GLH" in page.text_content(".toast.ok")
    page.wait_for_function("document.querySelector('.scene-panel').textContent.includes('not in their usual state')")
    assert "charge +2" not in page.text_content(".scene-panel") and numbers(page) == before        # the same place, other names
    assert objects(page) == 1 and page.errors == []


@browser
def test_a_simulation_is_analysed_from_its_page(page, server, inputs):
    import httpx

    made = httpx.post(f"{server}/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True}).json()
    for _ in range(200):
        if httpx.get(f"{server}/api/projects/P1/simulations/{made['uid']}").json()["status"] == "completed":
            break
        time.sleep(0.1)
    page.goto(f"{server}/#/projects/P1/{made['uid']}")
    page.click('button:has-text("Analyse")')
    page.wait_for_function("/#\\/projects\\/P1\\/S2$/.test(location.hash)")
    page.wait_for_selector(".chip.completed", timeout=60000)
    page.wait_for_selector(".plots figure")
    titles = page.eval_on_selector_all(".plots figure figcaption > b", "els => els.map(e => e.textContent)")
    assert titles == ["RMSD of the backbone", "Radius of gyration", "Fluctuation of each residue", "Density across the bilayer"]
    assert "between its two layers of phosphates" in page.text_content(".alert.info") and "Analysis of" in page.text_content(".page")
    page.click('button[role=tab]:has-text("Film")')
    page.wait_for_selector("iframe.viewer-frame")
    assert "mode=film" in page.get_attribute("iframe.viewer-frame", "src")
    # its simulation lists it
    page.goto(f"{server}/#/projects/P1/{made['uid']}")
    page.wait_for_function("document.querySelector('.page') && document.querySelector('.page').textContent.includes('Analyses')")
    assert "S2 step10_npt (completed)" in page.text_content(".page")


@browser
def test_replicas_are_asked_from_the_page_of_a_simulation(page, server, inputs):
    import httpx

    (inputs / "step2_nvt.mdp").write_text("integrator = md\ndt = 0.002\nnsteps = 5000\ngen_vel = yes\ngen_seed = 7\n")
    made = httpx.post(f"{server}/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs)}).json()
    page.goto(f"{server}/#/projects/P1/{made['uid']}")
    page.click('.actions button:has-text("Replicas")')
    page.fill("#f-count", "3")
    assert page.is_checked("#f-queue")
    page.click('button:has-text("Create the replicas")')
    # what was changed in the copies is said in a dialog that stays
    page.wait_for_selector(".modal ul.notes li")
    assert "S2, S3, S4 created and queued" in page.text_content(".modal h3")
    assert "step2_nvt.mdp: gen_seed = 7 set to -1" in page.text_content(".modal ul.notes")
    page.click('.modal-foot button:has-text("OK")')
    page.wait_for_function("document.querySelector('.page').textContent.includes('Replicas')")
    page.wait_for_function("['S2', 'S3', 'S4'].every((uid) => document.querySelector('.page dl.kv').textContent.includes(uid))")
    for _ in range(300):
        if all(httpx.get(f"{server}/api/projects/P1/simulations/S{n}").json()["status"] == "completed" for n in (2, 3, 4)):
            break
        time.sleep(0.1)
    page.goto(f"{server}/#/projects/P1/S3")
    page.wait_for_function("document.querySelector('.page') && document.querySelector('.page').textContent.includes('Replica of')")
    row = page.text_content(".page dl.kv")
    assert "S1 (the first run, not queued)" in row and "S2 (completed)" in row and "S4 (completed)" in row
    # a number that makes no sense stays in the dialog, with its reason
    page.click('.actions button:has-text("Replicas")')
    page.fill("#f-count", "0")
    page.click('button:has-text("Create the replicas")')
    page.wait_for_selector(".modal .alert.error:not([hidden])")
    assert "from 1 to 20" in page.text_content(".modal .alert.error")


@browser
def test_replicas_are_compared_and_a_chart_is_saved_as_a_figure(page, server, inputs):
    import httpx

    httpx.post(f"{server}/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True})
    httpx.post(f"{server}/api/projects/P1/simulations/S1/replicas", json={"count": 1, "queue": True})
    for _ in range(300):
        if all(httpx.get(f"{server}/api/projects/P1/simulations/{uid}").json()["status"] == "completed" for uid in ("S1", "S2")):
            break
        time.sleep(0.1)
    page.goto(f"{server}/#/projects/P1/S1")
    page.click('button[role=tab]:has-text("Replicas")')
    page.wait_for_selector("table.data tbody tr >> nth=1")
    assert "Compared on step10_npt: 0 of them have a completed analysis of it." in page.text_content(".page")
    assert "No replica has a completed analysis of this step yet" in page.text_content(".page")
    page.click('button:has-text("Analyse them all")')
    page.wait_for_selector(".plots figure", timeout=60000)
    page.wait_for_function("document.querySelectorAll('table.data tbody tr td:nth-child(4) a').length === 2", timeout=60000)
    rows = page.eval_on_selector_all("table.data tbody tr", "rows => rows.map(r => [...r.children].map(c => c.textContent.trim()))")
    assert [row[0] for row in rows] == ["S1 first run", "S2"] and [row[3] for row in rows] == ["S3", "S4"]
    foot = page.text_content("table.data tfoot")
    assert "Mean between the replicas" in foot and "±" in foot
    figure = page.locator("#content .plots figure").filter(has_text="RMSD of the backbone")
    assert figure.locator(".plot-legend").text_content().count("S") == 2          # one entry for each replica, named
    with page.expect_download() as download:
        figure.locator('button:has-text("SVG")').click()
    saved = Path(download.value.path()).read_text()
    assert download.value.suggested_filename == "RMSD_of_the_backbone.svg" and saved.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert 'xmlns="http://www.w3.org/2000/svg"' in saved and "RMSD of the backbone (nm)" in saved and ">S1<" in saved and ">S2<" in saved
    assert saved.count("<path") == 2 and 'stroke="rgb(' in saved and "var(--" not in saved       # the colours are written, not named


@browser
def test_a_simulation_is_benchmarked_and_a_setting_is_kept(page, server, inputs):
    import httpx

    httpx.post(f"{server}/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True,
                                                              "resources": {"num_cpus": 8, "num_gpus": 0}})
    for _ in range(300):
        if httpx.get(f"{server}/api/projects/P1/simulations/S1").json()["status"] == "completed":
            break
        time.sleep(0.1)
    page.goto(f"{server}/#/projects/P1/S1")
    page.click('.actions button:has-text("Benchmark")')
    page.fill("#f-seconds", "10")
    page.click('button:has-text("Run the benchmark")')
    page.wait_for_function("/#\\/projects\\/P1\\/S2$/.test(location.hash)")
    page.wait_for_selector(".chip.completed", timeout=60000)
    page.wait_for_function("document.querySelectorAll('#content table.data tbody tr td.num b').length === 6")
    rows = page.eval_on_selector_all("#content table.data tbody tr", "rows => rows.map(r => [...r.children].map(c => c.textContent.trim()))")
    assert [row[0].split("mdrun")[0] for row in rows] == ["As it runs now", "One rank, all the threads", "2 ranks of 4 threads", "4 ranks of 2 threads",
                                                          "2 simulations side by side", "4 simulations side by side"]
    assert rows[0][1] == "100" and rows[0][4] == "in use" and rows[2][1] == "99" and rows[2][2] == "× 0.99" and rows[2][4] == "Use"
    assert rows[5][1] == "238 in total (59.5 + 59.5 + 59.5 + 59.5)" and rows[5][4] == ""         # not a setting of one simulation
    told = page.text_content("#content .alert.info")
    assert "Fastest for one simulation: as it runs now, 100 ns/day, which is what it runs with now" in told
    assert "Most in total: 4 simulations side by side, 238 ns/day together (× 2.38). Simulations run side by side" in told
    assert "Each setting ran step10_npt of S1 for 10 s on local, with 8 CPU threads and 0 GPUs." in page.text_content("#content")
    # a setting is kept for the simulation
    page.click('#content table.data tbody tr:nth-child(3) button:has-text("Use")')
    assert page.is_checked("#f-family")
    page.click('button:has-text("Use this setting")')
    page.wait_for_function("document.querySelector('#content table.data tbody tr:nth-child(3) td.actions').textContent.trim() === 'in use'")
    assert page.text_content("#content table.data tbody tr:nth-child(1) td.actions").strip() == "Back to this"
    page.goto(f"{server}/#/projects/P1/S1")
    page.wait_for_function("document.querySelector('.page dl.kv') && document.querySelector('.page dl.kv').textContent.includes('mdrun settings')")
    facts = page.text_content(".page dl.kv")
    assert "-ntmpi 2 -ntomp 4 · 99 ns/day in the benchmark S2" in facts and "S2 step10_npt on local (completed)" in facts


@browser
def test_a_scene_in_water_takes_an_octahedron_and_a_longer_time_step(page, server):
    import httpx

    page.set_input_files("input[type=file]", str(VILLIN))
    page.wait_for_selector(".scene-objects li.on")
    assert page.query_selector("#s-box_shape") is None                   # with a bilayer the box is rectangular: nothing to choose
    page.uncheck("#s-membrane")
    page.wait_for_selector("#s-box_shape")
    cube = page.text_content(".scene-status")
    assert "box " in cube and "octahedron" not in cube
    page.select_option("#s-box_shape", "octahedron")
    page.wait_for_function("document.querySelector('.scene-status').textContent.includes('octahedron of')")
    lines = page.eval_on_selector_all("ul.estimate li", "els => els.map(e => e.textContent)")
    assert lines[0].startswith("Box: a truncated octahedron, about ") and "between a molecule and its images" in lines[0]
    assert any(line.startswith("A cube with the same distance between images would hold about ") for line in lines)
    atoms = lambda text: int(text.split("about ")[-1].split(" atoms")[0].replace(",", ""))                # noqa: E731
    assert 0.70 < atoms(page.text_content(".scene-status")) / atoms(cube) < 0.82                           # a quarter less
    # a bilayer takes the rectangular box back, whatever was chosen
    page.check("#s-membrane")
    page.wait_for_function("!document.querySelector('.scene-status').textContent.includes('octahedron')")
    page.uncheck("#s-membrane")
    page.wait_for_function("document.querySelector('.scene-status').textContent.includes('octahedron of')")
    page.click('summary:has-text("Protocol")')
    page.select_option("#s-time_step", "4")
    page.fill("#s-title", "Villin in an octahedron")
    page.click('button:has-text("Build")')
    page.wait_for_function("/#\\/projects\\/P1\\/S\\d+$/.test(location.hash)")
    page.wait_for_selector(".chip.completed", timeout=60000)
    build = httpx.get(f"{server}/api/projects/P1/simulations/S1").json()
    recipe = build["spec"]["recipe"]
    assert recipe["box_shape"] == "octahedron" and recipe["time_step"] == 4 and recipe["scene"]["box_shape"] == "octahedron"
    assert "not rectangular" in page.text_content(".page dl.kv") and "between periodic images" in page.text_content(".page dl.kv")
    assert page.errors == []


@browser
@pytest.mark.builder_settings(packmol_memgen="packmol-memgen-that-is-not-there", tleap="tleap-that-is-not-there")
def test_the_editor_says_before_the_build_which_programs_are_missing(page, server):
    page.wait_for_selector(".tools-notice:not([hidden])")
    told = page.text_content(".tools-notice")
    assert "A build would stop at once on lane local: these programs were not found on its machine." in told
    assert "tleap-that-is-not-there — tleap, of AmberTools" in told and "packmol-memgen-that-is-not-there — packmol-memgen" in told
    assert "What to do: AmberTools must be in the PATH of the build jobs" in told and told.count("What to do:") == 1
    # and a build launched all the same says the same thing on its page, not an exit code
    page.set_input_files("input[type=file]", str(VILLIN))
    page.wait_for_selector(".scene-objects li.on")
    page.click('button:has-text("Build")')
    page.wait_for_function("/#\\/projects\\/P1\\/S\\d+$/.test(location.hash)")
    page.wait_for_selector(".chip.failed", timeout=60000)
    page.wait_for_selector(".page .alert.error:not([hidden])")
    error = page.text_content(".page .alert.error")
    assert "tleap, of AmberTools (tleap-that-is-not-there) was not found on" in error and "exit code" not in error


@browser
def test_nothing_is_said_when_the_programs_of_the_builder_are_there(page, server):
    page.wait_for_selector(".scene-canvas canvas")
    page.wait_for_timeout(600)
    assert page.query_selector(".tools-notice:not([hidden])") is None


@browser
def test_a_known_membrane_fills_the_leaflets_and_says_where_it_comes_from(page, server):
    import httpx

    # the six steps of the panel, each with what it holds now next to its title
    assert page.eval_on_selector_all(".scene-panel details.step .step-title", "els => els.map(e => e.textContent)") == [
        "Molecules", "Membrane", "Box and water", "Force field, water and ions", "Simulation protocol", "Check and build"]
    page.wait_for_function("document.querySelector('[data-step=model] .step-sum').textContent.includes('ff14SB')")
    assert page.text_content("[data-step=model] .step-sum") == "ff14SB · TIP3P · 0.15 mol/L Na+ Cl-"
    assert page.text_content("[data-step=membrane] .step-sum") == "POPC 1"
    # a known membrane is read before it is taken: what was measured, the model, what it leaves out, the article
    page.select_option("#s-known-membrane", "ecoli_inner")
    card = page.text_content(".preset-card")
    assert "PE 79, PG 18, cardiolipin 4 — mol% of phospholipids" in card and "Romantsov 2009, Table 1" in card
    assert "PG, 18 mol%, and cardiolipin, 4 mol%, as two PG each (18 + 2 × 4)" in card and "Cardiolipin is in neither Lipid21" in card
    assert page.get_attribute('.preset-card a[href^="https://doi.org/"]', "href") == "https://doi.org/10.1016/j.bbamem.2009.06.010"
    assert "Staphylococcus aureus" in page.text_content(".preset-missing")
    page.click('button:has-text("Use this membrane")')
    page.wait_for_function("document.querySelector('[data-step=membrane] .step-sum').textContent.startsWith('Escherichia coli')")
    rows = page.eval_on_selector_all('.lipid-editor[data-field="lipids_upper"] .lipid-row', "els => els.map(e => e.dataset.lipid + ' ' + e.querySelector('input').value)")
    assert rows == ["POPE 79", "POPG 26"]
    assert "16:0/18:1 PE · neutral" in page.text_content('.lipid-row[data-lipid="POPE"]') and "charge -1" in page.text_content('.lipid-row[data-lipid="POPG"]')
    page.wait_for_function("document.querySelector('.lipid-row[data-lipid=POPG] .lipid-share').textContent.includes('molecules')")
    assert page.text_content('.lipid-row[data-lipid="POPG"] .lipid-share').startswith("25 %, about ")
    assert "The leaflets are those of: Escherichia coli" in page.text_content(".preset-follows")
    assert any(line.startswith("Net charge of the bilayer: -") for line in page.eval_on_selector_all("ul.estimate li", "els => els.map(e => e.textContent)"))
    # the server reads the recipe as the person goes: here it has a note, no warning
    page.wait_for_selector('.build-check [data-advice="note"]')
    assert "Escherichia coli, inner membrane" in page.text_content('.build-check [data-advice="note"]')
    assert page.eval_on_selector_all(".build-stages li", "els => els.length") == [4] or page.locator(".build-stages li").count() == 4
    page.fill("#s-title", "Inner membrane")
    page.fill("#s-threads", "2")
    page.click('button:has-text("Build")')
    page.wait_for_function("/#\\/projects\\/P1\\/S\\d+$/.test(location.hash)")
    build = httpx.get(f"{server}/api/projects/P1/simulations/S1").json()
    recipe = build["spec"]["recipe"]
    assert recipe["membrane_preset"] == "ecoli_inner" and recipe["lipids_upper"] == [{"name": "POPE", "ratio": 79.0}, {"name": "POPG", "ratio": 26.0}]
    assert build["resources"]["num_cpus"] == 2
    assert page.errors == []


@browser
def test_what_science_advises_against_is_shown_before_the_build(page, server):
    import httpx

    # every setting says what it is for: a first sentence, the rest on demand
    page.click('summary:has-text("Force field, water and ions")')
    help_text = page.locator("#s-force_field").locator("xpath=..").locator(".help")
    assert help_text.inner_text().startswith("ff14SB is the long-standing AMBER protein force field") and "ff19SB is its successor" not in help_text.inner_text()
    help_text.locator("button.help-toggle").click()
    assert "ff19SB is its successor" in help_text.inner_text() and help_text.locator("button.help-toggle").get_attribute("aria-expanded") == "true"
    assert page.eval_on_selector_all("#s-water option", "els => els.map(e => e.textContent)") == ["TIP3P", "OPC (4 sites)", "OPC3"]
    page.select_option("#s-force_field", "ff19SB")
    # a leaflet changed by hand: the ergosterol of Lipid_ext, whose parameters are experimental
    page.click('.scene-panel button:has-text("Add a lipid") >> nth=0')
    page.click('.lipid-editor[data-field="lipids_upper"] .lipid-filters button:has-text("sterols")')
    assert page.eval_on_selector_all('.lipid-editor[data-field="lipids_upper"] .lipid-result', "els => els.map(e => e.dataset.lipid)") == [
        "CHL1", "CAM", "ERG", "SIT", "STI"]
    assert "experimental parameters" in page.text_content('.lipid-result[data-lipid="ERG"]')
    page.click('.lipid-editor[data-field="lipids_upper"] .lipid-result[data-lipid="ERG"]')
    page.fill("#s-title", "A bilayer with ergosterol")
    page.click('button:has-text("Build")')
    # nothing is launched yet: the warnings are shown, and the button says what a second click does
    page.wait_for_selector('.build-check [data-advice="warning"]')
    warnings = page.eval_on_selector_all('.build-check [data-advice="warning"]', "els => els.map(e => e.textContent)")
    assert any(text.startswith("ff19SB with TIP3P water") for text in warnings) and any(text.startswith("ERG: parameters from Lipid_ext") for text in warnings)
    assert page.text_content(".scene-panel button.primary") == "Build anyway" and "/scene" in page.evaluate("location.hash")
    assert httpx.get(f"{server}/api/projects/P1").json()["status_counts"] == {}
    # a change of the recipe is read again
    page.select_option("#s-force_field", "ff14SB")
    page.wait_for_function("document.querySelector('.scene-panel button.primary').textContent === 'Build'")
    page.click('button:has-text("Build")')
    page.wait_for_function("document.querySelector('.scene-panel button.primary').textContent === 'Build anyway'")
    assert len(page.eval_on_selector_all('.build-check [data-advice="warning"]', "els => els.map(e => e.textContent)")) == 1
    page.click('button:has-text("Build anyway")')
    page.wait_for_function("/#\\/projects\\/P1\\/S\\d+$/.test(location.hash)")
    recipe = httpx.get(f"{server}/api/projects/P1/simulations/S1").json()["spec"]["recipe"]
    assert recipe["force_field"] == "ff14SB" and recipe["scene"]["lipid_ext"] == ["ERG"] and recipe["membrane_preset"] == ""
    assert page.errors == []


@browser
def test_the_wizard_describes_its_settings_and_checks_the_recipe(page, server):
    page.goto(f"{server}/#/projects/P1/build")
    page.wait_for_selector("#b-file")
    # each setting says what it is for, and the choices have names a person reads
    assert page.eval_on_selector_all("#b-thermostat option", "els => els.map(e => e.textContent)") == ["V-rescale", "Nose-Hoover"]
    assert page.eval_on_selector_all("#b-box_type option", "els => els.map(e => e.textContent)")[0] == "Rhombic dodecahedron"
    assert page.locator("#b-box_distance").locator("xpath=..").locator(".help").inner_text().startswith("Water between the protein and the edge of the box.")
    page.set_input_files("#b-file", str(VILLIN))
    # the server reads the recipe as the person goes
    page.wait_for_selector('.build-check [data-advice="none"]')
    assert page.locator(".build-stages li").count() == 6
    page.select_option("#b-barostat", "parrinello-rahman")
    page.wait_for_selector('.build-check [data-advice="none"]')
    assert page.errors == []
    # how mdrun uses the machine is chosen when a simulation is created, each setting described
    page.goto(f"{server}/#/projects/P1")
    page.click('button:has-text("New simulation")')
    page.wait_for_function("document.querySelectorAll('#ns-mdrun option').length > 1")
    # the lane of the tests has no GPU: the settings are those of a run on the CPU
    assert page.eval_on_selector_all("#ns-mdrun option", "els => els.map(e => e.textContent)")[:2] == ["As the lane is set", "One rank, all the threads"]
    page.eval_on_selector("#ns-mdrun", "el => { el.value = 'one_rank'; el.dispatchEvent(new Event('change')); }")
    assert "One process with all its threads" in page.text_content("#ns-mdrun ~ .help") and "(mdrun -ntmpi 1 -ntomp " in page.text_content("#ns-mdrun ~ .help")
    assert page.errors == []


# ------------------------------------------------------------------ the 3D viewer
def xtc(frames: list[list[tuple[float, float, float]]], every_ps: float) -> bytes:
    """A trajectory in the .xtc format, as GROMACS writes it for nine atoms or fewer: coordinates not compressed."""
    out = b""
    for i, atoms in enumerate(frames):
        out += struct.pack(">iiif", 1995, len(atoms), i * 5000, i * every_ps) + struct.pack(">9f", 6, 0, 0, 0, 6, 0, 0, 0, 6)
        out += struct.pack(">i", len(atoms)) + struct.pack(f">{3 * len(atoms)}f", *(value for atom in atoms for value in atom))
    return out


def viewer_idle(page) -> None:
    page.wait_for_function("window.nanoflipperScene && window.nanoflipperScene.components.size > 0 "
                           "&& document.getElementById('vw-busy').hidden", timeout=90000)


@browser
@pytest.mark.skipif(not VIEWER or not (Path(VIEWER) / "molstar.js").is_file(), reason="needs Mol* in NANOFLIPPER_VIEWER_DIR")
def test_the_viewer_draws_a_run_with_its_topology_and_plays_its_films(page, server, inputs):
    import httpx

    made = httpx.post(f"{server}/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True}).json()
    for _ in range(200):
        if httpx.get(f"{server}/api/projects/P1/simulations/{made['uid']}").json()["status"] == "completed":
            break
        time.sleep(0.1)
    # a small Martini system in place of what the fake GROMACS wrote: two lipids, two ions, four waters
    folder = Path(made["folder"])
    (folder / "topol.processed.top").write_text(MARTINI_TOP.replace("POPE 3\nNA 2\nCL 1\nW 4", "POPE 2\nNA 1\nCL 1\nW 4"))
    system = [("POPE", "PO4"), ("POPE", "GL1"), ("POPE", "C1A")] * 2 + [("NA", "NA"), ("CL", "CL")] + [("W", "W")] * 4
    for step in ("step1_em", "step2_nvt", "step10_npt"):
        (folder / f"{step}.gro").write_text(gro(system, box=13.0))
    dry = [(1.0 + i, 1.5 + i, 1.25 + i) for i in range(8)]
    for step in ("step2_nvt", "step10_npt"):
        (folder / f"{step}.film.xtc").write_bytes(xtc([[(x + 0.1 * k, y, z) for x, y, z in dry] for k in range(5)], 100.0))
    (folder / "step1_em.film.xtc").unlink()

    page.goto(f"{server}/viewer.html?project=P1&sim={made['uid']}")
    viewer_idle(page)
    badge = page.text_content("#vw-badge")
    assert "8 atoms (Martini beads)" in badge and "topology grompp wrote" in badge
    cards = page.eval_on_selector_all(".vw-comp .vw-comp-name", "els => els.map(e => e.firstChild.textContent)")
    assert cards == ["Lipids", "Ions"]
    assert page.eval_on_selector_all(".vw-comp .vw-comp-count", "els => els.map(e => e.textContent)") == ["2", "2"]
    assert "Martini 3 bead types" in page.text_content("#vw-legend")
    # the water, then the colours of the partial charges, then another way of drawing the lipids
    page.check("#vw-water")
    page.wait_for_function("window.nanoflipperScene.components.has('water')", timeout=60000)
    viewer_idle(page)
    assert page.eval_on_selector_all(".vw-comp .vw-comp-name", "els => els.map(e => e.firstChild.textContent)") == ["Lipids", "Ions", "Water"]
    page.click('.vw-preset:has-text("Charges")')
    page.wait_for_function("document.getElementById('vw-legend').textContent.includes('Partial charges')", timeout=60000)
    page.select_option(".vw-comp:has-text('Lipids') select >> nth=0", "beads")
    page.wait_for_function("window.nanoflipperScene.components.get('lipid').shown.repr === 'beads'", timeout=60000)
    assert page.get_attribute('.vw-preset:has-text("Charges")', "aria-pressed") == "false"
    # an image of the view
    with page.expect_download(timeout=60000) as download:
        page.click("#vw-shot")
    assert download.value.suggested_filename.startswith(f"P1-{made['uid']}-") and download.value.suggested_filename.endswith(".png")

    # the films of the steps, drawn with the same topology. The structure without water is asked for first and comes
    # last (its frame held back 2.5 s): the film, asked for after it, stays on screen
    assert page.is_disabled("#vw-mode-live") and not page.is_disabled("#vw-mode-film")
    page.evaluate("""() => { const plain = window.fetch; window.fetch = (url, ...more) => String(url).includes('/view/frame')
      ? new Promise((done) => setTimeout(done, 2500)).then(() => plain(url, ...more)) : plain(url, ...more); }""")
    page.uncheck("#vw-water")
    page.click("#vw-mode-film")
    page.wait_for_function("window.nanoflipperScene.frameCount === 5", timeout=60000)
    viewer_idle(page)
    page.wait_for_timeout(4000)
    assert page.evaluate("window.nanoflipperScene.frameCount") == 5 and "Film of step10_npt" in page.text_content("#vw-badge")
    assert page.is_hidden("#vw-busy")
    assert page.eval_on_selector_all("#vw-source option", "els => els.map(e => e.value)") == ["step2_nvt.film.xtc", "step10_npt.film.xtc"]
    assert page.input_value("#vw-source") == "step10_npt.film.xtc" and "topology grompp wrote" in page.text_content("#vw-badge")
    assert page.text_content("#vw-time") == "0 ps · frame 1 / 5"
    page.click("#vw-next")
    page.wait_for_function("document.getElementById('vw-time').textContent === '100 ps · frame 2 / 5'", timeout=60000)
    page.click("#vw-play")
    page.wait_for_function("window.nanoflipperScene.frame >= 3", timeout=60000)
    page.click("#vw-play")
    page.select_option("#vw-source", "step2_nvt.film.xtc")
    page.wait_for_function("document.getElementById('vw-badge').textContent.includes('step2_nvt')", timeout=60000)
    assert not [error for error in page.errors if "favicon" not in error], page.errors
