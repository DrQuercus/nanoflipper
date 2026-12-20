// Small DOM helpers. Data never goes through innerHTML: elements are built, text is set as text.

const SVG_NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  plus: 'M12 5v14M5 12h14',
  play: 'M8 5.5v13l11-6.5z',
  stop: 'M7 7h10v10H7z',
  trash: 'M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13',
  folder: 'M3 6.5A1.5 1.5 0 0 1 4.5 5h4.6l2 2h8.4A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z',
  file: 'M6 3h8l4 4v14H6zM14 3v4h4',
  up: 'M12 19V5M6 11l6-6 6 6',
  cube: 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 12l8-4.5M12 12v9M12 12L4 7.5',
  download: 'M12 4v11M7 11l5 5 5-5M5 20h14',
  edit: 'M4 20h4L18.5 9.5l-4-4L4 16zM13 7l4 4',
  check: 'M5 12.5l4.5 4.5L19 7',
  x: 'M6 6l12 12M18 6L6 18',
  pulse: 'M3 12h4l2.5-6 4 12 2.5-6H21',
  eye: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
};

export function icon(name) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'ic');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', ICONS[name] || '');
  svg.append(path);
  return svg;
}

const PROPERTIES = new Set(['hidden', 'disabled', 'checked', 'selected', 'required', 'open', 'value']);

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2), value);
    else if (PROPERTIES.has(key)) el[key] = value;
    else el.setAttribute(key, value === true ? '' : String(value));
  }
  add(el, children);
  return el;
}

function add(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
}

/** Replaces the content of an element; like h(), it skips null and flattens lists. */
export function setChildren(el, ...children) {
  el.replaceChildren();
  add(el, children);
  return el;
}

export function button(label, { iconName, kind = '', small = false, title, onclick, type = 'button' } = {}) {
  return h('button', { class: `btn ${kind}${small ? ' small' : ''}`.trim(), type, title, onclick },
    iconName ? icon(iconName) : null, label);
}

