// The colour and size themes the 3D view adds to Mol*: partial charges of the force field, hydrophobicity of the
// amino acids (Wimley–White, with the residue names of AMBER and CHARMM), Martini bead types and sizes. Each says
// where its values come from in its legend.

/** What the themes read of the system shown: per atom (index in the model), from its topology. */
export const atomData = { charges: null, types: null };

/** Wimley–White whole-residue free energies of transfer, kcal/mol: water to the POPC interface (Wimley & White 1996,
 * Nat Struct Biol 3:842, doi:10.1038/nsb1096-842) and water to octanol (Wimley, Creamer & White 1996, Biochemistry
 * 35:5109, doi:10.1021/bi9600153). The values are those of Mol* (src/mol-model/structure/model/types.ts), which
 * cites the first paper; the charged and neutral forms of Asp, Glu and His are told apart. */
const WIMLEY_WHITE = {
  ALA: [0.17, 0.50], ARG: [0.81, 1.81], ASN: [0.42, 0.85], ASP: [1.23, 3.64], ASH: [-0.07, 0.43], CYS: [-0.24, -0.02],
  GLN: [0.58, 0.77], GLU: [2.02, 3.63], GLH: [-0.01, 0.11], GLY: [0.01, 1.15], HIS: [0.17, 0.11], HIP: [0.96, 2.33],
  ILE: [-0.31, -1.12], LEU: [-0.56, -1.25], LYS: [0.99, 2.80], MET: [-0.23, -0.67], PHE: [-1.13, -1.71], PRO: [0.45, 0.14],
  SER: [0.13, 0.46], THR: [0.14, 0.25], TRP: [-1.85, -2.09], TYR: [-0.94, -0.71], VAL: [0.07, -0.46],
};
// the names force fields give the same residues: protonation states, disulfides; LYN (neutral lysine) and CYM
// (deprotonated cysteine) have no value
const SAME_AS = { HID: 'HIS', HIE: 'HIS', HSD: 'HIS', HSE: 'HIS', HISD: 'HIS', HISE: 'HIS', HISA: 'HIS', HISB: 'HIS', HSP: 'HIP', HISH: 'HIP',
  LYSH: 'LYS', CYX: 'CYS', CYS2: 'CYS', ASPP: 'ASH', ASPH: 'ASH', GLUP: 'GLH', GLUH: 'GLH' };

export function hydrophobicity(name, scale = 0) {
  let key = String(name || '').toUpperCase();
  // AMBER names its terminal residues NALA, CALA…
  if (key.length === 4 && (key[0] === 'N' || key[0] === 'C') && !WIMLEY_WHITE[key] && !SAME_AS[key]) {
    const rest = key.slice(1);
    if (WIMLEY_WHITE[rest] || SAME_AS[rest]) key = rest;
  }
  key = SAME_AS[key] || key;
  const values = WIMLEY_WHITE[key];
  return values ? values[scale] : null;
}

export const GREY = 0xb4b4b0;
function mix(a, b, t) {
  const c = (shift) => Math.round(((a >> shift) & 255) * (1 - t) + ((b >> shift) & 255) * t);
  return (c(16) << 16) | (c(8) << 8) | c(0);
}
const WHITE = 0xf7f7f4;
export const PALETTES = {
  charge: { negative: 0xd03b3b, positive: 0x2a5fd6 },
  hydro: { hydrophobic: 0xd99a1e, hydrophilic: 0x1f8fb3 },
};

/** The atom (index in its model) a location of Mol* is about: an atom, or the first atom of a bond. */
function atomOf(location) {
  if (location.kind === 'element-location') return { unit: location.unit, element: location.element };
  if (location.kind === 'bond-location') return { unit: location.aUnit, element: location.aUnit.elements[location.aIndex] };
  return null;
}
function residueName(atom) {
  return atom.unit.model.atomicHierarchy.atoms.label_comp_id.value(atom.element);
}

// Charge of the residues, by the names force fields give their protonation states (AMBER, CHARMM, GROMOS and
// OPLS-AA as in GROMACS): Arg, Lys and the doubly protonated His positive, Asp, Glu and the deprotonated Cys (CYM)
// negative, their neutral forms (ASH, GLH, LYN, HID…) neutral; HIS alone does not say which form the run used.
const POSITIVE = new Set(['ARG', 'LYS', 'LYSH', 'HIP', 'HSP', 'HISH']);
const NEGATIVE = new Set(['ASP', 'GLU', 'CYM']);
const AMBIGUOUS = new Set(['HIS']);
const NEUTRAL = new Set(['ALA', 'ASN', 'CYS', 'GLN', 'GLY', 'ILE', 'LEU', 'MET', 'PHE', 'PRO', 'SER', 'THR', 'TRP', 'TYR', 'VAL', 'HID',
  'HIE', 'HSD', 'HSE', 'HISD', 'HISE', 'HISA', 'HISB', 'ASH', 'GLH', 'ASPP', 'GLUP', 'ASPH', 'GLUH', 'LYN', 'LSN', 'ARGN', 'CYX', 'CYS2',
  'MSE', 'HYP']);
