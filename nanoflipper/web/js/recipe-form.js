// The controls of a recipe: one per field a builder describes (choice, number, boolean, lipids of a leaflet), each
// with what it is for. ``values`` holds what the person changed, by field name; ``onChange`` is called after each change.
import { h, button, setChildren } from './dom.js';

/** The description of a setting: its first sentence, the rest behind "more". */
export function helpNode(text) {
  if (!text) return null;
  const cut = text.search(/\. (?=\S)/);
  if (cut < 0 || text.length < 120) return h('div', { class: 'help' }, text);
  const more = h('span', { hidden: true }, ` ${text.slice(cut + 2)}`);
  const toggle = h('button', { class: 'link-btn help-toggle', type: 'button', 'aria-expanded': 'false', onclick: () => {
    more.hidden = !more.hidden;
    toggle.textContent = more.hidden ? 'more' : 'less';
    toggle.setAttribute('aria-expanded', String(!more.hidden));
  } }, 'more');
  return h('div', { class: 'help' }, text.slice(0, cut + 1), more, ' ', toggle);
}

const CLASSES = [['PC', 'PC'], ['PE', 'PE'], ['PG', 'PG'], ['PS', 'PS'], ['PA', 'PA'], ['SM', 'sphingomyelin'], ['sterol', 'sterols']];
const classOf = (lipid) => (lipid.class === 'sterol' ? 'sterol' : lipid.class === 'sphingomyelin' ? 'SM' : lipid.head || 'other');
const chargeText = (charge) => (charge === null || charge === undefined ? '' : charge === 0 ? 'neutral' : `charge ${charge > 0 ? '+' : ''}${charge}`);

/** What a lipid is, in a few words: its chains and head group, its charge, a warning when its parameters are experimental. */
function describeLipid(lipid) {
  if (!lipid) return '';
  return [lipid.short || lipid.full_name, chargeText(lipid.charge), lipid.experimental ? 'experimental parameters' : '']
    .filter(Boolean).join(' · ');
}

/**
 * The lipids of a leaflet. With the catalog of the builder (``catalog``: the lipids it places, each with what it is),
 * a lipid is found by searching its name, its chains or its head group, and every row says what the lipid is.
 * ``counts(fieldName)`` gives how many molecules of each lipid the box holds, when the page knows.
 */
