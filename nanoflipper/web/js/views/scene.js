// The scene editor: molecules are added, then moved and turned in 3D with handles; the bilayer and the box of water
// follow. What is drawn is what the recipe says: the server builds the same scene, atom for atom.
import { api, fileUrl, simPath } from '../api.js';
import { h, setChildren, button, icon, toast } from '../dom.js';
import { fieldControl, lipidControl, presetPicker, recipeOf } from '../recipe-form.js';
import { buildCheck } from '../build-check.js';
import { toolsNotice } from '../tools-check.js';
import { createStage, parseMolecule, findMembraneOrientation, OBJECT_COLORS, LIPID_COLORS, LEAFLET_NM } from '../scene3d.js';

const WATERS_PER_NM3 = 33.4;
const PROTEIN_NM3_PER_ATOM = 0.017;
const OCTAHEDRON = 0.7698;         // the volume of a truncated octahedron, for a cube whose side is the distance between its images
const AREA_PER_LIPID = { PC: 0.65, PE: 0.58, PG: 0.66, PS: 0.6, PA: 0.55, SM: 0.52, CHL1: 0.4 };   // when the server gave no table
const WATER_SITES = { tip3p: 3, opc: 4, opc3: 3 };
const BEAD_AREA = 0.82 * 0.82;
const drafts = new Map();     // the scene being edited in each project, kept while the page of the application lives

const round = (value) => (value >= 1000 ? Math.round(value / 100) * 100 : Math.round(value / 10) * 10).toLocaleString('en-GB');
const fixed = (value, digits = 2) => String(Number(value.toFixed(digits)) + 0);

function keyFor(label, taken) {
  const base = (label.replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9_.-]+/g, '_').replace(/^[^A-Za-z0-9]+/, '') || 'molecule').slice(0, 32);
  let key = base;
  for (let n = 2; taken.has(key); n += 1) key = `${base}_${n}`;
  return key;
}

/** How many atoms of ``second`` are closer than 0.2 nm to an atom of ``first`` (positions as [x, y, z, x…]). */
function clashes(first, second) {
  const cell = 0.2;
  const grid = new Map();
  const key = (x, y, z) => (Math.floor(x / cell) + 4096) * 67108864 + (Math.floor(y / cell) + 4096) * 8192 + Math.floor(z / cell) + 4096;
  for (let i = 0; i < first.length; i += 3) {
    const k = key(first[i], first[i + 1], first[i + 2]);
    if (grid.has(k)) grid.get(k).push(i); else grid.set(k, [i]);
  }
  let count = 0;
  for (let j = 0; j < second.length; j += 3) {
    let hit = false;
    for (let a = -1; a <= 1 && !hit; a += 1) for (let b = -1; b <= 1 && !hit; b += 1) for (let c = -1; c <= 1 && !hit; c += 1) {
      const found = grid.get(key(second[j] + a * cell, second[j + 1] + b * cell, second[j + 2] + c * cell));
      if (!found) continue;
      for (const i of found) {
        if ((first[i] - second[j]) ** 2 + (first[i + 1] - second[j + 1]) ** 2 + (first[i + 2] - second[j + 2]) ** 2 < 0.04) { hit = true; break; }
      }
    }
    if (hit) count += 1;
  }
  return count;
}

