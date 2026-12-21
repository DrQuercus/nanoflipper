// The 3D page of a simulation, three ways to look at it:
// - Structure: a structure of the run folder (the end of a step, the last checkpoint, the starting structure), by
//   default the latest one, followed as the run goes;
// - Film: the film a step made of its trajectory when it ended (water left out, molecules made whole, centred);
// - Live: the step that runs, one frame per checkpoint, brought up to date by itself.
// The system is drawn from the topology of the run when there is one (bonds of the force field, partial charges,
// Martini bead types), else from the structure file alone. Its molecules are sorted by kind (protein, lipids,
// sterols, ions, water…), each drawn and coloured as chosen in the panel.
import { api, ApiError, simPath, structureUrl, fileUrl } from './api.js';
import { createViewer } from './molstar.js';
import { h, setChildren, icon } from './dom.js';
import { Scene, CATEGORIES, REPRESENTATIONS, COLORS, PRESETS, defaultStyle, UNIFORM } from './viewer-scene.js';
import { PALETTES, MARTINI_CLASSES, RESIDUE_CHARGE_COLORS, GREY, ionElement, atomData } from './viewer-themes.js';

const params = new URLSearchParams(location.search);
const project = params.get('project') || '';
const sim = params.get('sim') || '';
const enc = encodeURIComponent;
const viewPath = `${simPath(project, sim)}/view`;
const STORE = 'nanoflipper.viewer';
const FOLLOW_MS = 20000;   // the latest structure, while the run goes
const LIVE_MS = 30000;     // the live film: the job adds a frame at each checkpoint, every few minutes
const el = (id) => document.getElementById(id);

const state = {
  info: null,
  scene: null,
  viewer: null,
  mode: 'structure',
  source: '',          // the structure ('' : the latest) or the film shown
  shown: null,         // what is loaded: { key, modified }
  water: false,
  styles: {},          // kind of molecule → { visible, repr, color, uniform, opacity }
  preset: 'overview',
  look: { background: 'auto', outline: false, shadows: false },
  fps: 10,
  loop: true,
  follow: true,        // live: go to the newest frame when one comes
  legend: true,        // the legend of the colours, open or folded
  playing: false,
  checkedAt: 0,
  topologies: new Map(),
};

// ------------------------------------------------------------------ settings kept between visits
function loadSettings() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE) || '{}');
    if (saved.look) Object.assign(state.look, saved.look);
    if (saved.fps) state.fps = saved.fps;
    if (typeof saved.loop === 'boolean') state.loop = saved.loop;
    if (typeof saved.follow === 'boolean') state.follow = saved.follow;
    if (typeof saved.legend === 'boolean') state.legend = saved.legend;
    else state.legend = window.innerWidth >= 820;   // a small view keeps its room for the molecules
    state.saved = saved;
  } catch (error) { state.saved = {}; }
}

function saveSettings() {
  try {
    const kind = state.scene && state.scene.coarse ? 'cg' : 'aa';
    const styles = { ...(state.saved.styles || {}), [kind]: state.styles };
    state.saved = { look: state.look, fps: state.fps, loop: state.loop, follow: state.follow, legend: state.legend, styles, preset: { ...(state.saved.preset || {}), [kind]: state.preset } };
    localStorage.setItem(STORE, JSON.stringify(state.saved));
  } catch (error) { /* private browsing: nothing kept */ }
}

// ------------------------------------------------------------------ messages
function say(text) {
  const box = el('vw-msg');
  box.hidden = !text;
  box.textContent = text || '';
}

function busy(text) {
  el('vw-busy').hidden = !text;
  el('vw-busy-text').textContent = text || '';
}

function sleep(ms) { return new Promise((resolve) => { setTimeout(resolve, ms); }); }

// Mol* changes one after the other: a frame of the film, a new representation, a new system
let tail = Promise.resolve();
function serial(task) {
  const run = tail.then(task);
  tail = run.catch(() => {});
  return run;
}

// ------------------------------------------------------------------ data from the server
async function fetchData(url, binary) {
  let response;
  try {
    response = await fetch(url, { credentials: 'same-origin' });
  } catch (error) {
    throw new ApiError('The nanoflipper server does not answer', 0);
  }
  if (response.status === 401) {
    location.href = '/login?next=' + enc(location.pathname + location.search);
    return new Promise(() => {});
  }
  if (!response.ok) {
    let detail = `The request failed (${response.status})`;
    try {
      const data = await response.json();
      if (typeof data.detail === 'string') detail = data.detail;
    } catch (error) { /* not JSON */ }
    throw new ApiError(detail, response.status);
  }
  return binary ? new Uint8Array(await response.arrayBuffer()) : response.text();
}

async function topology(water) {
  const topo = state.info.topology;
  const key = `${water}:${topo.source}:${topo.atoms}`;
  if (!state.topologies.has(key)) {
    state.topologies.set(key, fetchData(`${viewPath}/topology?water=${water}&v=${enc(`${topo.source}-${topo.atoms}`)}`, false));
  }
  try {
    return await state.topologies.get(key);
  } catch (error) {
    state.topologies.delete(key);
    throw error;
  }
}

async function refreshInfo() {
  state.info = await api(viewPath);
  state.checkedAt = Date.now();
  updateModes();
  return state.info;
}

