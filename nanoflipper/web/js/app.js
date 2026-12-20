// The shell of the interface: hash router, breadcrumbs, periodic refresh of the page shown.
import { api } from './api.js';
import { h, toast } from './dom.js';
import * as projects from './views/projects.js';
import * as project from './views/project.js';
import * as simulation from './views/simulation.js';
import * as resources from './views/resources.js';
import * as agents from './views/agents.js';
import * as builder from './views/builder.js';
import * as scene from './views/scene.js';

const REFRESH_MS = 3000;
const ROUTES = [
  [/^#\/projects\/(P\d+)\/build$/, builder, 'projects'],
  [/^#\/projects\/(P\d+)\/scene(?:\/(S\d+))?$/, scene, 'projects'],
  [/^#\/projects\/(P\d+)\/(S\d+)$/, simulation, 'projects'],
  [/^#\/projects\/(P\d+)$/, project, 'projects'],
  [/^#\/projects\/?$/, projects, 'projects'],
  [/^#\/resources\/?$/, resources, 'resources'],
  [/^#\/agents\/?$/, agents, 'agents'],
];
const state = { info: null, view: null, token: 0, offline: false, ticks: 0 };
const content = document.getElementById('content');

function setCrumbs(parts) {
  const crumbs = document.getElementById('crumbs');
  crumbs.replaceChildren();
  parts.forEach((part, i) => {
    if (i) crumbs.append(h('span', { class: 'sep', 'aria-hidden': 'true' }, '/'));
    crumbs.append(part.href ? h('a', { href: part.href }, part.label) : h('b', {}, part.label));
  });
  document.title = `${parts.map((part) => part.label).reverse().join(' · ')} · nanoflipper`;
}

function showError(error) {
  content.replaceChildren(h('div', { class: 'page' },
    h('div', { class: 'empty' }, h('h3', {}, error.status === 404 ? 'Not found' : 'Something went wrong'),
      h('div', {}, error.message), h('a', { class: 'btn', href: '#/projects' }, 'Back to the projects'))));
}

async function route() {
  refreshBadge().catch(() => {});      // the count of one's simulations follows the page, not only the clock
  const hash = location.hash || '#/projects';
  const token = ++state.token;
  if (state.view && state.view.destroy) state.view.destroy();
  state.view = null;
  const match = ROUTES.map(([pattern, module, nav]) => [hash.match(pattern), module, nav]).find(([found]) => found);
  document.querySelectorAll('.nav-link').forEach((link) => link.classList.toggle('active', !!match && link.dataset.nav === match[2]));
  if (!match) {
    setCrumbs([{ label: 'Not found' }]);
    showError({ status: 404, message: 'This page does not exist.' });
    return;
  }
  content.replaceChildren(h('div', { class: 'page' }, h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' })));
  content.scrollTop = 0;
  try {
    const view = await match[1].mount({ content, info: state.info, setCrumbs }, ...match[0].slice(1));
    if (token !== state.token) {  // the person moved on while this page loaded
      if (view && view.destroy) view.destroy();
      return;
    }
    state.view = view;
  } catch (error) {
    if (token === state.token) showError(error);
  }
}

async function tick() {
  if (document.hidden) return;
  state.ticks += 1;
  try {
    if (state.view && state.view.refresh) await state.view.refresh();
    if (state.ticks % 2 === 0) await refreshBadge();
    if (state.offline) toast('The server answers again', 'ok');
    state.offline = false;
  } catch (error) {
    if (error.status === 404) { showError(error); state.view = null; return; }
    if (!state.offline) toast(error.message, 'error');
    state.offline = true;
  }
}

async function refreshBadge() {
  const queue = await api('/api/queue');
  const mine = queue.filter((entry) => entry.uid).length;
  const badge = document.getElementById('queue-badge');
  badge.hidden = mine === 0;
  badge.textContent = String(mine);
  badge.title = `${mine} of your simulations waiting or running`;
}

function setupShell(info) {
  document.getElementById('version').textContent = `v${info.version}`;
  const user = info.user || {};
  const name = user.full_name || user.username;
  if (name) {
    const badge = document.getElementById('user-badge');
    badge.hidden = false;
    badge.textContent = name.split(/[\s._@-]+/).filter(Boolean).slice(0, 2).map((part) => part[0].toUpperCase()).join('');
    badge.title = `${name}${user.role === 'admin' ? ' (administrator)' : ''}`;
    document.getElementById('topbar-right').replaceChildren(h('span', { class: 'muted small' }, name));
  }
  // A CryoPlug session ends in CryoPlug; only the rescue session ends here.
  document.getElementById('logout').hidden = user.via !== 'rescue';
  document.getElementById('theme-toggle').addEventListener('click', () => {
    const root = document.documentElement;
    const dark = root.getAttribute('data-theme') === 'dark'
      || (!root.hasAttribute('data-theme') && matchMedia('(prefers-color-scheme: dark)').matches);
    root.setAttribute('data-theme', dark ? 'light' : 'dark');
    try { localStorage.setItem('nanoflipper.theme', dark ? 'light' : 'dark'); } catch (error) { /* not kept */ }
  });
}

async function start() {
  try {
    state.info = await api('/api/info');
  } catch (error) {
    showError(error);
    return;
  }
  setupShell(state.info);
  window.addEventListener('hashchange', route);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
  setInterval(tick, REFRESH_MS);
  await route();
  refreshBadge().catch(() => {});
}

start();
