// Calls to the REST API of nanoflipper. The session is CryoPlug's cookie (or the rescue one): nothing is stored here.

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export async function api(path, options = {}) {
  const init = { method: options.method || 'GET', headers: {}, credentials: 'same-origin' };
  if (options.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    throw new ApiError('The nanoflipper server does not answer', 0);
  }
  if (response.status === 401) {  // session ended: back to the login page, then to this very page
    location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search + location.hash);
    return new Promise(() => {});
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (error) { /* not JSON: handled below */ }
  if (!response.ok) {
    const detail = data && data.detail;
    throw new ApiError(typeof detail === 'string' ? detail : `The request failed (${response.status})`, response.status);
  }
  return data;
}

const enc = encodeURIComponent;
export const simPath = (project, sim) => `/api/projects/${enc(project)}/simulations/${enc(sim)}`;
export const fileUrl = (project, sim, path, download = false) =>
  `${simPath(project, sim)}/file?path=${enc(path)}${download ? '&download=true' : ''}`;
export const structureUrl = (project, sim, path, water, version) =>
  `${simPath(project, sim)}/structure?path=${enc(path)}&water=${water ? 'true' : 'false'}&v=${enc(version)}`;
export const viewerUrl = (project, sim, path) => `viewer.html?project=${enc(project)}&sim=${enc(sim)}&path=${enc(path)}`;
