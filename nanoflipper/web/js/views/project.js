// A project: its simulations, and what its owner may change.
import { api, simPath } from '../api.js';
import { h, setChildren, button, chip, fmtDate, fmtDuration, fmtSimTime, runDuration, formDialog, confirmDialog, act, toast } from '../dom.js';
import { newSimulationDialog } from './new-simulation.js';

const ACTIVE = ['queued', 'launched', 'running'];

/** The buttons that fit the state of a simulation (shared with the simulation page). */
export function simulationActions(sim, refresh, { small = true } = {}) {
  const path = simPath(sim.project_uid, sim.uid);
  const buttons = [];
  if (['building', 'failed', 'killed'].includes(sim.status)) {
    const again = sim.status !== 'building';
    buttons.push(button(again ? 'Continue' : 'Queue', {
      iconName: 'play', small, kind: again ? '' : 'primary',
      title: again ? 'Queue it again: completed steps are skipped, the interrupted one continues from its checkpoint'
        : 'Put the simulation in the queue of its lane',
      onclick: async () => { await act(() => api(`${path}/queue`, { method: 'POST' }), `${sim.uid} queued`); await refresh(); },
    }));
  }
  const lastStep = (sim.steps || [])[(sim.steps || []).length - 1];
  if (sim.status === 'completed' && lastStep && lastStep.kind === 'md' && !small) {
    buttons.push(button('Extend', {
      iconName: 'plus', small, title: `Run ${lastStep.name} longer: it continues from its last checkpoint`,
      onclick: () => formDialog(`Extend ${sim.uid}`, {
        submitLabel: 'Extend and queue',
        fields: [{ name: 'time_ns', label: `Time to add to ${lastStep.name} (ns)`, type: 'number', required: true, value: '100',
          help: `It has run ${fmtSimTime(lastStep.time_ps)}. The run continues from its last checkpoint and its files grow: nothing is started again.` }],
        onSubmit: async (values) => {
          await api(`${path}/extend`, { method: 'POST', body: { time_ns: Number(values.time_ns) } });
          await refresh();
        },
      }),
    }));
  }
  if (ACTIVE.includes(sim.status)) {
    buttons.push(button('Stop', {
      iconName: 'stop', small, kind: 'danger', title: 'Stop it: GROMACS writes a checkpoint, the simulation can continue later',
      onclick: async () => {
        const running = sim.status !== 'queued';
        if (running && !await confirmDialog(`Stop ${sim.uid}?`,
          'GROMACS stops at its next step and writes a checkpoint: the simulation can be continued later.',
          { okLabel: 'Stop the simulation', danger: true })) return;
        await act(() => api(`${path}/kill`, { method: 'POST' }), running ? `${sim.uid} is stopping` : `${sim.uid} removed from the queue`);
        await refresh();
      },
    }));
  }
  return buttons;
}

export function stepsDone(sim) {
  const steps = sim.steps || [];
  return `${steps.filter((step) => step.state === 'completed').length} / ${steps.length}`;
}

