// The tab "Watch": what a run does, as it happens or again afterwards. It is sent names, labels and verdicts, never a
// value (chaperone/live.py). Everything is put into the page as text (textContent), never as HTML.
'use strict';

const BOX = {width: 168, height: 40, across: 200, down: 92};

// What is known of a run after its first `count` events. The page is drawn from this alone, so going back is the same.
function replay(events, count) {
  const seen = {state: null, calling: null, saved: {}, visit: 0, ended: null};
  for (const e of events.slice(0, count)) {
    if (e.event === 'state') { seen.state = e.state; seen.visit += 1; seen.calling = null; }
    else if (e.event === 'calling') seen.calling = e.call;
    else if (e.event === 'call') seen.calling = null;
    else if (e.event === 'saved') seen.saved[e.name] = {labels: e.labels, visit: seen.visit, at: e.n_event};
    else if (e.event === 'end') { seen.ended = e; seen.calling = null; }
  }
  return seen;
}

// How new a saved value is, at the place shown: a word, so that the colour is never alone.
function age(value, seen, count) {
  if (value.at === count) return ['just', 'just saved'];
  if (value.visit === seen.visit) return ['here', 'in this state'];
  if (value.visit === seen.visit - 1) return ['before', 'in the state before'];
  return ['old', ''];
}

// One event in words, or null for one that the list leaves out.
function say(e) {
  if (e.event === 'start') return ['', `${e.workflow} started`];
  if (e.event === 'state') return ['state', `state ${e.state}`];
  if (e.event === 'offered') {
    const held = Object.keys(e.withheld);
    return ['', `offered: ${e.offered.join(', ') || 'none'}${held.length ? `; not offered: ${held.join(', ')}` : ''}`];
  }
  if (e.event === 'call') {
    const rules = (e.forbidden_by || []).filter(v => v.permitted_by);
    const by = rules.length ? `, permitted by ${[...new Set(rules.flatMap(v => v.permitted_by.split(', ')))].join(', ')}` : '';
    if (e.error && e.noticed) return null;                                         // the notice says it
    if (e.error) return ['error', `${e.call}${e.made ? ' was called and failed' : ''}: ${e.error.type}`];
    return ['', `${e.call}${by}`];
  }
  if (e.event === 'notice') return [e.what, e.text];
  if (e.event === 'attempt') return e.tool && e.outcome === 'done' ? ['chosen', `the choice was made: ${e.tool}`] : null;
  if (e.event === 'end') {
    const c = e.counts;
    return ['state', `${{end: 'ended', error: 'stopped on an error', too_many_states: 'stopped: too many states', stopped: 'stopped by the user'}[e.ended]} in ${e.state}: ` +
      `${c.refused} refused, ${c.errors} other errors, ${c.invalid_choices} choices not valid`];
  }
  return null;
}

// For each workflow: the run shown, and a newer run that started while the user looked at an earlier place. An event
// is added only to its own run. A run is created only from its event 1, so the events of a missed run are dropped.
function take(runs, workflow, run, events, following) {
  const add = kept => { for (const event of events) if (event.n_event === kept.events.length + 1) kept.events.push(event); };
  const kept = runs[workflow];
  if (kept && kept.run === run) return add(kept);
  if (kept && kept.newer && kept.newer.run === run) return add(kept.newer);
  if (!events.length || events[0].n_event !== 1) return;
  const begun = {run, events: [], newer: null};
  add(begun);
  if (kept && !following) kept.newer = begun; else runs[workflow] = begun;
}
function newest(runs, workflow) {
  if (runs[workflow] && runs[workflow].newer) runs[workflow] = runs[workflow].newer;
}

// Which run and place is shown, and what is not known.
function where(connected, kept, count, following) {
  const said = connected ? [] : ['Not connected: no event arrives.'];
  if (kept) said.push(`Run ${kept.run}, event ${count} of ${kept.events.length}${connected && following ? ', following' : ''}.`);
  else if (connected) said.push('No run is kept.');
  if (kept && kept.newer) said.push('A newer run has started: “Follow the run” shows it.');
  return said.join(' ');
}

const place = state => ({x: 20 + state.column * BOX.across, y: 20 + state.row * BOX.down});