// ------------------------------------------------------------------ formats
export function fmtDate(seconds) {
  if (!seconds) return '';
  return new Date(seconds * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

export function fmtDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '';
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, '0')} s`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
}

export function fmtSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  const units = ['kB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value >= 100 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

/** Simulated time, given in picoseconds. */
export function fmtSimTime(ps) {
  if (ps === null || ps === undefined) return '';
  const trim = (value) => String(Number(value.toPrecision(4)));
  if (ps >= 1e6) return `${trim(ps / 1e6)} µs`;
  if (ps >= 1e3) return `${trim(ps / 1e3)} ns`;
  return `${trim(ps)} ps`;
}

// killed: stopped by its owner, or by its machine (a time limit): the message of the simulation says which
export const STATUS_LABELS = { building: 'not queued', launched: 'starting', killed: 'stopped' };

export function chip(status) {
  return h('span', { class: `chip ${status}` }, STATUS_LABELS[status] || status);
}

/** How long a simulation has run (or ran). */
export function runDuration(sim) {
  if (!sim.started_at) return '';
  const end = sim.ended_at || (['launched', 'running'].includes(sim.status) ? Date.now() / 1000 : null);
  return end ? fmtDuration(end - sim.started_at) : '';
}

// --------------------------------------------------------- toasts and dialogs
export function toast(message, kind = '') {
  const el = h('div', { class: `toast ${kind}`.trim(), role: kind === 'error' ? 'alert' : 'status' }, message);
  document.getElementById('toasts').append(el);
  setTimeout(() => el.remove(), kind === 'error' ? 9000 : 4000);
}

export function openModal(title, { wide = false } = {}) {
  const previous = document.activeElement;
  const body = h('div', { class: 'modal-body' });
  const foot = h('div', { class: 'modal-foot' });
  const backdrop = h('div', { class: 'modal-backdrop' });
  const close = () => {
    backdrop.remove();
    document.removeEventListener('keydown', onKey);
    if (previous && previous.focus) previous.focus();
  };
  const onKey = (event) => { if (event.key === 'Escape') close(); };
  const dialog = h('div', { class: `modal${wide ? ' wide' : ''}`, role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    h('div', { class: 'modal-head' }, h('h3', {}, title), h('span', { class: 'grow' }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: close }, icon('x'))),
    body, foot);
  backdrop.append(dialog);
  backdrop.addEventListener('mousedown', (event) => { if (event.target === backdrop) close(); });
  document.addEventListener('keydown', onKey);
  document.getElementById('modal-root').append(backdrop);
  const focus = () => {
    const first = dialog.querySelector('.modal-body input, .modal-body select, .modal-body textarea, .modal-foot .btn.primary');
    if (first) first.focus();
  };
  return { body, foot, close, focus, dialog };
}

/** Asks before an action that stops or removes something. Resolves to true when confirmed. */
export function confirmDialog(title, message, { okLabel = 'OK', danger = false } = {}) {
  return new Promise((resolve) => {
    const modal = openModal(title);
    const finish = (answer) => { modal.close(); resolve(answer); };
    modal.body.append(h('p', { style: 'margin: 0; white-space: pre-wrap' }, message));
    modal.foot.append(button('Cancel', { onclick: () => finish(false) }),
      button(okLabel, { kind: danger ? 'danger' : 'primary', onclick: () => finish(true) }));
    modal.dialog.querySelector('.icon-btn').addEventListener('click', () => resolve(false));
    modal.foot.lastChild.focus();
  });
}

/**
 * A dialog with a form. ``fields``: [{name, label, type: text|textarea|number|checkbox, value, help, required, placeholder, max}].
 * ``onSubmit(values)`` may throw: its message is shown in the dialog, which stays open.
 */
export function formDialog(title, { fields, submitLabel = 'Save', onSubmit }) {
  const modal = openModal(title);
  const error = h('div', { class: 'alert error', role: 'alert', hidden: true });
  const inputs = {};
  const form = h('form', {}, error, fields.map((field) => {
    const id = `f-${field.name}`;
    const common = { id, name: field.name, required: field.required, placeholder: field.placeholder,
      step: field.type === 'number' ? 'any' : null, min: field.type === 'number' ? '0' : null };
    if (field.type === 'checkbox') {
      const box = h('input', { id, name: field.name, type: 'checkbox', checked: Boolean(field.value) });
      inputs[field.name] = box;
      return h('div', { class: 'field' }, h('div', { class: 'field check', style: 'margin: 0' }, box, h('label', { for: id }, field.label)),
        field.help ? h('div', { class: 'help' }, field.help) : null);
    }
    const input = field.type === 'textarea' ? h('textarea', { ...common, rows: 3 })
      : h('input', { ...common, type: field.type || 'text', autocomplete: 'off', spellcheck: 'false' });
    if (field.max !== undefined) input.max = field.max;
    input.value = field.value ?? '';
    inputs[field.name] = input;
    return h('div', { class: 'field' }, h('label', { for: id }, field.label), input,
      field.help ? h('div', { class: 'help' }, field.help) : null);
  }));
  const submit = button(submitLabel, { kind: 'primary', type: 'submit' });
  submit.setAttribute('form', 'modal-form');
  form.id = 'modal-form';
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    submit.disabled = true;
    error.hidden = true;
    try {
      await onSubmit(Object.fromEntries(Object.entries(inputs).map(([name, input]) =>
        [name, input.type === 'checkbox' ? input.checked : input.value.trim()])));
      modal.close();
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
      submit.disabled = false;
    }
  });
  modal.body.append(form);
  modal.foot.append(button('Cancel', { onclick: modal.close }), submit);
  modal.focus();
  return modal;
}

/** Runs an action of a button, showing what went wrong. */
export async function act(action, done) {
  try {
    const result = await action();
    if (done) toast(done, 'ok');
    return result;
  } catch (error) {
    toast(error.message, 'error');
    return null;
  }
}