export const RESIDUE_CHARGE_COLORS = { positive: 0x2a5fd6, negative: 0xd03b3b, ambiguous: 0x8fc4ec, neutral: 0xf2f1ec };
export function residueCharge(name) {
  let key = String(name || '').toUpperCase();
  if (key.length === 4 && (key[0] === 'N' || key[0] === 'C') && !NEUTRAL.has(key)) key = key.slice(1);  // NARG, CLYS…
  if (POSITIVE.has(key)) return 'positive';
  if (NEGATIVE.has(key)) return 'negative';
  if (AMBIGUOUS.has(key)) return 'ambiguous';
  if (NEUTRAL.has(key)) return 'neutral';
  return null;
}

// Ions by their residue name, in the colours of their element (the Jmol table, which Mol* uses too): Mol* guesses
// the element from the atom name, which fails for the AMBER names (Na+ read as nitrogen, Cl- as carbon).
const ION_ELEMENTS = [
  [['NA', 'Na+', 'SOD', 'Na'], 'Na', 0xab5cf2], [['CL', 'Cl-', 'CLA', 'Cl'], 'Cl', 0x1ff01f], [['K', 'K+', 'POT'], 'K', 0x8f40d4],
  [['MG', 'Mg', 'MG2', 'Mg2+'], 'Mg', 0x8aff00], [['CA', 'Ca', 'CAL', 'CA2', 'Ca2+'], 'Ca', 0x3dff00], [['ZN', 'Zn', 'ZN2', 'Zn2+'], 'Zn', 0x7d80b0],
  [['LI', 'Li+', 'LIT'], 'Li', 0xcc80ff], [['RB', 'Rb+', 'RUB'], 'Rb', 0x702eb0], [['CS', 'Cs+', 'CES'], 'Cs', 0x57178f],
  [['F', 'F-'], 'F', 0x90e050], [['BR', 'Br-'], 'Br', 0xa62929], [['I', 'I-', 'IOD'], 'I', 0x940094], [['BAR'], 'Ba', 0x00c900],
  [['CD', 'CD2'], 'Cd', 0xffd98f], [['CU'], 'Cu', 0xc88033], [['FE'], 'Fe', 0xe06633], [['MN'], 'Mn', 0x9c7ac7], [['NI'], 'Ni', 0x50d050],
  [['CO'], 'Co', 0xf090a0],
];
const ION_BY_NAME = new Map();
for (const [names, symbol, color] of ION_ELEMENTS) for (const name of names) ION_BY_NAME.set(name, { symbol, color });
export function ionElement(name) { return ION_BY_NAME.get(String(name || '')) || null; }

export function chargeColor(q) {
  const t = Math.min(1, Math.abs(q));
  return mix(WHITE, q < 0 ? PALETTES.charge.negative : PALETTES.charge.positive, t);
}

export function hydroColor(v, scale = 0) {
  const ends = scale ? [-2.09, 3.64] : [-1.85, 2.02];
  if (v === null) return GREY;
  return v < 0 ? mix(WHITE, PALETTES.hydro.hydrophobic, Math.min(1, v / ends[0]))
    : mix(WHITE, PALETTES.hydro.hydrophilic, Math.min(1, v / ends[1]));
}

// Martini 3 bead types (Souza et al. 2021, Nat Methods 18:382, doi:10.1038/s41592-021-01098-3): the letter tells the
// kind of chemistry, a leading S or T a small or tiny bead (σ of 0.41 and 0.34 nm, 0.47 nm for a regular one).
export const MARTINI_CLASSES = {
  Q: { label: 'Q · charged', color: 0x6a4ce2 },   // drawn blue or red by the sign of the charge when the topology gives it
  P: { label: 'P · polar', color: 0xe07b39 },
  N: { label: 'N · intermediate', color: 0x9cc65b },
  C: { label: 'C · apolar', color: 0xd2d2cc },
  X: { label: 'X · halo-compounds', color: 0x2fa58f },
  W: { label: 'W · water', color: 0x7fc6e8 },
  D: { label: 'D · divalent ions', color: 0x9b6fd6 },
};
export function martiniBead(type) {
  const name = String(type || '');
  let size = 'R';
  let rest = name;
  if (/^[ST][QPNCXWD]/.test(name)) { size = name[0]; rest = name.slice(1); }
  return { size, kind: MARTINI_CLASSES[rest[0]] ? rest[0] : '' };
}
export const MARTINI_RADII = { R: 2.35, S: 2.05, T: 1.70 };   // σ / 2, in ångström