const structureItem = (path) => state.info.structures.find((item) => item.path === path);
const filmItem = (path) => state.info.films.find((item) => item.path === path);
const liveFilm = () => state.info.films.find((item) => item.kind === 'live' && item.running);
const stepFilms = () => state.info.films.filter((item) => item.kind !== 'live' || !item.running);

function fmtAtoms(n) { return n === null || n === undefined ? '' : `${n.toLocaleString('en-GB')} ${n === 1 ? 'atom' : 'atoms'}`; }

function fmtTime(ps) {
  if (ps === null || ps === undefined) return '';
  if (Math.abs(ps) >= 1000) return `${(ps / 1000).toFixed(Math.abs(ps) >= 100000 ? 0 : 2)} ns`;
  return `${Math.round(ps)} ps`;
}

function fmtAgo(seconds) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

// ------------------------------------------------------------------ loading a system
/** Draws every kind of molecule of the system as its style says. */
async function drawAll() {
  const scene = state.scene;
  for (const key of scene.components.keys()) await scene.draw(key, styleOf(key));
  renderComponents();
  renderLegend();
}

function styleOf(key) {
  if (!state.styles[key]) {
    const preset = PRESETS.find((item) => item.key === state.preset) || PRESETS[0];
    state.styles[key] = { ...defaultStyle(key, state.scene.coarse), ...(preset.style(key, state.scene.coarse, state.scene.has) || {}) };
  }
  return state.styles[key];
}

/** After a load: the styles kept for this kind of system (all-atom or Martini), when the kind changes. */
function adoptStyles(coarseBefore) {
  if (coarseBefore === state.scene.coarse && Object.keys(state.styles).length) return;
  const kind = state.scene.coarse ? 'cg' : 'aa';
  state.styles = { ...((state.saved.styles || {})[kind] || {}) };
  state.preset = (state.saved.preset || {})[kind] || 'overview';
  renderPresets();
}

// Each structure or film asked for takes a number: when the person asks for another before the first is loaded (the
// water, then the film), only the last one asked is drawn, whichever file comes first, and only it ends the wait.
let showTicket = 0;

/** Draws a system, unless a newer one was asked for meanwhile (``ticket``): then returns false. */
async function loadSystem(load, { keepCamera, label, ticket }) {
  const scene = state.scene;
  const camera = keepCamera ? scene.camera() : null;
  const coarseBefore = scene.structure ? scene.coarse : null;
  const drawn = await serial(async () => {
    if (ticket !== showTicket) return false;
    await scene.load(load);
    adoptStyles(coarseBefore);
    await drawAll();
    return true;
  });
  if (!drawn) return false;
  say('');
  await scene.restoreCamera(camera);
  document.title = `${label} · 3D view · nanoflipper`;
  return true;
}

/** A structure of the run folder: with the topology when they hold the same atoms, else from the file alone. */
async function showStructure(item, keepCamera) {
  const topo = state.info.topology;
  const water = state.water;
  const names = state.info.names;
  const version = Math.round(item.modified);
  const ticket = ++showTicket;
  let how = '';
  let note = null;
  busy(`Loading ${item.path}…`);
  try {
    if (topo.source && item.path.endsWith('.gro') && item.atoms === topo.atoms) {
      try {
        const [text, frame] = await Promise.all([topology(water),
          fetchData(`${viewPath}/frame?path=${enc(item.path)}&water=${water}&v=${version}`, true)]);
        if (!await loadSystem({ topology: text, coordinates: { data: frame, format: 'dcd' }, coarse: topo.coarse, names },
          { keepCamera, label: item.path, ticket })) return;
        how = 'topology';
      } catch (error) {
        if (ticket !== showTicket) return;
        note = { text: 'The topology could not be used: bonds guessed from distances.', why: error.message };
      }
    } else if (topo.source) {
      note = { text: 'Not the atoms of the topology: bonds guessed from distances.',
        why: item.path.endsWith('.gro') ? `This file holds ${fmtAtoms(item.atoms)}, the topology ${fmtAtoms(topo.atoms)}.` : 'A .pdb file is drawn from itself.' };
    } else {
      note = { text: 'No topology: bonds guessed from distances, no partial charges.', why: topo.note || 'No topology found in the run folder.' };
    }
    if (!how) {
      const text = await fetchData(structureUrl(project, sim, item.path, water, version), false);
      if (!await loadSystem({ model: { data: text, format: item.path.toLowerCase().endsWith('.pdb') ? 'pdb' : 'gro' }, coarse: topo.source ? topo.coarse : null, names },
        { keepCamera, label: item.path, ticket })) return;
    }
    state.shown = { key: `structure:${item.path}:${water}`, modified: item.modified, item };
    renderBadge(item.label, how, note);
  } catch (error) {
    if (ticket === showTicket) throw error;     // the failure of what was asked before is no longer news
  } finally {
    if (ticket === showTicket) busy('');
  }
}

