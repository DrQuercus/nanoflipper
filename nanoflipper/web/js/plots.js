// Line charts of what a simulation writes over time (energies, box…), drawn in SVG without any library.
// One quantity per chart, one y axis; several series only when they share a unit (the three sides of the box).
import { h, button, openModal } from './dom.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const W = 520;
const H = 200;
const M = { top: 12, right: 70, bottom: 28, left: 62 };
export const SERIES = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)', 'var(--series-5)', 'var(--series-6)',
  'var(--series-7)', 'var(--series-8)'];
// The colour of a series: the one of its place in the chart, or of the place it names (``slot``), for what it stands
// for to keep its colour whatever else is drawn with it.
const colour = (one, k) => SERIES[(one.slot ?? k) % SERIES.length];

function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) if (value !== null && value !== undefined) el.setAttribute(key, String(value));
  for (const child of children.flat()) if (child !== null && child !== undefined) el.append(child);
  return el;
}

export function fmtNumber(value) {
  if (value === null || value === undefined || Number.isNaN(value)) return '–';
  const size = Math.abs(value);
  if (size !== 0 && (size >= 1e7 || size < 1e-3)) return value.toExponential(3);
  return Number(value.toPrecision(5)).toLocaleString('en-GB', { maximumFractionDigits: 6 });
}

/** Simulated times are in picoseconds: the unit that keeps the numbers short. */
export function timeScale(maxPs) {
  if (maxPs >= 2e6) return { unit: 'µs', factor: 1e-6 };
  if (maxPs >= 2e3) return { unit: 'ns', factor: 1e-3 };
  return { unit: 'ps', factor: 1 };
}

function niceStep(span, count) {
  const raw = span / Math.max(1, count);
  const power = 10 ** Math.floor(Math.log10(raw));
  const base = raw / power;
  return (base <= 1 ? 1 : base <= 2 ? 2 : base <= 5 ? 5 : 10) * power;
}

function ticks(min, max, count) {
  if (!(max > min)) {
    const pad = Math.abs(min) * 0.01 || 1;
    min -= pad;
    max += pad;
  }
  const step = niceStep(max - min, count);
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const out = [];
  for (let value = lo; value <= hi + step * 1e-9; value += step) out.push(Number(value.toPrecision(12)));
  return { lo, hi, values: out };
}

const DRAWN = ['stroke', 'stroke-width', 'stroke-dasharray', 'stroke-linejoin', 'stroke-linecap', 'fill', 'opacity', 'font-family',
  'font-size', 'font-weight', 'text-anchor'];

/**
 * The chart as a file: the drawing as it is on the screen (colours of the theme included), with its title and the
 * names of its series written in it, for a report or a slide. What the style sheet gives is written on each element,
 * for the file to look the same anywhere.
 */
export function chartSvg(figure, title, unit, series) {
  const svg = figure.querySelector('svg');
  const copy = svg.cloneNode(true);
  const pairs = [[svg, copy]];
  while (pairs.length) {
    const [shown, made] = pairs.pop();
    const style = getComputedStyle(shown);
    for (const name of DRAWN) {
      const value = style.getPropertyValue(name);
      if (value) made.setAttribute(name, value);
    }
    for (let i = 0; i < shown.children.length; i += 1) pairs.push([shown.children[i], made.children[i]]);
  }
  copy.querySelector('.cross')?.remove();
  copy.querySelector('rect[fill="transparent"]')?.remove();
  const ink = getComputedStyle(figure).color;
  const font = getComputedStyle(figure).fontFamily;
  const head = 26 + (series.length > 1 ? 18 : 0);
  const out = s('svg', { xmlns: SVG_NS, viewBox: `0 0 ${W} ${H + head}`, width: 2 * W, height: 2 * (H + head), 'font-family': font });
  let paper = 'rgb(255, 255, 255)';
  for (let el = figure; el; el = el.parentElement) {    // the first surface behind the chart that has a colour
    const colour = getComputedStyle(el).backgroundColor;
    if (colour && !/rgba\(.*, 0\)$|transparent/.test(colour)) { paper = colour; break; }
  }
  out.append(s('rect', { width: W, height: H + head, fill: paper }),
    s('text', { x: 10, y: 18, 'font-size': 13, 'font-weight': 600, fill: ink }, `${title}${unit ? ` (${unit})` : ''}`));
  if (series.length > 1) {
    let x = 10;
    const paths = svg.querySelectorAll('.series path');
    series.forEach((one, k) => {
      out.append(s('rect', { x, y: 27, width: 10, height: 3, fill: getComputedStyle(paths[k]).stroke }),
        s('text', { x: x + 14, y: 33, 'font-size': 11, fill: ink }, one.name));
      x += 26 + one.name.length * 6.2;
    });
  }
  const body = s('g', { transform: `translate(0 ${head})` });
  body.append(...copy.childNodes);
  out.append(body);
  return `<?xml version="1.0" encoding="UTF-8"?>\n${new XMLSerializer().serializeToString(out)}\n`;
}