if (typeof document !== 'undefined') {
  const $ = id => document.getElementById(id);
  const SVG = 'http://www.w3.org/2000/svg';
  let graph = null, runs = {}, following = true, playing = null, connected = false, waiting = false;

  const el = (tag, attributes, text) => {
    const made = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
    if (text !== undefined) made.textContent = text;
    return made;
  };
  const row = (kind, text) => {
    const made = document.createElement('div');
    made.className = `event ${kind}`;
    made.textContent = text;
    return made;
  };
  const short = (text, most) => text.length > most ? `${text.slice(0, most - 1)}…` : text;

  function drawGraph(name, seen) {
    const flow = graph.workflows[name], at = {};
    for (const state of flow.states) at[state.name] = place(state);
    const columns = Math.max(...flow.states.map(s => s.column)) + 1, rows = Math.max(...flow.states.map(s => s.row)) + 1;
    const modulesX = 20 + columns * BOX.across + 40;
    const height = Math.max(rows * BOX.down, flow.modules.length * 34) + 40;
    const svg = el('svg', {width: modulesX + 210, height, role: 'img', 'aria-label': `the states of ${name}`});
    const marker = el('marker', {id: 'tip', viewBox: '0 0 8 8', refX: 8, refY: 4, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse'});
    marker.append(el('path', {d: 'M0,0 L8,4 L0,8 z', class: 'tip'}));
    const defs = el('defs', {});
    defs.append(marker);
    svg.append(defs);
    for (const arrow of flow.arrows) {
      const a = at[arrow.from], b = at[arrow.to], w = BOX.width, h = BOX.height;
      let path, label;
      if (arrow.from === arrow.to) {
        path = `M${a.x + w},${a.y + 10} C${a.x + w + 28},${a.y} ${a.x + w + 28},${a.y + h} ${a.x + w},${a.y + h - 10}`;
        label = [a.x + w - 6, a.y - 4];
      } else {
        const down = b.y > a.y, x1 = a.x + w / 2 + (down ? -12 : 12), x2 = b.x + w / 2 + (down ? -12 : 12);
        const y1 = b.y === a.y ? a.y + h : down ? a.y + h : a.y, y2 = b.y === a.y ? b.y + h : down ? b.y : b.y + h;
        const bend = b.y === a.y ? 26 : (y2 - y1) / 2;
        path = `M${x1},${y1} C${x1},${y1 + bend} ${x2},${b.y === a.y ? y2 + bend : y2 - bend} ${x2},${y2}`;
        label = [(x1 + x2) / 2 + 4, (y1 + y2) / 2];
      }
      svg.append(el('path', {d: path, class: `arrow${arrow.error ? ' error' : ''}${seen.state === arrow.from ? ' from' : ''}`, 'marker-end': 'url(#tip)'}));
      if (arrow.key) svg.append(el('text', {x: label[0], y: label[1], class: 'key'}, short(arrow.key, 20)));
    }
    flow.modules.forEach((module, index) => {
      const y = 36 + index * 34, calledHere = flow.states.some(s => s.name === seen.state && s.calls.includes(module)), called = seen.calling === module;
      if (calledHere && seen.state) {
        const from = at[seen.state];
        svg.append(el('path', {d: `M${from.x + BOX.width},${from.y + BOX.height / 2} L${modulesX},${y}`, class: `arrow call${called ? ' called' : ''}`}));
      }
      const shape = el('g', {class: `module${called ? ' called' : calledHere ? ' here' : ''}`});
      shape.append(el('rect', {x: modulesX, y: y - 13, width: 196, height: 26, rx: 13}));
      shape.append(el('text', {x: modulesX + 12, y: y + 4}, short(module, called ? 17 : 25) + (called ? ' · called' : '')));
      svg.append(shape);
    });
    for (const state of flow.states) {
      const {x, y} = at[state.name], now = seen.state === state.name;
      const shape = el('g', {class: `state-box${now ? ' now' : ''}${state.agent ? ' agent' : ''}`});
      shape.append(el('rect', {x, y, width: BOX.width, height: BOX.height, rx: 4}));
      shape.append(el('text', {x: x + 10, y: y + 17, class: 'name'}, short(state.name, 20)));
      const notes = [now ? 'now' : '', state.name === flow.start ? 'start' : '', state.end ? 'end' : '', state.agent ? 'one call is chosen' : ''];
      shape.append(el('text', {x: x + 10, y: y + 32, class: 'note'}, notes.filter(Boolean).join(' · ')));
      svg.append(shape);
    }
    $('graph').replaceChildren(svg);
  }

  function draw() {
    const name = $('which').value;
    if (!graph || !name) return;
    if (following) newest(runs, name);
    const kept = runs[name] || null, events = kept ? kept.events : [], slider = $('at');
    slider.max = events.length;
    if (following) slider.value = events.length;
    const count = Number(slider.value), seen = replay(events, count);
    $('title').textContent = `${name} · a dashed arrow or ${graph.workflows[name].on_error}: where an error continues`;
    $('place').textContent = where(connected, kept, count, following);
    drawGraph(name, seen);
    const said = [];
    let first = count;
    while (first > 0 && said.length < 60) {
      const told = say(events[--first]);
      if (told) said.unshift(row(told[0], `${{refused: 'REFUSED ', error: 'ERROR ', invalid_choice: 'NOT VALID '}[told[0]] || ''}${told[1]}`));
    }
    $('events').replaceChildren(...said);
    if (first > 0) $('events').prepend(row('old', 'Earlier lines are not shown here: go back, or see the tab Log.'));
    $('events').scrollTop = $('events').scrollHeight;
    const names = Object.keys(seen.saved).sort((a, b) => seen.saved[b].at - seen.saved[a].at);
    $('saved').replaceChildren(...names.map(key => {
      const [kind, word] = age(seen.saved[key], seen, count);
      const labels = seen.saved[key].labels.map(label => graph.labels[label] || label).join(', ') || 'no label';
      return row(`value ${kind}`, `${key}${word ? ` · ${word}` : ''}: ${labels}`);
    }));
    if (!names.length) $('saved').replaceChildren(row('old', 'Nothing is saved at this place.'));
  }

  function soon() {                                                                // many events at once are drawn once
    if (!waiting) { waiting = true; requestAnimationFrame(() => { waiting = false; draw(); }); }
  }
  function move(by) {
    following = false;
    $('at').value = Math.max(0, Math.min(Number($('at').max), Number($('at').value) + by));
    draw();
  }
  function stop() { clearInterval(playing); playing = null; $('play').textContent = 'Play'; }
  $('back').onclick = () => { stop(); move(-1); };
  $('forward').onclick = () => { stop(); move(1); };
  $('at').oninput = () => { stop(); following = false; draw(); };
  $('now').onclick = () => { stop(); following = true; draw(); };
  $('which').onchange = () => { stop(); following = true; draw(); };
  $('play').onclick = () => {
    if (playing) return stop();
    if (Number($('at').value) >= Number($('at').max)) { following = false; $('at').value = 0; }
    $('play').textContent = 'Pause';
    playing = setInterval(() => { if (Number($('at').value) >= Number($('at').max)) stop(); else move(1); }, 450);
  };

  function connect() {
    const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
    socket.onmessage = message => {
      const told = JSON.parse(message.data);
      if (told.runs) {                                                             // all there is: on connecting, and after a reset
        connected = true;
        for (const name of Object.keys(runs)) if (!told.runs.some(run => run.workflow === name)) delete runs[name];
        for (const run of told.runs) take(runs, run.workflow, run.run, run.events, following);
      } else {
        take(runs, told.workflow, told.run, [told.event], following);
        if (told.event.event === 'start' && following && graph) $('which').value = told.workflow;
      }
      soon();
    };
    socket.onclose = () => { connected = false; soon(); setTimeout(connect, 1500); };
  }
  fetch('/graph').then(answer => answer.json()).then(told => {
    graph = told;
    for (const name of Object.keys(graph.workflows)) {
      const option = document.createElement('option');
      option.value = option.textContent = name;
      $('which').append(option);
    }
    connect();
    draw();
  }).catch(() => { $('place').textContent = 'The workflows could not be read from the program. Load this page again.'; });
}

if (typeof module !== 'undefined') module.exports = {replay, age, say, place, take, newest, where};