/** A film: its frames with the topology without water, else with a structure of the system without its water. */
async function showFilm(film, { keepCamera, frame = 0 }) {
  const topo = state.info.topology;
  const names = state.info.names;
  const ticket = ++showTicket;
  let how = '';
  let note = null;
  busy(`Loading the film (${(film.size / 1e6).toFixed(film.size > 1e7 ? 0 : 1)} MB)…`);
  try {
    const data = await fetchData(`${fileUrl(project, sim, film.path)}&v=${Math.round(film.modified)}`, true);
    const coordinates = { data, format: 'xtc' };
    if (topo.source && film.atoms === topo.dry_atoms) {
      if (!await loadSystem({ topology: await topology(false), coordinates, coarse: topo.coarse, names }, { keepCamera, label: film.path, ticket })) return;
      how = 'topology';
    } else if (film.model) {
      if (topo.source) note = { text: 'Not the atoms of the topology: bonds guessed from distances.', why: `The film holds ${fmtAtoms(film.atoms)}, the topology ${fmtAtoms(topo.dry_atoms)} without water; read with ${film.model}.` };
      else note = { text: 'No topology: bonds guessed from distances, no partial charges.', why: `${topo.note || 'No topology found in the run folder'}. Read with ${film.model}.` };
      const text = await fetchData(structureUrl(project, sim, film.model, false, Math.round(film.modified)), false);
      if (!await loadSystem({ model: { data: text, format: 'gro' }, coordinates, coarse: topo.source ? topo.coarse : null, names },
        { keepCamera, label: film.path, ticket })) return;
    } else {
      throw new Error('Neither a topology nor a structure of the system to read this film with.');
    }
    state.shown = { key: `film:${film.path}`, modified: film.modified, item: film };
    const last = state.scene.frameCount - 1;
    await serial(() => state.scene.setFrame(frame < 0 ? last : Math.min(frame, last)));
    updatePlayer();
    renderBadge(film.kind === 'live' ? `${film.step}: as it runs` : `Film of ${film.step || 'the trajectory'}`, how, note);
  } catch (error) {
    if (ticket === showTicket) throw error;
  } finally {
    if (ticket === showTicket) busy('');
  }
}

/** What the mode and the source chosen say to show; ``keepCamera`` for a newer version of the same thing. */
async function showCurrent(keepCamera = false) {
  pause();
  const info = state.info;
  try {
    if (state.mode === 'structure') {
      const path = state.source || info.latest;
      const item = structureItem(path);
      if (!item) { clearScene('No structure (.gro, .pdb) in this simulation yet.'); return; }
      await showStructure(item, keepCamera || (state.shown && state.shown.item && state.shown.item.path === item.path));
    } else if (state.mode === 'film') {
      const films = stepFilms();
      const film = filmItem(state.source) || [...films].reverse().find((item) => item.kind !== 'live') || films[films.length - 1];
      if (!film) { clearScene('No film yet: each step makes its film when it ends.'); return; }
      state.source = film.path;
      el('vw-source').value = film.path;
      await showFilm(film, { keepCamera, frame: 0 });
    } else {
      const film = liveFilm();
      if (film) await showFilm(film, { keepCamera, frame: -1 });
      else {
        const preview = info.running && structureItem(`${info.running}.preview.gro`);
        if (preview) await showStructure(preview, keepCamera);
        else clearScene(info.running ? 'The first frame comes with the first checkpoint of the step.' : 'Nothing runs now.');
      }
    }
  } catch (error) {
    busy('');
    say(`Could not show it: ${error.message || error}`);
  }
  renderLive();
}

async function clearScene(text) {
  showTicket += 1;       // what was being loaded is no longer wanted
  busy('');
  await serial(async () => { await state.scene.plugin.clear(); state.scene.clearState(); });
  state.shown = null;
  renderComponents();
  renderLegend();
  el('vw-badge').hidden = true;
  say(text);
}

// ------------------------------------------------------------------ modes and sources
function updateModes() {
  const info = state.info;
  const films = stepFilms();
  const tabs = { structure: el('vw-mode-structure'), film: el('vw-mode-film'), live: el('vw-mode-live') };
  tabs.structure.disabled = !info.structures.length;
  tabs.film.disabled = !films.length;
  tabs.film.title = films.length ? 'The film of a step: its trajectory without water, molecules made whole' : 'No film yet: each step makes its film when it ends';
  tabs.live.disabled = !info.running;
  tabs.live.title = info.running ? `${info.running} runs: one frame per checkpoint, brought up to date by itself` : 'Nothing runs now';
  tabs.live.classList.toggle('on-air', Boolean(info.running));
  for (const [mode, tab] of Object.entries(tabs)) tab.setAttribute('aria-selected', String(mode === state.mode));
  fillSource();
}

function fillSource() {
  const select = el('vw-source');
  const info = state.info;
  const options = [];
  if (state.mode === 'structure') {
    el('vw-source-title').textContent = 'Structure';
    const latest = structureItem(info.latest);
    options.push(new Option(`Latest${info.running ? ', follows the run' : ''}${latest ? ` (${latest.label})` : ''}`, ''));
    for (const item of info.structures) options.push(new Option(`${item.label}${item.atoms ? ` · ${fmtAtoms(item.atoms)}` : ''}`, item.path));
  } else if (state.mode === 'film') {
    el('vw-source-title').textContent = 'Film';
    for (const film of stepFilms()) {
      options.push(new Option(`${film.label}${film.kind === 'live' ? ' (as it ran)' : ''} · ${(film.size / 1e6).toFixed(1)} MB`, film.path));
    }
  } else {
    el('vw-source-title').textContent = 'Live';
  }
  const signature = options.map((item) => `${item.value}=${item.text}`).join('|');
  if (signature !== select.dataset.signature) {
    setChildren(select, options);
    select.dataset.signature = signature;
  }
  select.value = state.mode === 'live' ? '' : state.source;
  select.hidden = state.mode === 'live';
  el('vw-water-row').hidden = state.mode !== 'structure';
}

