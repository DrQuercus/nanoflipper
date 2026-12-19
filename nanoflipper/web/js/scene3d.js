// The 3D stage of the scene editor: molecules that are picked, moved and turned with handles, the bilayer and the box
// drawn around them. Lengths are in nanometres and z points up (the normal of the bilayer), as in the recipe.
// The stage draws and reports; what the scene holds is decided by the page that uses it.

export const OBJECT_COLORS = ['#2a78d6', '#e8552d', '#12a37f', '#c355b8', '#6a55d0', '#d43d6e', '#2e9fc4', '#59636e'];
export const LIPID_COLORS = ['#e3a13c', '#8a6fc2', '#6fae4f', '#d9788f', '#4ba3a0', '#a17551', '#c9c04a', '#7d8fa3'];
export const LEAFLET_NM = 2.3;      // half the thickness of the bilayer packmol-memgen builds
const HEADS_NM = 1.9;               // where the head groups are drawn
const BEAD_SPACING = 0.82;          // one bead stands for one lipid: about 0.65 nm² each
const ELEMENT_COLORS = { H: '#f2f2f2', N: '#3d6fd6', O: '#d9483b', S: '#d9b21c', P: '#e08a2d', F: '#5fc26a', Cl: '#3fb55a', Br: '#a8552d', I: '#8a4fb5' };
const CLASS_COLORS = { hydrophobic: '#e0a23a', polar: '#9fb3ad', positive: '#3d6fd6', negative: '#d9483b' };
const RESIDUE_CLASS = {
  ALA: 'hydrophobic', VAL: 'hydrophobic', LEU: 'hydrophobic', ILE: 'hydrophobic', MET: 'hydrophobic', PHE: 'hydrophobic',
  TRP: 'hydrophobic', CYS: 'hydrophobic', CYX: 'hydrophobic', PRO: 'hydrophobic',
  LYS: 'positive', ARG: 'positive', HIP: 'positive', ASP: 'negative', GLU: 'negative',
};
// Apparent free energy of insertion of a residue in the middle of a membrane helix, in kcal/mol (Hessa et al.,
// Nature 2005): what the search for the orientation of a protein in a bilayer adds up.
const INSERTION = {
  ILE: -0.60, LEU: -0.55, PHE: -0.32, VAL: -0.31, CYS: -0.13, CYX: -0.13, MET: -0.10, ALA: 0.11, TRP: 0.30, THR: 0.52, TYR: 0.68, GLY: 0.74,
  SER: 0.84, ASN: 2.05, HIS: 2.06, HID: 2.06, HIE: 2.06, HIP: 2.58, PRO: 2.23, GLN: 2.36, ARG: 2.58, GLU: 2.68, LYS: 2.71, ASP: 3.49,
};

let libraries = null;

/** Loads three.js and its controls once, from the files `nanoflipper fetch-viewer` installed. */
export function loadThree(urls) {
  if (!urls || !urls.local) {
    return Promise.reject(new Error('The 3D editor needs the three.js library. On the server, run:  nanoflipper fetch-viewer'));
  }
  if (!libraries) {
    libraries = Promise.all([import(urls.module), import(urls.orbit), import(urls.transform)])
      .then(([THREE, orbit, transform]) => ({ THREE, OrbitControls: orbit.OrbitControls, TransformControls: transform.TransformControls }))
      .catch((error) => { libraries = null; throw new Error(`three.js could not be loaded (${error.message})`); });
  }
  return libraries;
}

/**
 * Reads the PDB text of a molecule as the server prepared it. Coordinates come out in nanometres, relative to
 * ``centerNm``: the point a position of the scene moves.
 */
