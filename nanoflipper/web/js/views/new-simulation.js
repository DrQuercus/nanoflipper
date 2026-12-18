// "New simulation": choose a folder of GROMACS inputs on the shared storage, check what was detected, queue.
import { api } from '../api.js';
import { h, setChildren, button, icon, openModal, fmtSize, fmtSimTime, toast } from '../dom.js';

export function newSimulationDialog(ctx, project) {
  const lanes = ctx.info.lanes;
  const modal = openModal(`New simulation in ${project.uid}`, { wide: true });
  const error = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const browser = h('div', {});
  const form = h('div', {});
  const submit = button('Create and queue', { kind: 'primary', iconName: 'play' });
  let folder = null;      // what /api/fs answered for the folder shown
  let titleTouched = false;

  const title = h('input', { id: 'ns-title', type: 'text', autocomplete: 'off', oninput: () => { titleTouched = true; } });
  const structure = h('select', { id: 'ns-structure' });
  const topology = h('select', { id: 'ns-topology' });
  const index = h('input', { id: 'ns-index', type: 'text', autocomplete: 'off', spellcheck: 'false', placeholder: 'none' });
  const maxwarn = h('input', { id: 'ns-maxwarn', type: 'number', min: '0', max: '20', value: '0' });
  const lane = h('select', { id: 'ns-lane', onchange: laneChanged },
    lanes.map((l) => h('option', { value: l.name }, `${l.name}${l.machine ? ` (${l.machine})` : ''}`)));
  const gpus = h('input', { id: 'ns-gpus', type: 'number', min: '0', max: '16' });
  const cpus = h('input', { id: 'ns-cpus', type: 'number', min: '1', max: '1024' });
  const time = h('input', { id: 'ns-time', type: 'text', autocomplete: 'off', spellcheck: 'false' });
  const queueNow = h('input', { id: 'ns-queue', type: 'checkbox', checked: true,
    onchange: () => { submit.lastChild.textContent = queueNow.checked ? 'Create and queue' : 'Create'; } });
  const stepList = h('div', { class: 'step-pick', role: 'group', 'aria-label': 'Steps' });
  const length = h('input', { id: 'ns-length', type: 'number', min: '0.001', step: 'any' });
  const lengthLabel = h('label', { for: 'ns-length' }, 'Length of the last step (ns)');
  const lengthField = h('div', { class: 'field' }, lengthLabel, length,
    h('div', { class: 'help' }, 'Simulated time. A long run is cut in jobs that fit under the time limit and follow each other by themselves; it can also be extended later.'));
  let production = null;  // the last molecular dynamics step of the folder: the one whose length is chosen
  const timeField = field('Time limit', time, 'ns-time', 'Slurm stops the job at this limit; it can then be continued.');

  function field(label, input, id, help) {
    return h('div', { class: 'field' }, h('label', { for: id }, label), input, help ? h('div', { class: 'help' }, help) : null);
  }

  function laneChanged() {
    const chosen = lanes.find((l) => l.name === lane.value) || lanes[0];
    const slurm = chosen.type === 'slurm';
    gpus.value = slurm || chosen.gpus.length ? 1 : 0;
    cpus.value = chosen.cpus;
    time.value = '';
    time.placeholder = chosen.time_limit;
    timeField.hidden = !slurm;
  }

  function fill(select, names, chosen) {
    const options = names.map((name) => h('option', { value: name }, name));
    if (!names.length) options.unshift(h('option', { value: '' }, 'none in this folder'));
    else if (!chosen) options.unshift(h('option', { value: '' }, 'Choose…'));
    setChildren(select, options);
    select.value = chosen || '';
  }

  function showDetected() {
    const detected = folder && folder.detected;
    const usable = !!detected && detected.steps.length > 0;
    form.hidden = !usable;
    submit.disabled = !usable;
    if (!usable) return;
    if (!titleTouched) title.value = folder.path.split('/').filter(Boolean).slice(-2).join(' / ');
    fill(structure, detected.structures, detected.structure);
    fill(topology, detected.topologies, detected.topology);
    index.value = detected.index || '';
    const details = Object.fromEntries((detected.step_details || []).map((step) => [step.mdp, step]));
    setChildren(stepList, detected.steps.map((name) => {
      const step = details[name];
      const what = !step ? '' : step.kind === 'minimization' ? `minimization, up to ${step.nsteps.toLocaleString('en-GB')} steps`
        : step.time_ps ? fmtSimTime(step.time_ps) : `${step.nsteps.toLocaleString('en-GB')} steps`;
      return h('label', {}, h('input', { type: 'checkbox', value: name, checked: true }), name,
        what ? h('span', { class: 'muted', style: 'font-family: var(--font); margin-left: auto' }, what) : null);
    }));
    production = [...(detected.step_details || [])].reverse().find((step) => step.kind === 'md' && step.time_ps) || null;
    lengthField.hidden = !production;
    if (production) {
      lengthLabel.textContent = `Length of ${production.name} (ns)`;
      length.value = String(production.time_ps / 1000);
    }
  }

  async function open(path) {
    error.hidden = true;
    try {
      folder = await api(`/api/fs?path=${encodeURIComponent(path)}`);
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
      return;
    }
    const atRoots = folder.path === '';
    const detected = folder.detected;
    setChildren(browser,
      h('div', { class: 'fs-path' },
        button('Up', { iconName: 'up', small: true, title: 'Parent folder', onclick: () => open(folder.parent || '') }),
        h('span', { class: 'mono' }, atRoots ? 'Folders you can import from' : folder.path)),
      h('div', { class: 'fs-list' },
        folder.folders.map((item) => h('button', { class: 'fs-item', type: 'button', onclick: () => open(item.path) },
          icon('folder'), item.name)),
        folder.files.map((item) => h('div', { class: 'fs-item file' }, icon('file'), item.name,
          h('span', { class: 'size' }, fmtSize(item.size)))),
        !folder.folders.length && !folder.files.length ? h('div', { class: 'fs-item file' }, 'Empty folder') : null),
      atRoots ? null : h('div', { class: detected && detected.steps.length ? 'alert info' : 'alert warn', style: 'margin: 10px 0 0' },
        detected && detected.steps.length
          ? `This folder holds ${detected.steps.length} step${detected.steps.length === 1 ? '' : 's'} (.mdp), `
            + `${detected.structures.length} structure${detected.structures.length === 1 ? '' : 's'} (.gro) and `
            + `${detected.topologies.length} topolog${detected.topologies.length === 1 ? 'y' : 'ies'} (.top). It is copied into the project.`
          : 'No .mdp file here: open the folder that holds the GROMACS inputs (in a CHARMM-GUI archive, its gromacs/ folder).'));
    browser.querySelector('.fs-path .btn').disabled = atRoots;
    showDetected();
  }

  submit.addEventListener('click', async () => {
    error.hidden = true;
    submit.disabled = true;
    const resources = { num_gpus: Number(gpus.value), num_cpus: Number(cpus.value) };
    if (time.value.trim() && !timeField.hidden) resources.time = time.value.trim();
    const body = {
      title: title.value.trim(), input_dir: folder.path, structure: structure.value, topology: topology.value,
      index: index.value.trim(), steps: [...stepList.querySelectorAll('input:checked')].map((input) => input.value),
      maxwarn: Number(maxwarn.value), lane: lane.value, resources, queue: queueNow.checked,
    };
    try {
      if (!body.steps.length) throw new Error('Keep at least one step');
      if (production && body.steps.includes(production.mdp)) {
        const wanted = Number(length.value);
        if (!(wanted > 0)) throw new Error(`Give the length of ${production.name} in nanoseconds`);
        const nsteps = Math.round((wanted * 1000) / production.dt_ps);
        if (nsteps !== production.nsteps) body.nsteps = { [production.name]: nsteps };
      }
      const sim = await api(`/api/projects/${project.uid}/simulations`, { method: 'POST', body });
      modal.close();
      toast(`${sim.uid} created${body.queue ? ' and queued' : ''}`, 'ok');
      location.hash = `#/projects/${project.uid}/${sim.uid}`;
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
      error.scrollIntoView({ block: 'nearest' });
      submit.disabled = false;
    }
  });

  form.append(
    h('div', { class: 'section' }, h('h4', {}, 'Simulation'),
      field('Title', title, 'ns-title'),
      h('div', { class: 'fields' },
        field('Starting structure', structure, 'ns-structure'),
        field('Topology', topology, 'ns-topology'),
        field('Index file', index, 'ns-index'),
        field('grompp -maxwarn', maxwarn, 'ns-maxwarn', 'Warnings accepted by grompp.')),
      h('div', { class: 'field' }, h('label', {}, 'Steps, run in this order'), stepList,
        h('div', { class: 'help' }, 'Each step starts from the structure written by the previous one.')),
      lengthField),
    h('div', { class: 'section' }, h('h4', {}, 'Where it runs'),
      h('div', { class: 'fields' },
        field('Lane', lane, 'ns-lane'), field('GPUs', gpus, 'ns-gpus'), field('CPU threads', cpus, 'ns-cpus'), timeField),
      h('div', { class: 'field check' }, queueNow, h('label', { for: 'ns-queue' }, 'Queue it now'))));
  modal.body.append(error, browser, form);
  modal.foot.append(button('Cancel', { onclick: modal.close }), submit);
  laneChanged();
  showDetected();
  open('');
}