function lipidEditor(field, values, onChange, { colors, catalog, counts }) {
  const known = new Map((catalog || []).map((lipid) => [lipid.name, lipid]));
  const rows = h('div', { class: 'lipid-rows' });
  const footer = h('div', { class: 'help lipid-total' });
  const picker = h('div', { class: 'lipid-picker', hidden: true });
  const current = () => values[field.name] ?? field.default;
  const read = () => {
    values[field.name] = [...rows.children].map((row) => ({ name: row.dataset.lipid, ratio: Number(row.querySelector('input').value) || 0 }))
      .filter((lipid) => lipid.ratio > 0);
    paint();
    onChange(field.name);
  };
  const paint = () => {
    const lipids = current();
    const total = lipids.reduce((sum, lipid) => sum + lipid.ratio, 0) || 1;
    const numbers = counts ? counts(field.name) : null;
    for (const row of rows.children) {
      const name = row.dataset.lipid;
      const ratio = Number(row.querySelector('input').value) || 0;
      if (colors) row.querySelector('.key').style.background = colors(name);
      const n = numbers && numbers[name] !== undefined ? `, about ${numbers[name]} molecule${numbers[name] === 1 ? '' : 's'}` : '';
      row.querySelector('.lipid-share').textContent = ratio > 0 ? `${(100 * ratio / total).toFixed(ratio / total < 0.1 ? 1 : 0)} %${n}` : '';
    }
    const charge = lipids.reduce((sum, lipid) => sum + (known.get(lipid.name)?.charge || 0) * lipid.ratio, 0) / total;
    footer.textContent = !lipids.length ? (field.help || '')
      : known.size ? `${lipids.length} kind${lipids.length === 1 ? '' : 's'} of lipid; mean charge per lipid ${charge === 0 ? '0' : charge.toFixed(2)}.` : '';
  };
  const add = (lipid) => {
    const what = known.get(lipid.name);
    const row = h('div', { class: 'lipid-row', 'data-lipid': lipid.name },
      colors ? h('i', { class: 'key' }) : null,
      h('div', { class: 'lipid-name' }, h('b', {}, lipid.name), what ? h('span', { class: 'muted small', title: what.full_name }, describeLipid(what)) : null,
        h('span', { class: 'lipid-share muted small' })),
      h('input', { type: 'number', min: '0', step: 'any', value: String(lipid.ratio), 'aria-label': `Ratio of ${lipid.name}`, oninput: read }),
      h('button', { class: 'btn small', type: 'button', 'aria-label': `Remove ${lipid.name}`, onclick: () => { row.remove(); read(); } }, '×'));
    rows.append(row);
  };
  const used = () => new Set([...rows.children].map((row) => row.dataset.lipid));

  // ---- finding a lipid among those the builder places
  const search = h('input', { type: 'search', placeholder: 'Search: POPC, 18:1, oleoyl, PE, sterol…', 'aria-label': 'Search a lipid', autocomplete: 'off', spellcheck: 'false' });
  const found = h('div', { class: 'lipid-results', role: 'listbox', 'aria-label': 'Lipids' });
  const filters = h('div', { class: 'lipid-filters' });
  let chosenClass = '';
  const present = new Set((catalog || []).map(classOf));
  const showResults = () => {
    const words = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const taken = used();
    const matches = (catalog || []).filter((lipid) => {
      if (chosenClass && classOf(lipid) !== chosenClass) return false;
      const text = `${lipid.name} ${lipid.full_name} ${lipid.short || ''} ${lipid.head_name || ''} ${lipid.class} ${(lipid.tails || []).flat().join(' ')}`.toLowerCase();
      return words.every((word) => text.includes(word));
    });
    // an exact name first, then as the table has them
    matches.sort((a, b) => (b.name.toLowerCase() === search.value.trim().toLowerCase()) - (a.name.toLowerCase() === search.value.trim().toLowerCase()));
    setChildren(found, matches.slice(0, 40).map((lipid) => h('button', { class: 'lipid-result', type: 'button', role: 'option', disabled: taken.has(lipid.name),
      'data-lipid': lipid.name, title: lipid.description || lipid.full_name,
      onclick: () => { add({ name: lipid.name, ratio: 1 }); read(); showResults(); } },
    h('b', {}, lipid.name), h('span', { class: 'muted small' }, describeLipid(lipid) + (taken.has(lipid.name) ? ' · already in the leaflet' : '')))),
    matches.length > 40 ? h('div', { class: 'muted small', style: 'padding: 4px 6px' }, `${matches.length - 40} more: narrow the search.`) : null,
    matches.length ? null : h('div', { class: 'muted small', style: 'padding: 4px 6px' }, 'No lipid of this builder matches.'));
  };
  const showFilters = () => setChildren(filters, [['', 'All'], ...CLASSES.filter(([key]) => present.has(key))].map(([key, label]) => h('button', {
    class: 'btn small', type: 'button', 'aria-pressed': String(chosenClass === key), onclick: () => { chosenClass = key; showFilters(); showResults(); } }, label)));
  search.addEventListener('input', showResults);
  setChildren(picker, h('div', { class: 'row' }, search, h('button', { class: 'btn small', type: 'button', onclick: () => { picker.hidden = true; } }, 'Close')),
    filters, found);

  const open = () => {
    if (!known.size) {      // without the catalog: the first lipid of the builder that is not there yet
      const taken = used();
      add({ name: field.choices.find((name) => !taken.has(name)) || field.choices[0], ratio: 1 });
      read();
      return;
    }
    picker.hidden = false;
    showFilters();
    showResults();
    search.focus();
  };
  current().forEach(add);
  paint();
  return { node: h('div', { class: 'field lipid-editor', 'data-field': field.name }, h('label', {}, field.label), rows,
    h('div', {}, button('Add a lipid', { iconName: 'plus', small: true, onclick: open })), picker, footer), repaint: paint };
}

/** The control of one field. ``colors(name)`` gives lipids a colour key when the page draws them. */
export function fieldControl(field, values, onChange, { prefix = 'b', colors = null, catalog = null, counts = null, help = true } = {}) {
  const id = `${prefix}-${field.name}`;
  if (field.type === 'lipids') return lipidEditor(field, values, onChange, { colors, catalog, counts }).node;
  const set = (value) => { values[field.name] = value; onChange(field.name); };
  const about = help ? helpNode(field.help) : null;
  if (field.type === 'boolean') {
    const box = h('input', { type: 'checkbox', id, checked: values[field.name] ?? field.default, onchange: () => set(box.checked) });
    return h('div', { class: 'field' }, h('div', { class: 'field check' }, box, h('label', { for: id }, field.label)), about);
  }
  let input;
  if (field.type === 'choice') {
    const labels = field.labels || {};
    input = h('select', { id, onchange: () => set(input.value) }, field.choices.map((choice) => h('option', { value: choice }, labels[choice] || choice)));
    // a number read back from a build (1 for the choice "1.0") is the choice of the same value
    const wanted = values[field.name] ?? field.default;
    input.value = String(field.choices.find((choice) => choice === String(wanted))
      ?? field.choices.find((choice) => typeof wanted === 'number' && Number(choice) === wanted) ?? wanted);
  } else {
    input = h('input', { id, type: 'number', step: 'any', min: field.min, max: field.max, value: String(values[field.name] ?? field.default),
      oninput: () => { if (input.value !== '' && !Number.isNaN(Number(input.value))) set(Number(input.value)); } });
  }
  return h('div', { class: 'field' }, h('label', { for: id }, field.label, field.unit && !(field.labels) ? h('span', { class: 'muted' }, ` (${field.unit})`) : null), input, about);
}

