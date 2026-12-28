'use strict';

const $ = id => document.getElementById(id);
const STORE = 'importer.job';
const SPARE = 2 * 1024 ** 3; // the backend refuses below scan size + 2 GB
const STATUS_MS = 4000;
const JOB_MS = 1000;

const PHONE = {
  ready: ['iPhone ready', 'You can continue.'],
  locked: ['iPhone is locked or not trusted', 'Unlock the iPhone. If it asks "Trust This Computer?", tap Trust and enter your passcode. Keep the screen on.'],
  not_connected: ['No iPhone found', 'Plug the iPhone into this PC with a USB cable and unlock it. If it is already plugged in, unplug it and plug it in again.'],
  busy: ['iPhone is busy', 'Another job or app is using the phone. Wait for it to finish. If nothing is running, unplug the cable and plug it in again.'],
  offline: ['The importer app is not responding', 'Close it and open iPhone Importer again.']
};
const PHASE = {
  listing: 'Looking through the phone', copying: 'Copying files to this PC',
  verifying: 'Checking file sizes', sorting: 'Sorting into folders', done: 'Done'
};

let view = 'choose';
let session = null;       // {id, kind, scanId, start, end, dest}
let phone = null;         // last phone state
let defaultDest = '';
let scan = null;          // result of the finished scan
let jobActive = false;
let statusTimer = 0;
let jobTimer = 0;
let generation = 0;       // bumps whenever the watched job changes, so late replies are ignored
let posting = false;
let lastAnnounce = '';

/* ---------- helpers ---------- */

async function api(path, body) {
  const options = { cache: 'no-store' };
  if (body !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json', 'X-Importer': '1' };
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw Object.assign(new Error('Could not reach the importer app. Check that it is still running.'), { status: 0 });
  }
  let data = null;
  try { data = await response.json(); } catch { /* handled below */ }
  if (!response.ok || data === null) {
    const message = (data && data.error) || 'The app gave an unexpected reply (' + response.status + ').';
    throw Object.assign(new Error(message), { status: response.status });
  }
  return data;
}

function text(id, value) {
  const el = $(id);
  if (el.textContent !== value) el.textContent = value;
}
function note(id, value) {
  text(id, value || '');
  $(id).hidden = !value;
}
function make(tag, className, content) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (content !== undefined) el.textContent = content;
  return el;
}

const count = n => Number(n || 0).toLocaleString('en-IN');
const files = n => count(n) + (n === 1 ? ' file' : ' files');
function size(bytes) {
  let n = Number(bytes) || 0;
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return n.toFixed(i === 0 || n >= 100 ? 0 : 1) + ' ' + units[i];
}
function duration(seconds) {
  if (seconds === null || seconds === undefined || !isFinite(seconds)) return 'Estimating';
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + ' s';
  if (s < 3600) return Math.floor(s / 60) + ' min ' + (s % 60) + ' s';
  return Math.floor(s / 3600) + ' h ' + Math.round((s % 3600) / 60) + ' min';
}
function dayLabel(iso, withYear) {
  const date = new Date(iso + 'T00:00:00Z');
  if (isNaN(date)) return String(iso);
  const format = { day: 'numeric', month: 'short', timeZone: 'UTC' };
  if (withYear) format.year = 'numeric'; else format.weekday = 'short';
  return date.toLocaleDateString('en-GB', format);
}
const drive = path => (/^\s*([a-z]):/i.exec(path || '') || [, ''])[1].toUpperCase();

function save() {
  try {
    if (session) sessionStorage.setItem(STORE, JSON.stringify(session));
    else sessionStorage.removeItem(STORE);
  } catch { /* storage blocked: resume after reload is lost, nothing else */ }
}
function load() {
  try { return JSON.parse(sessionStorage.getItem(STORE)); } catch { return null; }
}

/* ---------- views ---------- */

function show(name, moveFocus = true) {
  const changed = view !== name;
  view = name;
  for (const v of ['choose', 'preview', 'progress', 'result']) $('view-' + v).hidden = v !== name;
  for (const li of document.querySelectorAll('.steps li')) {
    if (li.dataset.step === name) li.setAttribute('aria-current', 'step');
    else li.removeAttribute('aria-current');
  }
  if (name === 'choose' || name === 'preview') $('failures').hidden = true;
  if (changed && moveFocus) $(name + '-title').focus();
}

/* ---------- phone status ---------- */