export function parseMolecule(text, centerNm) {
  const xyz = [];
  const classes = [];
  const elements = [];          // for the atoms of a small molecule: their element; null for those of a protein
  const segments = [[]];        // alpha carbons of each continuous chain, as [x, y, z]
  const residues = [];          // one per residue: its name, its alpha carbon and the middle of its side chain
  let last = null;
  let radius = 0;
  for (const line of text.split('\n')) {
    if (line.startsWith('TER')) { if (segments[segments.length - 1].length) segments.push([]); continue; }
    const small = line.startsWith('HETATM');
    if (!small && !line.startsWith('ATOM')) continue;
    const name = line.slice(12, 16).trim();
    const resname = line.slice(17, 20).trim();
    const p = [Number(line.slice(30, 38)) / 10 - centerNm[0], Number(line.slice(38, 46)) / 10 - centerNm[1], Number(line.slice(46, 54)) / 10 - centerNm[2]];
    xyz.push(p[0], p[1], p[2]);
    classes.push(RESIDUE_CLASS[resname] || 'polar');
    elements.push(small ? line.slice(76, 78).trim() || name.replace(/[^A-Za-z]/g, '').slice(0, 1) : null);
    radius = Math.max(radius, Math.hypot(p[0], p[1], p[2]));
    if (small) continue;          // a small molecule has no residue to weigh, no chain to trace
    const key = line.slice(21, 27);
    if (key !== last) { residues.push({ name: resname, ca: p, sum: [0, 0, 0], n: 0 }); last = key; }
    const residue = residues[residues.length - 1];
    if (name === 'CA') { segments[segments.length - 1].push(p); residue.ca = p; } else if (!['N', 'C', 'O', 'OXT'].includes(name)) {
      residue.sum[0] += p[0]; residue.sum[1] += p[1]; residue.sum[2] += p[2]; residue.n += 1;
    }
  }
  for (const residue of residues) residue.side = residue.n ? residue.sum.map((v) => v / residue.n) : residue.ca;
  return { xyz: new Float32Array(xyz), classes, elements, segments: segments.filter((s) => s.length), residues, radius };
}

/** What each residue weighs in the search: how well it sits among lipids, times how much it shows at the surface. */
function membraneWeights(molecule) {
  if (molecule.weights) return molecule.weights;
  const { residues } = molecule;
  const reach2 = 1.3 * 1.3;
  molecule.weights = residues.map((a) => {
    // neighbours on the side the side chain points to: few of them, and the residue is at the surface
    const dir = [a.side[0] - a.ca[0], a.side[1] - a.ca[1], a.side[2] - a.ca[2]];
    const pointed = Math.hypot(dir[0], dir[1], dir[2]) > 0.01;
    let ahead = 0;
    let around = 0;
    for (const b of residues) {
      const v = [b.ca[0] - a.ca[0], b.ca[1] - a.ca[1], b.ca[2] - a.ca[2]];
      if (a === b || v[0] * v[0] + v[1] * v[1] + v[2] * v[2] > reach2) continue;
      around += 1;
      if (pointed && v[0] * dir[0] + v[1] * dir[1] + v[2] * dir[2] > 0) ahead += 1;
    }
    const exposed = Math.max(0, Math.min(1, (22 - (pointed ? ahead : around / 2)) / 14));
    return (1 - (INSERTION[a.name] ?? 1)) * exposed;
  });
  return molecule.weights;
}

/**
 * Looks for the way a protein sits in a bilayer: the slab of 3 nm that holds the most hydrophobic residues of its
 * surface and the fewest polar and charged ones. Returns null for a protein with no such belt (a soluble one), else
 * the normal of the slab in the frame of the molecule and the offset of its middle along that normal. Checked on
 * ten proteins of OPM (helix bundles, a barrel, channels, a pump): 6° and 0.1 nm from OPM on average, 12° at worst.
 */