async function setMode(mode, source = '') {
  if (state.mode === mode && !source) return;
  pause();
  state.mode = mode;
  state.source = source;
  updateModes();
  el('vw-player').hidden = mode === 'structure';
  el('vw-stage').classList.toggle('with-player', mode !== 'structure');
  el('vw-live').hidden = mode !== 'live';
  await showCurrent(false);
}

// ------------------------------------------------------------------ following the run
async function check() {
  if (document.hidden || state.playing || !state.scene || el('vw-busy').hidden === false) return;
  const wait = state.mode === 'live' ? LIVE_MS : FOLLOW_MS;
  if (Date.now() - state.checkedAt < wait) return;
  let info;
  try { info = await refreshInfo(); } catch (error) { return; }
  renderLive();
  if (state.mode === 'film' || (state.mode === 'structure' && state.source)) return;
  if (state.mode === 'structure') {
    const item = structureItem(info.latest);
    if (item && (!state.shown || state.shown.item.path !== item.path || item.modified > state.shown.modified + 0.5)) await showCurrent(true);
    return;
  }
  const film = liveFilm();
  if (film && state.shown && state.shown.key === `film:${film.path}`) {
    if (film.modified > state.shown.modified + 0.5) {
      const atEnd = state.scene.frame >= state.scene.frameCount - 1;
      await showFilm(film, { keepCamera: true, frame: state.follow || atEnd ? -1 : state.scene.frame });
    }
  } else if (film || !info.running || (state.shown && state.shown.item.path !== `${info.running}.preview.gro`)) {
    await showCurrent(true);
  } else {
    const preview = structureItem(`${info.running}.preview.gro`);
    if (preview && preview.modified > state.shown.modified + 0.5) await showCurrent(true);
  }
  renderLive();
}

/** The clock of the live box, every second. */
function tickLive() {
  const next = el('vw-live-next');
  if (next) next.textContent = `Checked ${fmtAgo(state.checkedAt / 1000)}; again in ${Math.max(0, Math.round((LIVE_MS - (Date.now() - state.checkedAt)) / 1000))} s.`;
}

function renderLive() {
  const box = el('vw-live');
  if (state.mode !== 'live' || !state.info) return;
  const info = state.info;
  const film = liveFilm();
  const ended = state.info.films.filter((item) => item.kind === 'film');
  if (!info.running) {
    const last = ended[ended.length - 1];
    setChildren(box, h('p', {}, 'Nothing runs now.'),
      last ? h('button', { class: 'btn small', type: 'button', onclick: () => setMode('film', last.path) }, `Open the film of ${last.step}`) : null);
    return;
  }
  const frames = state.shown && film && state.shown.key === `film:${film.path}` ? state.scene.frameCount : 0;
  setChildren(box,
    h('div', { class: 'vw-live-head' }, h('span', { class: 'vw-dot' }), h('b', {}, info.running), ' runs'),
    h('p', {}, film
      ? `${frames ? `${frames} frame${frames === 1 ? '' : 's'}, ` : ''}the newest ${fmtAgo(film.modified)}. A frame is added at each checkpoint of the run.`
      : 'The last checkpoint of the step; its frames come with the next checkpoints.'),
    h('p', { class: 'muted', id: 'vw-live-next' }),
    h('label', { class: 'vw-switch' }, h('input', { type: 'checkbox', checked: state.follow,
      onchange: (event) => { state.follow = event.target.checked; saveSettings(); } }), h('span', {}, 'Go to the newest frame when it comes')));
  tickLive();
}

// ------------------------------------------------------------------ the player
function setPlayIcon() {
  el('vw-play-icon').setAttribute('d', state.playing ? 'M7 5h4v14H7zM13 5h4v14h-4z' : 'M8 5.5v13l11-6.5z');
  el('vw-play').setAttribute('aria-label', state.playing ? 'Pause' : 'Play');
}

function updatePlayer() {
  const scene = state.scene;
  const n = scene.frameCount;
  const slider = el('vw-slider');
  slider.max = String(Math.max(0, n - 1));
  slider.value = String(scene.frame);
  slider.disabled = n < 2;
  el('vw-play').disabled = n < 2;
  const time = scene.frameTime(scene.frame);
  el('vw-time').textContent = `${time !== null ? `${fmtTime(time)} · ` : ''}frame ${scene.frame + 1} / ${n}`;
}

async function play() {
  if (state.playing || state.scene.frameCount < 2) return;
  state.playing = true;
  setPlayIcon();
  if (state.scene.frame >= state.scene.frameCount - 1) await serial(() => state.scene.setFrame(0));
  while (state.playing) {
    const n = state.scene.frameCount;
    let next = state.scene.frame + 1;
    if (next >= n) {
      if (!state.loop) break;
      next = 0;
    }
    const start = performance.now();
    await serial(() => state.scene.setFrame(next));
    updatePlayer();
    const wait = 1000 / state.fps - (performance.now() - start);
    await (wait > 0 ? sleep(wait) : new Promise((resolve) => { requestAnimationFrame(resolve); }));
  }
  state.playing = false;
  setPlayIcon();
}

function pause() {
  state.playing = false;
  setPlayIcon();
}