export async function mount(ctx, puid) {
  const head = h('div', { class: 'page-head' });
  const holder = h('div', {});
  let project = null;
  let last = '';

  function editProject() {
    formDialog(`Edit ${project.uid}`, {
      fields: [
        { name: 'title', label: 'Title', required: true, value: project.title },
        { name: 'description', label: 'Description', type: 'textarea', value: project.description },
        { name: 'members', label: 'Shared with', value: (project.members || []).join(', '), placeholder: 'e.g. mdupont, c.martin',
          help: 'CryoPlug user names, separated by commas. Members see the project, add and run simulations.' },
      ],
      onSubmit: async (values) => {
        const members = values.members.split(/[\s,;]+/).filter(Boolean);
        await api(`/api/projects/${puid}`, { method: 'PATCH', body: { ...values, members } });
        await refresh();
      },
    });
  }

  async function removeProject() {
    if (!await confirmDialog(`Remove ${project.uid}?`,
      `The project and its simulations leave nanoflipper. Nothing is deleted on the disk: the folder stays at\n${project.dir}`,
      { okLabel: 'Remove the project', danger: true })) return;
    if (await act(() => api(`/api/projects/${puid}`, { method: 'DELETE' }), `${project.uid} removed`)) location.hash = '#/projects';
  }

  function renderHead() {
    ctx.setCrumbs([{ label: 'Projects', href: '#/projects' }, { label: `${project.uid} ${project.title}` }]);
    const people = [`Owner: ${project.owner || 'local'}`];
    if ((project.members || []).length) people.push(`shared with ${project.members.join(', ')}`);
    setChildren(head,
      h('div', { class: 'title' },
        h('h2', {}, h('span', { class: 'uid' }, project.uid), project.title),
        project.description ? h('div', { class: 'sub' }, project.description) : null,
        h('div', { class: 'muted small', style: 'margin-top: 4px' }, people.join(' · '), ' · ', h('span', { class: 'mono' }, project.dir))),
      h('div', { class: 'actions' },
        button('New simulation', { iconName: 'plus', kind: 'primary', onclick: () => newSimulationDialog(ctx, project) }),
        h('a', { class: 'btn', href: `#/projects/${puid}/build`, title: 'Build a system from a recipe: protein in water, Martini membrane' }, 'Build a system'),
        h('a', { class: 'btn', href: `/api/projects/${encodeURIComponent(puid)}/archive`,
          title: 'The whole project as one zip file: inputs, recipes, scripts, logs, energies and results of every simulation, without the trajectories' },
        'Export'),
        project.can_manage ? button('Edit', { iconName: 'edit', onclick: editProject }) : null,
        project.can_manage ? button('Remove', { iconName: 'trash', kind: 'danger', onclick: removeProject }) : null));
  }

  function row(sim) {
    const steps = sim.steps || [];
    const done = steps.filter((step) => step.state === 'completed').length;
    const link = `#/projects/${puid}/${sim.uid}`;
    const now = sim.current || {};
    const left = now.eta_seconds !== undefined && now.eta_seconds !== null ? `about ${fmtDuration(now.eta_seconds)} left` : '';
    return h('tr', {},
      h('td', { class: 'mono' }, h('a', { href: link }, sim.uid)),
      h('td', {}, h('a', { href: link }, sim.title), sim.kind !== 'simulation' ? h('span', { class: 'tag', style: 'margin-left: 6px' }, sim.kind) : null),
      h('td', {}, chip(sim.status)),
      h('td', {}, h('div', { class: 'row' }, h('span', { class: 'nowrap' }, stepsDone(sim)),
        h('div', { class: `progress grow${done === steps.length && steps.length ? ' done' : ''}`, role: 'img',
          'aria-label': `${done} of ${steps.length} steps completed, ${Math.floor(sim.progress * 100)} % of the simulation` },
        h('i', { style: `width: ${sim.progress * 100}%` })))),
      h('td', {}, sim.lane),
      h('td', { class: 'msg' }, sim.message || '', left ? h('div', { class: 'muted small' }, left) : null),
      h('td', { class: 'nowrap' }, fmtDate(sim.started_at)),
      h('td', { class: 'nowrap num' }, runDuration(sim)),
      h('td', { class: 'actions' }, simulationActions(sim, refresh)));
  }

  async function refresh() {
    project = await api(`/api/projects/${puid}`);
    // the duration of running simulations is shown to the minute: no need to redraw the table every 3 s for it
    const key = JSON.stringify(project) + (project.simulations.some((sim) => sim.status === 'running') ? Math.floor(Date.now() / 30000) : '');
    if (key === last) return;
    last = key;
    renderHead();
    setChildren(holder, project.simulations.length
      ? h('div', { class: 'box table-scroll' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, ['ID', 'Title', 'Status', 'Steps', 'Lane', 'Message', 'Started', 'Duration', ''].map(
          (label) => h('th', label === 'Duration' ? { class: 'num' } : {}, label)))),
        h('tbody', {}, project.simulations.map(row))))
      : h('div', { class: 'empty' }, h('h3', {}, 'No simulation yet'),
        h('div', {}, 'Start from GROMACS inputs (a CHARMM-GUI archive, a folder on the server), or build a system here.'),
        h('div', { class: 'row', style: 'justify-content: center' },
          button('New simulation', { iconName: 'plus', kind: 'primary', onclick: () => newSimulationDialog(ctx, project) }),
          h('a', { class: 'btn', href: `#/projects/${puid}/build`, style: 'margin-top: 12px' }, 'Build a system'))));
  }

  setChildren(ctx.content, h('div', { class: 'page' }, head, holder));
  await refresh();
  return { refresh };
}