export function findMembraneOrientation(molecule) {
  const half = 1.5;
  const bin = 0.1;
  const window = Math.round((2 * half) / bin);
  const reach = Math.ceil((molecule.radius + half) / bin) + 2;
  const sums = new Float64Array(2 * reach + 2);
  const weights = membraneWeights(molecule);
  const { residues } = molecule;
  let best = null;
  const tryDirection = (n) => {
    sums.fill(0);
    for (let i = 0; i < residues.length; i += 1) {
      const p = residues[i].side;
      sums[Math.floor((p[0] * n[0] + p[1] * n[1] + p[2] * n[2]) / bin) + reach + 1] += weights[i];
    }
    for (let i = 1; i < sums.length; i += 1) sums[i] += sums[i - 1];
    for (let i = window; i < sums.length; i += 1) {
      const score = sums[i] - sums[i - window];
      if (!best || score > best.score) best = { score, normal: n, offset: (i - window / 2 - reach - 0.5) * bin };
    }
  };
  const directions = 800;
  for (let k = 0; k < directions; k += 1) {       // a spiral over the upper half of the sphere
    const nz = (k + 0.5) / directions;
    const r = Math.sqrt(1 - nz * nz);
    tryDirection([r * Math.cos(k * 2.399963229728653), r * Math.sin(k * 2.399963229728653), nz]);
  }
  // then closer around the best one: a spiral over a cap of 6 degrees
  const [ax, ay, az] = best.normal;
  const u = Math.abs(az) < 0.9 ? [-ay, ax, 0] : [0, -az, ay];
  const ul = Math.hypot(u[0], u[1], u[2]);
  const e1 = u.map((v) => v / ul);
  const e2 = [ay * e1[2] - az * e1[1], az * e1[0] - ax * e1[2], ax * e1[1] - ay * e1[0]];
  for (let k = 1; k <= 300; k += 1) {
    const angle = (6 * Math.PI / 180) * Math.sqrt(k / 300);
    const phi = k * 2.399963229728653;
    const s = Math.sin(angle);
    const c = Math.cos(angle);
    tryDirection([0, 1, 2].map((i) => c * best.normal[i] + s * (Math.cos(phi) * e1[i] + Math.sin(phi) * e2[i])));
  }
  return best.score >= 12 ? best : null;
}

