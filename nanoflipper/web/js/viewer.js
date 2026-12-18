// The 3D page: a structure of a run folder (.gro, .pdb) shown with Mol*. Without a ``path`` it shows the latest
// structure of the simulation and follows the run: the last checkpoint of the running step, else the last step done.
// Water is left out unless asked for: it is most of the atoms and hides the rest. The view starts from the side,
// the z axis up, which is how membranes are built.
import { api, simPath, structureUrl, fileUrl } from './api.js';
import { createViewer } from './molstar.js';

const params = new URLSearchParams(location.search);
const project = params.get('project') || '';
const sim = params.get('sim') || '';
const FOLLOW_MS = 20000;
const message = document.getElementById('vw-msg');
const select = document.getElementById('vw-file');
const water = document.getElementById('vw-water');
let viewer = null;
let shown = { path: '', modified: 0 };

function say(text) {
  message.hidden = !text;
  message.textContent = text;
}

/** The files that can be shown, and the one that is the latest state of the simulation. */
async function structures() {
  const [files, state] = await Promise.all([api(`${simPath(project, sim)}/files`), api(simPath(project, sim))]);
  const list = files.filter((file) => /\.(gro|pdb)$/i.test(file.path) && !/\.preview\.tmp\.gro$/.test(file.path));
  const known = new Map(list.map((file) => [file.path, file]));
  const steps = state.steps || [];
  const running = steps.find((step) => step.state === 'running' || step.state === 'incomplete');
  const done = steps.filter((step) => step.state === 'completed');
  const candidates = [running && `${running.name}.preview.gro`, done.length && `${done[done.length - 1].name}.gro`, state.spec.structure];
  const latest = candidates.find((path) => path && known.has(path)) || (list.length ? list[list.length - 1].path : '');
  return { list, known, latest };
}

/** Looks at the whole system from the side (z up) or from the top (down the z axis). */
function look(direction) {
  const canvas = viewer.plugin.canvas3d;
  const structure = viewer.plugin.managers.structure.hierarchy.current.structures[0];
  const data = structure && structure.cell.obj && structure.cell.obj.data;
  if (!canvas || !data) return;
  const { center, radius } = data.boundary.sphere;
  const [x, y, z] = center;
  const distance = canvas.camera.getTargetDistance(Math.max(radius, 0.01));
  canvas.camera.setState(direction === 'top'
    ? { target: [x, y, z], radius, position: [x, y, z + distance], up: [0, 1, 0] }
    : { target: [x, y, z], radius, position: [x, y - distance, z], up: [0, 0, 1] }, 0);
}

async function show(path, modified, keepView = false) {
  if (!keepView) say(`Loading ${path}…`);
  document.getElementById('vw-title').textContent = `${project}/${sim} · ${path}`;
  const camera = keepView && viewer.plugin.canvas3d ? viewer.plugin.canvas3d.camera.getSnapshot() : null;
  try {
    await viewer.plugin.clear();
    // the time of the file in the address: a newer checkpoint under the same name is fetched again
    await viewer.loadStructureFromUrl(structureUrl(project, sim, path, water.checked, Math.round(modified)),
      path.toLowerCase().endsWith('.pdb') ? 'pdb' : 'gro', false);
    shown = { path, modified };
    say('');
    // Mol* frames the new structure a moment after loading it: the view is set once that is done
    await new Promise((resolve) => { setTimeout(resolve, 120); });
    if (camera && viewer.plugin.canvas3d) viewer.plugin.canvas3d.camera.setState(camera, 0);
    else look('side');
  } catch (error) {
    say(`Could not show ${path}: ${error.message || error}`);
  }
}

async function follow() {
  if (select.value !== '' || document.hidden || !viewer) return;
  try {
    const { known, latest } = await structures();
    if (!latest) return;
    const modified = known.get(latest).modified_at;
    if (latest !== shown.path || modified > shown.modified + 0.5) await show(latest, modified, latest === shown.path);
  } catch (error) { /* the server did not answer: tried again at the next round */ }
}

/** The film an analysis made of a trajectory: its first frame and the frames, played with the controls of Mol*. */
async function film() {
  water.parentElement.hidden = true;        // a film holds no water, and one structure
  select.hidden = true;
  document.querySelector('label[for="vw-file"]').hidden = true;
  document.getElementById('vw-title').textContent = `${project}/${sim} · film of the trajectory`;
  say('Loading the film…');
  const info = await api('/api/info');
  viewer = await createViewer(info.molstar, 'vw-canvas', { viewportShowAnimation: true });
  window.nanoflipperViewer = viewer;
  await viewer.loadTrajectory({
    model: { kind: 'model-url', url: fileUrl(project, sim, 'results/film.gro'), format: 'gro' },
    coordinates: { kind: 'coordinates-url', url: fileUrl(project, sim, 'results/film.xtc'), format: 'xtc', isBinary: true },
    preset: 'default',
  });
  say('');
  await new Promise((resolve) => { setTimeout(resolve, 150); });
  look('side');
  document.getElementById('vw-side').addEventListener('click', () => look('side'));
  document.getElementById('vw-top').addEventListener('click', () => look('top'));
}

async function start() {
  document.getElementById('vw-home').href = `./#/projects/${encodeURIComponent(project)}/${encodeURIComponent(sim)}`;
  if (params.get('embed')) document.body.classList.add('embed');
  if (params.get('film')) { await film(); return; }
  const [info, found] = await Promise.all([api('/api/info'), structures()]);
  if (!found.list.length) {
    say('No structure (.gro, .pdb) in this simulation yet.');
    return;
  }
  const wanted = params.get('path') || '';
  select.append(new Option('Latest (follows the run)', '', false, !found.known.has(wanted)));
  for (const file of found.list) select.append(new Option(file.path, file.path, false, file.path === wanted));
  viewer = await createViewer(info.molstar, 'vw-canvas');
  window.nanoflipperViewer = viewer;  // handy in the browser console
  const reload = async (keepView) => {
    const now = await structures();
    const path = select.value || now.latest;
    await show(path, now.known.get(path).modified_at, keepView);
  };
  select.addEventListener('change', () => reload(false));
  water.addEventListener('change', () => reload(true));
  document.getElementById('vw-side').addEventListener('click', () => look('side'));
  document.getElementById('vw-top').addEventListener('click', () => look('top'));
  const first = found.known.has(wanted) ? wanted : found.latest;
  await show(first, found.known.get(first).modified_at);
  setInterval(follow, FOLLOW_MS);
}

start().catch((error) => say(error.message || String(error)));
