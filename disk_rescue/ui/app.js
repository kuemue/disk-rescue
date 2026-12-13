// Disk Rescue window. Polls api.status() once a second and draws step 1-5 from it.
// Names in status() come from a damaged disk: every api value goes in as textContent, never as HTML.
'use strict';

let api = null;
let lang = 'en';
let last = null;          // last status()
let shownStep = 0;
let disks = [];
let pickedDisk = null;
let place = null;         // check_place() result for the chosen folder
let treeIndex = null;     // path -> {node, parent}
let ticked = new Set();
let dlgOpen = false;

const $ = id => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};

function t(key, vars) {
  const s = (I18N[lang] && I18N[lang][key]) || I18N.en[key] || key;
  return vars ? s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m)) : s;
}
// Messages from the api are i18n keys; an unknown one is shown as plain text.
const msg = m => (m && I18N.en[m] ? t(m) : m || '');

const num = n => Number(n || 0).toLocaleString('en-US');
function gb(bytes) {
  const b = bytes || 0;
  const x = b / 1e9;
  if (x >= 1000) return (x / 1000).toFixed(x >= 10000 ? 0 : 2) + ' TB';
  if (x >= 1) return (x >= 100 ? x.toFixed(0) : x >= 10 ? x.toFixed(1) : x.toFixed(2)) + ' GB';
  // Under 1 GB: MB or KB, so a small folder never reads "0.00 GB"
  const small = (v, unit) => (v >= 10 ? v.toFixed(0) : v.toFixed(1).replace(/\.0$/, '')) + ' ' + unit;
  return b >= 1e6 ? small(b / 1e6, 'MB') : small(b / 1e3, 'KB');
}
function gbGib(bytes) {
  const f = x => (x >= 100 ? x.toFixed(0) : x.toFixed(1));
  return f(bytes / 1e9) + ' GB (' + f(bytes / 2 ** 30) + ' GiB)';
}
function timeLeft(s) {
  if (s === null || s === undefined) return t('working_it_out');
  if (s < 3600) return t('about_minutes', { n: Math.max(1, Math.round(s / 60)) });
  if (s < 2 * 86400) return t('about_hours', { n: Math.round(s / 3600) });
  return t('about_days', { n: Math.round(s / 86400) });
}

async function call(name, ...args) {
  try {
    return await api[name](...args);
  } catch (e) {
    showError(String((e && e.message) || e));
    return null;
  }
}
function showError(text) {
  $('err').textContent = text;
  $('err').hidden = !text;
}

// ---------- language ----------
function applyLang() {
  document.documentElement.lang = lang;
  document.querySelectorAll('[data-i18n]').forEach(e => { e.textContent = t(e.dataset.i18n); });
  document.querySelectorAll('[data-lang]').forEach(b => b.classList.toggle('on', b.dataset.lang === lang));
  if (shownStep === 1) drawDisks();
  if (shownStep === 2) drawPlace();
  if (shownStep === 3) drawTickTotal();
  if (last) render(last);
}
document.querySelectorAll('[data-lang]').forEach(b => b.addEventListener('click', async () => {
  lang = b.dataset.lang;
  applyLang();
  if (api) await call('set_language', lang);
}));

// ---------- step 1 ----------
async function loadDisks() {
  disks = (await call('list_disks')) || [];
  pickedDisk = disks.length === 1 ? disks[0].number : null;
  drawDisks();
}
function drawDisks() {
  $('help-box').hidden = disks.length > 0;
  $('disks-box').hidden = disks.length === 0;
  const box = $('disks');
  box.replaceChildren();
  for (const d of disks) {
    const b = el('button', 'disk' + (d.number === pickedDisk ? ' sel' : ''));
    b.type = 'button';
    const info = el('div');
    info.append(el('b', '', d.name || t('unnamed_disk')), el('small', '', gbGib(d.size) + ' · ' + (d.bus || '')));
    b.append(el('span', 'dico'), info);
    b.addEventListener('click', () => { pickedDisk = d.number; drawDisks(); });
    box.append(b);
  }
  $('s1-next').disabled = pickedDisk === null;
}
$('look-again').addEventListener('click', loadDisks);
$('s1-next').addEventListener('click', () => call('pick_disk', pickedDisk));

// ---------- step 2 ----------
$('pick-folder').addEventListener('click', async () => {
  const path = await call('pick_folder');
  if (!path) return;
  place = Object.assign({ path }, (await call('check_place', path)) || {});
  drawPlace();
});
function drawPlace() {
  $('place').hidden = !place;
  $('s2-next').disabled = !(place && place.ok);
  $('s2-continue').hidden = !(place && place.ok && place.same_disk);
  if (!place) { $('place-note').hidden = true; return; }
  $('place-path').textContent = place.path;
  $('place-room').textContent = t('free_needs', { free: gb(place.free), needs: gb(place.needs) });
  const note = !place.ok ? msg(place.message) : place.free < place.needs ? t('s2_may_not_fit') : '';
  $('place-note').textContent = note;
  $('place-note').hidden = !note;
  $('place-note').classList.toggle('bad', !place.ok);
}
$('s2-next').addEventListener('click', () => call('start_scan'));
$('s2-continue').addEventListener('click', () => call('start_rescue'));

