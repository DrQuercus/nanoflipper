// How an AI agent (Elsa, Claude Code…) connects to this server, and what it can do once connected.
import { api } from '../api.js';
import { h, setChildren } from '../dom.js';

const KINDS = { read: 'reads', write: 'changes', destructive: 'stops' };

function snippet(text) {
  return h('pre', { class: 'out', tabindex: '0' }, text);
}

export async function mount(ctx) {
  ctx.setCrumbs([{ label: 'AI agents' }]);
  const info = await api('/api/agent');
  const base = info.public_url || location.origin;
  const needsToken = info.auth !== 'none';
  const header = needsToken ? ' --header "Authorization: Bearer $NANOFLIPPER_TOKEN"' : '';
  const config = { mcpServers: { nanoflipper: { command: 'nanoflipper', args: ['mcp', '--url', base],
    ...(needsToken ? { env: { NANOFLIPPER_TOKEN: 'cpt_…' } } : {}) } } };
  setChildren(ctx.content, h('div', { class: 'page' },
    h('div', { class: 'page-head' }, h('div', { class: 'title' }, h('h2', {}, 'AI agents'),
      h('div', { class: 'sub' }, 'nanoflipper is an MCP server: an AI agent can look at projects, start simulations from inputs on the server, follow them and read their energies. It can delete nothing and run no command.'))),
    h('div', { class: 'cols' },
      h('div', { class: 'box' }, h('h4', {}, 'Connect by URL'),
        h('div', {}, 'For clients that take an address (Streamable HTTP):'),
        snippet(`${base}${info.mcp_path}`),
        h('div', { style: 'margin-top: 10px' }, 'With Claude Code:'),
        snippet(`claude mcp add --transport http nanoflipper ${base}${info.mcp_path}${header}`)),
      h('div', { class: 'box' }, h('h4', {}, 'Connect as a program'),
        h('div', {}, 'For clients that start a command (stdio), where nanoflipper is installed:'),
        snippet(JSON.stringify(config, null, 2)))),
    h('div', { class: needsToken ? 'alert info' : 'alert warn', style: 'margin-top: 14px' }, needsToken
      ? 'The agent acts as the person whose CryoPlug API token it holds (created in CryoPlug, in the settings of the account), with the same rights on projects. Keep tokens out of chats and repositories.'
      : 'This server has no login (localhost only): an agent on this machine needs no token.'),
    h('div', { class: 'section' }, h('h4', {}, `Tools (${info.tools.length})`),
      h('div', { class: 'box table-scroll' }, h('table', { class: 'data' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Tool'), h('th', {}, ''), h('th', {}, 'What it does'))),
        h('tbody', {}, info.tools.map((tool) => h('tr', {},
          h('td', { class: 'mono nowrap' }, tool.name),
          h('td', {}, h('span', { class: 'tag' }, KINDS[tool.kind] || tool.kind)),
          h('td', { class: 'msg', style: 'max-width: none' }, tool.description))))))),
    h('div', { class: 'section' }, h('h4', {}, 'Skills'),
      h('div', { class: 'box' }, info.skills.map((skill) => h('div', {},
        h('a', { class: 'mono', href: `/api/agent/skills/${encodeURIComponent(skill.name)}`, target: '_blank', rel: 'noopener' }, skill.name),
        h('div', { class: 'muted small' }, skill.description))),
      h('div', { class: 'muted small', style: 'margin-top: 8px' },
        `What an agent reads before it plans; also served as an MCP resource. Protocol versions: ${info.protocol_versions.join(', ')}.`)))));
  return {};
}
