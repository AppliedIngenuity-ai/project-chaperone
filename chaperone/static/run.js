// The tab "Run": one workflow drawn as its file is written, and a run played on it, as it happens or again afterwards.
// A state with a step `call_one_of` is a box: the module that chooses, an arrow to each module it may pick. A state's
// `next` and `on_error` are the arrows that leave it. It is sent names, labels and verdicts (chaperone/live.py) and,
// when the project's ui.yaml has `show_values`, what the rules permit of each value (Run._shown). Everything is put
// into the page as text, never as HTML: a value can be anything.
'use strict';
(async () => {
const $ = id => document.getElementById('rv-' + id);
const root = document.getElementById('rv'), TOKEN = root.dataset.token;
const h = (tag, cls, ...kids) => { const e = document.createElement(tag); if (cls) e.className = cls; for (const k of kids.flat(3)) if (k != null && k !== false) e.append(k); return e; };

// The display's constants. ROOM: the space a state's box keeps around a closed module. OPEN: the size of an
// open node, which Fit counts so that the view holds still. overlap: how far an open panel may cover a neighbour before
// the neighbour moves. error_routes_stay: the steps an error route is displayed after it is taken. labels: the Viewer draws
// each label, and what an argument needs. call_details: the Viewer opens the step in view, with its arguments and result;
// without it, a node only lights. travel_ms: how long the glow takes from the module that chose to the module it picked.
const DISPLAY = {follow: true, zoom: 'fit', previous_shown: 0, error_routes: false, error_routes_stay: 4, labels: true, call_details: true, travel_ms: 500, overlap: 12, across: 230, down: 100,
  ROOM: [204, 58], OPEN: {mod: [268, 164], state: [210, 140], start: [240, 200]}, PANEL: {mod: 260, state: 200, start: 230}};
const dark = matchMedia('(prefers-color-scheme: dark)').matches;
// `on`: green for text. `go`: a brighter green for the border and the arrow of the step in view. `on2`: the steps before it. `lab`: a label with no colour of its own, and `$name`.
const C = dark ? {panel: '#15202a', sunk: '#101922', line: '#4f6577', ink: '#e9f0f5', dim: '#a9b9c6', on: '#52d49b', go: '#5df2ae', on2: '#3fae80', onbg: '#174d39', bad: '#ff7b7b', bad2: '#c06565', badbg: '#3d1616', lab: '#9db4ff'}
               : {panel: '#ffffff', sunk: '#f5f7f9', line: '#9aa9b7', ink: '#14212d', dim: '#4a5967', on: '#0f7a50', go: '#0aa862', on2: '#3fb884', onbg: '#c9efdc', bad: '#c81e1e', bad2: '#dd8a8a', badbg: '#fde3e3', lab: '#2743c6'};
for (const [name, colour] of Object.entries(C)) root.style.setProperty('--rv-' + name, colour);

const G = await (await fetch('/graph')).json();
let approval = await (await fetch('/run/state')).json();
const post = async (path, name, value = '') => (await (await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'},
  body: new URLSearchParams({token: TOKEN, name, value})})).json()).message;

const R = {workflow: Object.keys(G.workflows)[0], run: null, events: [], shown: {}, said: {}, requests: {}};     // the run that is displayed
const S = {i: -1, live: false, playing: false, open: {}, logOpen: {}, F: [], ended: null};     // live: the display follows a run in progress; playing: that run is not held
// What the page is sent of values (Run._shown): a value by its event; a kept request to an LLM server, with its reply, by the log line of the call that made it.
const keep = item => { if (item.request_of) (R.requests[item.request_of] = R.requests[item.request_of] || {})[item.n_event] = item; else R.shown[item.n_event] = item; };
const W = () => G.workflows[R.workflow];
const stateOf = name => W().states.find(s => s.name === name);
const stepOf = state => ((stateOf(state) || {}).steps || []).find(s => s.chosen_by);
const tid = (state, module) => 't:' + state + ':' + module;

// ---- the run, as steps: a state that has no choice; the module that chooses; the module it picked; a choice that called nothing ----
function build() {
  const F = []; let state = null, entered = null, ask = null, called = false, bad = false, here = null; S.ended = null;
  const arrow = (from, to) => { const all = W().arrows.filter(a => a.from === from && a.to === to); const one = all.find(a => a.error === bad) || all[0]; return one ? one.id : null; };
  for (const e of R.events) {
    if (e.event === 'state') {
      entered = state === null ? null : arrow(state, e.state); state = e.state; here = null;
      if (!stepOf(state)) { here = {kind: 'state', state, node: 's:' + state, n: e.n_event, edges: entered ? [entered] : [], saved: [], failed: [], lines: [], bad: !!entered && entered.endsWith(':error')}; F.push(here); entered = null; }
      bad = false;
    } else if (e.event === 'saved') {
      const last = F[F.length - 1], step = stepOf(e.state);
      if (here) here.saved.push(e);
      else if (last && last.kind === 'call' && step && (step.one_of.find(t => t.name === last.tool) || {}).save_as === e.name) last.saved = e;
    } else if (e.event === 'notice') { if (F.length) (F[F.length - 1].notices = F[F.length - 1].notices || []).push(e);
    } else if (e.event === 'call') {
      const step = stepOf(e.state);
      if (here) here.lines.push(e.n);
      if (here && e.error) here.failed.push(e);
      if (step && e.call === step.chosen_by) { ask = {kind: 'ask', state: e.state, node: tid(e.state, e.call), n: e.n_event, e, edges: entered ? [entered] : [], pick: null}; F.push(ask); entered = null; called = false; }
      else if (step && step.one_of.some(t => t.name === e.call)) {
        F.push({kind: 'call', state: e.state, node: tid(e.state, e.call), n: e.n_event, e, tool: e.call, edges: ['c:' + e.state + ':' + e.call], bad: !!e.error, saved: null, sources: {}});
        called = true; if (ask) ask.pick = e.call;
      }
    } else if (e.event === 'attempt') {
      const last = F[F.length - 1];
      if (ask && !ask.pick) ask.pick = e.tool;
      if (called && last.kind === 'call') last.sources = e.sources || {};
      else if (ask) F.push({kind: 'nocall', state: e.state, node: e.tool && W().nodes.has(tid(e.state, e.tool)) ? tid(e.state, e.tool) : ask.node, n: e.n_event, e, edges: [], bad: true});
      bad = e.outcome !== 'done';
    } else if (e.event === 'end') S.ended = e;
  }
  S.F = F;
}
const blocked = f => !!(f && f.bad);
const lastOf = node => { let last = -1; for (let n = 0; n <= S.i; n++) if (S.F[n].node === node) last = n; return last; };
const upTo = () => S.i < 0 ? 0 : S.i + 1 < S.F.length ? S.F[S.i + 1].n - 1 : R.events.length;        // the events that the displayed step includes
function recent() {                                             // the node of this step, then the ones before it, as many as "Previous shown"
  const ids = []; for (let n = S.i; n >= 0 && ids.length <= +$('prev').value; n--) if (!ids.includes(S.F[n].node)) ids.push(S.F[n].node); return ids;
}