function hashUnit(i, j, salt) {   // a number between 0 and 1 that depends only on the place: beads stay put when the box moves
  let h = (i * 374761393 + j * 668265263 + salt * 2147483647) | 0;
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

export async function createStage(container, urls, { onChange, onSelect, onMoved } = {}) {
  const { THREE, OrbitControls, TransformControls } = await loadThree(urls);
  THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  } catch (error) {
    throw new Error('This browser cannot draw in 3D (WebGL is not available): molecules can still be placed by their numbers.');
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  container.append(renderer.domElement);
  renderer.domElement.setAttribute('aria-label', 'The scene in 3D: molecules, bilayer and box');
  renderer.domElement.setAttribute('role', 'img');
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 2000);
  camera.position.set(0, -24, 5);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x777788, 1.6));
  const lamp = new THREE.DirectionalLight(0xffffff, 1.8);
  camera.add(lamp);
  lamp.position.set(-2, 3, 6);
  scene.add(camera);

  let frame = 0;
  const render = () => { frame = 0; renderer.render(scene, camera); };
  const requestRender = () => { if (!frame) frame = requestAnimationFrame(render); };

  const orbit = new OrbitControls(camera, renderer.domElement);
  orbit.zoomToCursor = true;
  orbit.addEventListener('change', requestRender);
  const gizmo = new TransformControls(camera, renderer.domElement);
  gizmo.setSize(0.85);
  scene.add(gizmo.getHelper());
  gizmo.addEventListener('change', requestRender);
  gizmo.addEventListener('dragging-changed', (event) => {
    orbit.enabled = !event.value;
    if (!event.value && onMoved) onMoved();
  });
  gizmo.addEventListener('objectChange', () => {
    const group = gizmo.object;
    if (group && onChange) onChange(group.userData.id, group.position.toArray(), group.quaternion.toArray());
  });

  const objects = new Map();       // id -> THREE.Group
  let selected = null;
  let coloring = 'objects';
  let display = 'atoms';
  const shared = (geometry) => { geometry.userData.shared = true; return geometry; };
  const atomFine = shared(new THREE.IcosahedronGeometry(0.19, 1));
  const atomCoarse = shared(new THREE.IcosahedronGeometry(0.19, 0));
  const dot = (() => {             // a round sprite, for the atoms of molecules too large to draw as spheres
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 64;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#ffffff';
    ctx.beginPath();
    ctx.arc(32, 32, 30, 0, 2 * Math.PI);
    ctx.fill();
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    return texture;
  })();

  function paint(group) {
    const { molecule, color, atoms, tubes, id } = group.userData;
    const base = new THREE.Color(color);
    const one = new THREE.Color();
    const pointColors = atoms.isPoints ? atoms.geometry.getAttribute('color') : null;
    for (let i = 0; i < molecule.classes.length; i += 1) {
      const element = molecule.elements[i];
      if (element && element !== 'C') one.set(ELEMENT_COLORS[element] || '#999999');      // a small molecule shows its atoms
      else if (coloring === 'objects') one.copy(base);
      else one.set(element ? '#8a8a85' : CLASS_COLORS[molecule.classes[i]]);
      if (pointColors) pointColors.setXYZ(i, one.r, one.g, one.b); else atoms.setColorAt(i, one);
    }
    if (pointColors) pointColors.needsUpdate = true; else atoms.instanceColor.needsUpdate = true;
    const chosen = id === selected;
    for (const material of [atoms.material, ...tubes.map((tube) => tube.material)]) {
      if (!material.emissive) continue;
      material.emissive.set(chosen ? '#ffffff' : '#000000');
      material.emissiveIntensity = chosen ? 0.16 : 0;
    }
    for (const tube of tubes) tube.material.color.set(coloring === 'objects' ? base : '#77776f');
    atoms.visible = display === 'atoms' || !tubes.length;       // what has no backbone keeps its atoms
    for (const tube of tubes) tube.visible = display === 'backbone';
  }

  function addObject(id, molecule, color, position, quaternion) {
    const group = new THREE.Group();
    group.userData = { id, molecule, color, tubes: [] };
    const count = molecule.xyz.length / 3;
    let atoms;
    if (count <= 60000) {
      atoms = new THREE.InstancedMesh(count > 9000 ? atomCoarse : atomFine, new THREE.MeshStandardMaterial({ roughness: 0.62, metalness: 0.02 }), count);
      const matrix = new THREE.Matrix4();
      for (let i = 0; i < count; i += 1) {
        const size = molecule.elements[i] === 'H' ? 0.6 : 1;
        atoms.setMatrixAt(i, matrix.makeScale(size, size, size).setPosition(molecule.xyz[3 * i], molecule.xyz[3 * i + 1], molecule.xyz[3 * i + 2]));
        atoms.setColorAt(i, new THREE.Color(color));
      }
      atoms.computeBoundingSphere();
    } else {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(molecule.xyz, 3));
      geometry.setAttribute('color', new THREE.BufferAttribute(new Float32Array(molecule.xyz.length), 3));
      atoms = new THREE.Points(geometry, new THREE.PointsMaterial({ size: 0.4, map: dot, vertexColors: true, alphaTest: 0.5, sizeAttenuation: true }));
    }
    group.userData.atoms = atoms;
    group.add(atoms);
    for (const segment of molecule.segments) {
      if (segment.length < 2) continue;
      const curve = new THREE.CatmullRomCurve3(segment.map((p) => new THREE.Vector3(p[0], p[1], p[2])));
      const tube = new THREE.Mesh(new THREE.TubeGeometry(curve, Math.min(4000, segment.length * 3), 0.16, 6, false),
        new THREE.MeshStandardMaterial({ color, roughness: 0.55, metalness: 0.05 }));
      group.userData.tubes.push(tube);
      group.add(tube);
    }
    group.position.fromArray(position);
    group.quaternion.fromArray(quaternion);
    objects.set(id, group);
    scene.add(group);
    paint(group);
    requestRender();
  }

  function removeObject(id) {
    const group = objects.get(id);
    if (!group) return;
    if (selected === id) select(null);
    scene.remove(group);
    group.traverse((child) => {
      if (child.geometry && !child.geometry.userData.shared) child.geometry.dispose();
      if (child.material) child.material.dispose();
    });
    objects.delete(id);
    requestRender();
  }

  function select(id) {
    selected = objects.has(id) ? id : null;
    if (selected) gizmo.attach(objects.get(selected)); else gizmo.detach();
    for (const group of objects.values()) paint(group);
    requestRender();
  }

  function setTransform(id, position, quaternion) {
    const group = objects.get(id);
    if (!group) return;
    group.position.fromArray(position);
    group.quaternion.fromArray(quaternion).normalize();
    requestRender();
  }

  /** The atoms of every object where the scene puts them: [x, y, z, x, y, z…] per object id. */
  function worldAtoms() {
    const out = new Map();
    const v = new THREE.Vector3();
    for (const [id, group] of objects) {
      group.updateMatrixWorld();
      const local = group.userData.molecule.xyz;
      const world = new Float32Array(local.length);
      for (let i = 0; i < local.length; i += 3) {
        v.set(local[i], local[i + 1], local[i + 2]).applyMatrix4(group.matrixWorld);
        world[i] = v.x; world[i + 1] = v.y; world[i + 2] = v.z;
      }
      out.set(id, world);
    }
    return out;
  }

  // ---- the bilayer and the box
  const boxLines = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)), new THREE.LineBasicMaterial({ color: 0x5b8fd9 }));
  // a truncated octahedron whose opposite hexagonal faces are 1 apart (the distance between periodic images): its
  // 24 corners are the permutations of (0, ±1, ±2) and its 36 edges join the corners that are closest
  const corners = [];
  for (const [i, j, k] of [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]]) {
    for (const a of [-1, 1]) for (const b of [-1, 1]) { const p = [0, 0, 0]; p[j] = a; p[k] = 2 * b; corners.push(p); }
    void i;
  }
  const edges = [];
  for (let a = 0; a < corners.length; a += 1) {
    for (let b = a + 1; b < corners.length; b += 1) {
      const d = Math.hypot(corners[a][0] - corners[b][0], corners[a][1] - corners[b][1], corners[a][2] - corners[b][2]);
      if (Math.abs(d - Math.SQRT2) < 1e-6) edges.push(...corners[a], ...corners[b]);
    }
  }
  const octaGeometry = new THREE.BufferGeometry();
  octaGeometry.setAttribute('position', new THREE.Float32BufferAttribute(edges.map((v) => v / (2 * Math.sqrt(3))), 3));
  const octaLines = new THREE.LineSegments(octaGeometry, new THREE.LineBasicMaterial({ color: 0x5b8fd9 }));
  octaLines.visible = false;
  const boxFill = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial({ color: 0x5b8fd9, transparent: true, opacity: 0.05,
    depthWrite: false, side: THREE.BackSide }));
  const slab = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial({ color: 0xd9b36a, transparent: true, opacity: 0.08,
    depthWrite: false }));
  const MAX_BEADS = 12000;
  const beads = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(0.27, 1), new THREE.MeshStandardMaterial({ roughness: 0.7 }), MAX_BEADS);
  const tails = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.11, 0.07, 1.45, 5).rotateX(Math.PI / 2),
    new THREE.MeshStandardMaterial({ roughness: 0.8, color: 0xe9dcc0 }), MAX_BEADS);
  beads.count = tails.count = 0;
  beads.frustumCulled = tails.frustumCulled = false;
  const axes = new THREE.Group();
  [['x', 0xd9483b, [1, 0, 0]], ['y', 0x2f9e58, [0, 1, 0]], ['z', 0x3d6fd6, [0, 0, 1]]].forEach(([name, color, direction]) => {
    axes.add(new THREE.ArrowHelper(new THREE.Vector3(...direction), new THREE.Vector3(0, 0, 0), 1.6, color, 0.35, 0.16));
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 64;
    const ctx = canvas.getContext('2d');
    ctx.font = '600 44px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = `#${color.toString(16).padStart(6, '0')}`;
    ctx.fillText(name, 32, 32);
    const label = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(canvas), depthTest: false }));
    label.position.set(...direction.map((v) => v * 2.0));
    label.scale.set(0.7, 0.7, 1);
    axes.add(label);
  });
  scene.add(boxLines, octaLines, boxFill, slab, beads, tails, axes);
  let layout = null;

  /**
   * Draws the box and, when the scene has one, the bilayer: ``box`` {center, size} in nm, ``membrane`` null or
   * {upper: [{name, ratio}], lower: […], colors: {name: css color}}. One bead stands for one lipid and leaves room for
   * the molecules; returns how many beads each leaflet holds. ``setBox`` moves the box alone, while something is dragged.
   */
  function setBox(box) {
    const octahedron = box.shape === 'octahedron';
    boxLines.position.fromArray(box.center); boxLines.scale.fromArray(box.size);
    boxFill.position.copy(boxLines.position); boxFill.scale.copy(boxLines.scale);
    octaLines.position.copy(boxLines.position); octaLines.scale.copy(boxLines.scale);
    boxLines.visible = boxFill.visible = !octahedron;
    octaLines.visible = octahedron;
    axes.position.set(box.center[0] - box.size[0] / 2, box.center[1] - box.size[1] / 2, box.center[2] - box.size[2] / 2);
    slab.position.set(box.center[0], box.center[1], 0);
    slab.scale.set(box.size[0], box.size[1], 2 * HEADS_NM - 0.4);
    requestRender();
  }

  function setLayout(box, membrane) {
    layout = { box, membrane };
    setBox(box);
    slab.visible = beads.visible = tails.visible = !!membrane;
    const counts = [0, 0];
    if (membrane) {
      const cell = 0.4;
      const cellKey = (i, j) => (i + 32768) * 65536 + j + 32768;
      const taken = [new Set(), new Set()];     // where molecules cross each layer of head groups
      for (const world of worldAtoms().values()) {
        for (let i = 0; i < world.length; i += 3) {
          const z = world[i + 2];
          const leaflet = z > 0.2 && z < LEAFLET_NM + 0.2 ? 0 : (z < -0.2 && z > -LEAFLET_NM - 0.2 ? 1 : -1);
          if (leaflet >= 0) taken[leaflet].add(cellKey(Math.floor(world[i] / cell), Math.floor(world[i + 1] / cell)));
        }
      }
      const matrix = new THREE.Matrix4();
      const color = new THREE.Color();
      let count = 0;
      const low = [box.center[0] - box.size[0] / 2, box.center[1] - box.size[1] / 2];
      const high = [box.center[0] + box.size[0] / 2, box.center[1] + box.size[1] / 2];
      [membrane.upper, membrane.lower].forEach((lipids, leaflet) => {
        const total = lipids.reduce((sum, lipid) => sum + lipid.ratio, 0) || 1;
        for (let i = Math.floor(low[0] / BEAD_SPACING); i * BEAD_SPACING < high[0]; i += 1) {
          for (let j = Math.floor(low[1] / BEAD_SPACING); j * BEAD_SPACING < high[1]; j += 1) {
            const x = (i + 0.5 + 0.5 * (hashUnit(i, j, leaflet + 1) - 0.5)) * BEAD_SPACING;
            const y = (j + 0.5 + 0.5 * (hashUnit(j, i, leaflet + 3) - 0.5)) * BEAD_SPACING;
            if (x < low[0] || x > high[0] || y < low[1] || y > high[1]) continue;
            const ci = Math.floor(x / cell);
            const cj = Math.floor(y / cell);
            let blocked = false;
            for (let a = -1; a <= 1 && !blocked; a += 1) for (let b = -1; b <= 1 && !blocked; b += 1) blocked = taken[leaflet].has(cellKey(ci + a, cj + b));
            if (blocked) continue;
            counts[leaflet] += 1;
            if (count >= MAX_BEADS) continue;      // a very large bilayer: counted, not all drawn
            let pick = hashUnit(i, j, leaflet + 7) * total;
            let lipid = lipids[0];
            for (const candidate of lipids) { lipid = candidate; pick -= candidate.ratio; if (pick <= 0) break; }
            const side = leaflet === 0 ? 1 : -1;
            const z = side * (HEADS_NM + 0.25 * (hashUnit(i, j, 11) - 0.5));
            beads.setMatrixAt(count, matrix.makeTranslation(x, y, z));
            beads.setColorAt(count, color.set(membrane.colors[lipid.name] || '#999999'));
            tails.setMatrixAt(count, matrix.makeTranslation(x, y, z - side * 0.9));
            count += 1;
          }
        }
      });
      beads.count = tails.count = count;
      beads.instanceMatrix.needsUpdate = tails.instanceMatrix.needsUpdate = true;
      if (beads.instanceColor) beads.instanceColor.needsUpdate = true;
    }
    requestRender();
    return membrane ? counts : null;
  }

  // ---- the camera
  function look(direction) {
    const box = layout ? layout.box : { center: [0, 0, 0], size: [8, 8, 8] };
    const radius = Math.max(2, Math.hypot(...box.size) / 2);
    const distance = (radius / Math.sin((camera.fov * Math.PI) / 360)) * 1.02;
    const from = direction === 'top' ? [0, -0.001, 1] : (direction === 'side' ? [0, -1, 0.12] : null);
    const target = new THREE.Vector3(...box.center);
    const way = from ? new THREE.Vector3(...from).normalize() : camera.position.clone().sub(orbit.target).normalize();
    camera.position.copy(target).addScaledVector(way, distance);
    camera.near = distance / 100; camera.far = distance * 20;
    camera.updateProjectionMatrix();
    orbit.target.copy(target);
    orbit.update();
    requestRender();
  }

  // ---- picking: a click (not a drag) on a molecule selects it, on nothing clears the selection
  const raycaster = new THREE.Raycaster();
  raycaster.params.Points.threshold = 0.2;
  let pressed = null;
  const onDown = (event) => { pressed = [event.clientX, event.clientY]; };
  const onUp = (event) => {
    if (!pressed || Math.hypot(event.clientX - pressed[0], event.clientY - pressed[1]) > 4 || gizmo.axis !== null || gizmo.dragging) { pressed = null; return; }
    pressed = null;
    const rect = renderer.domElement.getBoundingClientRect();
    raycaster.setFromCamera(new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1), camera);
    const hits = raycaster.intersectObjects([...objects.values()], true);
    let group = hits.length ? hits[0].object : null;
    while (group && !group.userData.id) group = group.parent;
    const id = group ? group.userData.id : null;
    select(id);
    if (onSelect) onSelect(id);
  };
  renderer.domElement.addEventListener('pointerdown', onDown);
  renderer.domElement.addEventListener('pointerup', onUp);

  const resize = () => {
    const width = Math.max(50, container.clientWidth);
    const height = Math.max(50, container.clientHeight);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    render();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  const setBackground = () => {
    const color = getComputedStyle(container).backgroundColor;
    scene.background = new THREE.Color(color && color !== 'rgba(0, 0, 0, 0)' ? color : '#f0efec');
    requestRender();
  };
  const themeWatch = new MutationObserver(setBackground);
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  setBackground();
  resize();

  return {
    addObject, removeObject, select, setTransform, setLayout, setBox, look, worldAtoms,
    setMode: (mode) => { gizmo.setMode(mode); gizmo.setSpace(mode === 'rotate' ? 'local' : 'world'); requestRender(); },
    setColoring: (mode) => { coloring = mode; for (const group of objects.values()) paint(group); requestRender(); },
    setDisplay: (mode) => { display = mode; for (const group of objects.values()) paint(group); requestRender(); },
    setColor: (id, color) => { const group = objects.get(id); if (group) { group.userData.color = color; paint(group); requestRender(); } },
    /** Euler angles in degrees (about x, then y, then z of the scene) of a quaternion, and back. */
    toDegrees: (quaternion) => {
      const e = new THREE.Euler().setFromQuaternion(new THREE.Quaternion().fromArray(quaternion), 'ZYX');
      return [e.x, e.y, e.z].map((v) => Math.round((v * 180 / Math.PI) * 10) / 10 + 0);
    },
    fromDegrees: (degrees) => new THREE.Quaternion().setFromEuler(new THREE.Euler(...degrees.map((v) => (v * Math.PI) / 180), 'ZYX')).toArray(),
    /**
     * The rotation that brings the direction ``normal`` of a molecule onto the z axis, turning the molecule the least
     * from where it is now: ``sign`` tells whether the normal ends up or down.
     */
    alignToZ: (normal, current) => {
      const now = new THREE.Quaternion().fromArray(current);
      const tip = new THREE.Vector3(...normal).normalize().applyQuaternion(now);
      const sign = tip.z >= 0 ? 1 : -1;
      const fix = new THREE.Quaternion().setFromUnitVectors(tip, new THREE.Vector3(0, 0, sign));
      return { quaternion: fix.multiply(now).normalize().toArray(), sign };
    },
    /** Where an attached molecule goes: its parent's position plus the turned offset between their middles. */
    follow: (parentPosition, parentQuaternion, offset) => {
      const v = new THREE.Vector3(...offset).applyQuaternion(new THREE.Quaternion().fromArray(parentQuaternion));
      return [parentPosition[0] + v.x, parentPosition[1] + v.y, parentPosition[2] + v.z];
    },
    multiply: (first, second) => new THREE.Quaternion().fromArray(first).multiply(new THREE.Quaternion().fromArray(second)).normalize().toArray(),
    dispose: () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      themeWatch.disconnect();
      renderer.domElement.removeEventListener('pointerdown', onDown);
      renderer.domElement.removeEventListener('pointerup', onUp);
      gizmo.detach(); gizmo.dispose(); orbit.dispose();
      scene.traverse((child) => {
        if (child.geometry) child.geometry.dispose();
        if (child.material && child.material.dispose) { if (child.material.map) child.material.map.dispose(); child.material.dispose(); }
      });
      dot.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    },
  };
}