function provider(name, label, description, color) {
  const theme = {
    name, label, category: 'nanoflipper',
    factory: (ctx, props) => ({ factory: theme.factory, granularity: 'group', props, description, color: (location) => {
      const atom = atomOf(location);
      return atom ? color(atom) : GREY;
    } }),
    getParams: () => ({}), defaultValues: {}, isApplicable: () => true,
  };
  return theme;
}

/** Adds the themes to a Mol* plugin, once. */
export function registerThemes(plugin) {
  const colors = plugin.representation.structure.themes.colorThemeRegistry;
  const sizes = plugin.representation.structure.themes.sizeThemeRegistry;
  if (colors.has && colors.has('nf-partial-charge')) return;
  colors.add(provider('nf-partial-charge', 'Partial charge (force field)', 'Partial charges of the topology the run used, −1 e red to +1 e blue',
    (atom) => (atomData.charges && atom.element < atomData.charges.length ? chargeColor(atomData.charges[atom.element]) : GREY)));
  colors.add(provider('nf-ion', 'Ion (element)', 'Ions in the colours of their element, from their residue name',
    (atom) => { const ion = ionElement(residueName(atom)); return ion ? ion.color : GREY; }));
  colors.add(provider('nf-residue-charge', 'Charge of the residues', 'Amino acids by their charge at neutral pH, from their names',
    (atom) => { const kind = residueCharge(residueName(atom)); return kind ? RESIDUE_CHARGE_COLORS[kind] : GREY; }));
  colors.add(provider('nf-hydrophobicity', 'Hydrophobicity (Wimley–White)', 'Amino acids by their free energy of transfer from water to a membrane interface',
    (atom) => hydroColor(hydrophobicity(residueName(atom), 0), 0)));
  colors.add(provider('nf-hydrophobicity-octanol', 'Hydrophobicity (octanol)', 'Amino acids by their free energy of transfer from water to octanol',
    (atom) => hydroColor(hydrophobicity(residueName(atom), 1), 1)));
  colors.add(provider('nf-martini', 'Martini bead type', 'Martini 3 beads by the kind of chemistry their type stands for',
    (atom) => {
      if (!atomData.types || atom.element >= atomData.types.length) return GREY;
      const bead = martiniBead(atomData.types[atom.element]);
      if (bead.kind === 'Q' && atomData.charges) {
        const q = atomData.charges[atom.element];
        if (q > 0) return PALETTES.charge.positive;
        if (q < 0) return PALETTES.charge.negative;
      }
      return bead.kind ? MARTINI_CLASSES[bead.kind].color : GREY;
    }));
  const size = {
    name: 'nf-martini-size', label: 'Martini bead size', category: 'nanoflipper',
    factory: (ctx, props) => ({ factory: size.factory, granularity: 'group', props, description: 'σ/2 of the Martini 3 bead: regular, small, tiny',
      size: (location) => {
        const atom = atomOf(location);
        if (!atom || !atomData.types || atom.element >= atomData.types.length) return MARTINI_RADII.R;
        return MARTINI_RADII[martiniBead(atomData.types[atom.element]).size];
      } }),
    getParams: () => ({}), defaultValues: {}, isApplicable: () => true,
  };
  sizes.add(size);
}

/** Per-atom charges and types, in the order of the atoms, from a topology in the format the server sends. */
export function readTopology(text) {
  const molecules = {};
  const order = [];
  let section = '';
  let current = null;
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    const head = /^\[\s*(\w+)\s*\]$/.exec(line);
    if (head) { section = head[1]; continue; }
    const f = line.split(/\s+/);
    if (section === 'moleculetype') { current = { charges: [], types: [] }; molecules[f[0]] = current; }
    else if (section === 'atoms' && current) { current.charges.push(parseFloat(f[6]) || 0); current.types.push(f[1]); }
    else if (section === 'molecules') order.push([f[0], parseInt(f[1], 10) || 0]);
  }
  let total = 0;
  for (const [name, count] of order) total += (molecules[name] ? molecules[name].charges.length : 0) * count;
  const charges = new Float32Array(total);
  const types = new Array(total);
  let k = 0;
  for (const [name, count] of order) {
    const molecule = molecules[name];
    if (!molecule) continue;
    for (let i = 0; i < count; i += 1) {
      for (let j = 0; j < molecule.charges.length; j += 1) { charges[k] = molecule.charges[j]; types[k] = molecule.types[j]; k += 1; }
    }
  }
  return { charges, types, atoms: total };
}
