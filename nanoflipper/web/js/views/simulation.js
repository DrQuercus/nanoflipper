// A simulation: its steps and progress, where it runs, its curves, its log, its files and its 3D view.
import { api, simPath, fileUrl, viewerUrl } from '../api.js';
import { h, setChildren, button, icon, chip, fmtDate, fmtDuration, fmtSize, fmtSimTime, runDuration, confirmDialog, formDialog, openModal, act, toast,
  STATUS_LABELS } from '../dom.js';
import { lineChart, fmtNumber, SERIES } from '../plots.js';
import { simulationActions } from './project.js';
import { newSimulationDialog } from './new-simulation.js';

const ACTIVE = ['queued', 'launched', 'running'];
const STRUCTURES = /(\.(gro|pdb)|\.film\.xtc|\.live\.xtc|^results\/film\.xtc)$/i;   // what the 3D view opens: structures and films
const STEP_STATES = { pending: 'waiting', running: 'running', completed: 'done', incomplete: 'interrupted', failed: 'failed' };
// The curves shown first, when the step wrote them. The three sides of the box share one chart (same unit).
const CHARTS = [
  { title: 'Temperature', terms: ['Temperature'] },
  { title: 'Pressure', terms: ['Pressure'] },
  { title: 'Potential energy', terms: ['Potential'] },
  { title: 'Density', terms: ['Density'] },
  { title: 'Box', terms: ['Box-X', 'Box-Y', 'Box-Z'] },
];
const CURVES_EVERY = 4;   // refreshes of the page between two readings of the energies
// The numbers compared between replicas, as the columns of their table.
const COMPARED = { rmsd: 'RMSD', rmsd_ligands: 'RMSD of ligands', gyration: 'Rg', thickness: 'Thickness', area: 'Area per lipid' };

function describeStep(step) {
  if (['build', 'analysis', 'benchmark'].includes(step.kind)) return step.title || 'Stage';
  if (step.kind === 'minimization') return `Energy minimization (${step.integrator}), up to ${step.nsteps.toLocaleString('en-GB')} steps`;
  const length = step.time_ps ? `${fmtSimTime(step.time_ps)} ` : '';
  return `${length}molecular dynamics (${step.nsteps.toLocaleString('en-GB')} steps of ${Number((step.dt_ps * 1000).toPrecision(3))} fs)`;
}

export function fmtSpeed(nsPerDay) {
  return nsPerDay >= 100 ? `${Math.round(nsPerDay)} ns/day` : `${Number(nsPerDay.toPrecision(3))} ns/day`;
}

const BUILDER_TITLES = { all_atom_scene: 'All-atom scene', protein_in_water: 'Protein in water', martini_membrane: 'Martini 3 membrane' };

/** The recipe of a build, in a line. */
function recipeText(recipe) {
  const parts = [];
  for (const [key, value] of Object.entries(recipe)) {
    if (key === 'scene' || (recipe.membrane === false && key.startsWith('lipids_'))) continue;
    const label = key.replace(/_/g, ' ');
    if (key === 'objects') {
      parts.push(`objects: ${value.length ? value.map((object) => `${object.name} at (${object.position.map((v) => Number(v.toFixed(2))).join(', ')}) nm`).join(', ') : 'none'}`);
    } else if (Array.isArray(value)) parts.push(`${label}: ${value.map((lipid) => `${lipid.name} ${lipid.ratio}`).join(' + ')}`);
    else if (value && typeof value === 'object') {
      // the net charges of the small molecules, by name
      const entries = Object.entries(value);
      if (entries.length) parts.push(`${label}: ${entries.map(([name, charge]) => `${name} ${typeof charge === 'number' && charge > 0 ? '+' : ''}${charge}`).join(', ')}`);
    } else if ((key === 'box_x' || key === 'box_y') && value === 0) continue;
    else if (key === 'membrane_preset' && !value) continue;
    else parts.push(`${label}: ${value === true ? 'yes' : value === false ? 'no' : value}`);
  }
  return parts.join(' · ');
}

function moleculeText(spec) {
  const molecule = spec.molecule;
  if (!molecule) return '';
  if (!molecule.structures) return `${molecule.residues} residues, ${molecule.atoms} atoms`;
  const names = Object.keys(molecule.structures);
  return `${spec.recipe.objects.length} placed (${names.join(', ') || 'none'}): ${molecule.residues} residues, ${molecule.atoms.toLocaleString('en-GB')} atoms without hydrogens, `
    + `charge ${molecule.charge > 0 ? '+' : ''}${molecule.charge}; box of about ${molecule.box_nm.join(' × ')} nm once equilibrated`;
}

