// The 3D page: a structure of a run folder (.gro, .pdb) shown with Mol*. Without a ``path`` it shows the latest
// structure of the simulation and follows the run: the last checkpoint of the running step, else the last step done.
// Water is left out unless asked for: it is most of the atoms and hides the rest. The view starts from the side,
// the z axis up, which is how membranes are built.
import { api, simPath, structureUrl } from './api.js';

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

function loadScript(url) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = url;
    script.onload = resolve;
    script.onerror = () => reject(new Error('Mol* could not be loaded. On the server, run:  nanoflipper fetch-viewer'));
    document.head.append(script);
  });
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

async function start() {
  document.getElementById('vw-home').href = `./#/projects/${encodeURIComponent(project)}/${encodeURIComponent(sim)}`;
  if (params.get('embed')) document.body.classList.add('embed');
  const [info, found] = await Promise.all([api('/api/info'), structures()]);
  if (!found.list.length) {
    say('No structure (.gro, .pdb) in this simulation yet.');
    return;
  }
  const wanted = params.get('path') || '';
  select.append(new Option('Latest (follows the run)', '', false, !found.known.has(wanted)));
  for (const file of found.list) select.append(new Option(file.path, file.path, false, file.path === wanted));
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = info.molstar.css;
  document.head.append(css);
  await loadScript(info.molstar.js);
  viewer = await window.molstar.Viewer.create('vw-canvas', {
    layoutIsExpanded: false, layoutShowControls: false, layoutShowSequence: false, layoutShowLog: false,
    layoutShowLeftPanel: false, viewportShowExpand: false, viewportShowSelectionMode: false, viewportShowAnimation: false,
    collapseLeftPanel: true,
  });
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