// ---------- step 3 ----------
function buildTree(tree) {
  treeIndex = new Map();
  ticked = new Set();
  const walk = (nodes, parent) => nodes.forEach(n => { treeIndex.set(n.path, { node: n, parent }); walk(n.children || [], n); });
  walk(tree, null);
  const box = $('tree');
  box.replaceChildren(...tree.map(n => foldRow(n, 0)));
  box.querySelectorAll('.tg:not(:disabled)').forEach(b => b.click());  // open the partitions: folders show at once
  drawTickTotal();
}
function foldRow(n, depth) {
  const wrap = el('div');
  const row = el('div', 'fold');
  row.style.paddingLeft = 8 + depth * 22 + 'px';
  const kids = n.children || [];
  const tg = el('button', 'tg', kids.length ? '▸' : '');
  tg.type = 'button';
  tg.disabled = !kids.length;
  const box = el('input');
  box.type = 'checkbox';
  box.dataset.path = n.path;
  box.setAttribute('aria-label', n.name);
  box.checked = ticked.has(n.path);
  box.addEventListener('change', () => tick(n, box.checked));
  const nm = el('span', 'nm', n.name);
  nm.title = n.path;
  row.append(tg, box, nm, el('span', 'sz', gb(n.size)));
  wrap.append(row);
  let sub = null;
  tg.addEventListener('click', () => {
    if (!sub) { sub = el('div'); sub.append(...kids.map(k => foldRow(k, depth + 1))); wrap.append(sub); }
    else sub.hidden = !sub.hidden;
    tg.textContent = sub.hidden ? '▸' : '▾';
  });
  return wrap;
}
// Ticking a folder ticks everything inside; unticking anything unticks the folders above it.
function tick(n, on) {
  const all = x => { on ? ticked.add(x.path) : ticked.delete(x.path); (x.children || []).forEach(all); };
  all(n);
  if (!on) for (let p = treeIndex.get(n.path).parent; p; p = treeIndex.get(p.path).parent) ticked.delete(p.path);
  document.querySelectorAll('#tree input[type=checkbox]').forEach(b => { b.checked = ticked.has(b.dataset.path); });
  drawTickTotal();
}
// The top-most ticked folders: what set_ticks gets.
function tickedTops() {
  const out = [];
  const walk = nodes => nodes.forEach(n => (ticked.has(n.path) ? out.push(n) : walk(n.children || [])));
  walk(last && last.tree ? last.tree : []);
  return out;
}
function drawTickTotal() {
  if (!treeIndex) return;
  const size = tickedTops().reduce((a, n) => a + (n.size || 0), 0);
  $('tick-total').textContent = t('s3_total', { size: gb(size) });
  const noRoom = !!(place && place.free !== undefined && size > place.free);
  $('tick-room').hidden = !noRoom;
  $('s3-start').disabled = size === 0 || noRoom;
}
$('s3-start').addEventListener('click', async () => {
  await call('set_ticks', tickedTops().map(n => n.path));
  await call('start_rescue');
});
$('s3-whole').addEventListener('click', () => call('start_rescue'));

// ---------- step 4 ----------
const mapCells = [];
for (let i = 0; i < 800; i++) mapCells.push(el('i', 'n'));
$('map').append(...mapCells);

$('det').addEventListener('change', () => {
  $('expert').hidden = !$('det').checked;
  $('simple').hidden = $('det').checked;
});
$('open-ready').addEventListener('click', () => call('open_files'));
$('pause-btn').addEventListener('click', () => openDialog());
$('resume-btn').addEventListener('click', () => call('resume'));

function openDialog() {
  $('dlg-text').textContent = t('dlg_text', { n: num(last ? last.files_ready : 0) });
  $('dlg').hidden = false;
  dlgOpen = true;
}
function closeDialog() { $('dlg').hidden = true; dlgOpen = false; }
$('dlg-pause').addEventListener('click', () => { closeDialog(); call('pause'); });
// When closing the window asked (ask_pause), "keep going" tells the api the window stays open.
$('dlg-keep').addEventListener('click', () => { const asked = last && last.ask_pause; closeDialog(); if (asked) call('resume'); });