function renderPhone(state, message) {
  phone = state;
  const [title, help] = PHONE[state] || ['Phone state unknown', 'Unplug the cable, plug it in again and unlock the iPhone.'];
  $('phone').dataset.state = state;
  text('phone-title', title);
  text('phone-help', help);
  text('phone-message', message || '');
  updateButtons();
}

function stopStatus() {
  clearTimeout(statusTimer);
  statusTimer = 0;
}

async function pollStatus() {
  stopStatus();
  if (jobActive || posting) return;
  const mine = generation;
  $('phone-retry').disabled = true;
  try {
    const status = await api('/api/status');
    if (mine !== generation || jobActive) return;
    $('demo').hidden = !status.demo;
    if (status.default_dest) {
      defaultDest = status.default_dest;
      if (!$('dest').value) { $('dest').value = defaultDest; $('dest2').value = defaultDest; checkDest(); }
    }
    renderPhone(status.phone, status.message);
  } catch (error) {
    if (mine !== generation || jobActive) return;
    renderPhone(error.status === 0 ? 'offline' : 'busy', error.message);
  }
  $('phone-retry').disabled = false;
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => { if (!document.hidden) pollStatus(); else statusTimer = 0; }, STATUS_MS);
}

/* ---------- choose and preview ---------- */

function phoneReason() {
  if (phone === 'ready') return '';
  if (phone === null) return 'Waiting for the phone check.';
  return (PHONE[phone] || ['The iPhone is not ready'])[0] + '. See the instructions above.';
}

function updateButtons() {
  const why = phoneReason();
  $('scan-btn').disabled = posting || !!why;
  note('scan-why', why);

  let block = why;
  let space = '';
  let spaceClass = 'note';
  if (scan) {
    const need = scan.bytes + SPARE;
    const measured = drive(defaultDest);
    const chosen = drive($('dest2').value);
    if (measured && chosen && measured !== chosen) {
      space = 'The free space shown is for drive ' + measured + ':, not ' + chosen + ':. It is checked again when the copy starts.';
      spaceClass = 'note warn';
    } else if (scan.free_bytes < need) {
      block = 'Not enough space: this needs ' + size(need) + ' free (' + size(scan.bytes) + ' of files plus 2 GB spare), but only ' +
        size(scan.free_bytes) + ' is free. Free up ' + size(need - scan.free_bytes) + ' or choose fewer days.';
    }
    if (!scan.files) block = 'There is nothing to copy for these days. Choose other dates.';
    else if (!$('dest2').value.trim()) block = 'Enter a destination folder.';
  }
  $('preview-space').className = spaceClass;
  note('preview-space', space);
  $('copy-btn').disabled = posting || !!block;
  note('copy-why', block);
}

function checkDest() {
  for (const [input, warning] of [['dest', 'choose-onedrive'], ['dest2', 'preview-onedrive']]) {
    note(warning, /onedrive/i.test($(input).value)
      ? 'This folder is inside OneDrive. OneDrive may upload everything and use up your cloud space. A folder outside OneDrive is safer.' : '');
  }
  updateButtons();
}

function bars(list, rows) {
  const max = Math.max(1, ...rows.map(r => r.files));
  list.replaceChildren(...rows.map(r => {
    const li = make('li');
    const track = make('span', 'track');
    const fill = make('span', 'fill');
    fill.style.width = (100 * r.files / max) + '%';
    track.setAttribute('aria-hidden', 'true');
    track.append(fill);
    li.append(make('span', '', r.label), track, make('span', 'value', files(r.files) + ', ' + size(r.bytes)));
    return li;
  }));
}

function renderPreview(result) {
  scan = result;
  text('preview-range', dayLabel(session.start, true) + ' to ' + dayLabel(session.end, true) + ' (IST)');
  text('pv-files', count(result.files));
  text('pv-bytes', size(result.bytes));
  text('pv-free', size(result.free_bytes));
  bars($('pv-days'), (result.by_day || []).map(d => ({ label: dayLabel(d.day), files: d.files, bytes: d.bytes })));
  bars($('pv-types'), (result.by_type || []).map(t => ({ label: String(t.type), files: t.files, bytes: t.bytes })));
  $('pv-charts').hidden = !result.files;
  $('dest2').value = session.dest;
  note('preview-error', '');
  show('preview');
  checkDest();
}

/* ---------- jobs ---------- */

function stopWatching() {
  generation++;
  clearTimeout(jobTimer);
  jobActive = false;
}

