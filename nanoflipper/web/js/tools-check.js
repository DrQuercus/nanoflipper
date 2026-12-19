// Before a build is launched: are the programs it runs on the machine of the lane chosen? The server asks the machine.
import { api } from './api.js';
import { h, setChildren } from './dom.js';

/**
 * A notice that shows, for the builder named and the lane a select holds, the programs that are missing on its
 * machine and what to do about each. It stays hidden when they are all there, and follows the select.
 */
export function toolsNotice(builderName, laneSelect) {
  const box = h('div', { class: 'alert warn tools-notice', role: 'status', hidden: true });
  let asked = 0;
  async function refresh() {
    const turn = ++asked;
    let status;
    try {
      status = await api(`/api/builders/${encodeURIComponent(builderName)}/tools?lane=${encodeURIComponent(laneSelect.value)}`);
    } catch (failure) {
      return;          // nothing is said of what could not be asked: the build itself will tell
    }
    if (turn !== asked) return;
    if (!status.checked) {
      box.hidden = !status.message;
      setChildren(box, status.message ? h('div', {}, `The programs of this builder could not be looked for on lane ${status.lane}: ${status.message}`) : null);
      return;
    }
    const missing = status.tools.filter((tool) => tool.found === false);
    box.hidden = !missing.length;
    if (!missing.length) return;
    const remedies = [...new Set(missing.map((tool) => tool.remedy))];
    setChildren(box,
      h('div', {}, h('b', {}, `A build would stop at once on lane ${status.lane}: `),
        `${missing.length === 1 ? 'this program was' : 'these programs were'} not found on its machine.`),
      h('ul', {}, missing.map((tool) => h('li', {}, h('span', { class: 'mono' }, tool.command), ` — ${tool.what}`))),
      remedies.map((remedy) => h('div', { class: 'small' }, `What to do: ${remedy}.`)),
      h('div', { class: 'small muted' }, 'The administrator can verify with the command “nanoflipper check”.'));
  }
  laneSelect.addEventListener('change', refresh);
  refresh();
  return box;
}