function drawRescue(s) {
  const b = s.bytes || {};
  const total = (b.saved || 0) + (b.bad || 0) + (b.not_read || 0) || 1;
  $('r-files').textContent = t('files_ready', { n: num(s.files_ready), m: num(s.files_total) });
  $('r-sub').textContent = s.state === 'paused' ? t('r_paused') : t('r_sub', { left: gb(b.not_read) });
  $('r-msg').textContent = msg(s.message);
  $('r-msg').hidden = !s.message;
  $('m-g').style.width = (100 * (b.saved || 0)) / total + '%';
  $('m-r').style.width = (100 * (b.bad || 0)) / total + '%';
  $('m-n').style.width = (100 * (b.not_read || 0)) / total + '%';
  $('k-saved').textContent = t('saved_gb', { gb: gb(b.saved) });
  $('k-bad').textContent = t('bad_gb', { gb: gb(b.bad) });
  $('k-not').textContent = t('not_read_gb', { gb: gb(b.not_read) });
  $('f-time').textContent = s.state === 'paused' ? '-' : timeLeft(s.time_left_s);
  $('f-photos').textContent = num(s.photos_ready);
  $('f-drops').textContent = t('times', { n: num(s.drops) });
  $('pause-btn').hidden = s.state === 'paused';
  $('resume-btn').hidden = s.state !== 'paused';

  const d = s.details || {};
  const disk = s.disk || {};
  $('map-title').textContent = t('map_title', { size: gb(disk.size), sq: gb((disk.size || 0) / 800) });
  const sq = d.squares || '';
  for (let i = 0; i < 800; i++) {
    const c = 'gyrnb'.includes(sq[i]) && sq[i] ? sq[i] : 'n';
    if (mapCells[i].className !== c) mapCells[i].className = c;
  }
  $('d-pass').textContent = /^[1-5]$/.test(String(d.pass)) ? t('pass_of', { n: d.pass }) : String(d.pass || '-');
  $('d-speed').textContent = (d.speed_mbs || 0).toFixed(2) + ' MB/s';
  $('d-errors').textContent = num(d.errors);
  const log = $('log');
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = (s.log || []).join('\n');
  if (atEnd) log.scrollTop = log.scrollHeight;
}

// ---------- step 5 ----------
$('open-saved').addEventListener('click', () => call('open_files'));
$('save-list').addEventListener('click', async () => {
  const path = await call('save_list');
  if (path) { $('res-msg').textContent = t('list_saved', { path }); $('res-msg').hidden = false; }
});
$('rescue-rest').addEventListener('click', () => call('rescue_rest'));
$('find-photos').addEventListener('click', () => call('find_photos'));
$('make-image').addEventListener('click', () => call('make_image'));

const STATE_PILL = { saved: ['p-ok', 'st_saved'], mostly: ['p-dm', 'st_mostly'], many_lost: ['p-ls', 'st_many_lost'] };
function drawResults(s) {
  const b = s.bytes || {};
  $('res-sub').textContent = t('s5_sub', { saved: gb(b.saved) });
  if (s.message) { $('res-msg').textContent = msg(s.message); $('res-msg').hidden = false; }
  const rows = (s.results || []).map(r => {
    const tr = el('tr');
    const pill = STATE_PILL[r.state] || STATE_PILL.many_lost;
    const st = el('td');
    st.append(el('span', 'pill ' + pill[0], t(pill[1])));
    tr.append(el('td', '', r.folder), el('td', 'num', num(r.saved)), el('td', 'num', num(r.partly)),
      el('td', 'num', num(r.lost)), st);
    return tr;
  });
  $('res-rows').replaceChildren(...rows);
}

// ---------- the poll ----------
function render(s) {
  $('loading').hidden = true;
  const step = s.step || 1;
  document.querySelectorAll('.side .step').forEach(e => {
    const n = +e.dataset.s;
    e.className = 'step' + (n < step ? ' done' : n === step ? ' now' : '');
    e.querySelector('i').textContent = n < step ? '✓' : n;
  });
  document.querySelectorAll('[data-p]').forEach(p => { p.hidden = +p.dataset.p !== step; });
  showError(s.state === 'error' ? msg(s.message) || t('error_generic') : '');

  if (step !== shownStep) {
    if (step === 1) loadDisks();
    if (step === 2) { place = null; drawPlace(); }
    treeIndex = null;
    shownStep = step;
  }
  if (step === 3) {
    const scanning = s.state === 'scanning';
    $('scan-box').hidden = !scanning;
    $('tick-box').hidden = scanning || !(s.tree && s.tree.length);
    $('whole-box').hidden = scanning || !!(s.tree && s.tree.length);
    $('scan-found').textContent = t('s3_found', { n: num(s.files_total) });
    $('scan-last').textContent = (s.log || []).slice(-1)[0] || '';
    if (!scanning && s.tree && s.tree.length && !treeIndex) buildTree(s.tree);
  }
  if (step === 4) drawRescue(s);
  if (step === 5) drawResults(s);
  if (s.ask_pause && !dlgOpen) openDialog();
}

let busy = false;
async function poll() {
  if (busy) return;
  busy = true;
  try {
    last = await api.status();
    render(last);
  } catch (e) {
    showError(String((e && e.message) || e));
  } finally {
    busy = false;
  }
}

async function start() {
  if (api) return;
  api = window.pywebview.api;
  lang = (await call('get_language')) === 'ms' ? 'ms' : 'en';
  applyLang();
  await poll();
  setInterval(poll, 1000);
}
applyLang();
// pywebview fires 'pywebviewready' once the api is there; mock.js fires it too in a normal browser.
if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.status === 'function') start();
else window.addEventListener('pywebviewready', start);
