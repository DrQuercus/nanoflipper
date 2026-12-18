// The builder: choose what to build, give the molecule, set the recipe, and see what will come out before building.
// The 3D view shows the molecule as it was given; the sketch and the numbers follow every change of the form. They are
// estimates: the build itself says how many particles the system has.
import { api } from '../api.js';
import { h, setChildren, button, toast } from '../dom.js';
import { createViewer } from '../molstar.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const WATERS_PER_NM3 = 33.4;        // liquid water
const MARTINI_BEADS_PER_NM3 = 8.3;  // one water bead stands for four molecules
const AREA_PER_LIPID = 0.6;         // nm², what insane uses
const BILAYER_NM = 4.0;
const LEAFLET_COLORS = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)'];

function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) if (value !== null && value !== undefined) el.setAttribute(key, String(value));
  for (const child of children.flat()) if (child !== null && child !== undefined) el.append(child);
  return el;
}

const round = (value) => (value >= 1000 ? Math.round(value / 100) * 100 : Math.round(value / 10) * 10).toLocaleString('en-GB');

/** What a protein in water will be: the box and the number of atoms, from the size of the molecule. */
function estimateWater(recipe, molecule) {
  if (!molecule) return null;
  const d = recipe.box_distance;
  let edge;
  let volume;
  if (recipe.box_type === 'cubic') {
    edge = Math.max(...molecule.size_nm) + 2 * d;
    volume = edge ** 3;
  } else {
    edge = molecule.diameter_nm + 2 * d;     // the distance between periodic images
    volume = (recipe.box_type === 'dodecahedron' ? 0.707 : 0.77) * edge ** 3;
  }
  const proteinVolume = molecule.residues * 0.14;
  const waters = Math.max(0, (volume - proteinVolume) * WATERS_PER_NM3);
  const ions = recipe.salt * 0.602 * volume * 2;
  return { edge, volume, waters, atoms: molecule.atoms * 2 + waters * 3 + ions,
    lines: [`${recipe.box_type} box, ${edge.toFixed(1)} nm between periodic images`,
      `about ${round(waters)} water molecules`, `about ${round(molecule.atoms * 2 + waters * 3 + ions)} atoms in all`] };
}

/** What a Martini membrane will be: lipids per leaflet, water beads, particles. */
function estimateMembrane(recipe, molecule) {
  const area = recipe.box_x * recipe.box_y;
  const footprint = molecule ? Math.min(area * 0.5, Math.PI * (Math.min(molecule.size_nm[0], molecule.size_nm[1]) / 2) ** 2) : 0;
  const lipids = Math.max(0, (area - footprint) / AREA_PER_LIPID);
  const water = Math.max(0, area * (recipe.box_z - BILAYER_NM)) * MARTINI_BEADS_PER_NM3;
  const beads = lipids * 2 * 12 + water + (molecule ? molecule.residues * 2.3 : 0);
  return { lipids, water, beads,
    lines: [`about ${Math.round(lipids)} lipids in each leaflet`, `about ${round(water)} water beads (${(recipe.box_z - BILAYER_NM).toFixed(1)} nm of water)`,
      `about ${round(beads)} particles in all`] };
}

function sketchWater(recipe, molecule, estimate) {
  const W = 320;
  const H = 210;
  const side = 170;
  const x0 = (W - side) / 2;
  const y0 = 18;
  const scale = side / estimate.edge;
  const mw = Math.max(8, molecule.size_nm[0] * scale);
  const mh = Math.max(8, molecule.size_nm[2] * scale);
  const mx = W / 2 - mw / 2;
  const my = y0 + side / 2 - mh / 2;
  const box = recipe.box_type === 'cubic'
    ? s('rect', { x: x0, y: y0, width: side, height: side, class: 'sk-box' })
    : s('polygon', { class: 'sk-box', points: [[0.29, 0], [0.71, 0], [1, 0.29], [1, 0.71], [0.71, 1], [0.29, 1], [0, 0.71], [0, 0.29]]
      .map(([a, b]) => `${x0 + a * side},${y0 + b * side}`).join(' ') });
  return s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img',
    'aria-label': `Sketch: the protein in a ${recipe.box_type} box, ${recipe.box_distance} nm from its edge` },
  box, s('ellipse', { cx: W / 2, cy: y0 + side / 2, rx: mw / 2, ry: mh / 2, class: 'sk-protein' }),
  s('line', { x1: mx + mw, x2: x0 + side, y1: y0 + side / 2, y2: y0 + side / 2, class: 'sk-dim' }),
  s('text', { x: (mx + mw + x0 + side) / 2, y: y0 + side / 2 - 5, 'text-anchor': 'middle' }, `${recipe.box_distance} nm`),
  s('text', { x: W / 2, y: H - 4, 'text-anchor': 'middle' }, `${estimate.edge.toFixed(1)} nm`),
  s('text', { x: W / 2, y: my - 5 > y0 + 12 ? my - 5 : y0 + 12, 'text-anchor': 'middle' }, 'protein'));
}