let wanted = null;
let seeking = false;
async function seek(index) {
  wanted = index;
  if (seeking) return;
  seeking = true;
  while (wanted !== null) {
    const target = wanted;
    wanted = null;
    await serial(() => state.scene.setFrame(target));
    updatePlayer();
  }
  seeking = false;
}

// ------------------------------------------------------------------ the panel
function renderBadge(title, how, note) {
  const badge = el('vw-badge');
  const topo = state.info.topology;
  const atoms = [...state.scene.components.values()].reduce((sum, item) => sum + item.atoms, 0);
  const from = how === 'topology'
    ? `bonds and charges from the ${topo.source === 'grompp' ? 'topology grompp wrote' : 'topology of the run'}`
    : 'from the file alone';
  setChildren(badge, h('b', {}, title), h('span', {}, `${fmtAtoms(atoms)}${state.scene.coarse ? ' (Martini beads)' : ''} · ${from}`),
    note ? h('span', { class: 'vw-note', title: note.why }, note.text) : null);
  badge.hidden = false;
  setChildren(el('vw-meta'), `${fmtAtoms(atoms)}${state.scene.coarse ? ', Martini beads' : ''}. `,
    how === 'topology' ? 'Drawn with the topology of the run: its bonds, charges and atom types.' : 'Drawn from the file alone.',
    note && note.why ? h('span', { class: 'vw-why' }, ` ${note.why}`) : null);
}

function renderPresets() {
  const box = el('vw-presets');
  setChildren(box, PRESETS.map((preset) => h('button', { type: 'button', class: 'vw-preset', 'aria-pressed': String(preset.key === state.preset), title: preset.hint,
    onclick: () => applyPreset(preset.key) }, preset.label)));
}

async function applyPreset(key) {
  const preset = PRESETS.find((item) => item.key === key);
  if (!preset || !state.scene.structure) return;
  state.preset = key;
  for (const category of state.scene.components.keys()) {
    const change = preset.style(category, state.scene.coarse, state.scene.has);
    const before = styleOf(category);
    if (change) state.styles[category] = { ...before, ...change, visible: before.visible, uniform: change.uniform || before.uniform };
  }
  if (preset.scene) {
    Object.assign(state.look, preset.scene);
    applyLook();
  }
  renderPresets();
  saveSettings();
  busy('Drawing…');
  try { await serial(drawAll); } finally { busy(''); }
}

function option(value, label, selected) { return h('option', { value, selected: value === selected }, label); }

function renderComponents() {
  const box = el('vw-components');
  const scene = state.scene;
  if (!scene.components.size) {
    setChildren(box, h('p', { class: 'muted small' }, 'Nothing loaded.'));
    return;
  }
  const cards = [];
  for (const { key, label, hint } of CATEGORIES) {
    const component = scene.components.get(key);
    if (!component) continue;
    const style = styleOf(key);
    const shown = component.shown || { repr: style.repr, color: style.color };
    const change = (patch) => updateStyle(key, patch);
    const reprs = Object.entries(REPRESENTATIONS).filter(([, item]) => scene.fits(item, key));
    const colors = Object.entries(COLORS).filter(([, item]) => scene.fits(item, key));
    cards.push(h('div', { class: `vw-comp${style.visible ? '' : ' off'}` },
      h('div', { class: 'vw-comp-head' },
        h('button', { type: 'button', class: 'vw-eye', 'aria-pressed': String(style.visible), title: style.visible ? `Hide the ${label.toLowerCase()}` : `Show the ${label.toLowerCase()}`,
          onclick: () => change({ visible: !style.visible }) }, icon('eye')),
        h('span', { class: 'vw-comp-name', title: `Residues: ${component.names.slice(0, 40).join(', ')}${component.names.length > 40 ? '…' : ''}` }, label,
          hint ? h('small', {}, ` ${hint}`) : null),
        h('span', { class: 'vw-comp-count' }, key === 'protein' || key === 'nucleic' || key === 'other'
          ? `${component.residues.toLocaleString('en-GB')} res.` : `${component.residues.toLocaleString('en-GB')}`)),
      style.visible ? h('div', { class: 'vw-comp-body' },
        h('label', {}, h('span', {}, 'Draw as'), h('select', { onchange: (event) => change({ repr: event.target.value }) },
          reprs.map(([value, item]) => option(value, item.label, shown.repr)))),
        h('label', {}, h('span', {}, 'Colour'), h('div', { class: 'vw-color-row' },
          h('select', { onchange: (event) => change({ color: event.target.value }) }, colors.map(([value, item]) => option(value, item.label, shown.color))),
          shown.color === 'uniform' || shown.color === 'illustrative' ? h('input', { type: 'color', value: style.uniform || UNIFORM[key], title: 'The colour',
            onchange: (event) => change({ uniform: event.target.value }) }) : null)),
        h('label', {}, h('span', {}, 'Opacity'), h('input', { type: 'range', min: '0.1', max: '1', step: '0.05', value: String(style.opacity),
          title: `${Math.round(style.opacity * 100)} %`, onchange: (event) => change({ opacity: Number(event.target.value) }) }))) : null));
  }
  setChildren(box, cards);
}

