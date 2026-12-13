// Fake api for a normal browser (no pywebview). Every name and number here is made up.
// index.html?demo=step1 .. step5 jumps to that step (README screenshot); ?demo=nodisk shows the help screen.
'use strict';
(function () {
  const demo = new URLSearchParams(location.search).get('demo');
  const GB = 1e9;
  const DISK = { number: 1, name: 'USB Disk 500 GB', serial: '', size: 500 * GB, bus: 'USB' };
  const TREE = [{
    name: 'Partition 1, NTFS, 500 GB', path: 'P1', size: 212 * GB, children: [
      { name: 'Holiday 2023', path: 'P1\\Holiday 2023', size: 38 * GB, children: [
        { name: 'Beach', path: 'P1\\Holiday 2023\\Beach', size: 21 * GB },
        { name: 'Hills', path: 'P1\\Holiday 2023\\Hills', size: 17 * GB }] },
      { name: 'Wedding', path: 'P1\\Wedding', size: 64 * GB },
      { name: 'Documents', path: 'P1\\Documents', size: 6.5 * GB },
      { name: 'Phone backup', path: 'P1\\Phone backup', size: 42 * GB },
      { name: 'Program Files', path: 'P1\\Program Files', size: 31 * GB },
      { name: 'Windows', path: 'P1\\Windows', size: 30.5 * GB }] }];
  const RESULTS = [
    { folder: 'Holiday 2023', saved: 3120, partly: 42, lost: 18, state: 'mostly' },
    { folder: 'Wedding', saved: 2210, partly: 0, lost: 0, state: 'saved' },
    { folder: 'Documents', saved: 940, partly: 3, lost: 1, state: 'mostly' },
    { folder: 'Phone backup', saved: 5400, partly: 380, lost: 1650, state: 'many_lost' }];
  const LOG = [
    '10:02:11 pass 1 forward at 12.40 GB  read error, skip 1 MB',
    '10:02:40 pass 1 forward at 48.02 GB  slow read 4.2 s, skip 1 MB',
    '10:05:03 disk dropped off, waiting... back after 1 min 05 s',
    '10:07:19 pass 2 reverse at 131.77 GB  read error, skip 2 MB'];

  // made-up disk map: mostly saved, a few retry/bad spots, the end not tried yet
  let seed = 11;
  const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  let squares = '';
  for (let i = 0; i < 800; i++) {
    const r = rnd();
    squares += i > 560 ? (r < 0.1 ? 'b' : 'n') : r < 0.05 ? 'y' : r < 0.07 ? 'r' : 'g';
  }

  const s = { step: 1, state: 'pick_disk', message: null, files_ready: 0, files_total: 0, photos_ready: 0,
    saved: 0, bad: 0, ask_pause: false, lang: 'en', scanTicks: 0 };
  const set = (step, state, extra) => Object.assign(s, { step, state, message: null }, extra || {});
  const ok = v => Promise.resolve(v === undefined ? null : v);

  const api = {
    status() {
      if (s.state === 'scanning' && ++s.scanTicks > 3) set(3, 'ticking');
      if (s.state === 'rescuing' && !demo && s.files_ready < s.files_total) {
        s.files_ready = Math.min(s.files_total, s.files_ready + 37);
        s.saved += 0.4 * GB;
        if (s.files_ready === s.files_total) set(5, 'done');
      }
      const notRead = Math.max(0, 212 * GB - s.saved - s.bad);
      return ok({
        step: s.step, state: s.state, message: s.message, disk: { name: DISK.name, size: DISK.size, bus: DISK.bus },
        files_ready: s.files_ready, files_total: s.files_total, photos_ready: s.photos_ready,
        bytes: { saved: s.saved, bad: s.bad, not_read: notRead }, time_left_s: 4 * 3600 + 1200, drops: 3,
        details: { pass: '2', pos: 131.77 * GB, speed_mbs: 18.4, errors: 214, squares },
        log: s.state === 'scanning' ? ['10:00:04 reading the file table, 4,812 files found'] : LOG,
        tree: s.step === 3 && s.state === 'ticking' ? TREE : null,
        results: s.step === 5 ? RESULTS : null,
        ask_pause: s.ask_pause,
      });
    },
    list_disks: () => ok(demo === 'nodisk' ? [] : [DISK]),
    pick_disk: () => ok(set(2, 'pick_place')),
    pick_folder: () => ok('D:\\Rescue'),
    check_place: () => ok({ ok: true, free: 1200 * GB, needs: DISK.size, same_disk: false, message: null }),
    start_scan: () => ok(set(3, 'scanning', { scanTicks: 0, files_total: 4812 })),
    set_ticks: () => ok(),
    start_rescue: () => ok(set(4, 'rescuing', { files_total: 13250, files_ready: 9870, saved: 141 * GB, bad: 1.2 * GB, photos_ready: 2315 })),
    pause: () => ok(set(4, 'paused', { ask_pause: false })),
    resume: () => ok(set(4, 'rescuing', { ask_pause: false })),
    open_files: () => ok(),
    save_list: () => ok('D:\\Rescue\\rescue-list.csv'),
    rescue_rest: () => ok(set(4, 'rescuing', { files_total: 15400 })),
    find_photos: () => ok((s.message = 'msg_photos_running', null)),
    make_image: () => ok((s.message = 'msg_image_done', null)),
    get_language: () => ok(s.lang),
    set_language: code => ok((s.lang = code, null)),
  };

  const jump = { step1: 'pick_disk', step2: 'pick_place', step3: 'ticking', step4: 'rescuing', step5: 'done', nodisk: 'pick_disk' };
  if (demo in jump) {
    const n = demo === 'nodisk' ? 1 : +demo.slice(4);
    if (n >= 4) api.start_rescue();
    set(n, jump[demo]);
    if (n === 5) Object.assign(s, { files_ready: 13250, saved: 198 * GB, photos_ready: 2980 });
  }

  // pywebview injects its own api; only fake one when it never shows up.
  setTimeout(() => {
    if (window.pywebview) return;
    window.pywebview = { api };
    window.dispatchEvent(new Event('pywebviewready'));
  }, demo ? 0 : 500);
})();
