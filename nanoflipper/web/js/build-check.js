// What a build would be, asked of the server before it is launched: the stages it will run, and what a person
// should know first (a choice science advises against, a consequence to keep in mind). Nothing is created.
import { api } from './api.js';
import { h, setChildren } from './dom.js';

/**
 * ``makeBody()`` gives what the build would be sent (recipe, structures). ``run()`` asks the server and shows the
 * answer; it resolves to {ok, warnings, error}. ``stale()`` says the recipe changed since the last answer.
 */
export function buildCheck(builderName, makeBody) {
  const node = h('div', { class: 'build-check', 'aria-live': 'polite' });
  let serial = 0;
  let shown = null;

  function render(result) {
    if (!result.ok) {
      setChildren(node, h('div', { class: 'alert error', style: 'margin: 0' }, `This recipe cannot be built: ${result.error}`));
      return;
    }
    const warnings = result.advice.filter((item) => item.level === 'warning');
    const notes = result.advice.filter((item) => item.level !== 'warning');
    setChildren(node,
      warnings.map((item) => h('div', { class: 'alert warn', 'data-advice': 'warning' }, item.text)),
      notes.map((item) => h('div', { class: 'alert info', 'data-advice': 'note' }, item.text)),
      result.advice.length ? null : h('div', { class: 'alert good', 'data-advice': 'none' }, 'No warning for this recipe.'),
      h('div', { class: 'build-stages' }, h('div', { class: 'preset-head' }, 'What the build will do'),
        h('ol', {}, result.stages.map((stage) => h('li', {}, stage.title)))));
  }

  async function run() {
    serial += 1;
    const mine = serial;
    let result;
    try {
      const name = typeof builderName === 'function' ? builderName() : builderName;
      result = { ok: true, ...(await api(`/api/builders/${name}/check`, { method: 'POST', body: makeBody() })) };
      result.warnings = result.advice.filter((item) => item.level === 'warning').length;
    } catch (failure) {
      result = { ok: false, error: failure.message, warnings: 0 };
    }
    if (mine !== serial) return shown;        // the recipe changed again meanwhile: a newer answer is on its way
    shown = result;
    render(result);
    return result;
  }

  function stale() {
    serial += 1;
    if (shown) {
      shown = null;
      setChildren(node, h('div', { class: 'muted small' }, 'The recipe changed: it is checked again before the build.'));
    }
  }

  setChildren(node, h('div', { class: 'muted small' }, 'The recipe is checked by the server before the build.'));
  return { node, run, stale, shown: () => shown };
}
