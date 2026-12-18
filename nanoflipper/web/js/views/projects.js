// The list of the projects one works in.
import { api } from '../api.js';
import { h, setChildren, button, chip, fmtDate, formDialog, toast } from '../dom.js';

const ORDER = ['running', 'launched', 'queued', 'failed', 'killed', 'completed', 'building'];

export async function mount(ctx) {
  ctx.setCrumbs([{ label: 'Projects' }]);
  const holder = h('div', {});
  let last = '';

  function newProject() {
    formDialog('New project', {
      submitLabel: 'Create',
      fields: [
        { name: 'title', label: 'Title', required: true, placeholder: 'e.g. Lipid flippase in a POPC:POPS membrane' },
        { name: 'description', label: 'Description', type: 'textarea' },
      ],
      onSubmit: async (values) => {
        const created = await api('/api/projects', { method: 'POST', body: values });
        toast(`Project ${created.uid} created`, 'ok');
        location.hash = `#/projects/${created.uid}`;
      },
    });
  }

  function card(project) {
    const counts = ORDER.filter((status) => project.status_counts[status])
      .map((status) => { const el = chip(status); el.prepend(`${project.status_counts[status]} `); return el; });
    return h('a', { class: 'card', href: `#/projects/${project.uid}` },
      h('div', { class: 'card-head' }, h('span', { class: 'uid' }, project.uid), h('span', { class: 'grow' }),
        h('span', { class: 'muted small' }, project.owner || '')),
      h('div', { class: 'card-title' }, project.title),
      project.description ? h('div', { class: 'card-desc' }, project.description) : null,
      counts.length ? h('div', { class: 'card-counts' }, counts) : null,
      h('div', { class: 'card-foot' },
        h('span', {}, `${project.num_simulations} simulation${project.num_simulations === 1 ? '' : 's'}`),
        h('span', {}, fmtDate(project.updated_at || project.created_at))));
  }

  async function refresh() {
    const list = await api('/api/projects');
    const key = JSON.stringify(list);
    if (key === last) return;
    last = key;
    setChildren(holder, list.length
      ? h('div', { class: 'cards' }, list.map(card))
      : h('div', { class: 'empty' }, h('h3', {}, 'No project yet'),
        h('div', {}, 'A project is a folder of simulations on the shared storage, yours or shared with colleagues.'),
        button('New project', { iconName: 'plus', kind: 'primary', onclick: newProject })));
  }

  setChildren(ctx.content, h('div', { class: 'page' },
    h('div', { class: 'page-head' },
      h('div', { class: 'title' }, h('h2', {}, 'Projects'),
        h('div', { class: 'sub' }, 'Simulations are grouped in projects; a project can be shared with colleagues.')),
      h('div', { class: 'actions' }, button('New project', { iconName: 'plus', kind: 'primary', onclick: newProject }))),
    holder));
  await refresh();
  return { refresh };
}
