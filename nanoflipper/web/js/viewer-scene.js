// The scene of the 3D view: a system loaded into Mol* (from the topology of the run and coordinates, or from a
// structure file alone), its molecules sorted into components (protein, lipids, water…), each drawn with the
// representation and colours chosen, and the frames of a film.
import { atomData, readTopology, registerThemes } from './viewer-themes.js';

export const CATEGORIES = [
  { key: 'protein', label: 'Protein' },
  { key: 'nucleic', label: 'Nucleic acids' },
  { key: 'lipid', label: 'Lipids' },
  { key: 'sterol', label: 'Sterols' },
  { key: 'other', label: 'Other molecules', hint: 'ligands, sugars, cofactors' },
  { key: 'ion', label: 'Ions' },
  { key: 'water', label: 'Water' },
];

// how to draw a component; ``polymer``: only for chains of residues, ``coarse``: only for (or ``atomic``: not for)
// coarse-grained systems. Sizes of the balls: a fraction of the van der Waals radius, or of σ/2 for Martini beads.
export const REPRESENTATIONS = {
  cartoon: { label: 'Cartoon', type: 'cartoon', polymer: true },
  backbone: { label: 'Backbone trace', type: 'backbone', polymer: true },
  sticks: { label: 'Sticks', type: 'ball-and-stick', params: { sizeFactor: 0.16, sizeAspectRatio: 1 }, atomic: true },
  'ball-and-stick': { label: 'Ball & stick', type: 'ball-and-stick', params: { sizeFactor: 0.25, sizeAspectRatio: 0.55 }, atomic: true },
  spheres: { label: 'Spheres (van der Waals)', type: 'spacefill', atomic: true },
  'beads-bonds': { label: 'Beads & bonds', type: 'ball-and-stick', size: 'nf-martini-size', params: { sizeFactor: 0.5, sizeAspectRatio: 0.45 }, coarse: true },
  beads: { label: 'Beads (σ/2)', type: 'spacefill', size: 'nf-martini-size', coarse: true },
  lines: { label: 'Lines', type: 'line' },
  points: { label: 'Points', type: 'point' },
  surface: { label: 'Surface (solvent-excluded)', type: 'molecular-surface', atomic: true },
  smooth: { label: 'Smooth surface', type: 'gaussian-surface' },
};

// how to colour it; ``needs``: what the system must have for the colouring to mean something
export const COLORS = {
  element: { label: 'Element', theme: 'element-symbol', atomic: true },
  ion: { label: 'Element of the ion', theme: 'nf-ion', only: 'ion' },
  secondary: { label: 'Secondary structure', theme: 'secondary-structure', polymer: true },
  chain: { label: 'Chain / molecule', theme: 'chain-id' },
  rainbow: { label: 'Rainbow (N → C)', theme: 'sequence-id', polymer: true },
  residue: { label: 'Residue name', theme: 'residue-name' },
  hydro: { label: 'Hydrophobicity (interface)', theme: 'nf-hydrophobicity', polymer: true },
  'hydro-octanol': { label: 'Hydrophobicity (octanol)', theme: 'nf-hydrophobicity-octanol', polymer: true },
  'residue-charge': { label: 'Charge of the residues', theme: 'nf-residue-charge', polymer: true },
  charge: { label: 'Partial charges (force field)', theme: 'nf-partial-charge', needs: 'charges' },
  martini: { label: 'Martini bead type', theme: 'nf-martini', needs: 'types', coarse: true },
  illustrative: { label: 'Illustrative', theme: 'illustrative' },
  uniform: { label: 'One colour', theme: 'uniform' },
};

// the colour of the carbons when atoms are coloured by element, one per kind of molecule: tells them apart
const CARBONS = { protein: 0x9aa4b2, nucleic: 0xc9a07a, lipid: 0xc8c6bd, sterol: 0xe2b33c, other: 0x4fb56a, ion: 0x909090, water: 0x909090 };
export const UNIFORM = { protein: '#5b8fd9', nucleic: '#d9875b', lipid: '#c9c4b6', sterol: '#e2b33c', other: '#4fb56a', ion: '#9b6fd6', water: '#7fc6e8' };