/** The lipid editor with a way to refresh the shares and the numbers of molecules it shows (after the box changed). */
export function lipidControl(field, values, onChange, options = {}) {
  return lipidEditor(field, values, onChange, options);
}

const valuesText = (item) => item.values.map(([name, value]) => `${name} ${value}`).join(', ');

/**
 * The known membranes a builder can place: one is chosen, read (what was measured and where, what the model keeps of
 * it, what it replaces or leaves out), then taken: ``onApply(preset)`` fills the leaflets.
 */
export function presetPicker({ presets, notOffered = [], current = '', onApply, prefix = 'b' }) {
  const id = `${prefix}-known-membrane`;
  // what a membrane is and where it comes from: open while it is being chosen, folded once it is the one in use
  const about = h('div', {});
  const card = h('details', { class: 'preset-card', hidden: true },
    h('summary', {}, 'What was measured, what the model keeps of it, and the sources'), about);
  const groups = [['organism', 'Membranes of organisms'], ['model', 'Model membranes']];
  const select = h('select', { id, onchange: () => show(select.value) }, h('option', { value: '' }, 'Choose a known membrane…'),
    groups.map(([kind, label]) => h('optgroup', { label }, presets.filter((preset) => preset.kind === kind).map((preset) => h('option', {
      value: preset.name, disabled: !preset.available }, preset.available ? preset.title : `${preset.title} (not available)`)))));
  const link = (ref) => h('li', {}, ref.text, ' ', h('a', { href: ref.url, target: '_blank', rel: 'noopener' }, `doi:${ref.doi}`), ' · ',
    h('a', { href: ref.pubmed, target: '_blank', rel: 'noopener' }, `PMID ${ref.pmid}`), ref.note ? h('div', { class: 'muted' }, ref.note) : null);
  const leaflet = (label, rows) => h('div', {}, h('div', { class: 'preset-sub' }, label),
    h('table', { class: 'preset-table' }, h('tbody', {}, rows.map((row) => h('tr', {}, h('td', {}, h('b', {}, row.name)), h('td', { class: 'num' }, String(row.ratio)),
      h('td', { class: 'muted' }, row.stands_for || ''))))));
  function show(name, open = true) {
    const preset = presets.find((one) => one.name === name);
    card.hidden = !preset;
    card.open = open;
    if (!preset) return;
    setChildren(about,
      h('div', { class: 'preset-summary' }, preset.summary),
      preset.available ? null : h('div', { class: 'alert warn', style: 'margin: 8px 0 0' }, preset.reason),
      preset.measured.length ? h('div', {}, h('div', { class: 'preset-head' }, 'What was measured'),
        h('ul', { class: 'preset-list' }, preset.measured.map((item) => h('li', {}, h('b', {}, valuesText(item)), ` — ${item.unit}; ${item.sample} (${item.citation}, ${item.where}).`)))) : null,
      preset.available ? h('div', {}, h('div', { class: 'preset-head' }, 'The model that is built'),
        leaflet(preset.lipids_lower.length ? 'Upper leaflet' : 'Both leaflets', preset.lipids_upper),
        preset.lipids_lower.length ? leaflet('Lower leaflet', preset.lipids_lower) : null) : null,
      preset.approximations.length ? h('div', {}, h('div', { class: 'preset-head' }, 'What the model replaces or leaves out'),
        h('ul', { class: 'preset-list' }, preset.approximations.map((text) => h('li', {}, text)))) : null,
      preset.references.length ? h('div', {}, h('div', { class: 'preset-head' }, 'Sources'), h('ul', { class: 'preset-list' }, preset.references.map(link))) : null,
      preset.available ? h('div', { class: 'row', style: 'margin-top: 10px' },
        button('Use this membrane', { kind: 'primary', small: true, onclick: () => onApply(preset) }),
        h('span', { class: 'muted small' }, 'It fills the leaflets, which stay yours to change.')) : null);
  }
  const missing = notOffered.length ? h('details', { class: 'preset-missing' }, h('summary', {}, 'Membranes that are not offered, and why'),
    h('ul', { class: 'preset-list' }, notOffered.map((item) => h('li', {}, h('b', {}, item.membrane), `: ${item.why}`,
      item.reference ? [' ', h('a', { href: item.reference.url, target: '_blank', rel: 'noopener' }, `doi:${item.reference.doi}`)] : null)))) : null;
  if (current && presets.some((preset) => preset.name === current)) { select.value = current; show(current, false); }
  return h('div', { class: 'field preset-picker' }, h('label', { for: id }, 'Start from a known membrane'), select,
    helpNode('The membrane of an organism, or a usual model membrane, with the composition that was measured, the article it was read in, '
      + 'and what the model replaces or leaves out: the force fields do not hold every lipid of a cell.'), card, missing);
}

/** The values of a recipe: what was changed, else the defaults. */
export function recipeOf(fields, values) {
  const out = {};
  for (const field of fields) out[field.name] = values[field.name] ?? field.default;
  return out;
}
