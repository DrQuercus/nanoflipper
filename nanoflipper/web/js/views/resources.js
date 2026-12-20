// The lanes (where simulations run), the queue of nanoflipper and, for Slurm lanes, the queue of the machine.
import { api } from '../api.js';
import { h, setChildren, button, chip, fmtDate, toast } from '../dom.js';

const OVERVIEW_EVERY = 7;  // refreshes (the server itself asks Slurm at most every 20 s)

export async function mount(ctx) {
  ctx.setCrumbs([{ label: 'Resources' }]);
  const admin = (ctx.info.user || {}).role === 'admin';
  const lanesHolder = h('div', { class: 'stack' });
  const queueHolder = h('div', {});
  const auditHolder = h('div', {});
  const overviews = {};   // lane name → what its machine answered
  const tests = {};       // lane name → result of "Test"
  let lanes = [];
  let last = { lanes: '', queue: '', audit: '' };
  let count = 0;

  async function test(lane, control) {
    control.disabled = true;
    try {
      tests[lane.name] = await api(`/api/lanes/${encodeURIComponent(lane.name)}/test`, { method: 'POST' });
    } catch (error) {
      toast(error.message, 'error');
    }
    control.disabled = false;
    renderLanes();
  }

  function partitions(overview) {
    return h('div', { class: 'table-scroll' }, h('table', { class: 'data' },
      h('thead', {}, h('tr', {}, ['Partition', 'State', 'Time limit', 'Nodes', 'CPUs used', 'GPUs'].map((label) => h('th', {}, label)))),
      h('tbody', {}, overview.partitions.map((part) => h('tr', {},
        h('td', { class: 'mono' }, part.name, part.default ? h('span', { class: 'tag', style: 'margin-left: 6px' }, 'default') : null),
        h('td', {}, part.available),
        h('td', {}, part.time_limit),
        h('td', {}, Object.entries(part.nodes).map(([state, n]) => `${n} ${state}`).join(', ')),
        h('td', {}, `${part.cpus.allocated} / ${part.cpus.total}`),
        h('td', { class: 'mono' }, part.gres.join(', ') || 'none'))))));
  }

  function machineQueue(overview) {
    if (!overview.jobs.length) return h('div', { class: 'muted small', style: 'margin-top: 8px' }, 'No job in the queue of this machine.');
    return h('div', { class: 'table-scroll tall', style: 'margin-top: 8px' }, h('table', { class: 'data' },
      h('thead', {}, h('tr', {}, ['Job', 'User', 'State', 'Name', 'GPUs', 'Elapsed', 'Limit'].map((label) => h('th', {}, label)))),
      h('tbody', {}, overview.jobs.map((job) => h('tr', {},
        h('td', { class: 'mono' }, job.id), h('td', {}, job.user), h('td', {}, job.state.toLowerCase()),
        h('td', { class: 'mono' }, job.name), h('td', { class: 'mono' }, job.gres === 'N/A' ? '' : job.gres),
        h('td', {}, job.elapsed), h('td', {}, job.time_limit))))));
  }

  function gpuCards(status) {
    if (!status || !status.available) return null;
    if (!status.gpus.length) return h('div', { class: 'muted small', style: 'margin-top: 8px' }, 'No graphics card on this machine.');
    const gb = (mb) => (mb === null ? '–' : (mb / 1024).toFixed(1));
    return h('div', { class: 'gpus' }, status.gpus.map((gpu) => {
      const used = gpu.utilization === null ? 0 : gpu.utilization;
      const memory = gpu.memory_total_mb ? (100 * (gpu.memory_used_mb || 0)) / gpu.memory_total_mb : 0;
      return h('div', { class: 'gpu' },
        h('div', { class: 'gpu-head' }, h('b', {}, `GPU ${gpu.index}`), h('span', { class: 'muted' }, gpu.name),
          h('span', { class: 'grow' }), gpu.temperature === null ? null : h('span', { class: 'muted' }, `${gpu.temperature} °C`)),
        h('div', { class: 'meter' }, h('span', {}, 'Load'),
          h('div', { class: 'progress', role: 'img', 'aria-label': `Load ${used} %` }, h('i', { style: `width: ${used}%` })),
          h('b', {}, gpu.utilization === null ? '–' : `${used} %`)),
        h('div', { class: 'meter' }, h('span', {}, 'Memory'),
          h('div', { class: 'progress', role: 'img', 'aria-label': `Memory ${Math.round(memory)} %` }, h('i', { style: `width: ${memory}%` })),
          h('b', {}, `${gb(gpu.memory_used_mb)} / ${gb(gpu.memory_total_mb)} GB`)),
        h('div', { class: 'muted small' }, gpu.processes.length
          ? gpu.processes.map((proc) => `${proc.user || 'pid ' + proc.pid} ${proc.command || ''}`.trim()).join(' · ')
          : 'free'));
    }));
  }

  function laneBox(lane) {
    const slurm = lane.type === 'slurm';
    const overview = overviews[lane.name];
    const result = tests[lane.name];
    const control = admin ? button('Test', { iconName: 'pulse', small: true, title: 'Check that Slurm and GROMACS answer on this lane' }) : null;
    if (control) control.addEventListener('click', () => test(lane, control));
    const facts = [
      ['Running', `${lane.running} / ${lane.max_jobs}`], ['Queued', String(lane.queued)],
      slurm ? ['Partition', lane.partition || 'default'] : ['GPUs', lane.gpus.length ? lane.gpus.join(', ')
        : (overview && overview.gpus && (overview.gpus.gpus || []).length ? 'not handed out: every job sees all the cards' : 'none')],
      ['CPU threads', String(lane.cpus)], slurm ? ['Time limit', lane.time_limit] : null, lane.mem ? ['Memory', lane.mem] : null,
    ].filter(Boolean);
    return h('div', { class: 'box' },
      h('div', { class: 'lane-head' },
        h('h3', {}, lane.name), h('span', { class: 'tag' }, slurm ? 'Slurm' : 'on the server'),
        lane.machine ? h('span', { class: 'muted' }, lane.machine) : null,
        lane.default ? h('span', { class: 'tag' }, 'default') : null,
        h('span', { class: 'grow' }),
        result ? h('span', { class: `st ${result.ok ? 'good' : 'bad'}` }, result.ok ? 'Test passed' : 'Test failed') : null,
        control),
      h('div', { class: 'lane-stats' }, facts.map(([label, value]) => h('span', {}, `${label}: `, h('b', {}, value)))),
      admin && lane.registry && lane.registry.length
        ? h('div', { class: 'muted small', style: 'margin-top: 6px' }, `Software from the lab registry: ${lane.registry.join(', ')}`) : null,
      result ? h('pre', { class: 'out' }, result.output) : null,
      overview && overview.gpus && overview.gpus.available ? h('div', { class: 'section' },
        h('h4', {}, `Graphics cards of ${lane.machine || 'the server'}`), gpuCards(overview.gpus)) : null,
      slurm && overview && overview.available ? h('div', { class: 'section' }, h('h4', {}, `Slurm on ${lane.machine || 'the server'}`),
        partitions(overview), machineQueue(overview)) : null,
      slurm && overview && !overview.available ? h('div', { class: 'alert warn', style: 'margin: 10px 0 0' }, overview.message) : null);
  }

  function renderLanes() {
    setChildren(lanesHolder, lanes.map(laneBox));
  }

  function renderQueue(queue) {
    setChildren(queueHolder, queue.length
      ? h('div', { class: 'box table-scroll' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, ['Status', 'Simulation', 'User', 'Lane', 'GPUs', 'Since', 'Message'].map((label) => h('th', {}, label)))),
        h('tbody', {}, queue.map((entry) => h('tr', {},
          h('td', {}, chip(entry.status)),
          h('td', {}, entry.uid
            ? h('a', { href: `#/projects/${entry.project_uid}/${entry.uid}` }, `${entry.project_uid}/${entry.uid} ${entry.title}`)
            : h('span', { class: 'muted' }, 'in a project of someone else')),
          h('td', {}, entry.created_by || ''),
          h('td', {}, entry.lane),
          h('td', { class: 'nowrap' }, (entry.gpus || []).length ? `GPU ${entry.gpus.join(', ')}` : entry.num_gpus ? `${entry.num_gpus} GPU${entry.num_gpus === 1 ? '' : 's'}` : 'none'),
          h('td', { class: 'nowrap' }, fmtDate(entry.started_at || entry.queued_at)),
          h('td', { class: 'msg' }, entry.message || ''))))))
      : h('div', { class: 'empty' }, 'Nothing waits or runs.'));
  }

  function renderAudit(entries) {
    setChildren(auditHolder, h('div', { class: 'box table-scroll tall' }, h('table', { class: 'data' },
      h('thead', {}, h('tr', {}, ['When', 'Who', 'Through', 'Action', 'On', 'Detail'].map((label) => h('th', {}, label)))),
      h('tbody', {}, entries.map((entry) => h('tr', {},
        h('td', { class: 'nowrap' }, fmtDate(entry.at)), h('td', {}, entry.username), h('td', {}, entry.via),
        h('td', { class: 'mono' }, entry.action), h('td', { class: 'mono' }, entry.target), h('td', { class: 'msg' }, entry.detail)))))));
  }

  async function refresh() {
    const withOverview = count % OVERVIEW_EVERY === 0;
    count += 1;
    const [newLanes, queue, audit] = await Promise.all([api('/api/lanes'), api('/api/queue'),
      admin && withOverview ? api('/api/audit?limit=40') : null]);
    lanes = newLanes;
    let changed = false;
    if (withOverview) {
      await Promise.all(lanes.map(async (lane) => {
        const overview = await api(`/api/lanes/${encodeURIComponent(lane.name)}/overview`)
          .catch((error) => ({ available: false, message: error.message }));
        changed = changed || JSON.stringify(overviews[lane.name]) !== JSON.stringify(overview);
        overviews[lane.name] = overview;
      }));
    }
    const lanesKey = JSON.stringify(lanes);
    if (changed || lanesKey !== last.lanes) {
      last.lanes = lanesKey;
      renderLanes();
    }
    const queueKey = JSON.stringify(queue);
    if (queueKey !== last.queue) {
      last.queue = queueKey;
      renderQueue(queue);
    }
    if (audit && JSON.stringify(audit) !== last.audit) {
      last.audit = JSON.stringify(audit);
      renderAudit(audit);
    }
  }

  setChildren(ctx.content, h('div', { class: 'page' },
    h('div', { class: 'page-head' }, h('div', { class: 'title' }, h('h2', {}, 'Resources'),
      h('div', { class: 'sub' }, `A lane is a place where simulations run. ${ctx.info.quotas.max_running_per_user
        ? `Each person runs at most ${ctx.info.quotas.max_running_per_user} at a time.` : 'There is no limit to the simulations a person runs at once.'}`))),
    h('div', { class: 'section', style: 'margin-top: 0' }, h('h4', {}, 'Lanes'), lanesHolder),
    h('div', { class: 'section' }, h('h4', {}, 'Queue of nanoflipper'), queueHolder),
    admin ? h('div', { class: 'section' }, h('h4', {}, 'Recent activity'), auditHolder) : null));
  await refresh();
  return { refresh };
}
