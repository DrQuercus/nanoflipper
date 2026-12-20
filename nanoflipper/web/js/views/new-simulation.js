// "New simulation": choose a folder of GROMACS inputs on the shared storage, check what was detected, queue.
import { api } from '../api.js';
import { h, setChildren, button, icon, openModal, fmtSize, fmtSimTime, toast } from '../dom.js';

export function newSimulationDialog(ctx, project, startPath = '') {
  const lanes = ctx.info.lanes;
  const modal = openModal(`New simulation in ${project.uid}`, { wide: true });
  const error = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const browser = h('div', {});
  const form = h('div', {});
  const submit = button('Create and queue', { kind: 'primary', iconName: 'play' });
  let folder = null;      // what /api/fs answered for the folder shown
  const picker = h('input', { type: 'file', hidden: true, accept: '.tgz,.gz,.zip,.tar,.bz2,.tbz2,.xz,.txz',
    onchange: () => { if (picker.files[0]) upload(picker.files[0]); picker.value = ''; } });
  const meter = h('progress', { max: '1', value: '0', hidden: true, style: 'flex: 1; min-width: 120px' });
  const uploadNote = h('span', { class: 'muted small' }, 'A CHARMM-GUI archive (.tgz) or a .zip of GROMACS inputs; it can also be dropped here.');
  const uploadButton = button('Upload an archive…', { iconName: 'up', onclick: () => picker.click() });
  const uploader = h('div', { class: 'row wrap', style: 'margin-bottom: 12px' }, uploadButton, picker, meter, uploadNote);

  /** Sends an archive to the server, which unpacks it in the project, then opens the folder of its inputs. */
  function upload(file) {
    error.hidden = true;
    uploadButton.disabled = true;
    meter.hidden = false;
    meter.value = 0;
    uploadNote.textContent = `Uploading ${file.name}…`;
    const request = new XMLHttpRequest();
    request.open('POST', `/api/projects/${project.uid}/uploads?name=${encodeURIComponent(file.name)}`);
    request.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      meter.value = event.loaded / event.total;
      if (event.loaded === event.total) uploadNote.textContent = `Unpacking ${file.name}…`;
    };
    const done = (message) => {
      uploadButton.disabled = false;
      meter.hidden = true;
      uploadNote.textContent = message || 'A CHARMM-GUI archive (.tgz) or a .zip of GROMACS inputs; it can also be dropped here.';
    };
    request.onerror = () => { done(); error.textContent = 'The upload did not reach the server'; error.hidden = false; };
    request.onload = async () => {
      if (request.status === 401) { location.href = `/login?next=${encodeURIComponent(location.pathname + location.hash)}`; return; }
      let answer = null;
      try { answer = JSON.parse(request.responseText); } catch (failure) { /* handled below */ }
      if (request.status !== 200 || !answer) {
        done();
        error.textContent = (answer && typeof answer.detail === 'string' && answer.detail) || `The upload failed (${request.status})`;
        error.hidden = false;
        return;
      }
      done(`${file.name}: ${answer.files} files unpacked in the project.`);
      titleTouched = false;
      await open(answer.inputs.length ? answer.inputs[0].path : answer.folder);
    };
    request.send(file);
  }
  let titleTouched = false;

  const title = h('input', { id: 'ns-title', type: 'text', autocomplete: 'off', oninput: () => { titleTouched = true; } });
  const structure = h('select', { id: 'ns-structure' });
  const topology = h('select', { id: 'ns-topology' });
  const index = h('input', { id: 'ns-index', type: 'text', autocomplete: 'off', spellcheck: 'false', placeholder: 'none' });
  const maxwarn = h('input', { id: 'ns-maxwarn', type: 'number', min: '0', max: '20', value: '0' });
  const lane = h('select', { id: 'ns-lane', onchange: laneChanged },
    lanes.length > 1 ? h('option', { value: 'auto' }, 'Automatic: where there is room') : null,
    lanes.map((l) => h('option', { value: l.name }, `${l.name}${l.machine ? ` (${l.machine})` : ''}`)));
  lane.value = lanes[0].name;
  const gpus = h('input', { id: 'ns-gpus', type: 'number', min: '0', max: '16', oninput: () => settingsSoon() });
  const gpusHelp = h('div', { class: 'help' });
  const cpus = h('input', { id: 'ns-cpus', type: 'number', min: '1', max: '1024', oninput: () => settingsSoon() });
  // how mdrun uses the machine: the settings the server offers for the lane and the resources asked, each described
  const mdrun = h('select', { id: 'ns-mdrun', onchange: () => describeSetting() }, h('option', { value: '' }, 'As the lane is set'));
  const mdrunHelp = h('div', { class: 'help' });
  let offered = [];
  let settingsTimer = 0;
  function describeSetting() {
    const chosen = offered.find((one) => one.name === mdrun.value);
    mdrunHelp.textContent = chosen ? `${chosen.help}${chosen.name ? ` (mdrun ${chosen.flags} -ntomp ${chosen.threads})` : ''}`
      : 'What runs on the GPU and how the CPU threads are shared. Benchmark, on the page of a simulation, measures which setting is fastest for it.';
  }
  async function loadSettings() {
    const params = new URLSearchParams();
    if (lane.value !== 'auto') params.set('lane', lane.value);
    if (gpus.value !== '') params.set('num_gpus', gpus.value);
    if (cpus.value.trim()) params.set('num_cpus', cpus.value.trim());
    const kept = mdrun.value;
    try { offered = await api(`/api/mdrun-settings?${params}`); } catch (failure) { offered = []; }
    setChildren(mdrun, offered.length ? offered.map((one) => h('option', { value: one.name }, one.title)) : h('option', { value: '' }, 'As the lane is set'));
    mdrun.value = offered.some((one) => one.name === kept) ? kept : '';
    describeSetting();
  }
  const settingsSoon = () => { clearTimeout(settingsTimer); settingsTimer = setTimeout(loadSettings, 400); };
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
    const auto = lane.value === 'auto';
    const chosen = lanes.find((l) => l.name === lane.value) || lanes[0];
    const slurm = auto ? lanes.some((l) => l.type === 'slurm') : chosen.type === 'slurm';
    // a lane on the server that does not hand out its GPUs: the number asked here changes nothing for GROMACS
    gpusHelp.textContent = !auto && !slurm && !chosen.gpus.length
      ? 'This lane does not hand out GPUs: GROMACS uses the cards it finds on the machine, whatever is asked here (the administrator sets gpus in the lane).'
      : 'One GPU is what a simulation uses best: a second one rarely speeds up a single run. 0: on the CPU alone.';
    gpus.value = auto || slurm || chosen.gpus.length ? 1 : 0;
    cpus.value = auto ? '' : chosen.cpus;
    cpus.placeholder = auto ? 'of the lane' : '';
    time.value = '';
    time.placeholder = auto ? 'of the lane' : chosen.time_limit;
    timeField.hidden = !slurm;
    settingsSoon();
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
    maxwarn.value = String(detected.maxwarn || 0);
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
          ? `${detected.source ? `${detected.source} inputs: ` : 'This folder holds '}${detected.steps.length} step${detected.steps.length === 1 ? '' : 's'} (.mdp), `
            + `${detected.structures.length} structure${detected.structures.length === 1 ? '' : 's'} and `
            + `${detected.topologies.length} topolog${detected.topologies.length === 1 ? 'y' : 'ies'} (.top). The folder is copied into the simulation.`
            + (detected.maxwarn ? ` Its README lets grompp accept ${detected.maxwarn} warning${detected.maxwarn === 1 ? '' : 's'}: the same is set below.` : '')
          : 'No .mdp file here: open the folder that holds the GROMACS inputs (in a CHARMM-GUI archive, its gromacs/ folder).',
        (folder.inputs || []).length ? h('div', { style: 'margin-top: 6px' }, 'Inputs found below: ',
          folder.inputs.map((found) => h('button', { class: 'link-btn', type: 'button', style: 'margin-right: 12px', onclick: () => open(found.path) },
            `${found.path.slice(folder.path.length + 1)} (${found.steps} step${found.steps === 1 ? '' : 's'})`))) : null));
    browser.querySelector('.fs-path .btn').disabled = atRoots;
    showDetected();
  }

  submit.addEventListener('click', async () => {
    error.hidden = true;
    submit.disabled = true;
    const resources = { num_gpus: Number(gpus.value) };
    if (cpus.value.trim()) resources.num_cpus = Number(cpus.value);
    if (time.value.trim() && !timeField.hidden) resources.time = time.value.trim();
    const body = {
      title: title.value.trim(), input_dir: folder.path, structure: structure.value, topology: topology.value,
      index: index.value.trim(), steps: [...stepList.querySelectorAll('input:checked')].map((input) => input.value),
      maxwarn: Number(maxwarn.value), lane: lane.value, resources, queue: queueNow.checked,
    };
    if (mdrun.value) body.mdrun = mdrun.value;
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
        field('Lane', lane, 'ns-lane', 'The machine or the queue the simulation runs on.'),
        h('div', { class: 'field' }, h('label', { for: 'ns-gpus' }, 'GPUs'), gpus, gpusHelp),
        field('CPU threads', cpus, 'ns-cpus', 'With a GPU a few threads usually suffice; without one, more threads run faster. Benchmark measures it.'),
        timeField),
      h('div', { class: 'field' }, h('label', { for: 'ns-mdrun' }, 'How mdrun uses the machine'), mdrun, mdrunHelp),
      h('div', { class: 'field check' }, queueNow, h('label', { for: 'ns-queue' }, 'Queue it now'))));
  modal.body.append(error, uploader, browser, form);
  modal.body.addEventListener('dragover', (event) => { event.preventDefault(); });
  modal.body.addEventListener('drop', (event) => {
    event.preventDefault();
    const file = event.dataTransfer && event.dataTransfer.files[0];
    if (file && !uploadButton.disabled) upload(file);
  });
  modal.foot.append(button('Cancel', { onclick: modal.close }), submit);
  laneChanged();
  showDetected();
  open(startPath);
}