async function updateStyle(key, patch) {
  state.styles[key] = { ...styleOf(key), ...patch };
  state.preset = '';
  renderPresets();
  saveSettings();
  const heavy = patch.repr === 'surface' || patch.repr === 'smooth';
  if (heavy) busy('Computing the surface…');
  try {
    await serial(() => state.scene.draw(key, state.styles[key]));
  } catch (error) {
    say(`Could not draw it: ${error.message || error}`);
  } finally {
    if (heavy) busy('');
  }
  renderComponents();
  renderLegend();
}

// ------------------------------------------------------------------ the legend of the colours
const hex = (value) => `#${value.toString(16).padStart(6, '0')}`;
const DOI = (doi, text) => h('a', { href: `https://doi.org/${doi}`, target: '_blank', rel: 'noopener' }, text);

function gradient(left, right, labels) {
  return h('div', { class: 'vw-grad' },
    h('i', { style: `background: linear-gradient(90deg, ${hex(left)}, #f7f7f4, ${hex(right)})` }),
    h('div', { class: 'vw-grad-labels' }, labels.map((text) => h('span', {}, text))));
}

function swatches(list) {
  return h('div', { class: 'vw-swatches' }, list.map(([color, text]) => h('span', {}, h('i', { style: `background: ${hex(color)}` }), text)));
}

const LEGENDS = {
  hydro: () => [h('b', {}, 'Hydrophobicity'),
    gradient(PALETTES.hydro.hydrophobic, PALETTES.hydro.hydrophilic, ['hydrophobic −1.85', '0', '+2.02 kcal/mol']),
    h('small', {}, 'ΔG of transfer of the residue from water to a POPC interface, ', DOI('10.1038/nsb1096-842', 'Wimley & White 1996'),
      '. Grey: not an amino acid, or no value (neutral Lys).')],
  'hydro-octanol': () => [h('b', {}, 'Hydrophobicity (octanol)'),
    gradient(PALETTES.hydro.hydrophobic, PALETTES.hydro.hydrophilic, ['hydrophobic −2.09', '0', '+3.64 kcal/mol']),
    h('small', {}, 'ΔG of transfer of the residue from water to octanol, ', DOI('10.1021/bi9600153', 'Wimley, Creamer & White 1996'),
      '. Grey: not an amino acid, or no value.')],
  'residue-charge': () => [h('b', {}, 'Charge of the residues'),
    swatches([[RESIDUE_CHARGE_COLORS.positive, 'Arg, Lys, His+'], [RESIDUE_CHARGE_COLORS.negative, 'Asp, Glu, Cys−'],
      [RESIDUE_CHARGE_COLORS.ambiguous, 'His (form not named)'], [RESIDUE_CHARGE_COLORS.neutral, 'neutral'], [GREY, 'not an amino acid']]),
    h('small', {}, 'From the residue names, which tell the protonation state the run used (ASH, GLH, HIP, LYN…).')],
  charge: () => [h('b', {}, 'Partial charges'),
    gradient(PALETTES.charge.negative, PALETTES.charge.positive, ['−1 e', '0', '+1 e']),
    h('small', {}, 'Charges of the atoms in the topology the run used (the force field), beyond ±1 e the full colour.')],
  martini: () => [h('b', {}, 'Martini 3 bead types'),
    swatches([[PALETTES.charge.positive, 'Q · charged +'], [PALETTES.charge.negative, 'Q · charged −'],
      ...Object.entries(MARTINI_CLASSES).filter(([key]) => key !== 'Q').map(([, item]) => [item.color, item.label])]),
    h('small', {}, 'The letter of the bead type: the kind of chemistry it stands for. Sizes (σ/2): regular 0.235, small 0.205, tiny 0.17 nm. ',
      DOI('10.1038/s41592-021-01098-3', 'Souza et al. 2021'), '.')],
  secondary: () => [h('b', {}, 'Secondary structure'),
    swatches([[0xff0080, 'α helix'], [0xa00080, '3₁₀ helix'], [0x600080, 'π helix'], [0xffc800, 'β strand'], [0x6080ff, 'turn'], [0xffffff, 'coil']]),
    h('small', {}, 'Assigned by Mol* from the coordinates (DSSP); a coarse-grained protein has no backbone to assign it from.')],
  ion: () => {
    const component = state.scene.components.get('ion');
    const seen = new Map();
    for (const name of component ? component.names : []) {
      const ion = ionElement(name);
      if (!ion) continue;
      if (!seen.has(ion.symbol)) seen.set(ion.symbol, { color: ion.color, names: [] });
      seen.get(ion.symbol).names.push(name);
    }
    return [h('b', {}, 'Ions'), swatches([...seen].map(([symbol, item]) => [item.color, `${symbol} (${item.names.join(', ')})`])),
      h('small', {}, 'By their residue name, in the colours of their element.')];
  },
  element: () => [h('b', {}, 'Elements'), swatches([[0xff0d0d, 'O'], [0x3050f8, 'N'], [0xffff30, 'S'], [0xff8000, 'P'], [0xffffff, 'H']]),
    h('small', {}, 'Carbons tinted by kind of molecule, to tell them apart.')],
};