export async function mount(ctx, puid, suid) {
  const path = simPath(puid, suid);
  const project = await api(`/api/projects/${puid}`);
  const head = h('div', { class: 'page-head' });
  const alert = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const warnings = h('div', { class: 'alert warn', hidden: true });     // what the job says a person should know, without stopping
  const steps = h('ol', { class: 'steps' });
  const stepsTitle = h('h4', {}, 'Steps');
  const facts = h('dl', { class: 'kv' });
  const log = h('pre', { class: 'log', tabindex: '0', 'aria-label': 'Job log' });
  const logNote = h('span', { class: 'muted small' });
  const follow = h('input', { type: 'checkbox', id: 'log-follow', checked: true });
  const files = h('div', {});
  const curveStep = h('select', { id: 'curve-step', onchange: () => { curves.step = curveStep.value; curves.key = ''; refreshCurves(true); } });
  const curveMore = h('select', { id: 'curve-more', onchange: () => {
    if (curveMore.value) curves.extra.push(curveMore.value);
    curves.key = '';
    refreshCurves(true);
  } });
  const curveNote = h('span', { class: 'muted small' });
  const plots = h('div', { class: 'plots' });
  const tabs = { curves: h('div', {}), results: h('div', { hidden: true }), family: h('div', { hidden: true }), log: h('div', { hidden: true }),
    files: h('div', { hidden: true }), view: h('div', { hidden: true }) };
  const resultsBox = h('div', {});
  const familyBox = h('div', {});
  let shownResults = '';
  let shownFamily = '';
  const tabButtons = {};
  const curves = { step: '', extra: [], key: '', ticks: 0 };
  let sim = null;
  let last = { sim: '', log: -1, files: '' };
  let tab = 'curves';

  function showTab(name) {
    tab = name;
    for (const [key, panel] of Object.entries(tabs)) {
      panel.hidden = key !== name;
      tabButtons[key].classList.toggle('on', key === name);
      tabButtons[key].setAttribute('aria-selected', String(key === name));
    }
    if (name === 'view' && sim.kind === 'analysis') {
      // the film the analysis made of the trajectory, once it is there
      const ready = sim.steps.some((step) => step.name === 'film' && step.state === 'completed');
      if (ready && !tabs.view.querySelector('iframe')) {
        const address = `${viewerUrl(puid, suid, '')}&mode=film`;
        setChildren(tabs.view, h('iframe', { class: 'viewer-frame', src: `${address}&embed=1`, title: 'Film of the trajectory', allow: 'fullscreen' }),
          h('div', { class: 'muted small', style: 'margin-top: 6px' }, 'The trajectory without its water, molecules made whole. ',
            h('a', { href: address, target: '_blank', rel: 'noopener' }, 'Open in its own tab')));
      } else if (!ready) setChildren(tabs.view, h('div', { class: 'empty' }, 'The film comes with the last stage of the analysis.'));
    } else if (name === 'view' && !tabs.view.firstChild) {
      // a running simulation opens on its live film; the others on their latest structure, with the films of
      // their steps a click away
      const live = ['running', 'launched'].includes(sim.status);
      const address = `${viewerUrl(puid, suid, '')}${live ? '&mode=live' : ''}`;
      tabs.view.append(
        h('iframe', { class: 'viewer-frame', src: `${address}&embed=1`, title: '3D view of the simulation', allow: 'fullscreen' }),
        h('div', { class: 'muted small', style: 'margin-top: 6px' },
          'Structure: the latest the simulation wrote (while a step runs, its last checkpoint). Film: each step, once done. ',
          'Live: the step that runs, a frame per checkpoint. ',
          h('a', { href: address, target: '_blank', rel: 'noopener' }, 'Open in its own tab')));
    }
    refreshTab(true).catch(() => {});
  }

  async function remove() {
    if (!await confirmDialog(`Remove ${sim.uid}?`,
      `The simulation leaves nanoflipper. Nothing is deleted on the disk: its folder stays at\n${sim.folder}`,
      { okLabel: 'Remove the simulation', danger: true })) return;
    if (await act(() => api(path, { method: 'DELETE' }), `${sim.uid} removed`)) location.hash = `#/projects/${puid}`;
  }

  function progressLine() {
    if (!ACTIVE.includes(sim.status) && sim.status !== 'completed') return null;
    const now = sim.current || {};
    const parts = [h('b', {}, `${Math.floor(sim.progress * 100)} %`)];
    if (now.step) parts.push(` · ${now.step} at ${Math.floor((now.fraction || 0) * 100)} %`);
    if (now.ns_per_day) parts.push(` · ${fmtSpeed(now.ns_per_day)}`);
    if (now.eta_seconds !== undefined && now.eta_seconds !== null) parts.push(` · about ${fmtDuration(now.eta_seconds)} left`);
    return h('div', { class: 'run-progress' },
      h('div', { class: `progress${sim.status === 'completed' ? ' done' : ''}`, role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100,
        'aria-valuenow': Math.floor(sim.progress * 100), 'aria-label': 'Progress of the simulation' },
      h('i', { style: `width: ${sim.progress * 100}%` })),
      h('span', {}, parts));
  }

  function render() {
    ctx.setCrumbs([{ label: 'Projects', href: '#/projects' }, { label: `${project.uid} ${project.title}`, href: `#/projects/${puid}` },
      { label: `${sim.uid} ${sim.title}` }]);
    setChildren(head,
      h('div', { class: 'title' },
        h('h2', {}, h('span', { class: 'uid' }, sim.uid), sim.title, chip(sim.status)),
        h('div', { class: 'sub' }, sim.message || ''),
        progressLine()),
      h('div', { class: 'actions' },
        sim.built ? button('New simulation from this system', { iconName: 'play', kind: 'primary',
          title: 'Create a simulation from the inputs this build made', onclick: () => newSimulationDialog(ctx, project, sim.built.folder) }) : null,
        sim.kind === 'simulation' && sim.steps.some((step) => step.kind === 'md' && step.state !== 'pending') ? button('Analyse', { iconName: 'pulse',
          title: 'Run the analyses of the trajectory as a job: RMSD, fluctuations, density across the bilayer, area per lipid, and a film', onclick: analyse }) : null,
        sim.kind === 'simulation' && sim.steps.some((step) => step.kind === 'md' && step.state !== 'pending') ? button('Benchmark', { iconName: 'pulse',
          title: 'Measure how fast this simulation can run on its lane: a few minutes of short runs under several settings of mdrun', onclick: benchmark }) : null,
        sim.kind === 'simulation' ? button('Replicas', { iconName: 'plus',
          title: 'Repeat this simulation: new simulations from the same inputs, each drawing its own starting velocities', onclick: replicate }) : null,
        sim.kind === 'build' && sim.spec.builder === 'all_atom_scene' ? h('a', { class: 'btn', href: `#/projects/${puid}/scene/${sim.uid}`,
          title: 'Open this scene in the 3D editor, to change it and build again' }, icon('cube'), 'Edit a copy of the scene') : null,
        simulationActions(sim, refresh, { small: false }),
        ACTIVE.includes(sim.status) ? null : button('Remove', { iconName: 'trash', kind: 'danger', onclick: remove })));
    alert.hidden = !sim.error;
    alert.textContent = sim.error || '';
    warnings.hidden = !(sim.warnings || []).length;
    warnings.textContent = (sim.warnings || []).join('\n');
    const now = sim.current || {};
    setChildren(steps, (sim.steps || []).map((step) => {
      const took = step.started_at && step.ended_at ? fmtDuration(step.ended_at - step.started_at)
        : step.state === 'running' && step.started_at ? fmtDuration(Date.now() / 1000 - step.started_at) : '';
      const running = step.state === 'running' && now.step === step.name;
      const detail = [took, step.ns_per_day ? fmtSpeed(step.ns_per_day) : '', running ? `${Math.floor((now.fraction || 0) * 100)} %` : '']
        .filter(Boolean).join(' · ');
      return h('li', { class: step.state },
        h('span', { class: 'dot', 'aria-hidden': 'true' }),
        h('span', { class: 'name' }, step.name),
        h('span', { class: 'state' }, STEP_STATES[step.state] || step.state, detail ? h('div', { class: 'muted' }, detail) : null),
        h('span', { class: 'what' }, describeStep(step)));
    }));
    const r = sim.resources || {};
    const isBuild = sim.kind === 'build';
    tabButtons.curves.hidden = sim.kind !== 'simulation';
    tabButtons.results.hidden = !['analysis', 'benchmark'].includes(sim.kind);
    tabButtons.view.hidden = sim.kind === 'benchmark';
    tabButtons.family.hidden = !(sim.kind === 'simulation' && (sim.replicas || []).length);
    const rows = [
      ['Lane', sim.lane],
      ['Runs on', sim.host || ''],
      ['Slurm job', sim.cluster_job_id || ''],
      ['Resources', [`${r.num_cpus} CPU threads`, `${r.num_gpus} GPU${r.num_gpus === 1 ? '' : 's'}`, r.time ? `limit ${r.time}` : '',
        (sim.gpus || []).length ? `GPU ${sim.gpus.join(', ')}` : ''].filter(Boolean).join(' · ')],
      ...(sim.kind === 'analysis' ? [
        ['Analysis of', h('span', {}, h('a', { href: `#/projects/${puid}/${sim.parent}` }, sim.parent), `, step ${sim.spec.step}`)],
      ] : sim.kind === 'benchmark' ? [
        ['Benchmark of', h('span', {}, h('a', { href: `#/projects/${puid}/${sim.parent}` }, sim.parent), `, step ${sim.spec.step}, ${sim.spec.seconds} s for each setting`)],
      ] : isBuild ? [
        ['Builder', BUILDER_TITLES[sim.spec.builder] || sim.spec.builder.replace(/_/g, ' ')],
        ['Built', sim.built ? `${sim.built.particles.toLocaleString('en-GB')} particles in ` + (sim.built.shape === 'triclinic'
          ? `a box that is not rectangular, ${sim.built.image_nm} nm between periodic images` : `a box of ${sim.built.box_nm.join(' × ')} nm`) : ''],
        ['Recipe', recipeText(sim.spec.recipe)],
        ['Molecule', moleculeText(sim.spec)],
      ] : [
        ['Inputs', [sim.spec.structure, sim.spec.topology, sim.spec.index].filter(Boolean).join(', ')],
        ['Imported from', sim.spec.imported_from],
        ['Analyses', (sim.analyses || []).length ? h('span', {}, sim.analyses.flatMap((one, index) => [index ? ' · ' : '',
          h('a', { href: `#/projects/${puid}/${one.uid}` }, one.uid), ` ${one.step} (${one.status})`])) : ''],
        ['Benchmarks', (sim.benchmarks || []).length ? h('span', {}, sim.benchmarks.flatMap((one, index) => [index ? ' · ' : '',
          h('a', { href: `#/projects/${puid}/${one.uid}` }, one.uid), ` ${one.step} on ${one.lane} (${one.status})`])) : ''],
        ['mdrun settings', sim.tuning ? h('span', {}, h('span', { class: 'mono' }, `${sim.tuning.flags} -ntomp ${sim.tuning.threads}`),
          sim.tuning.chosen ? ' · chosen by hand, not measured: Benchmark tells whether another is faster'
            : [` · ${fmtNumber(sim.tuning.ns_per_day)} ns/day in the benchmark `, h('a', { href: `#/projects/${puid}/${sim.tuning.benchmark}` }, sim.tuning.benchmark)]) : ''],
        [sim.replica_of ? 'Replica of' : 'Replicas', (sim.replicas || []).length ? h('span', {}, sim.replicas.flatMap((one, index) => [index ? ' · ' : '',
          h('a', { href: `#/projects/${puid}/${one.uid}`, title: one.title }, one.uid),
          one.uid === sim.replica_of ? ' (the first run' : ' (', `${one.uid === sim.replica_of ? ', ' : ''}${STATUS_LABELS[one.status] || one.status})`])) : ''],
      ]),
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
    log.textContent = data.text || 'Nothing written yet: the log starts with the job.';
    logNote.textContent = data.truncated ? `End of the log (${fmtSize(data.size)} in all): the whole file is job.log in the files.` : '';
    if (follow.checked) log.scrollTop = log.scrollHeight;
  }

  async function refreshFiles() {
    const list = await api(`${path}/files`);
    const key = JSON.stringify(list);
    if (key === last.files) return;
    last.files = key;
    const heavy = /\.(xtc|trr|cpt|tng)$/i;
    const total = list.reduce((sum, file) => sum + file.size, 0);
    const light = list.filter((file) => !heavy.test(file.path)).reduce((sum, file) => sum + file.size, 0);
    setChildren(files, list.length
      ? [h('div', { class: 'toolbar' },
        h('a', { class: 'btn', href: `${path}/archive`, title: 'Structures, topology, parameters, logs and energies as one zip file' },
          icon('download'), `Download the results (${fmtSize(light)})`),
        total > light ? h('a', { class: 'btn', href: `${path}/archive?trajectories=true`, title: 'Everything, trajectories and checkpoints included' },
          icon('download'), `With the trajectories (${fmtSize(total)})`) : null),
      h('div', { class: 'table-scroll tall' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, h('th', {}, 'File'), h('th', { class: 'num' }, 'Size'), h('th', {}, 'Modified'), h('th', {}, ''))),
        h('tbody', {}, list.map((file) => h('tr', {},
          h('td', { class: 'mono' }, h('a', { href: fileUrl(puid, suid, file.path), target: '_blank', rel: 'noopener' }, file.path)),
          h('td', { class: 'num nowrap' }, fmtSize(file.size)),
          h('td', { class: 'nowrap' }, fmtDate(file.modified_at)),
          h('td', { class: 'actions' },
            STRUCTURES.test(file.path) ? h('a', { class: 'btn small', href: viewerUrl(puid, suid, file.path), target: '_blank', rel: 'noopener' }, icon('cube'), '3D') : null,
            h('a', { class: 'btn small', href: fileUrl(puid, suid, file.path, true), title: `Download ${file.path}`, 'aria-label': `Download ${file.path}` }, icon('download'))))))))]
      : h('div', { class: 'empty' }, 'No file in the run folder.'));
  }

  /** The step whose curves are shown when none was chosen: the running one, else the last one that started. */
  function defaultStep() {
    const all = sim.steps || [];
    const running = all.find((step) => step.state === 'running');
    const started = all.filter((step) => step.state !== 'pending');
    return (running || started[started.length - 1] || all[0] || {}).name || '';
  }

  async function refreshCurves(now = false) {
    curves.ticks += 1;
    if (!now && curves.ticks % CURVES_EVERY !== 0) return;
    if ([...plots.children].some((chart) => chart.isBusy && chart.isBusy())) return;  // someone is reading a value
    const step = curves.step || defaultStep();
    if (!step) return;
    const wanted = [...CHARTS.flatMap((chart) => chart.terms), ...curves.extra];
    const data = await api(`${path}/energies?step=${encodeURIComponent(step)}&terms=${encodeURIComponent(wanted.join(','))}`);
    const key = JSON.stringify([step, data.frames, data.block, curves.extra, (sim.steps || []).map((s) => s.state)]);
    if (key === curves.key) return;
    curves.key = key;
    setChildren(curveStep, h('option', { value: '' }, 'Latest step'), (sim.steps || []).map((one) =>
      h('option', { value: one.name, selected: one.name === curves.step }, `${one.name} (${STEP_STATES[one.state] || one.state})`)));
    curveStep.value = curves.step;
    const shown = new Set(wanted);
    setChildren(curveMore, h('option', { value: '' }, 'Add a curve…'),
      data.available.filter((term) => !shown.has(term.name)).map((term) => h('option', { value: term.name }, term.name)));
    curveMore.disabled = !data.available.length;
    const byName = Object.fromEntries(data.terms.map((term) => [term.name, term]));
    const charts = [...CHARTS, ...curves.extra.map((name) => ({ title: name, terms: [name] }))]
      .map((chart) => ({ ...chart, series: chart.terms.map((name) => byName[name]).filter(Boolean) }))
      .filter((chart) => chart.series.length && data.times.length);
    curveNote.textContent = !data.frames ? ''
      : `${step} · ${data.frames.toLocaleString('en-GB')} frames${data.block > 1 ? `, shown as averages over ${data.block} frames` : ''}`;
    setChildren(plots, charts.length
      ? charts.map((chart) => lineChart({ title: chart.title, unit: chart.series[0].unit, times: data.times,
        series: chart.series.map((term) => ({ ...term, name: chart.series.length > 1 ? term.name.replace('Box-', '') : term.name })) }))
      : h('div', { class: 'empty' }, data.error ? `The energy file of ${step} cannot be read: ${data.error}`
        : `No energy written yet for ${step}: the curves appear when GROMACS writes its first values.`));
  }

  /** What a benchmark measured: each setting with its speed, the best one, and the way to keep it. */
  async function refreshBenchmark() {
    const data = await api(`${path}/benchmark`);
    const key = JSON.stringify(data);
    if (key === shownResults) return;
    shownResults = key;
    const top = Math.max(1, ...data.variants.map((one) => one.ns_per_day || 0));
    const round = (value) => fmtNumber(Number(value.toPrecision(3)));      // a timed run tells no more than three digits
    const named = (name) => data.variants.find((one) => one.name === name);
    const use = (one) => formDialog(`Use “${one.title}” for ${data.parent}`, {
      submitLabel: 'Use this setting',
      fields: [{ name: 'family', label: `Also for the replicas of ${data.parent} on ${data.lane}`, type: 'checkbox', value: true,
        help: `${data.parent} will run mdrun with ${one.flags} -ntomp ${one.threads} from its next job on. A job that is running keeps the setting it started with.` }],
      onSubmit: async (values) => {
        const done = await api(`${path}/apply`, { method: 'POST', body: { variant: one.name, family: values.family } });
        toast(`${done.applied_to.join(', ')}: ${one.name === 'current' ? 'the settings of the lane again' : 'setting kept'}`);
        shownResults = '';
        await refreshBenchmark();
      },
    });
    const speed = (one) => {
      if (one.ns_per_day) {
        return [h('b', {}, round(one.ns_per_day)), one.copies > 1 ? h('span', { class: 'muted' }, ` in total (${one.each.map((v) => round(v)).join(' + ')})`) : null];
      }
      if (one.state === 'failed') return h('span', { class: 'muted', title: one.reason }, 'did not run');
      return h('span', { class: 'muted' }, one.state === 'running' ? 'running…' : one.state === 'completed' ? '' : 'waiting');
    };
    const action = (one) => {
      if (one.copies > 1 || (!one.ns_per_day && one.name !== 'current')) return null;
      if (data.applied === one.name || (!data.applied && one.name === 'current')) return h('span', { class: 'chip completed' }, 'in use');
      return button(one.name === 'current' ? 'Back to this' : 'Use', { small: true, onclick: () => use(one),
        title: `Run ${data.parent} with this setting from its next job on` });
    };
    const table = h('div', { class: 'box table-scroll' }, h('table', { class: 'data' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Setting'), h('th', { class: 'num' }, 'ns/day'), h('th', { class: 'num' }, 'Against now'), h('th', {}, ''), h('th', {}, ''))),
      h('tbody', {}, data.variants.map((one) => h('tr', {},
        h('td', {}, h('div', {}, one.name === data.best ? h('b', {}, one.title) : one.title, one.copies > 1 ? '' : ''),
          // what mdrun really ran with (one rank added to a thread-MPI GROMACS…), else the setting as asked
          h('div', { class: 'muted small mono' }, `${one.ran || `mdrun ${one.flags} -ntomp ${one.threads}`}${one.copies > 1 ? `  × ${one.copies}` : ''}`),
          one.state === 'failed' && one.reason ? h('div', { class: 'small', style: 'color: var(--st-failed); max-width: 560px' }, one.reason) : null),
        h('td', { class: 'num' }, speed(one)),
        h('td', { class: 'num' }, one.relative && one.name !== 'current' ? `× ${round(one.relative)}` : ''),
        h('td', { style: 'width: 28%' }, one.ns_per_day ? h('div', { class: 'progress speed', role: 'img',
          'aria-label': `${round(one.ns_per_day)} ns/day` }, h('i', { style: `width: ${(100 * one.ns_per_day) / top}%` })) : null),
        h('td', { class: 'actions' }, action(one)))))));
    const facts = [];
    const best = data.best ? named(data.best) : null;
    if (best) {
      facts.push(`Fastest for one simulation: ${best.title.toLowerCase()}, ${round(best.ns_per_day)} ns/day`
        + (best.relative && best.name !== 'current' ? ` (× ${round(best.relative)} of what it runs with now)` : best.name === 'current' ? ', which is what it runs with now' : ''));
    }
    const together = data.best_together && data.best_together !== data.best ? named(data.best_together) : null;
    if (together) {
      facts.push(`Most in total: ${together.title.toLowerCase()}, ${round(together.ns_per_day)} ns/day together`
        + `${together.relative ? ` (× ${round(together.relative)})` : ''}. Simulations run side by side, as replicas, would yield more than one after the other: `
        + 'sharing is a setting of the lane, for its administrator');
    }
    const r = data.resources || {};
    setChildren(resultsBox,
      h('div', { class: 'muted small', style: 'margin-bottom: 10px' },
        `Each setting ran ${data.step} of ${data.parent} for ${data.seconds} s on ${data.lane}, with ${r.num_cpus} CPU threads and ${r.num_gpus} GPU${r.num_gpus === 1 ? '' : 's'}. `
        + 'The speed is the one GROMACS reports for the second half of the run.'),
      facts.length ? h('div', { class: 'alert info' }, facts.join('. ') + '.') : null,
      table);
  }

  /** The curves an analysis wrote: one chart per quantity, with the numbers that sum each up. */
  async function refreshResults() {
    if (sim.kind === 'benchmark') return refreshBenchmark();
    const data = await api(`${path}/results`);
    const key = JSON.stringify(data);
    if (key === shownResults) return;
    shownResults = key;
    const results = data.results;
    const over = (r) => ({ unit: r.xunit, label: r.xunit === 'ns' ? 'Time' : r.xunit === 'residue' ? 'Residue' : 'Position across the bilayer' });
    const one = (r, name) => lineChart({ title: r.title, unit: r.unit, times: r.x, x: over(r),
      series: [{ name, values: r.y, mean: r.mean, sd: null, last: r.y[r.y.length - 1] }],
      note: r.mean_second_half !== undefined ? `second half of the run: ${fmtNumber(r.mean_second_half)} ${r.unit}` : null });
    const charts = [];
    if (results.rmsd) charts.push(one(results.rmsd, 'RMSD'));
    if (results.rmsd_ligands) charts.push(one(results.rmsd_ligands, 'RMSD'));
    if (results.gyration) charts.push(one(results.gyration, 'Rg'));
    if (results.rmsf) charts.push(one(results.rmsf, 'RMSF'));
    if (results.area) charts.push(one(results.area, 'Area'));
    if (results.density) {
      const r = results.density;
      charts.push(lineChart({ title: r.title, unit: r.unit, times: r.x, x: over(r),
        series: Object.entries(r.series).map(([name, values]) => ({ name, values, mean: values.reduce((sum, v) => sum + v, 0) / values.length, sd: null,
          last: Math.max(...values) })),
        note: r.thickness_nm ? `${fmtNumber(r.thickness_nm)} nm between the two layers of phosphates` : null }));
    }
    const facts = [];
    if (results.density && results.density.thickness_nm) facts.push(`Bilayer: ${fmtNumber(results.density.thickness_nm)} nm between its two layers of phosphates`);
    if (results.area) facts.push(`${fmtNumber(results.area.mean_second_half)} nm² of bilayer per phospholipid (${results.area.lipids_per_leaflet} per leaflet if both hold as many; `
      + 'a protein or sterols in the bilayer share that area)');
    if (results.rmsf) facts.push(`most mobile residue: ${results.rmsf.max_at} (${fmtNumber(results.rmsf.max)} nm)`);
    const missing = data.status === 'completed' && !results.rmsd ? 'No protein was found in this system: no RMSD, fluctuation or radius of gyration. ' : '';
    setChildren(resultsBox,
      facts.length || missing ? h('div', { class: 'alert info' }, `${missing}${facts.join(' · ')}`) : null,
      charts.length ? h('div', { class: 'plots' }, charts)
        : h('div', { class: 'empty' }, data.status === 'failed' ? 'The analysis failed before any result: its log says why.' : 'The curves appear as the stages of the analysis end.'));
  }

  /** The simulation beside its replicas: where each is, what its latest analysis found, and all their curves together. */
  async function refreshFamily() {
    const data = await api(`${path}/family`);
    const key = JSON.stringify(data);
    if (key === shownFamily) return;
    if ([...familyBox.querySelectorAll('figure.plot')].some((figure) => figure.isBusy && figure.isBusy())) return;   // a curve is being read
    shownFamily = key;
    const members = data.members;
    const slot = new Map(members.map((member, index) => [member.uid, index]));      // a replica keeps its colour in every chart
    const drawn = new Set(members.slice(0, SERIES.length).map((member) => member.uid));
    const analysed = members.filter((member) => member.analysis).length;
    const ready = members.filter((member) => member.has_trajectory && !member.analysing);
    const analyseAll = button('Analyse them all', { iconName: 'pulse',
      title: `Run a new analysis of ${data.step} for every replica that has begun it; the comparison reads the latest completed analysis of each`,
      onclick: async () => {
        analyseAll.disabled = true;
        const made = await act(async () => {
          const out = [];
          for (const member of ready) out.push(await api(`${simPath(puid, member.uid)}/analyses`, { method: 'POST', body: { step: data.step } }));
          return out;
        });
        if (made) toast(`${made.map((one) => one.uid).join(', ')} queued: the comparison follows as they end`);
        shownFamily = '';
        await refreshFamily();
      } });
    analyseAll.disabled = !ready.length;
    // a mean between replicas needs two of them analysed: one value alone is that replica, not a mean
    const spread = (n) => (n.n < 2 ? h('span', { class: 'muted' }, 'two analysed replicas needed')
      : n.sem === null ? fmtNumber(n.mean) : `${fmtNumber(n.mean)} ± ${fmtNumber(n.sem)}`);
    const table = h('div', { class: 'box table-scroll' }, h('table', { class: 'data' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Replica'), h('th', {}, 'State'), h('th', { class: 'num' }, 'Progress'), h('th', {}, 'Analysis'),
        data.numbers.map((n) => h('th', { class: 'num', title: n.title }, `${COMPARED[n.key] || n.key} (${n.unit})`)))),
      h('tbody', {}, members.map((member) => h('tr', {},
        h('td', {}, drawn.has(member.uid) ? h('i', { class: 'key', style: `background: ${SERIES[slot.get(member.uid)]}` }) : null,
          member.uid === sim.uid ? h('b', { title: member.title }, member.uid) : h('a', { href: `#/projects/${puid}/${member.uid}`, title: member.title }, member.uid),
          member.uid === data.first ? h('span', { class: 'muted' }, ' first run') : null),
        h('td', {}, chip(member.status)),
        h('td', { class: 'num' }, `${Math.floor(member.progress * 100)} %`),
        h('td', {}, member.analysis ? h('a', { href: `#/projects/${puid}/${member.analysis}` }, member.analysis) : h('span', { class: 'muted' }, 'none'),
          member.analysing ? h('span', { class: 'muted' }, ' · one is running') : null),
        data.numbers.map((n) => h('td', { class: 'num' }, n.values[member.uid] === undefined ? '' : fmtNumber(n.values[member.uid])))))),
      data.numbers.length ? h('tfoot', {}, h('tr', {},
        h('td', { colspan: 4 }, 'Mean between the replicas ', h('span', { class: 'muted', style: 'font-weight: 400' }, '± standard error')),
        data.numbers.map((n) => h('td', { class: 'num', title: n.sd === null ? 'one replica only: no spread'
          : `${n.n} replicas, standard deviation ${fmtNumber(n.sd)} ${n.unit}` }, spread(n))))) : null));
    const average = (values) => {
      const have = values.filter((v) => v !== null);
      return have.length ? Number((have.reduce((sum, v) => sum + v, 0) / have.length).toPrecision(4)) : null;
    };
    const lastOf = (values) => { const last = [...values].reverse().find((v) => v !== null); return last === undefined ? null : Number(last.toPrecision(4)); };
    const charts = Object.values(data.curves).map((curve) => {
      const series = curve.series.filter((one) => drawn.has(one.uid));
      const left = curve.series.length - series.length;
      return lineChart({ title: curve.title, unit: curve.unit, times: curve.x, x: { unit: curve.xunit, label: 'Time' },
        series: series.map((one) => ({ name: one.uid, slot: slot.get(one.uid), values: one.y, mean: average(one.y), sd: null,
          last: lastOf(one.y) })),
        note: left > 0 ? `${series.length} of ${curve.series.length} replicas drawn: the table has them all` : null });
    });
    setChildren(familyBox,
      h('div', { class: 'row', style: 'margin-bottom: 10px' },
        h('span', { class: 'muted small' }, `${members.length} runs of the same system and protocol, each from its own starting velocities. `
          + `Compared on ${data.step}: ${analysed} of them ${analysed === 1 ? 'has' : 'have'} a completed analysis of it.`),
        h('span', { class: 'grow' }), analyseAll),
      table,
      charts.length ? h('div', { class: 'plots', style: 'margin-top: 14px' }, charts)
        : h('div', { class: 'empty', style: 'margin-top: 14px' }, 'No replica has a completed analysis of this step yet: « Analyse them all » runs one for each that has begun it.'));
  }

  function benchmark() {
    formDialog(`Benchmark of ${sim.uid}`, {
      submitLabel: 'Run the benchmark',
      fields: [{ name: 'seconds', label: 'Seconds for each setting', type: 'number', required: true, value: '60', max: '600',
        help: `About eight settings of mdrun are tried on ${sim.lane}, one after the other, with the CPU threads and the GPU of ${sim.uid}: `
          + 'what goes to the GPU, how many threads, and several simulations side by side. It takes a GPU for ten minutes or so.' }],
      onSubmit: async (values) => {
        const seconds = Number(values.seconds);
        if (!Number.isInteger(seconds) || seconds < 10 || seconds > 600) throw new Error('Give a number of seconds from 10 to 600');
        const made = await api(`${path}/benchmarks`, { method: 'POST', body: { seconds } });
        location.hash = `#/projects/${puid}/${made.uid}`;
      },
    });
  }

  function replicate() {
    const lanes = ctx.info.lanes || [];
    formDialog(`Replicas of ${sim.uid}`, {
      submitLabel: 'Create the replicas',
      fields: [
        { name: 'count', label: 'Number of replicas', type: 'number', required: true, value: '2', max: '20',
          help: 'Each replica is a new simulation with the same system and the same steps, in its own folder. They differ by the '
            + 'velocities GROMACS draws at the start: random seeds fixed in the .mdp files are set free in the copies.' },
        { name: 'queue', label: 'Queue them now', type: 'checkbox', value: true,
          help: `They go to the lane of ${sim.uid} (${sim.lane})${lanes.length > 1 ? ', with the same resources' : ''}.` },
      ],
      onSubmit: async (values) => {
        const count = Number(values.count);
        if (!Number.isInteger(count) || count < 1 || count > 20) throw new Error('Give a number of replicas from 1 to 20');
        const made = await api(`${path}/replicas`, { method: 'POST', body: { count, queue: values.queue } });
        const what = `${made.simulations.map((one) => one.uid).join(', ')} created${values.queue ? ' and queued' : ''}`;
        await refresh();
        if ((made.notes || []).length) {
          // what was changed in the copies, or why they are not independent: to be read, not to flash by.
          // Opened once the form has closed, for the focus to stay in it.
          setTimeout(() => {
            const note = openModal(what);
            note.body.append(h('ul', { class: 'notes' }, made.notes.map((line) => h('li', {}, line))));
            note.foot.append(button('OK', { kind: 'primary', onclick: note.close }));
            note.focus();
          }, 0);
        } else toast(what);
      },
    });
  }

  async function analyse() {
    const made = await act(() => api(`${path}/analyses`, { method: 'POST', body: {} }));
    if (made) location.hash = `#/projects/${puid}/${made.uid}`;
  }

  function refreshTab(now = false) {
    if (tab === 'results') return refreshResults();
    if (tab === 'family') return refreshFamily();
    if (tab === 'log') return refreshLog();
    if (tab === 'files') return refreshFiles();
    if (tab === 'curves') return refreshCurves(now);
    return Promise.resolve();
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

  for (const [key, label] of [['curves', 'Curves'], ['results', 'Results'], ['family', 'Replicas'], ['log', 'Log'], ['files', 'Files'], ['view', '3D view']]) {
    tabButtons[key] = h('button', { type: 'button', role: 'tab', onclick: () => showTab(key) }, label);
  }
  tabs.curves.append(h('div', { class: 'filters' },
    h('label', { for: 'curve-step' }, 'Step', curveStep), h('label', { for: 'curve-more' }, 'More', curveMore), curveNote), plots);
  tabs.log.append(h('div', { class: 'row', style: 'margin-bottom: 8px' },
    h('span', { class: 'field check', style: 'margin: 0' }, follow, h('label', { for: 'log-follow' }, 'Follow the end of the log')),
    h('span', { class: 'grow' }), logNote), log);
  tabs.files.append(files);
  tabs.results.append(resultsBox);
  tabs.family.append(familyBox);
  setChildren(ctx.content, h('div', { class: 'page' }, head, alert, warnings,
    h('div', { class: 'cols' },
      h('div', { class: 'box' }, stepsTitle, steps),
      h('div', { class: 'box' }, h('h4', {}, 'Run'), facts)),
    h('div', { class: 'section' },
      h('div', { class: 'tabs', role: 'tablist' }, Object.values(tabButtons)),
      Object.values(tabs))));
  await refresh();
  stepsTitle.textContent = sim.kind === 'build' ? 'Stages of the build' : sim.kind === 'analysis' ? 'Stages of the analysis'
    : sim.kind === 'benchmark' ? 'Settings tried' : 'Steps';
  tabButtons.view.textContent = sim.kind === 'analysis' ? 'Film' : '3D view';
  showTab(sim.kind === 'build' ? (sim.built ? 'view' : 'log') : ['analysis', 'benchmark'].includes(sim.kind) ? 'results'
    : sim.status === 'building' || sim.status === 'queued' ? 'files' : 'curves');
  return { refresh };
}