/** The default look of a kind of molecule. */
export function defaultStyle(category, coarse) {
  const cg = {
    protein: ['beads-bonds', 'chain'], nucleic: ['beads-bonds', 'chain'], lipid: ['beads-bonds', 'martini'], sterol: ['beads-bonds', 'martini'],
    other: ['beads-bonds', 'martini'], ion: ['beads-bonds', 'martini'], water: ['points', 'uniform'],
  };
  const aa = {
    protein: ['cartoon', 'secondary'], nucleic: ['cartoon', 'chain'], lipid: ['sticks', 'element'], sterol: ['sticks', 'element'],
    other: ['ball-and-stick', 'element'], ion: ['spheres', 'ion'], water: ['lines', 'element'],
  };
  const [repr, color] = (coarse ? cg : aa)[category];
  return { visible: true, repr, color, uniform: UNIFORM[category], opacity: 1 };
}

/** Ready-made looks: each changes the style of some kinds of molecules (the others keep theirs) and of the scene. */
export const PRESETS = [
  { key: 'overview', label: 'Overview', hint: 'Each kind of molecule drawn as is usual for it',
    style: (category, coarse) => defaultStyle(category, coarse) },
  { key: 'hydrophobic', label: 'Hydrophobic surface', hint: 'The surface of the protein by the hydrophobicity of its amino acids, the membrane faint',
    style: (category, coarse) => {
      if (category === 'protein') return { repr: coarse ? 'smooth' : 'surface', color: 'hydro', opacity: 1 };
      if (category === 'lipid' || category === 'sterol') return { ...defaultStyle(category, coarse), opacity: 0.35 };
      return null;
    } },
  { key: 'charges', label: 'Charges', hint: 'Partial charges of the force field where the topology gives them, else the charge of the residues',
    style: (category, coarse, has) => {
      const color = has.charges ? 'charge' : 'residue-charge';
      if (category === 'protein') return { repr: coarse ? 'smooth' : 'surface', color, opacity: 1 };
      if (category === 'lipid' || category === 'sterol' || category === 'other') {
        return has.charges ? { repr: coarse ? 'beads-bonds' : 'sticks', color: 'charge', opacity: 1 } : null;
      }
      if (category === 'ion') return has.charges ? { repr: coarse ? 'beads' : 'spheres', color: 'charge', opacity: 1 } : null;
      return null;
    } },
  { key: 'membrane', label: 'Packed membrane', hint: 'Lipids and sterols as spheres, the protein as a cartoon: how the bilayer packs around it',
    style: (category, coarse) => {
      if (category === 'protein') return { repr: coarse ? 'beads-bonds' : 'cartoon', color: 'chain', opacity: 1 };
      if (category === 'lipid' || category === 'sterol') return { repr: coarse ? 'beads' : 'spheres', color: coarse ? 'martini' : 'element', opacity: 1 };
      return null;
    } },
  { key: 'atoms', label: 'Every atom', hint: 'All molecules as balls and sticks, coloured by element (by bead type in Martini)',
    style: (category, coarse) => ({ repr: coarse ? 'beads-bonds' : ({ water: 'lines', ion: 'spheres' }[category] || 'ball-and-stick'),
      color: coarse ? 'martini' : category === 'ion' ? 'ion' : 'element', opacity: 1 }) },
  { key: 'illustrative', label: 'Illustration', hint: 'Spheres, flat colours, outlines and shadows: a figure in the style of David Goodsell',
    style: (category, coarse) => ({ repr: coarse ? 'beads' : 'spheres', color: 'illustrative', opacity: 1 }),
    scene: { outline: true, shadows: true } },
];

/** Whether a system read from a structure file alone is made of Martini beads: a backbone bead (BB), a phosphate or
 * choline bead (PO4, NC3), water of one bead. */
function guessCoarse(h, residues) {
  const offsets = h.residueAtomSegments.offsets;
  const atomName = h.atoms.label_atom_id;
  const compId = h.atoms.label_comp_id;
  for (let r = 0; r < Math.min(residues, 50000); r += 1) {
    const first = offsets[r];
    const size = offsets[r + 1] - first;
    for (let a = first; a < first + Math.min(size, 4); a += 1) {
      const name = atomName.value(a);
      if (name === 'BB' || name === 'PO4' || name === 'NC3' || name === 'ROH') return true;
    }
    if (size === 1 && (compId.value(first) === 'W' || compId.value(first) === 'PW')) return true;
  }
  return false;
}