function leafletBand(lipids, x, y, width, height) {
  const total = lipids.reduce((sum, lipid) => sum + lipid.ratio, 0) || 1;
  let at = x;
  return lipids.map((lipid, i) => {
    const w = (width * lipid.ratio) / total;
    const rect = s('rect', { x: at + 1, y, width: Math.max(0, w - 2), height, rx: 2, fill: LEAFLET_COLORS[i % LEAFLET_COLORS.length], opacity: i < 3 ? 1 : 0.5 });
    at += w;
    return rect;
  });
}

function sketchMembrane(recipe, molecule) {
  const W = 320;
  const H = 210;
  const width = 230;
  const x0 = (W - width) / 2;
  const height = 160;
  const y0 = 14;
  const scale = height / recipe.box_z;
  const band = (BILAYER_NM / 2) * scale;
  const mid = y0 + height / 2;
  const lower = recipe.lipids_lower.length ? recipe.lipids_lower : recipe.lipids_upper;
  const protein = molecule ? s('rect', { class: 'sk-protein',
    x: W / 2 - Math.max(10, (molecule.size_nm[0] * width) / recipe.box_x) / 2,
    y: mid - Math.min(height, molecule.size_nm[2] * scale) / 2 - recipe.protein_shift * scale,
    width: Math.max(10, (molecule.size_nm[0] * width) / recipe.box_x), height: Math.min(height, molecule.size_nm[2] * scale), rx: 8 }) : null;
  return s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img',
    'aria-label': `Sketch, side view: a bilayer in a box of ${recipe.box_x} by ${recipe.box_z} nm, water above and below` },
  s('rect', { x: x0, y: y0, width, height, class: 'sk-box' }),
  leafletBand(recipe.lipids_upper, x0, mid - band, width, band - 1),
  leafletBand(lower, x0, mid + 1, width, band - 1),
  protein,
  s('text', { x: x0 + 6, y: y0 + 14 }, 'water'), s('text', { x: x0 + 6, y: y0 + height - 6 }, 'water'),
  s('text', { x: W / 2, y: H - 22, 'text-anchor': 'middle' }, `${recipe.box_x} nm`),
  s('text', { x: x0 - 6, y: mid + 4, 'text-anchor': 'end' }, `${recipe.box_z} nm`));
}