function renderLegend() {
  const box = el('vw-legend');
  const used = new Set();
  for (const [key, component] of state.scene.components) {
    if (styleOf(key).visible && component.shown) used.add(component.shown.color);
  }
  const blocks = [...used].filter((key) => LEGENDS[key]).map((key) => h('div', { class: 'vw-legend-block' }, LEGENDS[key]()));
  const fold = h('button', { type: 'button', class: 'vw-legend-fold', 'aria-expanded': String(state.legend),
    title: state.legend ? 'Fold the legend' : 'Show the legend of the colours',
    onclick: () => { state.legend = !state.legend; saveSettings(); renderLegend(); } }, state.legend ? 'Colours ▾' : 'Colours ▸');
  setChildren(box, fold, state.legend ? blocks : null);
  box.classList.toggle('folded', !state.legend);
  box.hidden = !blocks.length;
}

// ------------------------------------------------------------------ the scene: background, outlines, shadows
function darkInterface() {
  return getComputedStyle(document.documentElement).getPropertyValue('color-scheme').trim() === 'dark';
}

function applyLook() {
  const look = state.look;
  const background = look.background === 'white' ? 0xffffff : look.background === 'black' ? 0x000000 : darkInterface() ? 0x141414 : 0xffffff;
  state.scene.setLook({ background, outline: look.outline, shadows: look.shadows });
  for (const button of el('vw-background').querySelectorAll('button')) button.setAttribute('aria-checked', String(button.dataset.value === look.background));
  el('vw-outline').checked = look.outline;
  el('vw-shadows').checked = look.shadows;
  document.body.classList.toggle('vw-dark-stage', background < 0x808080);
}

// ------------------------------------------------------------------ hover, image, full screen, keys
/** What is under the mouse: the residue and atom (or bead), its kind of molecule, its partial charge or Martini
 * type from the topology. */
function describe(loci) {
  const L = window.molstar.lib.structure;
  const P = L.StructureProperties;
  const scene = state.scene;
  if (!loci || !scene.structure) return '';
  const atomText = (loc) => {
    const parts = [P.atom.label_atom_id(loc)];
    const index = loc.element;
    if (scene.coarse && atomData.types && index < atomData.types.length) parts.push(`bead ${atomData.types[index]}`);
    if (atomData.charges && index < atomData.charges.length) {
      const q = atomData.charges[index];
      parts.push(`${q > 0 ? '+' : q < 0 ? '−' : ''}${Math.abs(q).toFixed(scene.coarse ? 1 : 3)} e`);
    }
    return parts.join(' ');
  };
  // a topology numbers the residues of each molecule from 1: the residues of the other molecules than proteins and
  // nucleic acids are told by their rank in the system (#), as in a .gro file numbered from 1
  const residueText = (loc) => {
    const name = P.residue.label_comp_id(loc);
    const key = scene.kindByName.get(name);
    const kind = CATEGORIES.find((item) => item.key === key);
    const rank = loc.unit.model.atomicHierarchy.residueAtomSegments.index[loc.element] + 1;
    const number = scene.has.charges && key !== 'protein' && key !== 'nucleic' ? `#${rank}` : P.residue.auth_seq_id(loc);
    return `${name} ${number}${kind ? ` · ${kind.label.toLowerCase()}` : ''}`;
  };
  if (loci.kind === 'element-loci') {
    if (L.StructureElement.Loci.isEmpty(loci)) return '';
    const loc = L.StructureElement.Loci.getFirstLocation(loci);
    const size = L.StructureElement.Loci.size(loci);
    return `${residueText(loc)} · ${size === 1 ? atomText(loc) : `${size} ${scene.coarse ? 'beads' : 'atoms'}`}`;
  }
  if (loci.kind === 'bond-loci' && loci.bonds.length) {
    const bond = loci.bonds[0];
    const a = L.StructureElement.Location.create(loci.structure, bond.aUnit, bond.aUnit.elements[bond.aIndex]);
    const b = L.StructureElement.Location.create(loci.structure, bond.bUnit, bond.bUnit.elements[bond.bIndex]);
    return `${residueText(a)} · bond ${P.atom.label_atom_id(a)}–${P.atom.label_atom_id(b)}`;
  }
  return '';
}

async function saveImage() {
  try {
    busy('Making the image…');
    const uri = await state.scene.screenshot();
    const what = state.shown ? state.shown.item.path.replace(/[^A-Za-z0-9._-]+/g, '_') : 'view';
    const frame = state.mode !== 'structure' ? `-frame${state.scene.frame + 1}` : '';
    const link = h('a', { href: uri, download: `${project}-${sim}-${what}${frame}.png` });
    document.body.append(link);
    link.click();
    link.remove();
  } catch (error) {
    say(`The image could not be made: ${error.message || error}`);
  } finally {
    busy('');
  }
}

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {});
}

function togglePanel(open) {
  const show = open === undefined ? document.body.classList.contains('vw-panel-hidden') : open;
  document.body.classList.toggle('vw-panel-hidden', !show);
  el('vw-panel-toggle').setAttribute('aria-expanded', String(show));
  requestAnimationFrame(() => { if (state.viewer) state.viewer.handleResize(); });
}