export async function mount(ctx, puid, fromUid) {
  const [project, builders, lipidTable, known] = await Promise.all([api(`/api/projects/${puid}`), api('/api/builders'),
    api('/api/builders/all_atom_scene/lipids').catch(() => null), api('/api/builders/all_atom_scene/membranes').catch(() => null)]);
  const builder = builders.find((b) => b.name === 'all_atom_scene');
  if (!builder) throw new Error('This server has no builder of all-atom scenes');
  // the lipids as the tool that packs them describes them: what the estimates count with
  const catalog = lipidTable ? lipidTable.lipids : null;
  const lipidInfo = new Map((catalog || []).map((lipid) => [lipid.name, lipid]));
  const lipidArea = (name) => (lipidInfo.get(name) && lipidInfo.get(name).area_nm2) || AREA_PER_LIPID[name] || AREA_PER_LIPID[name.slice(-2)] || 0.65;
  const lipidAtoms = (name) => (lipidInfo.get(name) && lipidInfo.get(name).atoms) || (name === 'CHL1' ? 74 : 130);
  const lipidCharge = (name) => (lipidInfo.has(name) ? (lipidInfo.get(name).charge || 0) : (/P[GSA]$/.test(name) ? -1 : 0));
  const leafletCounts = { lipids_upper: {}, lipids_lower: {} };     // molecules of each lipid the box holds, as estimated
  const lipidEditors = [];
  ctx.setCrumbs([{ label: 'Projects', href: '#/projects' }, { label: `${project.uid} ${project.title}`, href: `#/projects/${puid}` },
    { label: 'Build a system', href: `#/projects/${puid}/build` }, { label: 'All-atom scene' }]);
  const fields = builder.fields.filter((field) => field.type !== 'objects');
  const fieldOf = (name) => fields.find((field) => field.name === name);
  const lanes = ctx.info.lanes;
  const draft = drafts.get(puid) || { structures: new Map(), objects: [], values: {}, title: '', nextId: 1 };
  drafts.set(puid, draft);
  const { structures, objects, values } = draft;
  let selected = null;
  let stage = null;
  let measured = null;
  let layoutTimer = 0;

  // an octahedron is for water alone, around molecules: with a bilayer or a size given, the box is the rectangular one
  const recipeNow = () => {
    const recipe = recipeOf(fields, values);
    if (recipe.membrane || recipe.box_x > 0 || recipe.box_y > 0) recipe.box_shape = 'cube';
    return recipe;
  };
  const lipidNames = () => { const r = recipeNow(); return [...new Set([...r.lipids_upper, ...r.lipids_lower].map((lipid) => lipid.name))]; };
  const lipidColor = (name) => LIPID_COLORS[Math.max(0, lipidNames().indexOf(name)) % LIPID_COLORS.length];
  const objectColor = (object) => OBJECT_COLORS[(object.id - 1) % OBJECT_COLORS.length];

  // ---- the page
  const error = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const fail = (failure) => { error.textContent = failure.message || String(failure); error.hidden = false; error.scrollIntoView({ block: 'nearest' }); };
  const canvas = h('div', { class: 'scene-canvas', tabindex: '0', 'aria-label': 'The scene. Arrow keys move the selected molecule, Page Up and Page Down along z.' });
  const hint = h('div', { class: 'scene-hint' });
  const status = h('div', { class: 'scene-status', 'aria-live': 'polite' });
  const list = h('ul', { class: 'scene-objects' });
  const editor = h('div', {});
  const warnings = h('div', {});
  const numbers = h('ul', { class: 'estimate' });
  const legend = h('div', { class: 'scene-legend' });
  const boxFields = h('div', {});
  const membraneFields = h('div', {});
  const modelFields = h('div', {});
  const protocolFields = h('div', {});
  const follows = h('div', { class: 'preset-follows', hidden: true });
  const summaries = {};       // what each step of the panel holds now, in a line next to its title
  const steps = {};
  const step = (number, key, label, intro, open, ...content) => {
    summaries[key] = h('span', { class: 'step-sum' });
    steps[key] = h('details', { class: 'box step', open, 'data-step': key },
      h('summary', {}, h('span', { class: 'step-n' }, String(number)), h('span', { class: 'step-title' }, label), summaries[key]),
      intro ? h('div', { class: 'step-intro' }, intro) : null, content);
    return steps[key];
  };
  const title = h('input', { id: 's-title', type: 'text', autocomplete: 'off', value: draft.title });
  title.addEventListener('input', () => { draft.title = title.value; });
  const lane = h('select', { id: 's-lane' }, lanes.length > 1 ? h('option', { value: 'auto' }, 'Automatic: where there is room') : null,
    lanes.map((l) => h('option', { value: l.name }, `${l.name}${l.machine ? ` (${l.machine})` : ''}`)));
  lane.value = lanes[0].name;
  const submit = button('Build', { kind: 'primary', iconName: 'play' });
  submit.disabled = !builder.available;
  const threads = h('input', { id: 's-threads', type: 'number', min: '1', max: '256', placeholder: 'of the lane' });
  let checkTimer = 0;
  let acknowledged = '';      // the recipe whose warnings the person has been shown
  const picker = h('input', { type: 'file', accept: '.pdb,.ent,.sdf,.mol,.mol2', multiple: true, hidden: true });
  const code = h('input', { type: 'text', placeholder: '1abc', maxlength: '4', size: '6', 'aria-label': 'PDB code', autocomplete: 'off', spellcheck: 'false' });
  const source = h('select', { 'aria-label': 'Database' },
    h('option', { value: 'opm' }, 'OPM (oriented in the membrane)'), h('option', { value: 'rcsb' }, 'PDB'));
  const modes = {};
  const setMode = (mode) => {
    for (const [name, control] of Object.entries(modes)) control.setAttribute('aria-pressed', String(name === mode));
    if (stage) stage.setMode(mode);
  };
  modes.translate = h('button', { class: 'btn small', type: 'button', title: 'Move the selected molecule (G)', onclick: () => setMode('translate') }, 'Move');
  modes.rotate = h('button', { class: 'btn small', type: 'button', title: 'Turn the selected molecule (R)', onclick: () => setMode('rotate') }, 'Turn');
  const coloring = h('select', { class: 'small', 'aria-label': 'Colours of the molecules', onchange: () => { if (stage) stage.setColoring(coloring.value); classKey.hidden = coloring.value !== 'residues'; } },
    h('option', { value: 'objects' }, 'Colour: by molecule'), h('option', { value: 'residues' }, 'Colour: hydrophobic and charged'));
  const display = h('select', { class: 'small', 'aria-label': 'How molecules are drawn', onchange: () => stage && stage.setDisplay(display.value) },
    h('option', { value: 'atoms' }, 'Show: atoms'), h('option', { value: 'backbone' }, 'Show: backbone'));
  const classKey = h('div', { class: 'scene-legend', hidden: true }, [['hydrophobic', '#e0a23a'], ['polar', '#9fb3ad'], ['positive', '#3d6fd6'], ['negative', '#d9483b']]
    .map(([name, color]) => h('span', {}, h('i', { class: 'key', style: `background: ${color}` }), name)));

  // ---- undo and redo: the scene as it was after each change
  const history = { past: [], future: [], now: '', timer: 0 };
  const snapshot = () => JSON.stringify({ objects, values, nextId: draft.nextId, sizedAlone: !!draft.sizedAlone });
  const undoButton = h('button', { class: 'btn small', type: 'button', title: 'Undo (Ctrl+Z)', disabled: true, onclick: () => travel(history.past, history.future) }, 'Undo');
  const redoButton = h('button', { class: 'btn small', type: 'button', title: 'Redo (Ctrl+Shift+Z)', disabled: true, onclick: () => travel(history.future, history.past) }, 'Redo');
  history.now = snapshot();
  function remember() {
    const now = snapshot();
    if (now !== history.now) {
      history.past.push(history.now);
      if (history.past.length > 200) history.past.shift();
      history.future.length = 0;
      history.now = now;
    }
    undoButton.disabled = !history.past.length;
    redoButton.disabled = !history.future.length;
  }
  function travel(from, to) {
    if (!from.length) return;
    clearTimeout(history.timer);
    to.push(history.now);
    history.now = from.pop();
    const state = JSON.parse(history.now);
    for (const object of objects) if (stage) stage.removeObject(object.id);
    objects.length = 0;
    for (const object of state.objects) {
      objects.push(object);
      if (stage) stage.addObject(object.id, structures.get(object.structure).molecule, objectColor(object), object.position, object.rotation);
    }
    for (const key of Object.keys(values)) delete values[key];
    Object.assign(values, state.values);
    draft.nextId = state.nextId;
    draft.sizedAlone = state.sizedAlone;
    selected = find(selected) ? selected : null;
    if (stage) stage.select(selected);
    renderForm();
    refreshLayout();
    refreshWarnings();
    remember();
  }

  // ---- what the scene measures: the same rules as the server
  function measure() {
    const recipe = recipeNow();
    const worlds = stage ? stage.worldAtoms() : new Map();
    const low = [Infinity, Infinity, Infinity];
    const high = [-Infinity, -Infinity, -Infinity];
    let count = 0;
    let sumX = 0;
    let sumY = 0;
    for (const world of worlds.values()) {
      for (let i = 0; i < world.length; i += 3) {
        for (let k = 0; k < 3; k += 1) { if (world[i + k] < low[k]) low[k] = world[i + k]; if (world[i + k] > high[k]) high[k] = world[i + k]; }
        sumX += world[i]; sumY += world[i + 1]; count += 1;
      }
    }
    const margin = recipe.box_margin;
    const water = recipe.water_thickness;
    const sized = recipe.box_x > 0 && recipe.box_y > 0;
    if (!count) {
      const size = [recipe.box_x || 8, recipe.box_y || 8, 2 * (LEAFLET_NM + water)];
      return { recipe, worlds, count, box: { center: [0, 0, 0], size }, low: null, high: null };
    }
    let size;
    let center = [(low[0] + high[0]) / 2, (low[1] + high[1]) / 2, (low[2] + high[2]) / 2];
    if (recipe.membrane) {
      const z0 = Math.min(low[2], -LEAFLET_NM) - water;
      const z1 = Math.max(high[2], LEAFLET_NM) + water;
      let radius = 0;
      for (const world of worlds.values()) {
        for (let i = 0; i < world.length; i += 3) radius = Math.max(radius, Math.hypot(world[i] - sumX / count, world[i + 1] - sumY / count));
      }
      const side = 2 * (radius + 0.12 + margin);      // hydrogens reach 0.12 nm farther: as the build measures the molecules
      size = sized ? [recipe.box_x, recipe.box_y, z1 - z0] : [side, side, z1 - z0];
      center = [center[0], center[1], (z0 + z1) / 2];
    } else {
      // in water molecules turn every way: a cube, wide enough for their longest side
      const around = [0, 1, 2].map((k) => high[k] - low[k] + 2 * (k < 2 ? margin : water));
      size = sized ? [recipe.box_x, recipe.box_y, around[2]] : around.map(() => Math.max(...around));
    }
    // an octahedron keeps the distance between images that cube would give: its "size" is that distance
    return { recipe, worlds, count, box: { center, size, shape: recipe.box_shape === 'octahedron' ? 'octahedron' : 'box' }, low, high };
  }

  function refreshNumbers(beadCounts) {
    const { recipe, count, box, low, high } = measured;
    const [x, y, z] = box.size;
    const octahedron = box.shape === 'octahedron';
    const lines = [octahedron ? `Box: a truncated octahedron, about ${fixed(x, 1)} nm between a molecule and its images once equilibrated`
      : `Box: about ${fixed(x, 1)} × ${fixed(y, 1)} × ${fixed(z, 1)} nm once equilibrated`];
    const heavy = objects.reduce((sum, object) => sum + (isSmall(object) ? 0 : structures.get(object.structure).report.atoms), 0);
    const smallAtoms = objects.reduce((sum, object) => sum + (isSmall(object) ? structures.get(object.structure).report.atoms : 0), 0);
    const charge = objects.reduce((sum, object) => sum + (isSmall(object) ? chargeOf(object.structure) : structures.get(object.structure).report.charge), 0);
    let atoms = heavy * 2 + smallAtoms;
    let waterVolume = (octahedron ? OCTAHEDRON : 1) * x * y * z - heavy * PROTEIN_NM3_PER_ATOM;
    let bilayerCharge = 0;
    if (recipe.membrane) {
      const leaflets = [recipe.lipids_upper, recipe.lipids_lower.length ? recipe.lipids_lower : recipe.lipids_upper];
      const perLeaflet = leaflets.map((lipids, index) => {
        const total = lipids.reduce((sum, lipid) => sum + lipid.ratio, 0) || 1;
        const area = lipids.reduce((sum, lipid) => sum + lipid.ratio * lipidArea(lipid.name), 0) / total;
        const free = beadCounts ? beadCounts[index] * BEAD_AREA : x * y;
        const n = free / area;
        // each kind rounded as the packing rounds it: under half a molecule, a lipid is left out
        const counts = Object.fromEntries(lipids.map((lipid) => [lipid.name, Math.round(n * lipid.ratio / total)]));
        leafletCounts[index ? 'lipids_lower' : 'lipids_upper'] = counts;
        atoms += lipids.reduce((sum, lipid) => sum + counts[lipid.name] * lipidAtoms(lipid.name), 0);
        bilayerCharge += lipids.reduce((sum, lipid) => sum + lipidCharge(lipid.name) * counts[lipid.name], 0);
        return Math.round(n);
      });
      if (!recipe.lipids_lower.length) leafletCounts.lipids_lower = {};
      lines.push(`About ${perLeaflet[0]} lipids in the upper leaflet, ${perLeaflet[1]} in the lower one`);
      if (bilayerCharge) lines.push(`Net charge of the bilayer: ${bilayerCharge > 0 ? '+' : ''}${bilayerCharge}`);
      waterVolume = x * y * (z - 2 * LEAFLET_NM) - (low ? heavy * PROTEIN_NM3_PER_ATOM * 0.5 : 0);
    }
    const waters = Math.max(0, waterVolume * WATERS_PER_NM3);
    const ions = recipe.salt * 0.6022 * Math.max(0, waterVolume) * 2 + Math.abs(charge + bilayerCharge);
    const sites = WATER_SITES[recipe.water] || 3;
    atoms += waters * sites + ions;
    lines.push(`About ${round(waters)} water molecules, ${Math.round(ions)} ions`);
    lines.push(`About ${round(atoms)} atoms in all`);
    if (octahedron) {
      const cube = x * y * z * WATERS_PER_NM3 * sites;
      lines.push(`A cube with the same distance between images would hold about ${round(cube * (1 - OCTAHEDRON))} atoms more`);
    }
    if (objects.length) lines.push(`Net charge of the molecules: ${charge > 0 ? '+' : ''}${charge} (neutralized with ${charge > 0 ? 'Cl-' : recipe.cation})`);
    if (recipe.membrane && low && (high[2] < -LEAFLET_NM || low[2] > LEAFLET_NM)) lines.push('No molecule touches the bilayer.');
    setChildren(numbers, lines.map((line) => h('li', {}, line)));
    setChildren(legend, recipe.membrane ? lipidNames().map((name) => h('span', {}, h('i', { class: 'key', style: `background: ${lipidColor(name)}` }), name)) : null);
    for (const editor of lipidEditors) editor.repaint();
    refreshSummaries(recipe, box, atoms);
    status.textContent = `${count ? `${objects.length} molecule${objects.length === 1 ? '' : 's'}` : 'No molecule'}`
      + `${recipe.membrane ? ', bilayer' : ''} · ${octahedron ? `octahedron of ${fixed(x, 1)} nm` : `box ${fixed(x, 1)} × ${fixed(y, 1)} × ${fixed(z, 1)} nm`}`
      + ` · about ${round(atoms)} atoms`;
  }

  /** Box, bilayer and numbers, after any change. While a molecule is dragged, the beads wait a little. */
  function refreshLayout(now = true) {
    clearTimeout(history.timer);
    history.timer = setTimeout(remember, 350);      // a change is remembered once it has settled
    recipeChanged();
    measured = measure();
    hint.hidden = objects.length > 0 || !stage;
    if (!stage) { refreshNumbers(null); return; }
    clearTimeout(layoutTimer);
    const draw = () => {
      const { recipe, box } = measured;
      const lower = recipe.lipids_lower.length ? recipe.lipids_lower : recipe.lipids_upper;
      const colors = Object.fromEntries(lipidNames().map((name) => [name, lipidColor(name)]));
      refreshNumbers(stage.setLayout(box, recipe.membrane && recipe.lipids_upper.length ? { upper: recipe.lipids_upper, lower, colors } : null));
    };
    if (now) draw(); else { stage.setBox(measured.box); layoutTimer = setTimeout(draw, 90); }
  }

  function refreshWarnings() {
    const found = [];
    if (stage) {
      const worlds = stage.worldAtoms();
      for (let i = 0; i < objects.length; i += 1) {
        for (let j = 0; j < i; j += 1) {
          const a = objects[i];
          const b = objects[j];
          const reach = structures.get(a.structure).molecule.radius + structures.get(b.structure).molecule.radius + 0.2;
          if (Math.hypot(a.position[0] - b.position[0], a.position[1] - b.position[1], a.position[2] - b.position[2]) > reach) continue;
          if (clashes(worlds.get(b.id), worlds.get(a.id))) found.push(`${b.name} and ${a.name} are on top of each other: move them apart.`);
        }
      }
    }
    setChildren(warnings, found.map((text) => h('div', { class: 'alert warn', style: 'margin: 8px 0 0' }, text)));
  }

  // ---- objects
  const find = (id) => objects.find((object) => object.id === id);
  const isSmall = (object) => structures.get(object.structure).kind === 'ligand';
  const childrenOf = (id) => objects.filter((object) => object.attachedTo === id);
  const chargeOf = (key) => (values.ligand_charges && values.ligand_charges[key] !== undefined ? values.ligand_charges[key] : (structures.get(key).report.charge || 0));

  /** An attached molecule is where its own file has it, seen from the file of the molecule it follows. */
  function follow(child) {
    const parent = find(child.attachedTo);
    if (!parent) { child.attachedTo = null; return; }
    const own = structures.get(child.structure).report.center_nm;
    const other = structures.get(parent.structure).report.center_nm;
    const offset = [own[0] - other[0], own[1] - other[1], own[2] - other[2]];
    child.rotation = [...parent.rotation];
    if (stage) child.position = stage.follow(parent.position, parent.rotation, offset);
    else child.position = parent.position.map((value, index) => value + offset[index]);
    if (stage) stage.setTransform(child.id, child.position, child.rotation);
  }
  const followAll = (id) => { for (const child of childrenOf(id)) follow(child); };

  function renderList() {
    const ordered = objects.filter((object) => !object.attachedTo).flatMap((object) => [object, ...childrenOf(object.id)]);
    setChildren(list, ordered.map((object) => {
      const report = structures.get(object.structure).report;
      return h('li', { class: `${object.id === selected ? 'on' : ''}${object.attachedTo ? ' attached' : ''}` },
        h('button', { class: 'scene-object', type: 'button', 'aria-pressed': String(object.id === selected), onclick: () => select(object.id) },
          h('i', { class: 'key', style: `background: ${objectColor(object)}` }), h('span', { class: 'grow' }, object.name),
          h('span', { class: 'muted small' }, isSmall(object) ? report.formula.replace(/ /g, '') : `${report.residues} residues`)),
        h('button', { class: 'icon-btn', type: 'button', title: `Duplicate ${object.name}`, 'aria-label': `Duplicate ${object.name}`, onclick: () => duplicate(object.id) }, icon('plus')),
        h('button', { class: 'icon-btn', type: 'button', title: `Remove ${object.name}`, 'aria-label': `Remove ${object.name}`, onclick: () => remove(object.id) }, icon('trash')));
    }), objects.length ? null : h('li', { class: 'muted small', style: 'padding: 6px 2px' }, 'No molecule yet: a bilayer can be built alone.'));
  }

  const inputs = {};
  function renderEditor() {
    const object = find(selected);
    if (!object) {
      setChildren(editor, objects.length ? h('div', { class: 'muted small' }, 'Click a molecule, in the scene or in the list, to move it.') : null);
      return;
    }
    const structure = structures.get(object.structure);
    const report = structure.report;
    const small = isSmall(object);
    const parent = find(object.attachedTo);
    const number = (key, index, step, label) => {
      const input = h('input', { type: 'number', step: String(step), 'aria-label': label, disabled: !!parent, oninput: () => {
        if (input.value === '' || Number.isNaN(Number(input.value))) return;
        if (key === 'position') object.position[index] = Number(input.value);
        else if (stage) {
          const degrees = ['x', 'y', 'z'].map((axis) => Number(inputs[`rotation-${axis}`].value) || 0);
          object.rotation = stage.fromDegrees(degrees);
        }
        if (stage) stage.setTransform(object.id, object.position, object.rotation);
        followAll(object.id);
        refreshLayout(false);
        moved();
      } });
      inputs[`${key}-${'xyz'[index]}`] = input;
      return h('label', { class: 'scene-number' }, h('span', {}, 'xyz'[index]), input);
    };
    const name = h('input', { type: 'text', value: object.name, maxlength: '60', 'aria-label': 'Name of the molecule',
      oninput: () => { object.name = name.value.trim() || object.structure; renderList(); } });
    const notes = [];
    if (small) {
      notes.push(`${report.mass} g/mol, ${report.atoms} atoms with its hydrogens`);
      if (report.charge === null) notes.push('its file does not give its charge');
    } else if (report.disulfides.length) notes.push(`${report.disulfides.length} disulfide bridge${report.disulfides.length === 1 ? '' : 's'} (${report.disulfides.map((pair) => pair.join('–')).join(', ')})`);
    if (!small && report.gaps.length) notes.push(`residues are missing: the chain is cut ${report.gaps.map((gap) => `between ${gap.after} and ${gap.before} (${gap.chain})`).join(', ')}, the ends become chain ends`);
    if (!small && report.caps) notes.push(`${report.caps} end${report.caps === 1 ? '' : 's'} closed with ACE or NME`);
    if (!small && report.protonation.length) notes.push(`not in their usual state: ${report.protonation.map((entry) => `${entry.state} ${entry.residue}`).join(', ')}`);
    const left = Object.entries(report.removed || {}).map(([resname, n]) => `${n} ${resname}`);
    if (left.length) notes.push(`left out: ${left.join(', ')}`);
    if (report.residues_removed) notes.push(`${report.residues_removed} residue${report.residues_removed === 1 ? '' : 's'} without backbone left out`);
    const membrane = recipeNow().membrane;
    const ph = h('input', { type: 'number', step: '0.5', min: '0', max: '14', value: String((report.pka && report.pka.ph) || 7), 'aria-label': 'pH' });
    const charge = small ? h('input', { type: 'number', step: '1', min: '-12', max: '12', value: String(chargeOf(object.structure)), id: 's-charge',
      oninput: () => {
        if (charge.value === '' || !Number.isInteger(Number(charge.value))) return;
        values.ligand_charges = { ...(values.ligand_charges || {}), [object.structure]: Number(charge.value) };
        refreshLayout();
      } }) : null;
    // the molecules it could follow: those with a place of their own, whose file holds it
    const hosts = objects.filter((other) => other !== object && !other.attachedTo && !childrenOf(object.id).length);
    const attach = h('select', { id: 's-attach', onchange: () => {
      object.attachedTo = attach.value ? Number(attach.value) : null;
      if (object.attachedTo) follow(object);
      renderList(); renderEditor(); refreshLayout(); refreshWarnings();
    } }, h('option', { value: '' }, 'nothing: it has its own place'), hosts.map((other) => h('option', { value: String(other.id), selected: other.id === object.attachedTo }, other.name)));
    setChildren(editor,
      h('div', { class: 'field' }, h('label', {}, 'Name'), name),
      small ? h('div', { class: 'fields' },
        h('div', { class: 'field' }, h('label', { for: 's-charge' }, 'Net charge'), charge,
          h('div', { class: 'help' }, 'Of the molecule as drawn, hydrogens included: a wrong charge stops the build.')),
        h('div', { class: 'field' }, h('label', { for: 's-attach' }, 'Follows'), attach,
          h('div', { class: 'help' }, 'A ligand given in the coordinates of the file of its protein follows it.'))) : null,
      h('div', { class: 'field' }, h('label', {}, 'Position of its middle ', h('span', { class: 'muted' }, '(nm)')),
        h('div', { class: 'scene-numbers' }, number('position', 0, 0.1, 'Position along x, in nm'), number('position', 1, 0.1, 'Position along y, in nm'), number('position', 2, 0.1, 'Position along z, in nm'))),
      h('div', { class: 'field' }, h('label', {}, 'Rotation ', h('span', { class: 'muted' }, '(degrees about x, then y, then z)')),
        h('div', { class: 'scene-numbers' }, number('rotation', 0, 5, 'Rotation about x, in degrees'), number('rotation', 1, 5, 'Rotation about y, in degrees'), number('rotation', 2, 5, 'Rotation about z, in degrees'))),
      parent ? h('div', { class: 'help', style: 'margin-bottom: 8px' }, `It moves with ${parent.name}: move that one, or detach this one to place it alone.`) : h('div', { class: 'row wrap' },
        membrane && !small ? button('Insert in the bilayer', { small: true, title: 'Find how this protein sits in a bilayer (its hydrophobic belt) and put it there', onclick: () => insert(object.id, true) }) : null,
        button('Flip', { small: true, title: 'Turn it upside down', onclick: () => {
          object.rotation = stage ? stage.multiply([1, 0, 0, 0], object.rotation) : object.rotation;
          applyTransform(object);
        } }),
        button('Centre', { small: true, title: 'Put it at x = 0, y = 0', onclick: () => { object.position[0] = 0; object.position[1] = 0; applyTransform(object); } }),
        button('As in the file', { small: true, title: 'Put it back where and how its file has it', onclick: () => {
          object.position = [...report.center_nm]; object.rotation = [0, 0, 0, 1]; applyTransform(object);
        } })),
      small ? null : h('div', { class: 'row wrap', style: 'margin-top: 8px' },
        h('label', { class: 'scene-number', style: 'max-width: 96px', title: 'The pH at which the states are chosen' }, h('span', {}, 'pH'), ph),
        button('States by pKa', { small: true, title: 'Name ASP, GLU, HIS, LYS and CYS by the state PROPKA gives them at this pH, from their surroundings in the structure',
          onclick: () => { if (ph.value !== '' && Number(ph.value) >= 0 && Number(ph.value) <= 14) prepareAgain(object.structure, { ph: Number(ph.value) }); } }),
        report.gaps.length && report.caps < 2 * report.gaps.length ? button('Close the cut ends', { small: true,
          title: 'Where residues are missing, end the chain with the neutral groups ACE and NME instead of charged ends',
          onclick: () => prepareAgain(object.structure, { caps: true }) }) : null),
      h('div', { class: 'help', style: 'margin-top: 8px' }, small ? `${report.formula}: ${notes.join('; ')}.`
        : `${report.residues} residues in ${Object.keys(report.chains).length} chain${Object.keys(report.chains).length === 1 ? '' : 's'}, `
        + `${report.atoms.toLocaleString('en-GB')} atoms without hydrogens, charge ${report.charge > 0 ? '+' : ''}${report.charge}`
        + `${notes.length ? `; ${notes.join('; ')}` : ''}.`));
    syncEditor();
  }

  function syncEditor() {
    const object = find(selected);
    if (!object || !inputs['position-x']) return;
    const degrees = stage ? stage.toDegrees(object.rotation) : [0, 0, 0];
    ['x', 'y', 'z'].forEach((axis, index) => {
      if (document.activeElement !== inputs[`position-${axis}`]) inputs[`position-${axis}`].value = fixed(object.position[index]);
      if (document.activeElement !== inputs[`rotation-${axis}`]) inputs[`rotation-${axis}`].value = fixed(degrees[index], 1);
    });
  }

  let movedTimer = 0;
  const moved = () => { clearTimeout(movedTimer); movedTimer = setTimeout(refreshWarnings, 250); };

  function applyTransform(object) {
    if (stage) stage.setTransform(object.id, object.position, object.rotation);
    followAll(object.id);
    syncEditor();
    refreshLayout();
    refreshWarnings();
  }

  function select(id) {
    selected = find(id) ? id : null;
    const object = find(selected);
    if (stage) stage.select(object && object.attachedTo ? object.attachedTo : selected);
    renderList();
    renderEditor();
  }

  /** Puts a protein in the bilayer the way its hydrophobic belt asks. Says so when it has none. */
  function insert(id, tell) {
    const object = find(id);
    const found = stage ? findMembraneOrientation(structures.get(object.structure).molecule) : null;
    if (!found) {
      if (tell) toast(`${object.name} has no hydrophobic belt: it looks like a soluble protein. Place it by hand.`);
      return false;
    }
    const aligned = stage.alignToZ(found.normal, object.rotation);
    object.rotation = aligned.quaternion;
    object.position[2] = -aligned.sign * found.offset;
    applyTransform(object);
    return true;
  }

  function addObject(key, { position = null, rotation = [0, 0, 0, 1], name = null, place = false, attachedTo = null } = {}) {
    const structure = structures.get(key);
    const object = { id: draft.nextId, structure: key, name: name || structure.label, position: position ? [...position] : [0, 0, 0], rotation: [...rotation],
      attachedTo };
    draft.nextId += 1;
    const base = object.name;
    for (let n = 2; objects.some((other) => other.name === object.name); n += 1) object.name = `${base} (${n})`;
    objects.push(object);
    if (stage) stage.addObject(object.id, structure.molecule, objectColor(object), object.position, object.rotation);
    if (attachedTo) follow(object);
    if (place && structure.kind === 'ligand') {
      // a small molecule whose file puts it inside a protein of the scene is a ligand of that protein: it follows it
      const own = structure.report.center_nm;
      const host = objects.find((other) => other !== object && !other.attachedTo && !isSmall(other)
        && Math.hypot(...structures.get(other.structure).report.center_nm.map((value, index) => value - own[index])) < structures.get(other.structure).molecule.radius + 0.4);
      if (host) {
        object.attachedTo = host.id;
        follow(object);
        toast(`${object.name} is where its file puts it in ${host.name}, and follows it. "Follows: nothing" lets it go.`);
        return object;
      }
    }
    if (place) {
      const membrane = recipeNow().membrane;
      if (membrane && structure.source === 'opm') object.position[2] = structure.report.center_nm[2];     // OPM files have the bilayer at z = 0
      else if (membrane && (structure.kind === 'ligand' || !insert(object.id, false))) object.position[2] = LEAFLET_NM + structure.molecule.radius + 0.6;   // in the water above
      const free = () => objects.every((other) => other === object || Math.hypot(other.position[0] - object.position[0],
        other.position[1] - object.position[1], other.position[2] - object.position[2]) > structures.get(other.structure).molecule.radius + structure.molecule.radius + 0.3);
      for (let tries = 0; tries < 400 && !free(); tries += 1) object.position[0] += 0.5;
      if (stage) stage.setTransform(object.id, object.position, object.rotation);
    }
    return object;
  }

  function duplicate(id) {
    const original = find(id);
    const reach = 2 * structures.get(original.structure).molecule.radius + 0.4;
    const copy = addObject(original.structure, { position: [original.position[0] + reach, original.position[1], original.position[2]],
      rotation: original.rotation, name: original.name.replace(/ \(\d+\)$/, '') });
    for (const child of childrenOf(original.id)) addObject(child.structure, { name: child.name.replace(/ \(\d+\)$/, ''), attachedTo: copy.id });   // with its ligands
    refreshLayout();
    select(copy.id);
    refreshWarnings();
    if (stage) stage.look();
  }

  function remove(id) {
    const index = objects.findIndex((object) => object.id === id);
    if (index < 0) return;
    objects.splice(index, 1);
    if (stage) stage.removeObject(id);
    for (const child of childrenOf(id)) child.attachedTo = null;        // what followed it stays where it is
    if (selected === id) selected = null;
    ensureBox();
    renderList();
    renderEditor();
    renderBoxFields();
    refreshLayout();
    refreshWarnings();
  }

  /** The same protein prepared again by the server (ends closed, states by pKa): its atoms stay where they are. */
  async function prepareAgain(key, options) {
    const structure = structures.get(key);
    error.hidden = true;
    let inspected;
    try {
      inspected = await api('/api/builders/inspect', { method: 'POST', body: { structure: structure.text, scene: true, ...options } });
    } catch (failure) { fail(failure); return; }
    const { text, original, ...report } = inspected;
    const before = structure.report.center_nm;
    const shift = report.center_nm.map((value, index) => value - before[index]);       // its middle moves when atoms are added
    Object.assign(structure, { text, report: { ...report, pka: report.pka || structure.report.pka }, molecule: parseMolecule(text, report.center_nm) });
    for (const object of objects.filter((other) => other.structure === key)) {
      if (!object.attachedTo) object.position = stage ? stage.follow(object.position, object.rotation, shift) : object.position.map((value, index) => value + shift[index]);
      if (stage) {
        stage.removeObject(object.id);
        stage.addObject(object.id, structure.molecule, objectColor(object), object.position, object.rotation);
      }
    }
    for (const object of objects) if (object.attachedTo) follow(object);
    const chosen = find(selected);
    if (stage) stage.select(chosen && chosen.attachedTo ? chosen.attachedTo : selected);
    renderList();
    renderEditor();
    refreshLayout();
    refreshWarnings();
    if (options.ph !== undefined) {
      const changes = report.pka ? report.pka.changes : [];
      toast(changes.length ? `${structure.label}: ${changes.map((change) => `${change.from} ${change.residue} becomes ${change.to} (pKa ${change.pka})`).join(', ')}`
        : `${structure.label}: at pH ${options.ph}, every residue PROPKA looked at keeps its usual state`, 'ok');
    }
  }

  /** A molecule read by the server (what it keeps of the file, and its text): in the scene, placed where it makes sense. */
  function addStructure(label, inspected, from) {
    const { text, original, ...report } = inspected;
    const key = keyFor(label, new Set(structures.keys()));
    // of a small molecule, the build is given the file as it came; of a protein, what the server kept of it
    structures.set(key, { key, label: label.replace(/\.[^.]+$/, ''), text: original || text, report, source: from, kind: report.kind || 'protein',
      molecule: parseMolecule(text, report.center_nm) });
    const object = addObject(key, { place: true });
    if (!draft.title && !title.value) { title.value = draft.title = `${structures.get(key).label}, all-atom`; }
    ensureBox();
    renderBoxFields();
    refreshLayout();
    select(object.id);
    refreshWarnings();
    if (stage) stage.look(objects.length === 1 ? 'side' : undefined);
  }

  async function addFiles(files) {
    error.hidden = true;
    for (const file of files) {
      try {
        addStructure(file.name, await api('/api/builders/inspect', { method: 'POST', body: { structure: await file.text(), scene: true } }), 'file');
      } catch (failure) { fail(new Error(`${file.name}: ${failure.message}`)); }
    }
  }

  async function addFromDatabase() {
    const id = code.value.trim();
    if (!id) { code.focus(); return; }
    error.hidden = true;
    try {
      addStructure(id.toLowerCase(), await api('/api/builders/inspect', { method: 'POST', body: { source: source.value, id, scene: true } }), source.value);
      code.value = '';
    } catch (failure) { fail(failure); }
  }

  // ---- the form
  /** A bilayer alone has no molecule to take its size from: the box is then given. */
  function ensureBox() {
    if (!objects.length && !(values.box_x > 0 && values.box_y > 0)) { values.box_x = 8; values.box_y = 8; draft.sizedAlone = true; }
    // a size that was only given for the bilayer alone: with a molecule, the box follows it again
    if (objects.length && draft.sizedAlone) { values.box_x = 0; values.box_y = 0; draft.sizedAlone = false; }
  }

  function renderBoxFields() {
    const recipe = recipeNow();
    const sized = recipe.box_x > 0 && recipe.box_y > 0;
    const alone = !objects.length;
    const toggle = h('input', { type: 'checkbox', id: 's-sized', checked: sized, disabled: alone, onchange: () => {
      draft.sizedAlone = false;
      if (toggle.checked) { values.box_x = Number(fixed(measured.box.size[0], 1)); values.box_y = Number(fixed(measured.box.size[1], 1)); } else { values.box_x = 0; values.box_y = 0; }
      renderBoxFields();
      refreshLayout();
    } });
    const control = (name) => fieldControl({ ...fieldOf(name), min: 3, help: null }, values, () => { draft.sizedAlone = false; refreshLayout(); }, { prefix: 's' });
    setChildren(boxFields,
      h('div', { class: 'fields' }, sized ? null : fieldControl(fieldOf('box_margin'), values, () => refreshLayout(), { prefix: 's' }),
        fieldControl(fieldOf('water_thickness'), values, () => refreshLayout(), { prefix: 's' })),
      h('div', { class: 'field check' }, toggle, h('label', { for: 's-sized' }, 'Set the size of the box in x and y')),
      sized ? h('div', { class: 'fields' }, control('box_x'), control('box_y')) : null,
      !recipe.membrane && !sized && !alone ? fieldControl(fieldOf('box_shape'), values, () => { renderBoxFields(); refreshLayout(); }, { prefix: 's' }) : null,
      h('div', { class: 'help' }, alone ? 'A bilayer alone needs its size.' : (sized ? 'The box no longer follows the molecules: keep them inside.'
        : (recipe.membrane ? 'The box follows the molecules as they move: square in x and y, wide enough for them to turn in the bilayer.'
          : recipe.box_shape === 'octahedron' ? 'The octahedron follows the molecules as they move. It is drawn around them as they stand; the build turns the whole scene to fit it.'
            : 'The box follows the molecules as they move: a cube, wide enough for them to turn every way.'))));
  }

  /** The known membrane the leaflets come from, as long as they are still its own. */
  function renderFollows() {
    const preset = known && known.membranes.find((one) => one.name === values.membrane_preset);
    follows.hidden = !preset;
    follows.textContent = preset ? `The leaflets are those of: ${preset.title}.` : '';
  }

  function applyPreset(preset) {
    values.membrane_preset = preset.name;
    values.lipids_upper = preset.lipids_upper.map(({ name, ratio }) => ({ name, ratio }));
    values.lipids_lower = preset.lipids_lower.map(({ name, ratio }) => ({ name, ratio }));
    renderMembraneFields();
    renderBoxFields();
    refreshLayout();
    toast(`${preset.title}: the leaflets are filled.${preset.approximations.length ? ' Read what the model replaces or leaves out.' : ''}`, 'ok');
  }

  function renderMembraneFields() {
    const on = recipeNow().membrane;
    const changed = (name) => {
      if (name === 'membrane') { ensureBox(); renderMembraneFields(); renderEditor(); }
      // a leaflet changed by hand is no longer the known membrane
      if (name.startsWith('lipids_') && values.membrane_preset) { values.membrane_preset = ''; renderFollows(); }
      renderBoxFields();
      refreshLayout();
    };
    lipidEditors.length = 0;
    const leaflets = on ? ['lipids_upper', 'lipids_lower'].map((name) => {
      const editor = lipidControl(fieldOf(name), values, changed, { colors: lipidColor, catalog, counts: (field) => leafletCounts[field] });
      lipidEditors.push(editor);
      return editor.node;
    }) : null;
    setChildren(membraneFields, fieldControl(fieldOf('membrane'), values, changed, { prefix: 's' }),
      on && known ? presetPicker({ presets: known.membranes, notOffered: known.not_offered, current: values.membrane_preset || '', prefix: 's', onApply: applyPreset }) : null,
      on ? follows : null, leaflets,
      on && fieldOf('packing') ? fieldControl(fieldOf('packing'), values, () => refreshLayout(), { prefix: 's' }) : null);
    renderFollows();
  }

  function renderOthers() {
    const control = (field) => fieldControl(field, values, () => refreshLayout(), { prefix: 's' });
    const group = (name) => h('div', { class: 'fields' }, fields.filter((field) => field.group === name).map(control));
    setChildren(modelFields, group('Model'), group('Ions'));
    setChildren(protocolFields, group('Protocol'));
  }

  /** What each step holds now, next to its title: the choices are read without opening it. */
  function refreshSummaries(recipe, box, atoms) {
    const proteins = objects.filter((object) => !isSmall(object)).length;
    const small = objects.length - proteins;
    summaries.molecules.textContent = objects.length ? [proteins ? `${proteins} protein${proteins === 1 ? '' : 's'}` : '',
      small ? `${small} small molecule${small === 1 ? '' : 's'}` : ''].filter(Boolean).join(', ') : 'none yet';
    const preset = known && known.membranes.find((one) => one.name === values.membrane_preset);
    summaries.membrane.textContent = !recipe.membrane ? 'none: water alone'
      : (preset ? preset.title : recipe.lipids_upper.map((lipid) => `${lipid.name} ${lipid.ratio}`).join(' : ') + (recipe.lipids_lower.length ? ', two different leaflets' : ''));
    const [x, y, z] = box.size;
    summaries.box.textContent = box.shape === 'octahedron' ? `octahedron, ${fixed(x, 1)} nm` : `${fixed(x, 1)} × ${fixed(y, 1)} × ${fixed(z, 1)} nm`;
    summaries.model.textContent = `${recipe.force_field} · ${String(recipe.water).toUpperCase()} · ${recipe.salt} mol/L ${recipe.cation} Cl-`;
    summaries.protocol.textContent = `${recipe.temperature} K · ${recipe.production_ns} ns at ${recipe.time_step} fs`;
    summaries.build.textContent = `about ${round(atoms)} atoms`;
  }

  // ---- before the build: the server reads the recipe and says what to know of it
  /** What a build is asked with: the recipe as the scene stands, and the structures it places. */
  function payload() {
    const placed = new Set(objects.map((object) => object.structure));
    const recipe = { ...recipeNow(), objects: objects.map((object) => (object.attachedTo
      ? { structure: object.structure, name: object.name, attached_to: find(object.attachedTo).name }
      : { structure: object.structure, name: object.name, position: object.position.map((value) => Number(value.toFixed(4))), rotation: object.rotation })) };
    recipe.ligand_charges = Object.fromEntries([...structures.values()].filter((structure) => structure.kind === 'ligand' && placed.has(structure.key))
      .map((structure) => [structure.key, chargeOf(structure.key)]));
    if (!recipe.membrane) { delete recipe.lipids_upper; delete recipe.lipids_lower; delete recipe.membrane_preset; }
    const given = Object.fromEntries([...structures.values()].filter((structure) => placed.has(structure.key)).map((structure) => [structure.key, structure.text]));
    return { recipe, structures: given };
  }
  const check = buildCheck(builder.name, payload);
  function recipeChanged() {
    acknowledged = '';
    submit.lastChild.textContent = 'Build';
    check.stale();
    clearTimeout(checkTimer);
    // checked as the person goes, while the step is open and the structures are light enough to send at each change
    const weight = [...structures.values()].reduce((sum, structure) => sum + structure.text.length, 0);
    if (builder.available && steps.build && steps.build.open && weight < 600000) checkTimer = setTimeout(() => check.run(), 1200);
  }

  function renderForm() {
    ensureBox();
    renderMembraneFields();
    renderBoxFields();
    renderOthers();
    renderList();
    renderEditor();
  }

  function reset() {
    for (const object of objects) if (stage) stage.removeObject(object.id);
    objects.length = 0;
    structures.clear();
    for (const key of Object.keys(values)) delete values[key];
    selected = null;
    draft.sizedAlone = false;
    title.value = draft.title = '';
    error.hidden = true;
    renderForm();
    refreshLayout();
    refreshWarnings();
    if (stage) stage.look('side');
  }

  picker.addEventListener('change', async () => { await addFiles([...picker.files]); picker.value = ''; });
  code.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); addFromDatabase(); } });
  canvas.addEventListener('dragover', (event) => { event.preventDefault(); });
  canvas.addEventListener('drop', (event) => { event.preventDefault(); addFiles([...event.dataTransfer.files].filter((file) => /\.(pdb|ent|sdf|mol|mol2)$/i.test(file.name))); });
  canvas.addEventListener('keydown', (event) => {
    const object = find(selected);
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && (key === 'z' || key === 'y')) {
      if (key === 'y' || event.shiftKey) travel(history.future, history.past); else travel(history.past, history.future);
    } else if (event.ctrlKey || event.metaKey || event.altKey) return;
    else if (key === 'g' || key === 't') setMode('translate');
    else if (key === 'r') setMode('rotate');
    else if (key === 'f' && stage) stage.look();
    else if (key === 'escape') select(null);
    else if (!object) return;
    else if (key === 'delete' || key === 'backspace') remove(object.id);
    else if (key === 'd') duplicate(object.id);
    else {
      const step = event.shiftKey ? 0.5 : 0.1;
      const move = { arrowleft: [-step, 0, 0], arrowright: [step, 0, 0], arrowup: [0, step, 0], arrowdown: [0, -step, 0], pageup: [0, 0, step], pagedown: [0, 0, -step] }[key];
      if (!move) return;
      object.position = object.position.map((value, index) => value + move[index]);
      applyTransform(object);
    }
    event.preventDefault();
  });

  submit.addEventListener('click', async () => {
    error.hidden = true;
    submit.disabled = true;
    try {
      const { recipe, structures: given } = payload();
      const asked = JSON.stringify(recipe);
      if (acknowledged !== asked) {
        // the server reads the recipe first: what it warns of is shown before anything is launched
        clearTimeout(checkTimer);
        const result = await check.run();
        acknowledged = asked;
        if (result && (!result.ok || result.warnings)) {
          steps.build.open = true;
          check.node.scrollIntoView({ block: 'nearest' });
          if (result.ok) submit.lastChild.textContent = 'Build anyway';
          submit.disabled = false;
          return;
        }
      }
      const body = { builder: builder.name, title: title.value.trim(), recipe, structures: given, lane: lane.value, queue: true };
      if (threads.value.trim()) body.resources = { num_cpus: Number(threads.value) };
      const sim = await api(`/api/projects/${puid}/builds`, { method: 'POST', body });
      drafts.delete(puid);
      toast(`${sim.uid}: the build is queued`, 'ok');
      location.hash = `#/projects/${puid}/${sim.uid}`;
    } catch (failure) {
      fail(failure);
      submit.disabled = false;
    }
  });

  setChildren(ctx.content, h('div', { class: 'page wide' },
    h('div', { class: 'page-head' }, h('div', { class: 'title' }, h('h2', {}, 'All-atom scene'),
      h('div', { class: 'sub' }, 'Add molecules, move and turn them in space; the bilayer and the water follow. The build then makes exactly this scene: '
        + 'AMBER force fields, hydrogens, lipids, water and ions, converted to GROMACS with its equilibration protocol.')),
    h('div', { class: 'actions' }, button('Start again', { title: 'Empty the scene and put every setting back to its default', onclick: reset }))),
    builder.available ? toolsNotice(builder.name, lane) : h('div', { class: 'alert warn' }, `${builder.unavailable_reason} The scene can be composed, not built.`),
    error,
    h('div', { class: 'scene-editor' },
      h('div', { class: 'box scene-stage' },
        h('div', { class: 'scene-toolbar', role: 'toolbar', 'aria-label': 'Tools of the scene' },
          modes.translate, modes.rotate, h('span', { class: 'sep' }), undoButton, redoButton, h('span', { class: 'sep' }),
          h('button', { class: 'btn small', type: 'button', title: 'See the scene from the side', onclick: () => stage && stage.look('side') }, 'Side'),
          h('button', { class: 'btn small', type: 'button', title: 'See the scene from above', onclick: () => stage && stage.look('top') }, 'Top'),
          h('button', { class: 'btn small', type: 'button', title: 'Bring the whole scene in view (F)', onclick: () => stage && stage.look() }, 'Fit'),
          h('span', { class: 'grow' }), display, coloring),
        h('div', { class: 'scene-view' }, canvas, hint),
        h('div', { class: 'row wrap' }, status, h('span', { class: 'grow' }), classKey),
        h('div', { class: 'help' }, 'Click a molecule, then drag an arrow to move it or a ring to turn it. Drag the background to look around, '
          + 'right-drag to slide the view, wheel to zoom. z is up: the bilayer lies in the plane z = 0.')),
      h('div', { class: 'scene-panel' },
        step(1, 'molecules', 'Molecules', 'What is simulated: proteins and small molecules, placed in the scene.', true,
          h('div', { class: 'row wrap' }, button('Add files', { iconName: 'plus', title: 'Proteins as PDB files, small molecules as SDF or MOL2 files', onclick: () => picker.click() }), picker,
            h('span', { class: 'row', style: 'gap: 4px' }, code, source, button('Add', { onclick: addFromDatabase }))),
          h('div', { class: 'help', style: 'margin: 6px 0 8px' }, 'Proteins as PDB files: their water, ligands and ions are left out, their hydrogens rebuilt. '
            + 'Small molecules as SDF or MOL2 files with all their hydrogens: a ligand given in the coordinates of its protein follows it. '
            + 'Files can also be dropped on the scene.'),
          list, editor, warnings),
        step(2, 'membrane', 'Membrane', 'A bilayer or not, and its lipids: a known membrane, or leaflets composed by hand.', true, membraneFields),
        step(3, 'box', 'Box and water', 'How much room and water around the molecules.', true, boxFields),
        step(4, 'model', 'Force field, water and ions', 'The physical model: the parameters of the molecules, of the water and of the salt.', false, modelFields),
        step(5, 'protocol', 'Simulation protocol', 'Temperature, pressure, and how long the equilibration and the production last.', false, protocolFields),
        step(6, 'build', 'Check and build', 'What will be built, what to know before launching it, and where it runs.', true,
          legend, numbers, check.node,
          h('div', { class: 'fields', style: 'margin-top: 12px' },
            h('div', { class: 'field' }, h('label', { for: 's-title' }, 'Title'), title),
            h('div', { class: 'field' }, h('label', { for: 's-lane' }, 'Lane'), lane,
              h('div', { class: 'help' }, 'The machine or the queue the build runs on. A build uses CPU threads only, no GPU.')),
            h('div', { class: 'field' }, h('label', { for: 's-threads' }, 'CPU threads of the build'), threads,
              h('div', { class: 'help' }, 'Left empty: what the lane gives by default. More threads shorten the conversion and the checks; the packing of a bilayer runs on one.'))),
          h('div', { class: 'row' }, submit, h('span', { class: 'muted small' }, 'Packing a bilayer takes from minutes to more than an hour, on CPU.')))))));
  steps.build.addEventListener('toggle', () => { if (steps.build.open && !check.shown()) recipeChanged(); });

  renderForm();
  try {
    stage = await createStage(canvas, ctx.info.three, {
      onChange: (id, position, quaternion) => {
        const object = find(id);
        if (!object) return;
        object.position = position; object.rotation = quaternion;
        followAll(object.id);
        syncEditor();
        refreshLayout(false);
      },
      onSelect: (id) => { const picked = find(id); select(picked && picked.attachedTo ? picked.attachedTo : id); },
      onMoved: () => { refreshLayout(); refreshWarnings(); },
    });
    for (const object of objects) stage.addObject(object.id, structures.get(object.structure).molecule, objectColor(object), object.position, object.rotation);
    setMode('translate');
  } catch (failure) {
    setChildren(hint, failure.message);
    hint.hidden = false;
  }
  setChildren(hint, hint.textContent || 'Add a molecule to start: a PDB file, or a code of the PDB or of OPM. A bilayer can also be built alone.');
  if (fromUid && !objects.length) {
    try { await loadFrom(fromUid); } catch (failure) { fail(new Error(`Could not open the scene of ${fromUid}: ${failure.message}`)); }
  }
  refreshLayout();
  refreshWarnings();
  if (stage) stage.look('side');
  clearTimeout(history.timer);
  history.past.length = 0;          // the history starts with the scene as the page first shows it
  history.now = snapshot();
  remember();

  /** Opens the scene of a build, to change it and build again. */
  async function loadFrom(uid) {
    const sim = await api(simPath(puid, uid));
    const recipe = sim.spec && sim.spec.recipe;
    if (!recipe || sim.spec.builder !== builder.name) throw new Error('it is not an all-atom scene');
    for (const field of fields) if (recipe[field.name] !== undefined) values[field.name] = recipe[field.name];
    const known = (sim.spec.molecule && sim.spec.molecule.structures) || {};
    for (const key of new Set(recipe.objects.map((object) => object.structure))) {
      const file = `input/${key}.${known[key] && known[key].kind === 'ligand' ? known[key].format : 'pdb'}`;
      const response = await fetch(fileUrl(puid, uid, file), { credentials: 'same-origin' });
      if (!response.ok) throw new Error(`its file ${file} is gone`);
      const inspected = await api('/api/builders/inspect', { method: 'POST', body: { structure: await response.text(), scene: true } });
      const { text, original, ...report } = inspected;
      structures.set(key, { key, label: key, text: original || text, report, source: 'file', kind: report.kind || 'protein', molecule: parseMolecule(text, report.center_nm) });
    }
    const ids = {};
    for (const object of recipe.objects) ids[object.name] = addObject(object.structure, { position: object.position, rotation: object.rotation, name: object.name }).id;
    for (const object of recipe.objects) if (object.attached_to) { find(ids[object.name]).attachedTo = ids[object.attached_to]; follow(find(ids[object.name])); }
    title.value = draft.title = sim.title;
    renderForm();
  }

  return { destroy: () => { clearTimeout(layoutTimer); clearTimeout(movedTimer); clearTimeout(history.timer); if (stage) stage.dispose(); stage = null; } };
}