function watch() {
  stopWatching();
  stopStatus();
  jobActive = true;
  const isScan = session.kind === 'scan';
  text('progress-title', isScan ? "Checking what's there" : 'Copying to this PC');
  text('pr-phase', 'Starting');
  $('pr-bar').removeAttribute('value');
  for (const id of ['pr-files', 'pr-bytes', 'pr-speed', 'pr-eta']) text(id, '-');
  text('pr-message', '');
  note('pr-connection', '');
  note('notice', '');
  $('cancel-btn').disabled = false;
  $('failures').hidden = true;
  $('phone').hidden = true;
  lastAnnounce = '';
  show('progress');
  pollJob(generation);
}

async function pollJob(mine) {
  let job;
  try {
    job = await api('/api/jobs/' + encodeURIComponent(session.id));
  } catch (error) {
    if (mine !== generation) return;
    if (error.status === 404) return forget('The app no longer knows about that job, probably because it was restarted. ' +
      'Any files already copied are still on this PC. Run the same dates and folder again to continue.');
    note('pr-connection', error.message + ' Retrying.');
    jobTimer = setTimeout(() => pollJob(mine), JOB_MS * 2);
    return;
  }
  if (mine !== generation) return;
  note('pr-connection', '');
  renderFailures(job.failures);
  if (job.state === 'running') {
    renderProgress(job);
    jobTimer = setTimeout(() => pollJob(mine), JOB_MS);
  } else {
    finish(job);
  }
}

function renderProgress(job) {
  const phase = PHASE[job.phase] || 'Working';
  text('pr-phase', phase);
  // Bytes only describe the copy itself; other phases count files.
  const [done, total] = job.phase === 'copying' && job.bytes_total > 0
    ? [job.bytes_done, job.bytes_total] : [job.files_done, job.files_total];
  const bar = $('pr-bar');
  if (total > 0) bar.value = Math.min(1, done / total);
  else bar.removeAttribute('value');
  text('pr-files', job.files_total > 0 ? count(job.files_done) + ' of ' + count(job.files_total) : count(job.files_done));
  text('pr-bytes', job.bytes_total > 0 ? size(job.bytes_done) + ' of ' + size(job.bytes_total) : '-');
  const moving = job.phase === 'copying';
  text('pr-speed', moving && job.bytes_per_s > 0 ? size(job.bytes_per_s) + '/s' : '-');
  text('pr-eta', moving ? duration(job.eta_s) : '-');
  text('pr-message', job.message || '');
  // Announce phase changes and each further 10%, not every poll.
  const tenth = total > 0 ? Math.floor(10 * done / total) * 10 : null;
  const announce = phase + (tenth === null ? '' : ', ' + tenth + ' percent');
  if (announce !== lastAnnounce) { lastAnnounce = announce; text('live', announce); }
}

function renderFailures(failures) {
  const list = failures || [];
  $('failures').hidden = !list.length;
  if (!list.length) return;
  text('failures-title', files(list.length) + ' had a problem');
  const shown = list.slice(0, 200).map(f => make('li', '', f.name + ': ' + f.reason));
  if (list.length > 200) shown.push(make('li', '', 'and ' + count(list.length - 200) + ' more'));
  $('failures-list').replaceChildren(...shown);
}

function finish(job) {
  stopWatching();
  $('phone').hidden = false;
  renderPhone(null, '');
  text('phone-title', 'Checking your iPhone');
  text('phone-help', 'This can take a few seconds.');

  if (session.kind === 'scan' && job.state === 'done' && job.result) {
    renderPreview(job.result);
  } else if (session.kind === 'scan') {
    const message = job.state === 'cancelled' ? 'The check was cancelled.' : 'The check did not finish. ' + (job.message || '');
    session = null;
    save();
    show('choose');
    note('choose-error', message);
    renderFailures(job.failures);
  } else {
    renderResult(job);
  }
  pollStatus();
}

function renderResult(job) {
  const ok = job.state === 'done';
  const problems = (job.failures || []).length;
  text('result-title', ok ? (problems ? 'Finished with problems' : 'Copy finished')
    : job.state === 'cancelled' ? 'Copy cancelled' : 'Copy failed');
  text('rs-message', (ok ? '' : 'The copy is not complete. Files already copied stay on this PC, and trying again skips them. ') + (job.message || ''));
  const result = job.result;
  text('rs-dest', (result && result.dest) || session.dest);
  $('rs-counts').hidden = !result;
  if (result) {
    text('rs-camera', count(result.camera));
    text('rs-check', count(result.please_check));
    text('rs-shots', count(result.screenshots));
    text('rs-outside', count(result.outside_range));
  }
  $('retry-btn').hidden = ok && !problems;
  note('rs-error', '');
  show('result');
}