function sleep(ms) { return new Promise((resolve) => { setTimeout(resolve, ms); }); }

/** A residue name as mol-script reads it: between backquotes, which allow + and - (Na+, Cl-). */
function symbol(name) {
  return /^[^\s`()]+$/.test(name) ? `\`${name}\`` : null;
}

export class Scene {
  constructor(viewer) {
    this.viewer = viewer;
    this.plugin = viewer.plugin;
    this.lib = window.molstar.lib;
    registerThemes(this.plugin);
    this.uniformDefaults = this.plugin.representation.structure.themes.colorThemeRegistry.get('uniform').defaultValues;
    this.clearState();
  }

  clearState() {
    this.structure = null;   // the node of the structure
    this.trajectory = null;  // the node of the trajectory: its frames
    this.model = null;       // the node that picks a frame of the trajectory
    this.coordinates = null; // the node of the frames, for their times
    this.components = new Map();  // category → { node, repr, atoms, residues, names }
    this.kindByName = new Map();  // residue name → category
    this.coarse = false;
    this.has = { charges: false, types: false, polymer: false };
    this.frame = 0;
    atomData.charges = null;
    atomData.types = null;
  }

  get frameCount() {
    const cell = this.trajectory && this.plugin.state.data.cells.get(this.trajectory.ref);
    return cell && cell.obj ? cell.obj.data.frameCount || 1 : 1;
  }

  /** The time of a frame in ps, when the file gives one. Mol* labels the times of an XTC file as steps, but they are
   * the times GROMACS wrote, in ps. */
  frameTime(index) {
    const cell = this.coordinates && this.plugin.state.data.cells.get(this.coordinates.ref);
    const frame = cell && cell.obj && cell.obj.data.frames[index];
    return frame && frame.time && Number.isFinite(frame.time.value) ? frame.time.value : null;
  }

  /** Loads a system: ``topology`` (text the server reduced), ``coordinates`` ({data: bytes, format: dcd|xtc}),
   * ``model`` ({data: text, format: gro|pdb}), from the topology and coordinates, else from a model and
   * coordinates, else from the model alone. ``coarse``: Martini beads (null: guessed from the names of the
   * atoms); ``names``: the residue names of water, ions, sterols and lipids the server knows. */
  async load({ topology = null, coordinates = null, model = null, coarse = false, names }) {
    const pl = this.plugin;
    const T = this.lib.plugin.StateTransforms;
    await pl.clear();
    this.clearState();
    this.coarse = coarse;
    let trajectory;
    if (topology && coordinates) {
      const parsed = readTopology(topology);
      atomData.charges = parsed.charges;
      atomData.types = parsed.types;
      this.has.charges = true;
      this.has.types = coarse;
      const topo = await pl.dataFormats.get('top').parse(pl, await pl.builders.data.rawData({ data: topology, label: 'topology' }));
      this.coordinates = await pl.dataFormats.get(coordinates.format).parse(pl, await pl.builders.data.rawData({ data: coordinates.data, label: 'coordinates' }));
      trajectory = await pl.build().toRoot().apply(T.Model.TrajectoryFromModelAndCoordinates,
        { modelRef: topo.topology.ref, coordinatesRef: this.coordinates.ref }, { dependsOn: [topo.topology.ref, this.coordinates.ref] }).commit();
    } else if (model && coordinates) {
      const parsed = await pl.dataFormats.get(model.format).parse(pl, await pl.builders.data.rawData({ data: model.data, label: 'model' }));
      const first = await pl.builders.structure.createModel(parsed.trajectory);
      this.coordinates = await pl.dataFormats.get(coordinates.format).parse(pl, await pl.builders.data.rawData({ data: coordinates.data, label: 'coordinates' }));
      trajectory = await pl.build().toRoot().apply(T.Model.TrajectoryFromModelAndCoordinates,
        { modelRef: first.ref, coordinatesRef: this.coordinates.ref }, { dependsOn: [first.ref, this.coordinates.ref] }).commit();
    } else {
      const parsed = await pl.dataFormats.get(model.format).parse(pl, await pl.builders.data.rawData({ data: model.data, label: 'model' }));
      trajectory = parsed.trajectory;
    }
    this.trajectory = trajectory;
    this.model = await pl.builders.structure.createModel(trajectory);
    if (topology) {
      // the bonds of a topology are dropped by Mol* past a length it guesses from the elements, which Martini beads
      // and some atom names do not have: every bond of the topology is kept (the films are made whole, so none
      // crosses the box)
      const bonds = this.model.cell.obj.data._dynamicPropertyData && this.model.cell.obj.data._dynamicPropertyData.index_pair_bonds;
      if (bonds) bonds.maxDistance = Infinity;
    }
    this.structure = await pl.builders.structure.createStructure(this.model);
    await this.makeComponents(names || { water: [], ions: [], sterols: [], lipids: [] });
  }

  /** Sorts the residues by kind of molecule, from their names and what Mol* knows of them, and makes one component
   * of each kind. */
  async makeComponents(names) {
    const data = this.structure.cell.obj.data;
    const model = data.models[0];
    const h = model.atomicHierarchy;
    const types = h.derived.residue.moleculeType;
    const offsets = h.residueAtomSegments.offsets;
    const compId = h.atoms.label_comp_id;
    const water = new Set(names.water);
    const ions = new Set(names.ions);
    const sterols = new Set(names.sterols);
    const lipids = new Set(names.lipids || []);
    // Mol* MoleculeType: 2 water, 3 ion, 4 lipid, 5 protein, 6 RNA, 7 DNA, 8 PNA
    const kindOf = (name, type) => {
      if (water.has(name) || type === 2) return 'water';
      if (ions.has(name) || type === 3) return 'ion';
      if (sterols.has(name)) return 'sterol';
      if (lipids.has(name) || type === 4) return 'lipid';
      if (type === 5) return 'protein';
      if (type >= 6 && type <= 8) return 'nucleic';
      return 'other';
    };
    const byName = new Map();
    const found = new Map();
    const count = h.residues._rowCount;
    if (this.coarse === null) this.coarse = guessCoarse(h, count);
    for (let r = 0; r < count; r += 1) {
      const name = compId.value(offsets[r]);
      let kind = byName.get(name);
      if (!kind) { kind = kindOf(name, types[r]); byName.set(name, kind); }
      let entry = found.get(kind);
      if (!entry) { entry = { atoms: 0, residues: 0, names: new Set() }; found.set(kind, entry); }
      entry.atoms += offsets[r + 1] - offsets[r];
      entry.residues += 1;
      entry.names.add(name);
    }
    this.kindByName = byName;
    this.has.polymer = found.has('protein') || found.has('nucleic');
    for (const { key, label } of CATEGORIES) {
      const entry = found.get(key);
      if (!entry) continue;
      const symbols = [...entry.names].map(symbol).filter(Boolean);
      const expression = `(sel.atom.atom-groups :residue-test (set.has (set ${symbols.join(' ')}) atom.label_comp_id))`;
      const node = await this.plugin.builders.structure.tryCreateComponent(this.structure,
        { type: { name: 'script', params: { language: 'mol-script', expression } }, nullIfEmpty: true, label }, `nf-${key}`);
      if (node) this.components.set(key, { node, repr: null, atoms: entry.atoms, residues: entry.residues, names: [...entry.names].sort() });
    }
  }

  /** Whether a representation or colouring fits a kind of molecule of this system. */
  fits(option, category) {
    if (option.polymer && category !== 'protein' && category !== 'nucleic') return false;
    if (option.only && category !== option.only) return false;
    if (option.coarse && !this.coarse) return false;
    if (option.atomic && this.coarse) return false;
    if (option.needs && !this.has[option.needs]) return false;
    return true;
  }

  /** Draws a component as ``style`` says: {visible, repr, color, uniform, opacity}. */
  async draw(category, style) {
    const component = this.components.get(category);
    if (!component) return;
    const pl = this.plugin;
    if (component.repr) {
      await pl.build().delete(component.repr.ref).commit();
      component.repr = null;
    }
    if (!style.visible) return;
    let reprKey = style.repr;
    if (!REPRESENTATIONS[reprKey] || !this.fits(REPRESENTATIONS[reprKey], category)) reprKey = defaultStyle(category, this.coarse).repr;
    let colorKey = style.color;
    if (!COLORS[colorKey] || !this.fits(COLORS[colorKey], category)) colorKey = defaultStyle(category, this.coarse).color;
    if (!this.fits(COLORS[colorKey], category)) colorKey = 'uniform';
    const repr = REPRESENTATIONS[reprKey];
    const color = COLORS[colorKey];
    const typeParams = { ...(repr.params || {}) };
    if (style.opacity < 1) typeParams.alpha = style.opacity;
    if (repr.type === 'molecular-surface' || repr.type === 'gaussian-surface') typeParams.quality = 'auto';
    const one = (value) => ({ ...this.uniformDefaults, value });
    const own = parseInt(String(style.uniform || UNIFORM[category]).slice(1), 16);
    let colorParams;
    if (colorKey === 'uniform') colorParams = one(own);
    else if (colorKey === 'element') colorParams = { carbonColor: { name: 'uniform', params: one(CARBONS[category]) } };
    else if (colorKey === 'illustrative') colorParams = { style: { name: 'uniform', params: one(own) }, carbonLightness: 0.8 };
    const params = { type: repr.type, typeParams, color: color.theme };
    if (colorParams) params.colorParams = colorParams;
    if (repr.size) params.size = repr.size;
    component.repr = await pl.builders.structure.representation.addRepresentation(component.node, params, { tag: `nf-${category}` });
    component.shown = { repr: reprKey, color: colorKey };
  }

  /** Goes to a frame of the film. */
  async setFrame(index) {
    if (!this.model) return;
    const n = this.frameCount;
    const target = Math.max(0, Math.min(n - 1, index));
    await this.plugin.build().to(this.model.ref).update((old) => ({ ...old, modelIndex: target })).commit();
    this.frame = target;
  }

  // ------------------------------------------------------------------ camera and scene
  /** Looks at the whole system from the side (z up, how membranes are built) or down the z axis. */
  look(direction) {
    const canvas = this.plugin.canvas3d;
    const data = this.structure && this.structure.cell.obj && this.structure.cell.obj.data;
    if (!canvas || !data) return;
    const { center, radius } = data.boundary.sphere;
    const [x, y, z] = center;
    const distance = canvas.camera.getTargetDistance(Math.max(radius, 0.01));
    canvas.camera.setState(direction === 'top'
      ? { target: [x, y, z], radius, position: [x, y, z + distance], up: [0, 1, 0] }
      : { target: [x, y, z], radius, position: [x, y - distance, z], up: [0, 0, 1] }, 250);
  }

  camera() { return this.plugin.canvas3d ? this.plugin.canvas3d.camera.getSnapshot() : null; }

  async restoreCamera(snapshot) {
    // Mol* frames a new structure a moment after drawing it: the camera is set once that is done
    await sleep(120);
    if (snapshot && this.plugin.canvas3d) this.plugin.canvas3d.camera.setState(snapshot, 0);
    else this.look('side');
  }

  /** Background (a colour as a number), outlines and ambient occlusion (the shadows of the molecules on each other). */
  setLook({ background, outline, shadows }) {
    const canvas = this.plugin.canvas3d;
    if (!canvas) return;
    const dark = background < 0x808080;
    canvas.setProps({
      renderer: { backgroundColor: background },
      postprocessing: {
        outline: outline ? { name: 'on', params: { scale: 1, threshold: 0.33, color: dark ? 0xffffff : 0x000000, includeTransparent: true } } : { name: 'off', params: {} },
        occlusion: shadows ? { name: 'on', params: { samples: 32, multiScale: { name: 'off', params: {} }, radius: 5, bias: 0.8, blurKernelSize: 15,
          blurDepthBias: 0.5, resolutionScale: 1, color: 0x000000, transparentThreshold: 0.4 } } : { name: 'off', params: {} },
      },
    });
  }

  /** The view as a PNG (a data: address), twice the size of the canvas. */
  async screenshot() {
    const helper = this.plugin.helpers.viewportScreenshot;
    const canvas = this.plugin.canvas3d;
    const width = Math.round(canvas.webgl.gl.drawingBufferWidth * 2 / (window.devicePixelRatio || 1));
    const height = Math.round(canvas.webgl.gl.drawingBufferHeight * 2 / (window.devicePixelRatio || 1));
    helper.behaviors.values.next({ ...helper.behaviors.values.value, resolution: { name: 'custom', params: { width, height } }, transparent: false });
    return helper.getImageDataUri();
  }
}
