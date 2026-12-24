/* Agent Theater, trouble spotting for the Space view: reads one agent's recent actions and says if it looks stuck.
   Works for any moment, so a rewind shows the trouble as it was. The limits come from 134 real agents (Dec 2026):
   3 failures in a row or 4 in 10 happened to about 1 in 25 of them; the same call 4 times in 12 only to ones that were
   waiting on purpose (those calls carry no mark, see theater_tape.sign); a normal command ends within 10 minutes. */
(() => {
'use strict';
const MIN = 60000, LONG_CALL = 11 * MIN, SILENT = 10 * MIN;
const SLOW_BY_NATURE = new Set(['Agent', 'Task', 'Workflow', 'AskUserQuestion', 'ExitPlanMode', 'TaskOutput', 'Monitor']);
const mins = ms => Math.floor(ms / MIN) + ' minutes';
/* ev: the agent's actions, oldest first; ends: when it finished a turn; i: index of the last action at or before t */
function trouble(ev, ends, i, t) {
  if (i < 0) return null;
  let over = 0; for (let j = (ends || []).length - 1; j >= 0; j--) if (ends[j] <= t) { over = ends[j]; break; }
  if (over >= ev[i].ts) return null;                       // it finished what it was doing
  const calls = [];
  for (let j = i; j >= 0 && ev[j].ts > over && calls.length < 12; j--)      // only this job: trouble in one it finished is over
    if (ev[j].kind === 'tool') calls.unshift(ev[j]);
  const back = e => e.end && e.end <= t, done = calls.filter(back), bad = done.filter(e => e.x);
  let row = 0; while (row < done.length && done[done.length - 1 - row].x) row++;
  const ten = done.slice(-10).filter(e => e.x).length, lastBad = bad[bad.length - 1];
  if (row >= 3 || ten >= 4) return { kind: 'fail', word: 'Keeps failing', n: Math.max(row, ten), last: lastBad, since: (row >= 3 ? done[done.length - row] : done.slice(-10).find(e => e.x)).ts,
    text: (row >= 3 ? row + ' actions in a row went wrong.' : ten + ' of its last ' + Math.min(10, done.length) + ' actions went wrong.'), why: lastBad.x };
  const same = new Map(), wrote = new Map();
  calls.forEach((e, j) => {
    if (e.k) { if (!same.has(e.k)) same.set(e.k, []); same.get(e.k).push(j); }
    if (e.tool === 'Write' && e.file) { if (!wrote.has(e.file)) wrote.set(e.file, []); wrote.get(e.file).push(j); }
  });
  for (const js of same.values()) if (js.length >= 4) {
    // run, change something, run again is how work gets done: only a repeat with no change in between is a loop
    const changed = calls.slice(js[0], js[js.length - 1]).some(e => e.act === 'edit' && e.k !== calls[js[0]].k);
    if (!changed) return { kind: 'loop', word: 'Going in circles', n: js.length, since: calls[js[0]].ts, last: calls[js[js.length - 1]], text: 'It did the exact same thing ' + js.length + ' times in its last ' + calls.length + ' actions.', what: calls[js[0]] };
  }
  for (const js of wrote.values()) if (js.length >= 4) return { kind: 'loop', word: 'Going in circles', n: js.length, since: calls[js[0]].ts, last: calls[js[js.length - 1]], text: 'It wrote the same file from scratch ' + js.length + ' times in its last ' + calls.length + ' actions.', what: calls[js[0]] };
  const latest = Math.max(ev[i].ts, ...done.map(e => e.end));
  const open = calls.filter(e => e.c && !back(e) && !done.some(d => d.ts > e.ts));
  if (open.length) {
    const o = open[0], age = t - Math.max(o.ts, ...done.map(e => e.end));
    return age > LONG_CALL && !open.some(e => SLOW_BY_NATURE.has(e.tool)) ? { kind: 'quiet', word: 'Gone quiet', n: Math.floor(age / MIN), since: t - age, last: o, text: 'One action has been running for ' + mins(age) + '. It may be stuck, or waiting for a yes from you.', what: o } : null;
  }
  return t - latest > SILENT ? { kind: 'quiet', word: 'Gone quiet', n: Math.floor((t - latest) / MIN), since: latest, last: ev[i], text: 'It is in the middle of its work, but nothing new has come in for ' + mins(t - latest) + '.' } : null;
}
window.AgentWatch = { trouble };
})();