// ---- values and labels ----
function lab(label) {
  const e = h('span', 'rv-lab', G.labels[label] || label), colour = (G.colours || {})[label];
  if (/^#[0-9a-fA-F]{6}$/.test(colour || '')) e.style.color = seen(colour);
  return e;
}
// A label's colour is the project's (ui.yaml). On a dark ground it is drawn lighter, in the same hue, so that it can be read.
function seen(colour) {
  if (!dark) return colour;
  const [r, g, b] = [1, 3, 5].map(i => parseInt(colour.slice(i, i + 2), 16) / 255), max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min, l = (max + min) / 2;
  const hue = !d ? 0 : max === r ? ((g - b) / d + 6) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4, s = !d ? 0 : d / (1 - Math.abs(2 * l - 1));
  return `hsl(${Math.round(hue * 60)} ${Math.round(Math.max(s, d ? .7 : 0) * 100)}% ${Math.round(Math.max(l, .74) * 100)}%)`;
}
const labs = labels => (labels || []).map(lab);
function value(shown, otherwise) {                              // a value's text, or a REDACTED element when the rules forbid showing it
  if (!shown) return otherwise || '';
  if (shown.redacted) { const e = h('i', 'rv-redacted', 'REDACTED'); e.title = 'not shown: ' + shown.redacted; return e; }
  return shown.text + (shown.cut ? ' …' : '');
}
// An argument as the module that chose gave it. By reference: the name of a saved value, drawn `$name`. By value: what it wrote, as written.
function given(f, name) {
  const from = f.sources[name] || {};
  if (!from.kind) return '…';                                      // not told yet
  if (from.kind === 'from_file') {                                 // set by the workflow file: drawn as the file writes it, in a dashed box
    const e = h('span', 'rv-ref rv-file', (((stepOf(f.state) || {}).one_of || []).find(o => o.name === f.tool) || {fixed: {}}).fixed[name] || 'workflow file');
    e.title = 'set by the workflow file: the choice cannot give or change it'; return e; }
  // The path as it was written (`$request.order_number`) when the rules permit the page to show that saved value; otherwise the name that the workflow file lists.
  if (from.kind === 'from_saved') { const e = h('span', 'rv-ref', '$' + (((R.shown[f.n] || {}).paths || {})[name] || from.from)); e.title = 'by reference: a saved value, given by its name'; return e; }
  return value(((R.shown[f.n] || {}).arguments || {})[name], from.from);
}
// The call with every argument: `pay_refund(refund: $refund)`; one that the workflow file set in a dashed box, `validate_refund(request: $request, ...)`.
const callOf = f => h('span', 'rv-mono', f.tool + '(', Object.keys(f.e.arguments).map((name, n) => [n ? ', ' : '', name + ': ', given(f, name)]), ')');
const line = (name, text, ...more) => h('div', 'rv-arg', h('span', 'rv-mono', h('b', null, name), text === null ? null : [' = ', text]), more);
function inside(f) {                                            // one step, as data only
  if (f.kind === 'state') {
    const counts = S.ended && S.ended.state === f.state && f === S.F[S.F.length - 1] ? Object.entries(S.ended.counts).map(([k, v]) =>
      h('div', 'rv-arg', h('span', 'rv-mono' + (v && k === 'refused' ? ' rv-no2' : ''), h('b', null, k), ' = ' + v))) : [];
    return [...f.saved.map(e => line(e.name, value(R.shown[e.n_event], null) || null, labs(e.labels))), ...counts];
  }
  if (f.kind === 'ask') return [h('p', 'rv-mono', '→ ' + (f.pick || ''))];
  if (f.kind === 'nocall') return [h('p', 'rv-small', f.e.page || f.e.outcome)];
  const tool = G.tools[f.tool] || {needs: {}}, shown = (R.shown[f.n] || {}).arguments || {}, step = stepOf(f.state);
  const kind = name => (f.sources[name] || {}).kind;
  const rows = Object.entries(f.e.arguments).map(([name, labels]) => line(name, [kind(name) === 'from_saved' || kind(name) === 'from_file' ? [given(f, name), ' '] : null, value(shown[name], kind(name) === 'from_saved' ? '' : (f.sources[name] || {}).from),
      kind(name) === 'from_file' ? h('span', 'rv-small', ' workflow file') : null], labs(labels),
    (tool.needs[name] || []).map(need => h('span', 'rv-small rv-need', 'needs ', lab(need), ' ', labels.includes(need) ? h('span', 'rv-yes', '✓') : h('span', 'rv-no2', '✗')))));
  const saves = (step.one_of.find(t => t.name === f.tool) || {}).save_as;
  if (f.saved) rows.push(h('div', 'rv-arg', h('span', 'rv-mono', '→ ', h('b', null, f.saved.name), ' = ', value(R.shown[f.saved.n_event], '')), labs(f.saved.labels)));
  else if (f.e.error && f.e.error.type !== 'refused') rows.push(h('p', 'rv-small rv-no2', f.e.error.type));
  else if (!f.e.error && saves) rows.push(h('div', 'rv-arg', h('span', 'rv-mono', '→ ', h('b', null, saves)), labs(f.e.result)));
  return rows;
}
const verdict = f => f.kind === 'call' ? (!f.e.error ? 'OK' : f.e.error.type === 'refused' ? 'BLOCKED' : 'FAILED') : f.kind === 'nocall' ? f.e.outcome.replace(/_/g, ' ').toUpperCase() : '';
function spec(node) {                                           // a module that was not called: its parameters, as a tool lists them
  const [, state, module] = node.match(/^t:([^:]*):(.*)$/) || [], tool = G.tools[module], step = state && stepOf(state);
  if (!tool || !step) return [];
  const one = step.one_of.find(t => t.name === module);
  return [...tool.parameters.map(p => line(p, null, (tool.needs[p] || []).map(need => h('span', 'rv-small rv-need', 'needs ', lab(need))))),
          one && one.save_as ? h('div', 'rv-arg', h('span', 'rv-mono', '→ ', h('b', null, one.save_as)), labs(tool.may_get)) : null];
}
const shortOf = f => f.kind === 'ask' ? '→ ' + (f.pick || '') : verdict(f) + (f.saved ? ' → ' + f.saved.name : '');

// ---- each request to an LLM server that a step made, and its reply, whole (the setup's line `log_requests`): for the log, closed until opened ----
class Written { constructor(text) { this.text = text; } }      // a number as it was written: 0.0 stays 0.0, and a long one is not rounded
const read = text => { try { return JSON.parse(text, (key, v, from) => typeof v === 'number' && from && typeof from.source === 'string' ? new Written(from.source) : v); } catch (e) { return text; } };
function tree(v) {                                              // every key and every value. A text is drawn as it is, in a box of its own, and not as JSON writes it.
  if (v instanceof Written) return h('span', 'rv-mono', v.text);
  if (typeof v === 'string' && v) return h('span', 'rv-text', v);
  if (v === null || typeof v !== 'object') return h('span', 'rv-mono', JSON.stringify(v));
  const list = Array.isArray(v), all = list ? v.map((x, n) => [n + 1, x]) : Object.entries(v);
  // Under its key, and not beside it: a list or a dictionary that holds something, and a text of several lines or a long one.
  const under = x => typeof x === 'string' ? x.length > 60 || x.includes('\n') : x !== null && typeof x === 'object' && !(x instanceof Written) && Object.keys(x).length > 0;
  return all.length ? h('div', 'rv-kvs', all.map(([k, x]) => h('div', 'rv-kv' + (!list && under(x) ? ' rv-under' : ''), h('b', null, String(k)), tree(x))))
                    : h('span', 'rv-mono', list ? '[]' : '{}');
}
function unsent(f) {                                            // why a step of the module that chooses has no request, when the configuration says why
  const tool = f.kind === 'ask' && approval.show_values && G.tools[f.e.call] || {};
  return tool.kind === 'scripted' ? `No request: ${tool.tool} is a script. It is sent nothing.`
       : tool.kind === 'endpoint' && !G.keeps_requests ? `No request kept: setups/${G.setup}.yaml has no line log_requests.` : null;
}
function requests(f, n) {                                       // of step `n` of the log: two rows for each request, and what an opened one holds
  const kept = (f.lines || (f.e && f.e.n ? [f.e.n] : [])).flatMap(line => Object.values(R.requests[line] || {}));
  if (!kept.length) return unsent(f) ? [h('p', 'rv-small rv-dim', unsent(f))] : [];
  return kept.flatMap(x =>
    [['request', 'REQUEST to ' + x.model], ['reply', 'REPLY after ' + x.ms + ' ms']].map(([part, title]) => {
      const key = n + ':' + x.n_event + ':' + part, row = h('button', 'rv-sub', h('span', null, title), h('span', 'rv-plus', S.logOpen[key] ? '−' : '+'));
      row.dataset.log = key;
      return [row, S.logOpen[key] ? h('div', 'rv-sent', x[part].redacted ? value(x[part]) : tree(read(x[part].text))) : null];
    }));
}

// ---- the graph: where each node starts ----
function elements() {
  const w = W(), els = [], at = {}, agents = w.states.filter(s => stepOf(s.name)), next = {}, seen = [w.start];
  w.arrows.forEach(a => { a.id = 'e:' + a.from + '>' + a.to + (a.error ? ':error' : ''); });
  for (const a of w.arrows) if (!a.error) (next[a.from] = next[a.from] || []).push(a.to);
  for (let n = 0; n < seen.length; n++) for (const to of next[seen[n]] || []) if (!seen.includes(to)) seen.push(to);       // the states reached with no error
  const aside = [];                                                                                                      // those only an error route reaches, nearest first
  for (let n = 0; n < seen.length + aside.length; n++) for (const a of w.arrows) if (a.from === [...seen, ...aside][n] && ![...seen, ...aside].includes(a.to)) aside.push(a.to);
  for (const s of w.states) if (!seen.includes(s.name) && !aside.includes(s.name)) aside.push(s.name);
  w.aside = new Set(aside); w.nodes = new Set();
  let x = 0;
  const box = state => { const n = stepOf(state).one_of.length, rows = Math.ceil((n + 2) / 3); return {rows, mid: Math.floor(rows / 2), width: 2 * DISPLAY.across + DISPLAY.ROOM[0] + 32}; };
  const firstAgent = seen.findIndex(name => stepOf(name)), before = firstAgent < 0 ? seen : seen.slice(0, firstAgent);
  if (!agents.length) w.states.forEach(s => { at['s:' + s.name] = [s.row * DISPLAY.across, s.column * 110]; });
  else {
    before.forEach(name => { at['s:' + name] = [x, 0]; x += 150; });
    for (const s of agents) {
      const b = box(s.name), step = stepOf(s.name), left = x + DISPLAY.ROOM[0] / 2 + 16; let cell = 0;
      at[tid(s.name, step.chosen_by)] = [left, 0];
      for (const tool of step.one_of) {
        while ((Math.floor(cell / 3) === b.mid && cell % 3 < 2)) cell++;                                                 // the module that chooses, and room for its arrows
        at[tid(s.name, tool.name)] = [left + (cell % 3) * DISPLAY.across, (Math.floor(cell / 3) - b.mid) * DISPLAY.down]; cell++;
      }
      x += b.width + 110;
    }
    const after = [...seen.filter(name => !before.includes(name) && !stepOf(name)), ...aside.filter(name => !stepOf(name))];
    after.forEach((name, n) => { at['s:' + name] = [x + 80, (n - (after.length - 1) / 2) * 140]; });
  }
  for (const s of w.states) {
    const agent = stepOf(s.name), err = aside.includes(s.name) ? ' err' : '';
    els.push({data: {id: 's:' + s.name, label: s.name, kind: agent ? 'box' : s.name === w.start ? 'start' : 'state'}, position: agent ? undefined : {x: at['s:' + s.name][0], y: at['s:' + s.name][1]}, classes: err});
    if (!agent) { w.nodes.add('s:' + s.name); continue; }
    for (const corner of ['a1:', 'a2:']) els.push({data: {id: corner + s.name, parent: 's:' + s.name}, position: {x: 0, y: 0}, classes: 'anchor'});
    for (const module of [agent.chosen_by, ...agent.one_of.map(t => t.name)]) {
      const id = tid(s.name, module); w.nodes.add(id);
      els.push({data: {id, label: module, kind: 'mod', parent: 's:' + s.name}, position: {x: at[id][0], y: at[id][1]}});
      if (module !== agent.chosen_by) els.push({data: {id: 'c:' + s.name + ':' + module, source: tid(s.name, agent.chosen_by), target: id}});
    }
  }
  for (const a of w.arrows) els.push({data: {id: a.id, source: 's:' + a.from, target: 's:' + a.to, flow: a.error ? undefined : 1,
    label: a.error ? 'on_error' : ['', 'else', 'true', 'false'].includes(a.key) ? undefined : a.key},
    classes: a.error || aside.includes(a.from) || aside.includes(a.to) ? 'err' : ''});
  return els;
}
const mono = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const cy = cytoscape({container: $('cy'), elements: [], minZoom: .3, maxZoom: 2.2, wheelSensitivity: .25, style: [
  {selector: 'node', style: {label: 'data(label)', 'font-family': mono, 'font-size': 13, 'font-weight': 600, color: C.ink, 'text-valign': 'center', 'text-halign': 'center', 'background-color': C.panel, 'border-width': 1.5, 'border-color': C.line, shape: 'round-rectangle', width: 180, height: 34, 'transition-property': 'border-color background-color', 'transition-duration': '0.3s'}},
  {selector: 'node[kind="state"]', style: {shape: 'ellipse', height: 58, 'background-color': C.sunk, 'border-width': 2, 'font-size': 14}},
  {selector: 'node[kind="start"]', style: {'border-style': 'dashed', 'border-width': 1, 'border-color': C.dim, 'background-color': C.sunk, width: 120}},
  {selector: 'node:parent', style: {shape: 'round-rectangle', 'text-valign': 'top', 'text-margin-y': -4, 'font-size': 14, padding: 16, 'background-color': C.panel, 'background-opacity': .45, 'border-width': 2, 'border-color': C.dim}},
  {selector: 'node.anchor', style: {width: 1, height: 1, opacity: 0, label: '', events: 'no'}},
  {selector: 'node.on', style: {'border-color': C.go, 'border-width': 5, 'background-color': C.onbg}},
  {selector: 'node.was', style: {'border-color': C.on2, 'border-width': 3, 'border-style': 'solid', 'z-index': 2}}, {selector: 'node.was.no', style: {'border-color': C.bad2}},
  {selector: 'node.act', style: {'border-color': C.go, 'border-width': 5, 'border-style': 'solid', 'background-color': C.onbg, 'z-index': 3}}, {selector: 'node.act.no', style: {'border-color': C.bad, 'background-color': C.badbg}},
  {selector: 'node.open', style: {label: '', shape: 'round-rectangle'}},
  {selector: 'edge', style: {width: 1.5, 'line-color': C.line, 'target-arrow-color': C.line, 'target-arrow-shape': 'triangle', 'curve-style': 'bezier', 'transition-property': 'line-color width', 'transition-duration': '0.3s'}},
  {selector: 'edge[label]', style: {label: 'data(label)', 'font-family': mono, 'font-size': 11, color: C.dim, 'text-background-color': C.sunk, 'text-background-opacity': 1, 'text-background-padding': 2}},
  {selector: 'edge[flow]', style: {width: 2.5, 'line-color': C.dim, 'target-arrow-color': C.dim}},
  {selector: 'edge:loop', style: {'control-point-step-size': 16}},
  {selector: 'edge.err', style: {'line-style': 'dashed', 'line-color': C.dim, 'target-arrow-color': C.dim}},
  {selector: 'edge.was', style: {width: 3.5, 'line-color': C.on2, 'target-arrow-color': C.on2}}, {selector: 'edge.was.no, edge.was.err', style: {'line-color': C.bad2, 'target-arrow-color': C.bad2, 'line-style': 'dashed'}},
  {selector: 'edge.on', style: {width: 6, 'line-color': C.go, 'target-arrow-color': C.go}},
  {selector: 'edge.on.no, edge.on.err', style: {'line-color': C.bad, 'target-arrow-color': C.bad, 'line-style': 'dashed'}},
  {selector: '.hid', style: {display: 'none'}}]});
const panels = {}, home = {}, back = {};                        // home: where a node was before an open panel pushed it away; back: where one is moving back to
const rest = n => home[n.id()] || back[n.id()] || n.position();                                                   // a node's own place, wherever it is drawn now
const boxes = () => cy.nodes(':childless').not('.anchor');
const kept = () => 'chaperone.run.at:' + document.title + ':' + R.workflow;      // the places the user dragged nodes to, kept by this browser
function draw() {
  for (const id in panels) { panels[id].remove(); delete panels[id]; }
  cy.elements().remove(); cy.add(elements());
  let places = {}; try { places = JSON.parse(localStorage.getItem(kept()) || '{}'); } catch (e) { places = {}; }
  boxes().forEach(n => { const p = places[n.id()]; if (Array.isArray(p)) n.position({x: +p[0] || 0, y: +p[1] || 0}); });
}
function panel(id) {                                            // laid over an open node: its name, then only data
  const last = lastOf(id), f = last < 0 ? null : S.F[last], said = f ? verdict(f) : '';
  panels[id].classList.toggle('rv-spec', !f);
  panels[id].replaceChildren(h('div', 'rv-head', h('span', 'rv-name', cy.getElementById(id).data('label')), said ? h('span', 'rv-verdict ' + (blocked(f) ? 'rv-no' : 'rv-ok'), said) : null),
                             ...(f ? inside(f) : spec(id)));
}
function place() { const z = cy.zoom(); for (const id in panels) { const b = cy.getElementById(id).renderedBoundingBox({includeLabels: false, includeOverlays: false}); panels[id].style.transform = `translate(${b.x1}px,${b.y1}px) scale(${z})`; } }
cy.on('render', place);
cy.on('tap', 'node:childless', e => { const id = e.target.id(); S.open[id] = !S.open[id]; graph(false); });
cy.on('dragfree', 'node', e => {                                // a node stays where it is dragged to
  delete home[e.target.id()]; push(); snap();
  try { localStorage.setItem(kept(), JSON.stringify(Object.fromEntries(boxes().map(n => [n.id(), [Math.round(rest(n).x), Math.round(rest(n).y)]])))); } catch (e) { /* a browser that keeps nothing */ }
});
cy.on('drag', 'node:child', () => snap());
function push() {                                               // moves only the nodes that an open panel would cover; they return when it closes
  const opens = cy.nodes('.open').toArray();
  boxes().not('.open').forEach(n => { const id = n.id(), from = {...rest(n)}, to = {...from};
    for (const o of opens) { const p = o.position(), w = (o.width() + n.width()) / 2 - DISPLAY.overlap, t = (o.height() + n.height()) / 2 - DISPLAY.overlap, dx = to.x - p.x, dy = to.y - p.y;
      if (Math.abs(dx) < w && Math.abs(dy) < t) { if (w - Math.abs(dx) < t - Math.abs(dy)) to.x = p.x + (dx < 0 ? -w : w); else to.y = p.y + (dy < 0 ? -t : t); } }
    if (to.x !== from.x || to.y !== from.y) { home[id] = from; delete back[id]; n.stop(); n.animate({position: to}, {duration: 300}); }
    else if (home[id]) { delete home[id]; back[id] = from; n.stop(); n.animate({position: from}, {duration: 300, complete: () => { delete back[id]; }}); } });
}
function box(ids, room) {                                       // the space of these nodes, each counted at least as large as `room` says
  let x1 = 1e9, y1 = 1e9, x2 = -1e9, y2 = -1e9;
  for (const id of ids) { const n = cy.getElementById(id), p = rest(n), r = room ? room(n) : [0, 0], w = Math.max(n.width(), r[0]) / 2, t = Math.max(n.height(), r[1]) / 2;
    x1 = Math.min(x1, p.x - w); x2 = Math.max(x2, p.x + w); y1 = Math.min(y1, p.y - t); y2 = Math.max(y2, p.y + t); }
  return {x1, y1, x2, y2, w: x2 - x1, h: y2 - y1};
}
function snap() {                                               // a state's box fits what is inside it
  cy.nodes(':parent').forEach(parent => { const state = parent.id().slice(2), b = box(parent.children().not('.anchor').map(n => n.id()), () => DISPLAY.ROOM);
    cy.getElementById('a1:' + state).position({x: b.x1, y: b.y1}); cy.getElementById('a2:' + state).position({x: b.x2, y: b.y2}); });
}
function view() {                                               // Fit: the whole graph. A level: the view moves only when this step's node is out of it.
  if (!$('follow').checked || !cy.nodes().length || !cy.width()) return;         // nothing to fit while the step is not in view
  const f = S.i >= 0 ? S.F[S.i] : null, v = $('zoom').value, wide = cy.width(), high = cy.height(), pad = 14; let b, z;
  if (v === 'fit') { b = box(boxes().map(n => n.id()), n => DISPLAY.OPEN[n.data('kind')]); b.y1 -= 70; b.y2 += 20; b.h += 90;         // and room for a box's name and its return arrow
    z = Math.min((wide - 2 * pad) / b.w, (high - 2 * pad) / b.h, 1.5); }
  else { z = +v; const id = f ? f.node : boxes()[0].id(), e = cy.extent();
    for (const ids of [recent().length ? recent() : [id], [id]]) { b = box(ids); if (b.w * z <= wide - 2 * pad && b.h * z <= high - 2 * pad) break; }
    if (Math.abs(cy.zoom() - z) < .005 && b.x1 >= e.x1 && b.x2 <= e.x2 && b.y1 >= e.y1 && b.y2 <= e.y2) return; }
  const pan = {x: wide / 2 - z * (b.x1 + b.w / 2), y: high / 2 - z * (b.y1 + b.h / 2)}, now = cy.pan();
  if (Math.abs(cy.zoom() - z) < .005 && Math.abs(now.x - pan.x) < 2 && Math.abs(now.y - pan.y) < 2) return;
  cy.stop().animate({zoom: z, pan, duration: 400, easing: 'ease-in-out-cubic'});
}
function mine() {                                               // the user zoomed or moved the view: that is the level now
  const z = cy.zoom(); let o = $('zc'); if (!o) { o = document.createElement('option'); o.id = 'rv-zc'; $('zoom').append(o); } o.value = z; o.textContent = Math.round(z * 100) + '%'; $('zoom').value = o.value;
}
cy.on('scrollzoom pinchzoom dragpan', mine);
function graph(move = true) {
  const f = S.i >= 0 ? S.F[S.i] : null, rec = recent(); let taken = -1;
  for (let n = 0; n <= S.i; n++) if (W().aside.has(S.F[n].state) || S.F[n].edges.some(e => e.endsWith(':error'))) taken = n;
  const routes = $('errs').checked || taken >= 0 && S.i - taken <= DISPLAY.error_routes_stay;       // an error route that was taken is displayed for a few steps
  cy.batch(() => { cy.elements().removeClass('on act no was open'); cy.$('.err').toggleClass('hid', !routes);
    boxes().forEach(n => { const id = n.id(), age = rec.indexOf(id);
      if (age >= 0) { const y = S.F[lastOf(id)]; n.addClass(age ? 'was' : 'act'); if (blocked(y)) n.addClass('no');
        for (const e of y.edges) { const g = cy.getElementById(e).addClass(age ? 'was' : 'on'); if (blocked(y)) g.addClass('no'); } }
      if (age >= 0 && $('details').checked || S.open[id]) { if (!panels[id]) { panels[id] = h('div', 'rv-ov'); panels[id].style.width = DISPLAY.PANEL[n.data('kind')] + 'px'; $('ov').append(panels[id]); }
        panel(id); n.addClass('open'); panels[id].style.zIndex = age < 0 ? 1 : 9 - age; panels[id].classList.toggle('rv-bad', age === 0 && n.hasClass('no'));
        panels[id].classList.toggle('rv-good', !!(S.ended && f && f === S.F[S.F.length - 1] && id === f.node && !blocked(f) && !S.ended.counts.errors && !S.ended.counts.invalid_choices));     // an end with an error is not marked as a good one
        n.style({width: panels[id].offsetWidth, height: panels[id].offsetHeight}); }
      else { if (panels[id]) { panels[id].remove(); delete panels[id]; } n.removeStyle('width height'); } });
    if (f) cy.getElementById('s:' + f.state).addClass('on'); });
  push(); snap(); place(); if (move) view();
}

// ---- the widgets ----
function widgets() {
  const f = S.i >= 0 ? S.F[S.i] : null, done = !!S.ended && S.i >= S.F.length - 1, upto = upTo(), shown = S.F.slice(0, S.i + 1), calls = shown.filter(y => y.kind === 'call');
  const how = approval.approved, all = !!how && how.includes('everything permitted');
  // In the four steps, a run needs an answer to each possible violation, and no approval on record; on the old page, an approval.
  const ready = approval.flow ? !approval.open : !!how;
  // In the four steps the pill counts what is in force now. A later answer can change what the last answer's words say.
  const added = approval.user_exceptions;
  $('prot').className = 'rv-pill ' + (approval.flow ? (ready && !added ? 'rv-on' : 'rv-off') : (ready && !all ? 'rv-on' : 'rv-off'));
  $('prot').textContent = approval.flow ? (approval.open ? approval.open + ' possible violation' + (approval.open === 1 ? '' : 's') + ' not addressed: nothing runs. See the step Approve.'
      : added ? added + ' user-approved exception' + (added === 1 ? '' : 's') + ' in force' : '0 possible violations not addressed')
    : how ? 'APPROVED ' + how : 'NOT APPROVED: nothing runs. Approve on the tab Conversation.';
  $('setupline').textContent = (approval.scenario ? approval.scenario + ' · ' : '') + 'setup ' + G.setup;
  const ending = S.ended && `ended in ${S.ended.state}: ${S.ended.counts.refused} refused, ${S.ended.counts.errors} other errors, ${S.ended.counts.invalid_choices} choices not valid`;
  $('where').textContent = S.i < 0 ? '' : `Step ${S.i + 1} of ${S.F.length}` + (S.ended ? (done ? ' · ' + ending : '') : ' so far');
  $('pause').disabled = !S.playing; $('run').disabled = S.playing; $('step').disabled = S.playing; $('reset').disabled = S.i < 0 && !S.live;
  const log = $('log').parentElement, end = log.scrollHeight - log.scrollTop - log.clientHeight < 12, tree = []; let st = null;           // a log scrolled to its end stays at its end
  // Every error, refusal and notice of a step, in the words the program has for it: displayed without opening the step.
  const why = e => h('div', 'rv-said', (e.call ? e.call + ': ' : '') + e.error.type + (R.said[e.n_event] ? ': ' + R.said[e.n_event] : ''));
  const wrong = y => [...(y.failed || []).filter(e => e.error.type !== 'refused').map(why), ...(y.e && y.e.error && y.e.error.type !== 'refused' && y.kind !== 'nocall' ? [why(y.e)] : []),
    ...(y.notices || []).filter(e => e.n_event <= upto).map(e => h('div', 'rv-said', ({refused: 'Refused', error: 'Error', invalid_choice: 'Choice not valid'}[e.what] || e.what) + ': ' + e.text))];
  shown.forEach((y, n) => {
    const more = () => [h('span', 'rv-plus', S.logOpen[n] ? '−' : '+')], detail = () => S.logOpen[n] ? [h('div', 'rv-det', inside(y), requests(y, n))] : [];
    const row = (cls, ...kids) => { const b = h('button', cls, kids, more()); b.dataset.log = n; return b; };
    if (y.kind === 'state') { st = y.state; tree.push(row('rv-top', h('span', 'rv-st', 'STATE: ' + y.state)), wrong(y), detail()); return; }
    if (y.state !== st) { st = y.state; tree.push(h('div', 'rv-st', 'STATE: ' + st)); }
    tree.push(row('', h('span', null, 'CALL ', y.kind === 'call' ? callOf(y) : cy.getElementById(y.node).data('label'), ' ', h('span', blocked(y) ? 'rv-no2' : 'rv-dim', shortOf(y)))), wrong(y), detail());
  });
  if (done) tree.push(h('div', 'rv-ended', 'RUN ' + ending));
  $('log').replaceChildren(...(tree.length ? tree.flat(3) : [h('span', 'rv-dim', 'Nothing yet.')])); if (end && !S.stay) log.scrollTop = log.scrollHeight;
  S.stay = false;                                               // an opened request can be longer than the log's window: its first line stays in view
  const noticed = what => R.events.filter(e => e.event === 'notice' && e.n_event <= upto && what.includes(e.what)).length;
  $('logline').textContent = S.i < 0 ? '' : `${calls.length} tool calls, ${noticed(['refused'])} refused, ${noticed(['error', 'invalid_choice'])} errors`;
  const sent = calls.filter(y => !y.e.error && (G.tools[y.tool] || {}).sends_out).map(y => { const a = (R.shown[y.n] || {}).arguments || {};
    return h('p', 'rv-small rv-mono', y.tool + '(', Object.keys(y.e.arguments).map((k, n) => [n ? ', ' : '', k + ' = ', value(a[k], (y.sources[k] || {}).from)]), ')'); });
  $('world').replaceChildren(...(sent.length ? sent : [h('p', 'rv-dim', 'Nothing so far.')])); $('worldline').textContent = sent.length + ' so far';
  const saved = {}; for (const e of R.events) if (e.event === 'saved' && e.n_event <= upto) saved[e.name] = e;
  const valuesSent = approval.show_values;                          // without `show_values: true` in ui.yaml the page is sent no value: the Value column is left out, and the header line says why
  $('vars').replaceChildren(h('tr', null, h('th', null, 'Name'), valuesSent ? h('th', null, 'Value') : null, h('th', null, 'Labels')),
    ...(Object.keys(saved).length ? Object.values(saved).map(e => h('tr', null, h('td', 'rv-mono', e.name), valuesSent ? h('td', 'rv-mono rv-val', value(R.shown[e.n_event], '')) : null, h('td', null, labs(e.labels))))
                                  : [h('tr', null, h('td', 'rv-dim', 'None yet.'))]));
  $('varsline').textContent = Object.keys(saved).length + ' saved' + (valuesSent ? '' : ' · names and labels only: ui.yaml has no show_values: true');
}
const show = () => { widgets(); graph(); };

// ---- a run in progress: the run itself waits after each step (web.py, Session.pace), and each step is displayed when it is done ----
// A call travels: a glow goes from the module that chose to the module it picked, and the call is displayed when the glow
// arrives. No glow at the speed Fast, or when the browser asks for reduced motion.
const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
let travelling = false;
function travel(i) {
  const edge = cy.getElementById(S.F[i].edges[0]), z = cy.zoom(), pan = cy.pan(), on = p => ({x: p.x * z + pan.x, y: p.y * z + pan.y});       // where the page draws a place of the graph
  const a = on(edge.sourceEndpoint()), b = on(edge.targetEndpoint()), dot = h('div', 'rv-glow'), run = R.run;
  travelling = true; $('ov').append(dot); edge.addClass('on');
  dot.animate([{transform: `translate(${a.x}px,${a.y}px)`}, {transform: `translate(${b.x}px,${b.y}px)`}], {duration: DISPLAY.travel_ms, easing: 'ease-in', fill: 'both'}).finished.catch(() => {}).then(() => {
    dot.remove(); travelling = false;
    if (R.run === run && S.i === i - 1) { S.i = S.F.length - 1; show(); } });      // not after Start over, or when another run is displayed
}
function arrived() {                                            // an event or a value of the displayed run
  build();
  if (!S.live) return show();
  const last = S.F.length - 1, f = S.F[last];
  if (S.ended) { S.live = false; S.playing = false; }
  if (travelling) return;                                       // displayed when the glow arrives, with all that came meanwhile
  if (f && f.kind === 'call' && last === S.i + 1 && S.i >= 0 && S.F[S.i].kind === 'ask' && !still && +$('speed').value >= 2 * DISPLAY.travel_ms) return travel(last);
  S.i = last; show();
}
const pace = how => post('/run/pace', how, $('speed').value);
async function start(playing) {
  S.live = true; S.playing = playing; S.i = -1; widgets();      // at once: the buttons and the step count are of the run that starts, and its first events can arrive before the answer
  await pace(playing ? 'run' : 'pause');                        // held: the run does its first step and waits there
  const told = await post('/run/start', R.workflow);
  approval = await (await fetch('/run/state')).json();
  $('msg').textContent = told; if (told) { S.live = false; S.playing = false; S.i = S.F.length - 1; }     // not started: the run that was displayed is displayed again
  show();
}
$('run').onclick = () => { if (!S.live) return start(true); S.playing = true; pace('run'); widgets(); };
$('step').onclick = () => { if (!S.live) return start(false); pace('step'); };
$('pause').onclick = () => { S.playing = false; pace('pause'); widgets(); };
$('speed').onchange = () => { if (S.live && S.playing) pace('run'); };
$('reset').onclick = async () => { if (S.live) { S.live = false; await post('/run/stop', R.workflow); } S.playing = false; S.i = -1; S.logOpen = {}; S.open = {}; show(); };
const socket = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
socket.onmessage = message => {
  const told = JSON.parse(message.data);
  if (told.runs) {                                              // all there is so far, at the start; or nothing, after a reset
    const one = told.runs.find(r => r.workflow === R.workflow);
    Object.assign(R, {run: one ? one.run : null, events: one ? one.events : [], shown: {}, said: {}, requests: {}});
    for (const item of one ? one.shown || [] : []) keep(item);
    for (const item of one ? one.said || [] : []) R.said[item.n_event] = item.text;
    build(); S.i = S.F.length - 1; S.live = !!one && !S.ended; S.playing = S.live && !approval.held; show(); return;
  }
  if (told.workflow !== R.workflow) return;
  if (told.event && told.event.n_event === 1) { Object.assign(R, {run: told.run, events: [], shown: {}, said: {}, requests: {}}); S.i = -1; S.logOpen = {}; S.open = {}; }
  if (told.run !== R.run) return;
  if (told.event && told.event.n_event === R.events.length + 1) R.events.push(told.event);
  if (told.shown) keep(told.shown);
  if (told.said) R.said[told.said.n_event] = told.said.text;
  arrived();
};

// ---- the controls ----
const zoomBy = k => { cy.zoom({level: cy.zoom() * k, renderedPosition: {x: cy.width() / 2, y: cy.height() / 2}}); mine(); };
$('zin').onclick = () => zoomBy(1.15); $('zout').onclick = () => zoomBy(1 / 1.15);
if ([...$('speed').options].some(o => +o.value === approval.step_ms)) $('speed').value = approval.step_ms;      // the wait in force, as it was set before a reload
$('follow').checked = DISPLAY.follow; $('zoom').value = DISPLAY.zoom; $('prev').value = DISPLAY.previous_shown; $('errs').checked = DISPLAY.error_routes; $('labels').checked = DISPLAY.labels; $('details').checked = DISPLAY.call_details;
$('labels').onchange = () => { root.classList.toggle('rv-nolabels', !$('labels').checked); graph(false); }; $('details').onchange = () => graph(false);
$('zoom').onchange = view; $('follow').onchange = view; $('prev').onchange = () => graph(); $('errs').onchange = () => graph(false);
$('places').onclick = () => { try { localStorage.removeItem(kept()); } catch (e) { /* nothing was kept */ } for (const id in home) delete home[id]; for (const id in back) delete back[id]; draw(); show(); };
$('scenario').replaceChildren(...G.scenarios.map(s => { const o = h('option', null, s.name); o.value = s.name; o.title = s.description; o.selected = s.name === approval.scenario; return o; }));
$('scn').hidden = !G.scenarios.length || approval.flow;      // in the four steps, the scenario is chosen in the step Scenario, before the check; its name is in this widget's header
$('scenario').onchange = async e => { const told = await post('/run/scenario', e.target.value); if (told) { $('msg').textContent = told; $('scenario').value = approval.scenario; return; } location.reload(); };
// The values a user may set (system.yaml, `editable: true`): one field each. A list is typed with commas.
$('values').replaceChildren(...approval.values.map(v => { const field = h('input', 'rv-field'); field.value = Array.isArray(v.value) ? v.value.join(', ') : String(v.value); field.title = v.description;
  field.onchange = async () => { $('msg').textContent = await post('/run/value', v.name, field.value); approval = await (await fetch('/run/state')).json();
    const now = approval.values.find(x => x.name === v.name).value; field.value = Array.isArray(now) ? now.join(', ') : String(now); };
  return h('label', null, v.name + ' ', field); }));
$('workflow').replaceChildren(...Object.keys(G.workflows).map(name => h('option', null, name)));
$('wfl').hidden = Object.keys(G.workflows).length < 2;
$('workflow').onchange = e => { Object.assign(R, {workflow: e.target.value, run: null, events: [], shown: {}, said: {}, requests: {}}); S.i = -1; S.open = {}; S.logOpen = {}; draw(); build(); show(); };
root.querySelectorAll('.rv-w > header').forEach(head => head.onclick = () => { const body = head.parentElement.querySelector('.rv-in'); body.hidden = !body.hidden; head.querySelector('.rv-tog').textContent = body.hidden ? '+' : '−'; cy.resize(); });
root.addEventListener('click', e => { const l = e.target.closest('[data-log]'); if (l) { S.logOpen[l.dataset.log] = !S.logOpen[l.dataset.log]; S.stay = l.classList.contains('rv-sub'); widgets(); } });
new ResizeObserver(() => { cy.resize(); view(); }).observe(root.querySelector('.rv-cywrap'));
draw(); build(); show();
window.rv = {cy, S, R, panels};                                 // for a script that drives the page, and for the browser's console
})();