function keys(event) {
  const target = event.target;
  if (target && (target.tagName === 'INPUT' || target.tagName === 'SELECT' || target.tagName === 'TEXTAREA') && target.type !== 'range' && target.type !== 'checkbox') return;
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const player = !el('vw-player').hidden;
  if (event.key === ' ' && player) { event.preventDefault(); if (state.playing) pause(); else play(); }
  else if (event.key === 'ArrowRight' && player) { event.preventDefault(); pause(); seek(Math.min(state.scene.frameCount - 1, state.scene.frame + 1)); }
  else if (event.key === 'ArrowLeft' && player) { event.preventDefault(); pause(); seek(Math.max(0, state.scene.frame - 1)); }
  else if (event.key === 's' || event.key === 'S') state.scene.look('side');
  else if (event.key === 't' || event.key === 'T') state.scene.look('top');
  else if (event.key === 'r' || event.key === 'R') state.scene.plugin.managers.camera.reset();
  else if (event.key === 'f' || event.key === 'F') toggleFullscreen();
  else if (event.key === 'p' || event.key === 'P') togglePanel();
}

// ------------------------------------------------------------------ start
function wire() {
  for (const tab of document.querySelectorAll('.vw-modes button')) tab.addEventListener('click', () => { if (!tab.disabled) setMode(tab.dataset.mode); });
  el('vw-source').addEventListener('change', (event) => { state.source = event.target.value; showCurrent(false); });
  el('vw-water').addEventListener('change', (event) => { state.water = event.target.checked; showCurrent(true); });
  el('vw-side').addEventListener('click', () => state.scene.look('side'));
  el('vw-topview').addEventListener('click', () => state.scene.look('top'));
  el('vw-reset').addEventListener('click', () => state.scene.plugin.managers.camera.reset());
  el('vw-shot').addEventListener('click', saveImage);
  el('vw-full').addEventListener('click', toggleFullscreen);
  document.addEventListener('fullscreenchange', () => {
    el('vw-full').textContent = document.fullscreenElement ? 'Exit full screen' : 'Full screen';
    requestAnimationFrame(() => state.viewer && state.viewer.handleResize());
  });
  el('vw-panel-toggle').addEventListener('click', () => togglePanel());
  el('vw-play').addEventListener('click', () => (state.playing ? pause() : play()));
  el('vw-prev').addEventListener('click', () => { pause(); seek(Math.max(0, state.scene.frame - 1)); });
  el('vw-next').addEventListener('click', () => { pause(); seek(Math.min(state.scene.frameCount - 1, state.scene.frame + 1)); });
  el('vw-slider').addEventListener('input', (event) => { pause(); seek(Number(event.target.value)); });
  el('vw-fps').value = String(state.fps);
  el('vw-fps').addEventListener('change', (event) => { state.fps = Number(event.target.value); saveSettings(); });
  el('vw-loop').checked = state.loop;
  el('vw-loop').addEventListener('change', (event) => { state.loop = event.target.checked; saveSettings(); });
  for (const button of el('vw-background').querySelectorAll('button')) {
    button.addEventListener('click', () => { state.look.background = button.dataset.value; applyLook(); saveSettings(); });
  }
  el('vw-outline').addEventListener('change', (event) => { state.look.outline = event.target.checked; applyLook(); saveSettings(); });
  el('vw-shadows').addEventListener('change', (event) => { state.look.shadows = event.target.checked; applyLook(); saveSettings(); });
  document.addEventListener('keydown', keys);
  // the theme of the interface changes the background when it is left to it
  new MutationObserver(() => state.scene && applyLook()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => state.scene && applyLook());
  setInterval(() => { check(); tickLive(); }, 1000);
}

async function start() {
  loadSettings();
  document.getElementById('vw-home').href = `./#/projects/${enc(project)}/${enc(sim)}`;
  document.getElementById('vw-title').textContent = `${project} / ${sim}`;
  if (params.get('embed')) document.body.classList.add('embed');
  if (params.get('embed') && window.innerWidth < 820) togglePanel(false);
  const [info] = await Promise.all([refreshInfo()]);
  const molstar = (await api('/api/info')).molstar;
  const viewer = await createViewer(molstar, 'vw-canvas', {
    viewportShowReset: false, viewportShowScreenshotControls: false, viewportShowControls: false, viewportShowSettings: false,
    viewportShowSelectionMode: false, viewportShowAnimation: false, viewportShowTrajectoryControls: false, viewportShowExpand: false,
    viewportShowToggleFullscreen: false, layoutShowRemoteState: false,
  });
  state.viewer = viewer;
  state.scene = new Scene(viewer);
  window.nanoflipperViewer = viewer;    // handy in the browser console
  window.nanoflipperScene = state.scene;
  viewer.plugin.behaviors.interaction.hover.subscribe((event) => {
    let text = '';
    try { text = describe(event.current && event.current.loci); } catch (error) { text = ''; }
    el('vw-hover').hidden = !text;
    el('vw-hover').textContent = text;
  });
  if (viewer.plugin.canvas3d) viewer.plugin.canvas3d.setProps({ camera: { helper: { axes: { name: 'off', params: {} } } } });
  applyLook();
  renderPresets();
  wire();
  // what to show first: asked in the address (mode=, path=; film=1 is the film of an analysis), else the latest
  const asked = params.get('mode') || (params.get('film') ? 'film' : '');
  const path = params.get('path') || '';
  let mode = 'structure';
  let source = '';
  if (asked === 'film' && stepFilms().length) { mode = 'film'; source = filmItem(path) ? path : ''; }
  else if (asked === 'live' && info.running) mode = 'live';
  else if (path && filmItem(path)) { mode = 'film'; source = path; }
  else if (path && structureItem(path)) source = path;
  state.mode = '';
  await setMode(mode, source);
}

start().catch((error) => { busy(''); say(error.message || String(error)); });