function saveSvg(figure, title, unit, series) {
  const link = h('a', { download: `${title.replace(/[^\w.-]+/g, '_')}.svg`,
    href: URL.createObjectURL(new Blob([chartSvg(figure, title, unit, series)], { type: 'image/svg+xml' })) });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

function showTable(title, unit, times, series, scale) {
  const modal = openModal(`${title}${unit ? ` (${unit})` : ''}`, { wide: series.length > 1 });
  const header = [`${scale.label || 'Time'} (${scale.unit})`, ...series.map((one) => one.name)];
  const rows = times.map((time, i) => [Number((time * scale.factor).toPrecision(8)), ...series.map((one) => one.values[i])]);
  const csv = [header, ...rows].map((row) => row.map((cell) => (cell === null ? '' : String(cell))).join(',')).join('\n');
  const link = h('a', { class: 'btn', download: `${title.replace(/[^\w.-]+/g, '_')}.csv`,
    href: URL.createObjectURL(new Blob([csv], { type: 'text/csv' })) }, 'Download CSV');
  modal.body.append(h('div', { class: 'table-scroll tall' }, h('table', { class: 'data' },
    h('thead', {}, h('tr', {}, header.map((label, i) => h('th', { class: i ? 'num' : '' }, label)))),
    h('tbody', {}, rows.map((row) => h('tr', {}, row.map((cell, i) => h('td', { class: i ? 'num' : '' }, i ? fmtNumber(cell) : String(cell)))))))));
  modal.foot.append(link, button('Close', { onclick: modal.close }));
}

/**
 * A chart. ``series``: [{name, values, mean, sd, last, slot}], same length as ``times`` (picoseconds); ``note`` is shown
 * under the title (for example "block averages of 16 frames"). With ``x`` ({unit, label}), ``times`` is not a time
 * in picoseconds but that quantity, drawn as it is given (a residue number, a position across a bilayer).
 */
export function lineChart({ title, unit: rawUnit, times, series, note, x }) {
  const unit = (rawUnit || '').replace('^3', '³').replace('^2', '²');
  const scale = x ? { unit: x.unit, factor: 1, label: x.label } : timeScale(times.length ? times[times.length - 1] : 0);
  const xs = times.map((time) => time * scale.factor);
  const flat = series.flatMap((one) => one.values).filter((value) => value !== null);
  const y = ticks(Math.min(...flat), Math.max(...flat), 4);
  const x0 = xs.length ? xs[0] : 0;
  const x1 = xs.length > 1 ? xs[xs.length - 1] : x0 + 1;
  const px = (value) => M.left + ((value - x0) / (x1 - x0 || 1)) * (W - M.left - M.right);
  const py = (value) => H - M.bottom - ((value - y.lo) / (y.hi - y.lo || 1)) * (H - M.top - M.bottom);
  const xt = ticks(x0, x1, 5).values.filter((value) => value >= x0 - 1e-9 && value <= x1 + 1e-9);

  const grid = s('g', { class: 'grid' }, y.values.map((value) => s('line', { x1: M.left, x2: W - M.right, y1: py(value), y2: py(value) })));
  const axes = s('g', { class: 'axis' },
    y.values.map((value) => s('text', { x: M.left - 8, y: py(value) + 4, 'text-anchor': 'end' }, fmtNumber(value))),
    xt.map((value) => s('text', { x: px(value), y: H - M.bottom + 16, 'text-anchor': 'middle' }, fmtNumber(value))),
    s('text', { x: W - M.right, y: H - 2, 'text-anchor': 'end', class: 'unit' }, scale.unit),
    s('line', { x1: M.left, x2: W - M.right, y1: H - M.bottom, y2: H - M.bottom }));
  const lines = s('g', { class: 'series' }, series.map((one, k) => {
    let d = '';
    let pen = false;
    one.values.forEach((value, i) => {
      if (value === null) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${px(xs[i]).toFixed(1)} ${py(value).toFixed(1)}`;
      pen = true;
    });
    return s('path', { d, stroke: colour(one, k) });
  }));
  // one series: its last value sits at the end of the line; several: the legend carries the names and values
  const ends = s('g', { class: 'ends' });
  if (series.length === 1 && xs.length) {
    const last = series[0].values[xs.length - 1];
    if (last !== null) {
      ends.append(s('circle', { cx: px(xs[xs.length - 1]), cy: py(last), r: 4, fill: colour(series[0], 0) }),
        s('text', { x: px(xs[xs.length - 1]) + 8, y: py(last) + 4 }, fmtNumber(last)));
    }
  }
  const cross = s('g', { class: 'cross', visibility: 'hidden' }, s('line', { y1: M.top, y2: H - M.bottom }),
    series.map((one, k) => s('circle', { r: 4, fill: colour(one, k) })));
  const hit = s('rect', { x: M.left, y: M.top, width: W - M.left - M.right, height: H - M.top - M.bottom, fill: 'transparent' });
  const summary = series.map((one) => `${one.name}: last ${fmtNumber(one.last)}, mean ${fmtNumber(one.mean)}`).join('; ');
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', tabindex: 0,
    'aria-label': `${title}${unit ? ` in ${unit}` : ''} over ${fmtNumber(x1)} ${scale.unit}. ${summary}. Arrow keys read the values.` },
  grid, axes, lines, ends, cross, hit);

  const tip = h('div', { class: 'plot-tip', hidden: true });
  let index = -1;
  function show(i) {
    index = Math.max(0, Math.min(xs.length - 1, i));
    const x = px(xs[index]);
    cross.setAttribute('visibility', 'visible');
    cross.firstChild.setAttribute('x1', x);
    cross.firstChild.setAttribute('x2', x);
    series.forEach((one, k) => {
      const dot = cross.children[k + 1];
      const value = one.values[index];
      dot.setAttribute('visibility', value === null ? 'hidden' : 'inherit');
      if (value !== null) { dot.setAttribute('cx', x); dot.setAttribute('cy', py(value)); }
    });
    tip.replaceChildren(h('div', { class: 'tip-time' }, `${fmtNumber(xs[index])} ${scale.unit}`),
      ...series.map((one, k) => h('div', { class: 'tip-row' },
        h('i', { class: 'key', style: `background: ${colour(one, k)}` }),
        h('b', {}, fmtNumber(one.values[index])), unit ? h('span', { class: 'muted' }, ` ${unit}`) : null,
        series.length > 1 ? h('span', { class: 'name' }, one.name) : null)));
    tip.hidden = false;
    const share = x / W;
    tip.style.left = share > 0.6 ? '' : `calc(${(share * 100).toFixed(1)}% + 12px)`;
    tip.style.right = share > 0.6 ? `calc(${((1 - share) * 100).toFixed(1)}% + 12px)` : '';
  }
  function hide() {
    index = -1;
    cross.setAttribute('visibility', 'hidden');
    tip.hidden = true;
  }
  svg.addEventListener('pointermove', (event) => {
    if (!xs.length) return;
    const box = svg.getBoundingClientRect();
    const at = x0 + (((event.clientX - box.left) / box.width) * W - M.left) / (W - M.left - M.right) * (x1 - x0);
    let best = 0;
    for (let i = 1; i < xs.length; i += 1) if (Math.abs(xs[i] - at) < Math.abs(xs[best] - at)) best = i;
    show(best);
  });
  svg.addEventListener('pointerleave', hide);
  svg.addEventListener('blur', hide);
  svg.addEventListener('keydown', (event) => {
    if (!xs.length) return;
    const stride = Math.max(1, Math.round(xs.length / 50));
    if (event.key === 'ArrowRight') show(index < 0 ? xs.length - 1 : index + (event.shiftKey ? stride : 1));
    else if (event.key === 'ArrowLeft') show(index < 0 ? xs.length - 1 : index - (event.shiftKey ? stride : 1));
    else if (event.key === 'Escape') hide();
    else return;
    event.preventDefault();
  });

  const stat = series.length === 1
    ? h('span', { class: 'plot-stat' }, 'mean ', h('b', {}, fmtNumber(series[0].mean)), series[0].sd !== null ? ` ± ${fmtNumber(Number(series[0].sd.toPrecision(3)))}` : '')
    : null;
  const legend = series.length > 1 ? h('div', { class: 'plot-legend' }, series.map((one, k) => h('span', {},
    h('i', { class: 'key', style: `background: ${colour(one, k)}` }), one.name, ' ',
    h('b', {}, fmtNumber(one.last)), h('span', { class: 'muted' }, ` (mean ${fmtNumber(one.mean)})`)))) : null;
  const figure = h('figure', { class: 'plot' },
    h('figcaption', { class: 'plot-head' }, h('b', {}, title), unit ? h('span', { class: 'muted' }, unit) : null,
      h('span', { class: 'grow' }), stat,
      h('button', { class: 'link-btn', type: 'button', title: 'The values as a table, to read or download',
        onclick: () => showTable(title, unit, times, series, scale) }, 'Table'),
      h('button', { class: 'link-btn', type: 'button', title: 'Download this chart as an SVG figure, as it is drawn here',
        onclick: () => saveSvg(figure, title, unit, series) }, 'SVG')),
    legend, h('div', { class: 'plot-area' }, svg, tip), note ? h('div', { class: 'plot-note' }, note) : null);
  figure.isBusy = () => index >= 0;
  return figure;
}