function forget(message) {
  stopWatching();
  if (session) { $('start').value = session.start; $('end').value = session.end; $('dest').value = session.dest; }
  session = null;
  scan = null;
  save();
  $('phone').hidden = false;
  note('notice', message);
  show('choose');
  checkDest();
  pollStatus();
}

async function begin(path, body, next, errorId) {
  if (posting) return;
  posting = true;
  stopStatus();
  generation++;
  note(errorId, '');
  note('notice', '');
  updateButtons();
  $('retry-btn').disabled = true;
  try {
    const reply = await api(path, body);
    session = Object.assign(next, { id: reply.job_id });
    if (session.kind === 'scan') { session.scanId = reply.job_id; scan = null; }
    save();
    posting = false;
    watch();
  } catch (error) {
    posting = false;
    note(errorId, error.message);
    pollStatus();
  }
  $('retry-btn').disabled = false;
  updateButtons();
}

/* ---------- events ---------- */

$('choose-form').addEventListener('submit', event => {
  event.preventDefault();
  const start = $('start').value;
  const end = $('end').value;
  const dest = $('dest').value.trim();
  const [problem, field] = !start ? ['Enter a start date.', 'start']
    : !end ? ['Enter an end date.', 'end']
    : end < start ? ['The end date is before the start date.', 'end']
    : !dest ? ['Enter a destination folder.', 'dest'] : ['', ''];
  note('choose-error', problem);
  if (problem) { $(field).focus(); return; }
  begin('/api/scan', { start, end }, { kind: 'scan', start, end, dest }, 'choose-error');
});

$('copy-btn').addEventListener('click', () => {
  const dest = $('dest2').value.trim();
  $('dest').value = dest;
  begin('/api/copy', { scan_id: session.scanId, dest }, Object.assign({}, session, { kind: 'copy', dest }), 'preview-error');
});

$('retry-btn').addEventListener('click', () => {
  begin('/api/copy', { scan_id: session.scanId, dest: session.dest }, Object.assign({}, session), 'rs-error');
});

$('cancel-btn').addEventListener('click', async () => {
  $('cancel-btn').disabled = true;
  text('live', 'Cancelling');
  try {
    await api('/api/jobs/' + encodeURIComponent(session.id) + '/cancel', {});
  } catch (error) {
    note('pr-connection', 'Could not cancel. ' + error.message);
    $('cancel-btn').disabled = false;
  }
});

$('open-btn').addEventListener('click', async () => {
  note('rs-error', '');
  try {
    await api('/api/open-folder', { job_id: session.id });
  } catch (error) {
    note('rs-error', error.message);
  }
});

for (const button of document.querySelectorAll('.restart')) {
  button.addEventListener('click', () => {
    forget('');
    $('start').focus();
  });
}

$('phone-retry').addEventListener('click', pollStatus);
$('dest').addEventListener('input', () => { $('dest2').value = $('dest').value; checkDest(); });
$('dest2').addEventListener('input', () => {
  $('dest').value = $('dest2').value;
  if (session) { session.dest = $('dest2').value; save(); }
  checkDest();
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !jobActive && !statusTimer && !$('phone-retry').disabled) pollStatus();
});

/* ---------- start ---------- */

session = load();
if (session && session.id) {
  $('start').value = session.start;
  $('end').value = session.end;
  $('dest').value = session.dest;
  $('dest2').value = session.dest;
  view = '';
  watch(); // a finished job goes straight on to its preview or result
} else {
  session = null;
  show('choose', false);
  updateButtons();
  pollStatus();
}

// Folder picker: only in the Windows app, where pywebview provides it.
function enableBrowse() {
  for (const [button, input] of [['browse', 'dest'], ['browse2', 'dest2']]) {
    $(button).hidden = false;
    $(button).addEventListener('click', async () => {
      const folder = await window.pywebview.api.pick_folder($(input).value.trim());
      if (folder) { $(input).value = folder; $(input).dispatchEvent(new Event('input')); }
    });
  }
}
if (window.pywebview && window.pywebview.api) enableBrowse();
else window.addEventListener('pywebviewready', enableBrowse, { once: true });
