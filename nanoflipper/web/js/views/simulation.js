// A simulation: its steps, where it runs, its log and its files.
import { api, simPath, fileUrl, viewerUrl } from '../api.js';
import { h, setChildren, button, icon, chip, fmtDate, fmtDuration, fmtSize, fmtSimTime, runDuration, confirmDialog, act } from '../dom.js';
import { simulationActions } from './project.js';

const ACTIVE = ['queued', 'launched', 'running'];
const STRUCTURES = /\.(gro|pdb)$/i;
const STEP_STATES = { pending: 'waiting', running: 'running', completed: 'done', incomplete: 'interrupted', failed: 'failed' };

function describeStep(step) {
  if (step.kind === 'minimization') return `Energy minimization (${step.integrator}), up to ${step.nsteps.toLocaleString('en-GB')} steps`;
  const length = step.time_ps ? `${fmtSimTime(step.time_ps)} ` : '';
  return `${length}molecular dynamics (${step.nsteps.toLocaleString('en-GB')} steps of ${Number((step.dt_ps * 1000).toPrecision(3))} fs)`;
}

export async function mount(ctx, puid, suid) {
  const path = simPath(puid, suid);
  const project = await api(`/api/projects/${puid}`);
  const head = h('div', { class: 'page-head' });
  const alert = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const steps = h('ol', { class: 'steps' });
  const facts = h('dl', { class: 'kv' });
  const log = h('pre', { class: 'log', tabindex: '0', 'aria-label': 'Job log' });
  const logNote = h('span', { class: 'muted small' });
  const follow = h('input', { type: 'checkbox', id: 'log-follow', checked: true });
  const files = h('div', {});
  const tabs = { log: h('div', {}), files: h('div', { hidden: true }) };
  const tabButtons = {};
  let sim = null;
  let last = { sim: '', log: -1, files: '' };
  let tab = 'log';

  function showTab(name) {
    tab = name;
    for (const [key, panel] of Object.entries(tabs)) {
      panel.hidden = key !== name;
      tabButtons[key].classList.toggle('on', key === name);
      tabButtons[key].setAttribute('aria-selected', String(key === name));
    }
    refreshTab().catch(() => {});
  }

  /** The structure to show in 3D: the one written by the last completed step, else the starting one. */
  function latestStructure() {
    const done = (sim.steps || []).filter((step) => step.state === 'completed');
    return done.length ? `${done[done.length - 1].name}.gro` : sim.spec.structure;
  }

  async function remove() {
    if (!await confirmDialog(`Remove ${sim.uid}?`,
      `The simulation leaves nanoflipper. Nothing is deleted on the disk: its folder stays at\n${sim.folder}`,
      { okLabel: 'Remove the simulation', danger: true })) return;
    if (await act(() => api(path, { method: 'DELETE' }), `${sim.uid} removed`)) location.hash = `#/projects/${puid}`;
  }

  function render() {
    ctx.setCrumbs([{ label: 'Projects', href: '#/projects' }, { label: `${project.uid} ${project.title}`, href: `#/projects/${puid}` },
      { label: `${sim.uid} ${sim.title}` }]);
    setChildren(head,
      h('div', { class: 'title' },
        h('h2', {}, h('span', { class: 'uid' }, sim.uid), sim.title, chip(sim.status)),
        h('div', { class: 'sub' }, sim.message || '')),
      h('div', { class: 'actions' },
        simulationActions(sim, refresh, { small: false }),
        h('a', { class: 'btn', href: viewerUrl(puid, suid, latestStructure()), target: '_blank', rel: 'noopener',
          title: 'Open the latest structure in the 3D viewer' }, icon('cube'), '3D view'),
        ACTIVE.includes(sim.status) ? null : button('Remove', { iconName: 'trash', kind: 'danger', onclick: remove })));
    alert.hidden = !sim.error;
    alert.textContent = sim.error || '';
    setChildren(steps, (sim.steps || []).map((step) => {
      const took = step.started_at && step.ended_at ? fmtDuration(step.ended_at - step.started_at)
        : step.state === 'running' && step.started_at ? fmtDuration(Date.now() / 1000 - step.started_at) : '';
      return h('li', { class: step.state },
        h('span', { class: 'dot', 'aria-hidden': 'true' }),
        h('span', { class: 'name' }, step.name),
        h('span', { class: 'state' }, STEP_STATES[step.state] || step.state, took ? h('div', { class: 'muted' }, took) : null),
        h('span', { class: 'what' }, describeStep(step)));
    }));
    const r = sim.resources || {};
    const rows = [
      ['Lane', sim.lane],
      ['Runs on', sim.host || ''],
      ['Slurm job', sim.cluster_job_id || ''],
      ['Resources', [`${r.num_cpus} CPU threads`, `${r.num_gpus} GPU${r.num_gpus === 1 ? '' : 's'}`, r.time ? `limit ${r.time}` : '',
        (sim.gpus || []).length ? `GPU ${sim.gpus.join(', ')}` : ''].filter(Boolean).join(' · ')],
      ['Inputs', [sim.spec.structure, sim.spec.topology, sim.spec.index].filter(Boolean).join(', ')],
      ['Imported from', sim.spec.imported_from],
      ['Folder', sim.folder],
      ['Created', `${fmtDate(sim.created_at)}${sim.created_by ? ` by ${sim.created_by}` : ''}`],
      ['Started', fmtDate(sim.started_at)],
      ['Ended', fmtDate(sim.ended_at)],
      ['Duration', runDuration(sim)],
      ['Launches', sim.launches > 1 ? String(sim.launches) : ''],
    ];
    setChildren(facts, rows.filter(([, value]) => value).map(([label, value]) =>
      [h('dt', {}, label), h('dd', { class: ['Folder', 'Imported from', 'Inputs'].includes(label) ? 'mono' : '' }, value)]));
  }

  async function refreshLog() {
    const data = await api(`${path}/log`);
    if (data.size === last.log) return;
    last.log = data.size;
    const atEnd = follow.checked;
    log.textContent = data.text || 'Nothing written yet: the log starts with the job.';
    logNote.textContent = data.truncated ? `End of the log (${fmtSize(data.size)} in all): the whole file is job.log in the files.` : '';
    if (atEnd) log.scrollTop = log.scrollHeight;
  }

  async function refreshFiles() {
    const list = await api(`${path}/files`);
    const key = JSON.stringify(list);
    if (key === last.files) return;
    last.files = key;
    setChildren(files, list.length
      ? h('div', { class: 'table-scroll tall' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, h('th', {}, 'File'), h('th', { class: 'num' }, 'Size'), h('th', {}, 'Modified'), h('th', {}, ''))),
        h('tbody', {}, list.map((file) => h('tr', {},
          h('td', { class: 'mono' }, h('a', { href: fileUrl(puid, suid, file.path), target: '_blank', rel: 'noopener' }, file.path)),
          h('td', { class: 'num nowrap' }, fmtSize(file.size)),
          h('td', { class: 'nowrap' }, fmtDate(file.modified_at)),
          h('td', { class: 'actions' },
            STRUCTURES.test(file.path) ? h('a', { class: 'btn small', href: viewerUrl(puid, suid, file.path), target: '_blank', rel: 'noopener' }, icon('cube'), '3D') : null,
            h('a', { class: 'btn small', href: fileUrl(puid, suid, file.path, true), title: `Download ${file.path}`, 'aria-label': `Download ${file.path}` }, icon('download'))))))))
      : h('div', { class: 'empty' }, 'No file in the run folder.'));
  }

  function refreshTab() {
    return tab === 'log' ? refreshLog() : refreshFiles();
  }

  async function refresh() {
    sim = await api(path);
    const key = JSON.stringify(sim) + (sim.status === 'running' ? Math.floor(Date.now() / 5000) : '');
    if (key !== last.sim) {
      last.sim = key;
      render();
    }
    await refreshTab();
  }

  for (const [key, label] of [['log', 'Log'], ['files', 'Files']]) {
    tabButtons[key] = h('button', { type: 'button', role: 'tab', onclick: () => showTab(key) }, label);
  }
  tabs.log.append(h('div', { class: 'row', style: 'margin-bottom: 8px' },
    h('span', { class: 'field check', style: 'margin: 0' }, follow, h('label', { for: 'log-follow' }, 'Follow the end of the log')),
    h('span', { class: 'grow' }), logNote), log);
  tabs.files.append(files);
  setChildren(ctx.content, h('div', { class: 'page' }, head, alert,
    h('div', { class: 'cols' },
      h('div', { class: 'box' }, h('h4', {}, 'Steps'), steps),
      h('div', { class: 'box' }, h('h4', {}, 'Run'), facts)),
    h('div', { class: 'section' },
      h('div', { class: 'tabs', role: 'tablist' }, tabButtons.log, tabButtons.files),
      tabs.log, tabs.files)));
  await refresh();
  showTab('log');
  return { refresh };
}
