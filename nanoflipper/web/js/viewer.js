// The 3D page: a structure of a run folder (.gro, .pdb) shown with Mol*.
import { api, simPath, fileUrl } from './api.js';

const params = new URLSearchParams(location.search);
const project = params.get('project') || '';
const sim = params.get('sim') || '';
const message = document.getElementById('vw-msg');
const select = document.getElementById('vw-file');
let viewer = null;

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

async function show(path) {
  say(`Loading ${path}…`);
  document.getElementById('vw-title').textContent = `${project}/${sim} · ${path}`;
  history.replaceState(null, '', `?project=${encodeURIComponent(project)}&sim=${encodeURIComponent(sim)}&path=${encodeURIComponent(path)}`);
  try {
    await viewer.plugin.clear();
    await viewer.loadStructureFromUrl(fileUrl(project, sim, path), path.toLowerCase().endsWith('.pdb') ? 'pdb' : 'gro', false);
    say('');
  } catch (error) {
    say(`Could not show ${path}: ${error.message || error}`);
  }
}

async function start() {
  document.getElementById('vw-home').href = `./#/projects/${encodeURIComponent(project)}/${encodeURIComponent(sim)}`;
  const [info, files] = await Promise.all([api('/api/info'), api(`${simPath(project, sim)}/files`)]);
  const structures = files.map((file) => file.path).filter((path) => /\.(gro|pdb)$/i.test(path));
  const wanted = params.get('path') || '';
  const first = structures.includes(wanted) ? wanted : structures[structures.length - 1];
  if (!first) {
    say('No structure (.gro, .pdb) in this simulation yet.');
    return;
  }
  for (const path of structures) select.append(new Option(path, path, false, path === first));
  select.addEventListener('change', () => show(select.value));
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
  await show(first);
}

start().catch((error) => say(error.message || String(error)));
