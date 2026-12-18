// The controls of a recipe: one per field a builder describes (choice, number, boolean, lipids of a leaflet).
// ``values`` holds what the person changed, by field name; ``onChange`` is called after each change.
import { h, button } from './dom.js';

function lipidEditor(field, values, onChange, colors) {
  const rows = h('div', { class: 'stack', style: 'gap: 6px' });
  const read = () => {
    values[field.name] = [...rows.children].map((row) => ({ name: row.querySelector('select').value,
      ratio: Number(row.querySelector('input').value) || 0 })).filter((lipid) => lipid.ratio > 0);
    paint();
    onChange(field.name);
  };
  const paint = () => {
    if (!colors) return;
    for (const row of rows.children) row.querySelector('.key').style.background = colors(row.querySelector('select').value);
  };
  const add = (lipid) => {
    const row = h('div', { class: 'row' },
      colors ? h('i', { class: 'key' }) : null,
      h('select', { 'aria-label': 'Lipid', onchange: read }, field.choices.map((name) => h('option', { value: name, selected: name === lipid.name }, name))),
      h('input', { type: 'number', min: '0', step: 'any', value: String(lipid.ratio), 'aria-label': 'Ratio', style: 'max-width: 90px', oninput: read }),
      h('button', { class: 'btn small', type: 'button', 'aria-label': 'Remove this lipid', onclick: () => { row.remove(); read(); } }, '×'));
    rows.append(row);
  };
  (values[field.name] ?? field.default).forEach(add);
  paint();
  return h('div', { class: 'field' }, h('label', {}, field.label), rows,
    h('div', {}, button('Add a lipid', { iconName: 'plus', small: true, onclick: () => {
      const used = new Set([...rows.querySelectorAll('select')].map((select) => select.value));
      add({ name: field.choices.find((name) => !used.has(name)) || field.choices[0], ratio: 1 });
      read();
    } })),
    h('div', { class: 'help' }, field.help || 'Each lipid with its share of the leaflet (ratios, not percentages).'));
}

/** The control of one field. ``colors(name)`` gives lipids a colour key when the page draws them. */
export function fieldControl(field, values, onChange, { prefix = 'b', colors = null } = {}) {
  const id = `${prefix}-${field.name}`;
  if (field.type === 'lipids') return lipidEditor(field, values, onChange, colors);
  const set = (value) => { values[field.name] = value; onChange(field.name); };
  if (field.type === 'boolean') {
    const box = h('input', { type: 'checkbox', id, checked: values[field.name] ?? field.default, onchange: () => set(box.checked) });
    return h('div', { class: 'field' }, h('div', { class: 'field check' }, box, h('label', { for: id }, field.label)),
      field.help ? h('div', { class: 'help' }, field.help) : null);
  }
  let input;
  if (field.type === 'choice') {
    input = h('select', { id, onchange: () => set(input.value) }, field.choices.map((choice) => h('option', { value: choice }, choice)));
    input.value = values[field.name] ?? field.default;
  } else {
    input = h('input', { id, type: 'number', step: 'any', min: field.min, max: field.max, value: String(values[field.name] ?? field.default),
      oninput: () => { if (input.value !== '' && !Number.isNaN(Number(input.value))) set(Number(input.value)); } });
  }
  return h('div', { class: 'field' }, h('label', { for: id }, field.label, field.unit ? h('span', { class: 'muted' }, ` (${field.unit})`) : null), input,
    field.help ? h('div', { class: 'help' }, field.help) : null);
}

/** The values of a recipe: what was changed, else the defaults. */
export function recipeOf(fields, values) {
  const out = {};
  for (const field of fields) out[field.name] = values[field.name] ?? field.default;
  return out;
}
