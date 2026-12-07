// The page in four steps: this script fills Project, Scenario and Approve, and shows one step at a time. The step Run is
// static/run.js. A text from the configuration or a value is put into the page as text. Two parts are HTML that the program
// draws, with every value escaped there: the answers to possible violations, and what the workflows displayed and
// asked. They are inserted as sent.
'use strict';
(async () => {
const $ = id => document.getElementById('fl-' + id), TOKEN = document.getElementById('fl').dataset.token;
const h = (tag, cls, ...kids) => { const e = document.createElement(tag); if (cls) e.className = cls; for (const k of kids.flat(3)) if (k != null && k !== false) e.append(k); return e; };
const get = async path => (await fetch(path)).json();
const post = async (path, name, value = '') => (await (await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'},
  body: new URLSearchParams({token: TOKEN, name, value})})).json()).message;
const KEPT = 'chaperone.step';                                  // the step in view, kept by this browser's tab while the page reloads itself
// An address that was typed, pasted or followed opens the first step. The page reloads itself after a
// choice, and keeps its step. An answer on the step Approve is a form: the program then names the step to come back to (`?step=3`, or the page's own `data-step`).
try {
  const named = +(new URLSearchParams(location.search).get('step') || document.getElementById('fl').dataset.step || 0);
  if ([1, 2, 3, 4].includes(named)) { sessionStorage.setItem(KEPT, named); history.replaceState(null, '', '/'); }
  else if ((performance.getEntriesByType('navigation')[0] || {}).type !== 'reload') sessionStorage.removeItem(KEPT);
} catch (e) { /* a browser that keeps nothing */ }
const stepNow = () => { try { return +sessionStorage.getItem(KEPT) || 1; } catch (e) { return 1; } };
function show(step) {
  try { sessionStorage.setItem(KEPT, step); } catch (e) { /* a browser that keeps nothing */ }
  for (const n of [1, 2, 3, 4]) $(String(n)).hidden = n !== step;
  document.querySelectorAll('#fl-steps button').forEach(b => b.classList.toggle('on', +b.dataset.step === step));
  if (step === 3) risks(); if (step === 4) talk();
}
const say = text => { $('msg').textContent = text; };
const [listed, graph, state] = await Promise.all([get('/flow/projects'), get('/graph'), get('/run/state')]);

// 1. Project
$('projects').replaceChildren(...listed.projects.map(p => { const card = h('button', 'fl-card' + (p.folder === listed.open ? ' on' : ''), h('b', null, p.name), p.description ? h('span', null, p.description) : null, h('span', 'fl-small', p.folder));
  card.onclick = async () => { const told = p.folder === listed.open ? '' : await post('/flow/project', p.folder); if (told) return say(told); try { sessionStorage.setItem(KEPT, 2); } catch (e) { /* nothing kept */ } location.reload(); };
  return card; }));

// 2. Scenario, and every value it sets or leaves at its default
$('scenarios').replaceChildren(...(graph.scenarios.length ? graph.scenarios.map(s => { const card = h('button', 'fl-card' + (s.name === state.scenario ? ' on' : ''), h('b', null, s.name), s.description ? h('span', null, s.description) : null, ...s.chooses.map(c => h('span', null, c.name + ': ' + c.value + (c.says ? ' ' + c.says : ''))), s.setup ? h('span', 'fl-small', 'setup ' + s.setup) : null);
  card.onclick = async () => { const told = await post('/run/scenario', s.name); if (told) return say(told); location.reload(); };
  return card; }) : [h('p', 'fl-small', 'This project lists no scenario.')]));
// The Continue buttons, at the top and bottom of the step, are enabled once a scenario is in force. The first scenario is in force
// at a start. A project with no scenarios has nothing to choose.
document.querySelectorAll('#fl-2 [data-next]').forEach(b => { b.disabled = graph.scenarios.length > 0 && !state.scenario; });
$('vh').hidden = !state.every_value.length;
$('values').replaceChildren(...state.every_value.map(v => { const plain = ['string', 'number', 'boolean'].includes(typeof v.value) || Array.isArray(v.value) && v.value.every(x => typeof x !== 'object');
  // A value with `one_of` (system.yaml) is a choice among those; each is said with what the setup says of the tool of that name, if any.
  const field = h(v.one_of ? 'select' : plain ? 'input' : 'textarea');
  if (v.one_of) field.replaceChildren(...v.one_of.map(o => { const option = h('option', null, o.value + (o.says ? ' ' + o.says : '')); option.value = String(o.value); return option; }));
  field.value = !plain ? JSON.stringify(v.value, null, 1) : Array.isArray(v.value) ? v.value.join(', ') : String(v.value); if (!plain) field.rows = 7;
  field.disabled = state.initialized && !v.editable;
  field.onchange = async () => { const told = await post('/run/value', v.name, field.value); say(told); if (v.one_of && !told) location.reload(); };     // a choice can change the banner and the cards
  return h('label', 'fl-value', h('b', null, v.name), v.description ? h('span', 'fl-small', v.description) : null, field,
           h('span', 'fl-small', (v.adds.length ? 'labels: ' + v.adds.map(l => graph.labels[l] || l).join(', ') : 'no label') + (plain ? '' : ' · typed as JSON'))); }));

// 3. Approve, the pre-run check: its first button goes on to Run, and says what is in the way while a possible violation is unresolved
async function risks() { const r = await get('/flow/risks'); $('risks').innerHTML = r.html; $('begin').disabled = r.open > 0; $('reset').disabled = !r.added;
  $('blockall').hidden = !r.open;
  $('begin').textContent = r.open ? 'Address possible violations to continue' : 'Continue to Run'; }
// The detailed form: a link with `data-show` opens and closes the `data-panel` of the same name.
$('risks').addEventListener('click', e => { const b = e.target.closest('[data-show]'); if (!b) return;
  const part = $('risks').querySelector('[data-panel="' + b.dataset.show + '"]'); if (part) { part.hidden = !part.hidden; b.classList.toggle('on', !part.hidden); } });
$('begin').onclick = async () => { const told = await post('/flow/begin', ''); if (told) return say(told); try { sessionStorage.setItem(KEPT, 4); } catch (e) { /* nothing kept */ } location.reload(); };

// 4. Run: what the workflows displayed and asked, above the drawing; drawn again when it changes
let seen = null;
async function talk() { const t = await get('/flow/talk'); if (t.version === seen) return; seen = t.version; $('talk').innerHTML = t.html; }
setInterval(() => { if (stepNow() === 4) talk().catch(() => {}); }, 1500);

document.querySelectorAll('#fl-steps button').forEach(b => b.onclick = () => { say(''); show(+b.dataset.step); });
document.querySelectorAll('[data-next]').forEach(b => b.onclick = () => { say(''); show(+b.dataset.next); });
show(stepNow());
})();