export async function mount(ctx, puid) {
  const [project, builders] = await Promise.all([api(`/api/projects/${puid}`), api('/api/builders')]);
  ctx.setCrumbs([{ label: 'Projects', href: '#/projects' }, { label: `${project.uid} ${project.title}`, href: `#/projects/${puid}` },
    { label: 'Build a system' }]);
  const lanes = ctx.info.lanes;
  const state = { builder: builders.find((b) => b.available) || builders[0], molecule: null, structure: '', fileName: '', values: {} };
  const error = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const choices = h('div', { class: 'builder-choices', role: 'radiogroup', 'aria-label': 'What to build' });
  const moleculeBox = h('div', { class: 'box' });
  const fieldsBox = h('div', {});
  const sketch = h('div', { class: 'sketch' });
  const numbers = h('ul', { class: 'estimate' });
  const stage = h('div', { class: 'builder-stage' }, h('div', { id: 'builder-canvas', class: 'vw-canvas' }),
    h('div', { class: 'vw-msg', id: 'builder-msg' }, 'The molecule appears here once its file is chosen.'));
  const title = h('input', { id: 'b-title', type: 'text', autocomplete: 'off' });
  const lane = h('select', { id: 'b-lane' }, lanes.length > 1 ? h('option', { value: 'auto' }, 'Automatic: where there is room') : null,
    lanes.map((l) => h('option', { value: l.name }, `${l.name}${l.machine ? ` (${l.machine})` : ''}`)));
  lane.value = lanes[0].name;
  const submit = button('Build', { kind: 'primary', iconName: 'play' });
  const picker = h('input', { type: 'file', id: 'b-file', accept: '.pdb,.ent' });
  let viewer = null;
  let titleTouched = false;
  title.addEventListener('input', () => { titleTouched = true; });

  function recipe() {
    const out = {};
    for (const field of state.builder.fields) out[field.name] = state.values[field.name] ?? field.default;
    return out;
  }

  function refreshEstimate() {
    const now = recipe();
    const water = state.builder.name === 'protein_in_water';
    const estimate = water ? estimateWater(now, state.molecule) : estimateMembrane(now, state.molecule);
    if (!estimate) {
      setChildren(sketch, h('div', { class: 'muted small' }, 'The sketch and the numbers come with the molecule.'));
      setChildren(numbers);
      return;
    }
    setChildren(sketch, water ? sketchWater(now, state.molecule, estimate) : sketchMembrane(now, state.molecule));
    setChildren(numbers, estimate.lines.map((line) => h('li', {}, line)));
    if (!water) {
      const upper = now.lipids_upper.map((lipid, i) => h('span', {}, h('i', { class: 'key', style: `background: ${LEAFLET_COLORS[i % 3]}` }), lipid.name));
      numbers.prepend(h('li', { class: 'plot-legend' }, upper));
    }
  }

  function lipidEditor(field) {
    const rows = h('div', { class: 'stack', style: 'gap: 6px' });
    const read = () => { state.values[field.name] = [...rows.children].map((row) => ({ name: row.querySelector('select').value,
      ratio: Number(row.querySelector('input').value) || 0 })).filter((lipid) => lipid.ratio > 0); refreshEstimate(); };
    const add = (lipid) => {
      const row = h('div', { class: 'row' },
        h('select', { 'aria-label': 'Lipid', onchange: read }, field.choices.map((name) => h('option', { value: name, selected: name === lipid.name }, name))),
        h('input', { type: 'number', min: '0', step: 'any', value: String(lipid.ratio), 'aria-label': 'Ratio', style: 'max-width: 90px', oninput: read }),
        h('button', { class: 'btn small', type: 'button', 'aria-label': 'Remove this lipid', onclick: () => { row.remove(); read(); } }, '×'));
      rows.append(row);
    };
    (state.values[field.name] ?? field.default).forEach(add);
    return h('div', { class: 'field' }, h('label', {}, field.label), rows,
      h('div', {}, button('Add a lipid', { iconName: 'plus', small: true, onclick: () => { add({ name: field.choices[0], ratio: 1 }); read(); } })),
      h('div', { class: 'help' }, field.help || 'Each lipid with its share of the leaflet (ratios, not percentages).'));
  }

  function control(field) {
    const id = `b-${field.name}`;
    if (field.type === 'lipids') return lipidEditor(field);
    const set = (value) => { state.values[field.name] = value; refreshEstimate(); };
    if (field.type === 'boolean') {
      const box = h('input', { type: 'checkbox', id, checked: state.values[field.name] ?? field.default, onchange: () => set(box.checked) });
      return h('div', { class: 'field' }, h('div', { class: 'field check' }, box, h('label', { for: id }, field.label)),
        field.help ? h('div', { class: 'help' }, field.help) : null);
    }
    let input;
    if (field.type === 'choice') {
      input = h('select', { id, onchange: () => set(input.value) }, field.choices.map((choice) => h('option', { value: choice }, choice)));
      input.value = state.values[field.name] ?? field.default;
    } else {
      input = h('input', { id, type: 'number', step: 'any', min: field.min, max: field.max, value: String(state.values[field.name] ?? field.default),
        oninput: () => { if (input.value !== '' && !Number.isNaN(Number(input.value))) set(Number(input.value)); } });
    }
    return h('div', { class: 'field' }, h('label', { for: id }, field.label, field.unit ? h('span', { class: 'muted' }, ` (${field.unit})`) : null), input,
      field.help ? h('div', { class: 'help' }, field.help) : null);
  }

  function renderFields() {
    const groups = [];
    for (const field of state.builder.fields) {
      if (field.group === 'Protein' && !state.molecule) continue;   // nothing to place without a protein
      let group = groups.find((g) => g.name === field.group);
      if (!group) groups.push(group = { name: field.group, fields: [] });
      group.fields.push(field);
    }
    setChildren(fieldsBox, groups.map((group) => h('div', { class: 'box', style: 'margin-top: 12px' }, h('h4', {}, group.name),
      h('div', { class: group.fields.some((f) => f.type === 'lipids') ? '' : 'fields' }, group.fields.map(control)))));
  }

  function renderMolecule() {
    const need = state.builder.structure;
    const found = state.molecule;
    setChildren(moleculeBox, h('h4', {}, need === 'required' ? 'Molecule' : 'Protein (optional)'),
      h('div', { class: 'field' }, h('label', { for: 'b-file' }, 'Structure, as a PDB file'), picker,
        h('div', { class: 'help' }, need === 'required' ? 'Proteins only: water, ligands and other molecules of the file are left out.'
          : 'Without a file, the membrane is built alone. Give a structure oriented along z (from OPM, for example).')),
      found ? h('div', { class: 'alert info', style: 'margin: 0' },
        `${state.fileName}: ${found.residues} residues in ${Object.keys(found.chains).length} chain${Object.keys(found.chains).length === 1 ? '' : 's'} `
        + `(${Object.entries(found.chains).map(([chain, n]) => `${chain}: ${n}`).join(', ')}), ${found.atoms.toLocaleString('en-GB')} atoms, `
        + `${found.size_nm.map((v) => v.toFixed(1)).join(' × ')} nm.`
        + (Object.keys(found.removed).length ? `\nLeft out: ${Object.entries(found.removed).map(([name, n]) => `${n} ${name}`).join(', ')}.` : ''),
      state.builder.structure === 'optional' ? h('div', {}, h('button', { class: 'link-btn', type: 'button', onclick: () => {
        state.molecule = null; state.structure = ''; state.fileName = ''; picker.value = ''; renderAll();
        if (viewer) viewer.plugin.clear();
        document.getElementById('builder-msg').hidden = false;
      } }, 'Build without this protein')) : null) : null);
  }

  function renderChoices() {
    setChildren(choices, builders.map((builder) => {
      const id = `b-kind-${builder.name}`;
      const radio = h('input', { type: 'radio', name: 'builder', id, checked: builder === state.builder, disabled: !builder.available,
        onchange: () => { state.builder = builder; state.values = {}; renderAll(); } });
      return h('label', { class: `builder-choice${builder === state.builder ? ' on' : ''}${builder.available ? '' : ' off'}`, for: id }, radio,
        h('span', {}, h('b', {}, builder.title), h('span', { class: 'muted small' }, builder.available ? builder.description : builder.unavailable_reason)));
    }));
  }

  function renderAll() {
    renderChoices();
    renderMolecule();
    renderFields();
    refreshEstimate();
    if (!titleTouched) title.value = state.fileName ? `${state.fileName.replace(/\.[^.]+$/, '')}, ${state.builder.title.toLowerCase()}` : state.builder.title;
  }

  picker.addEventListener('change', async () => {
    const file = picker.files[0];
    if (!file) return;
    error.hidden = true;
    try {
      const text = await file.text();
      state.molecule = await api('/api/builders/inspect', { method: 'POST', body: { structure: text } });
      state.structure = text;
      state.fileName = file.name;
      renderAll();
      document.getElementById('builder-msg').hidden = true;
      if (!viewer) viewer = await createViewer(ctx.info.molstar, 'builder-canvas');
      await viewer.plugin.clear();
      await viewer.loadStructureFromData(text, 'pdb', false);
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
      error.scrollIntoView({ block: 'nearest' });
    }
  });

  submit.addEventListener('click', async () => {
    error.hidden = true;
    submit.disabled = true;
    try {
      const body = { builder: state.builder.name, title: title.value.trim(), recipe: recipe(), lane: lane.value, queue: true };
      if (state.structure) body.structure = state.structure;
      const sim = await api(`/api/projects/${puid}/builds`, { method: 'POST', body });
      toast(`${sim.uid}: the build is queued`, 'ok');
      location.hash = `#/projects/${puid}/${sim.uid}`;
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
      error.scrollIntoView({ block: 'nearest' });
      submit.disabled = false;
    }
  });

  setChildren(ctx.content, h('div', { class: 'page' },
    h('div', { class: 'page-head' }, h('div', { class: 'title' }, h('h2', {}, 'Build a system'),
      h('div', { class: 'sub' }, 'The build runs as a job and leaves GROMACS inputs in the project; a simulation is then created from them. For an all-atom membrane, build it with CHARMM-GUI and import its archive.'))),
    error,
    h('div', { class: 'builder' },
      h('div', { class: 'builder-form' }, choices, moleculeBox, fieldsBox,
        h('div', { class: 'box', style: 'margin-top: 12px' }, h('h4', {}, 'Build'),
          h('div', { class: 'fields' },
            h('div', { class: 'field' }, h('label', { for: 'b-title' }, 'Title'), title),
            h('div', { class: 'field' }, h('label', { for: 'b-lane' }, 'Lane'), lane)),
          h('div', { class: 'row' }, submit, h('span', { class: 'muted small' }, 'A build takes a few CPU threads for some minutes, no GPU.')))),
      h('div', { class: 'builder-preview' },
        h('div', { class: 'box' }, h('h4', {}, 'Molecule'), stage),
        h('div', { class: 'box', style: 'margin-top: 12px' }, h('h4', {}, 'What will be built (estimate)'), sketch, numbers)))));
  renderAll();
  return { destroy: () => { if (viewer) viewer.dispose(); } };
}
