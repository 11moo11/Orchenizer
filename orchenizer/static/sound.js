/* Interface sounds: tiny CC0 samples played through Web Audio. See static/sounds/README.txt for credits. */
(function () {
  const NAMES = ['down', 'up', 'hover', 'on', 'off', 'box', 'detent', 'tick', 'confirm', 'deny', 'chime'];
  const GAIN = {down: .6, up: .4, hover: .16, on: .55, off: .5, box: .55, detent: .7, tick: .45, confirm: .6, deny: .45, chime: .3};
  const bufs = {}, V = document.documentElement.dataset.v || '';
  let ctx = null, master = null;

  const enabled = () => localStorage.getItem('orch.snd') !== '0';
  const volume = () => Math.max(0, Math.min(1, (+(localStorage.getItem('orch.vol') || 60)) / 100));

  function init() {
    if (ctx) return ctx;
    const AC = window.AudioContext || window.webkitAudioContext; if (!AC) return null;
    ctx = new AC(); master = ctx.createGain(); master.connect(ctx.destination);
    NAMES.forEach(n => fetch('/static/sounds/' + n + '.wav' + (V ? '?v=' + V : '')).then(r => r.arrayBuffer())
      .then(b => new Promise((ok, no) => ctx.decodeAudioData(b, ok, no))).then(b => { bufs[n] = b; }).catch(() => {}));
    return ctx;
  }

  function play(name, o) {
    o = o || {};
    if (!enabled() || !init() || !bufs[name]) return;
    if (ctx.state === 'suspended') ctx.resume();
    const src = ctx.createBufferSource(), g = ctx.createGain();
    src.buffer = bufs[name];
    src.playbackRate.value = (o.rate || 1) * (o.still ? 1 : 0.97 + Math.random() * 0.06);   // a hair of variation, like real keys
    g.gain.value = (o.gain || 1) * (GAIN[name] || .5) * volume();
    src.connect(g); g.connect(master); src.start();
  }

  window.sfx = {
    play,
    get on() { return enabled(); },
    set(on) { if (!on) play('off', {still: true}); localStorage.setItem('orch.snd', on ? '1' : '0'); if (on) play('on', {still: true}); sync(); },
    setVolume(v) { localStorage.setItem('orch.vol', String(v)); },
  };

  const KEY = '.key, .toolbar button, .vkeys button, .kl, .tabs a, .snd';
  const blocked = el => el.disabled || el.getAttribute('aria-disabled') === 'true';
  let lastHover = 0, down = null;

  document.addEventListener('pointerover', e => {
    if (e.pointerType !== 'mouse') return;
    const k = e.target.closest && e.target.closest(KEY);
    if (!k || (e.relatedTarget && k.contains(e.relatedTarget)) || blocked(k)) return;
    const t = performance.now(); if (t - lastHover < 70) return; lastHover = t;
    play('hover');
  });
  document.addEventListener('pointerdown', e => {
    init(); if (ctx && ctx.state === 'suspended' && enabled()) ctx.resume();
    let b = e.target.closest && e.target.closest(KEY + ', button');
    if (!b && e.target.closest && e.target.closest('.toolbar')) {          // browsers swallow events on disabled buttons; find one under the pointer
      b = document.elementsFromPoint(e.clientX, e.clientY).find(x => x.tagName === 'BUTTON' && x.disabled); if (b) { play('deny'); return; }
    }
    if (!b || b.closest('.kn') || b.classList.contains('kl')) return;
    if (blocked(b)) { play('deny'); return; }
    down = b; play('down');
  }, true);
  document.addEventListener('pointerup', () => { if (down) { play('up'); down = null; } }, true);
  document.addEventListener('keydown', e => {
    if ((e.key === 'Enter' || e.key === ' ') && !e.repeat && e.target.matches && e.target.matches('button, a.key, .tabs a') && !blocked(e.target)) play('down');
  }, true);

  // check boxes
  document.addEventListener('change', e => {
    if (e.target.matches && e.target.matches('input[type=checkbox], input[type=radio]')) play('box', {rate: e.target.checked ? 1.06 : .9});
  });
  // faders tick as they pass each tenth
  let lastStep = {}, lastTick = 0;
  document.addEventListener('input', e => {
    const r = e.target; if (!r.matches || !r.matches('input[type=range]')) return;
    const step = Math.round(r.value / 10), t = performance.now();
    if (lastStep[r.id] === step || t - lastTick < 35) return;
    lastStep[r.id] = step; lastTick = t; play('tick', {rate: .8 + step * .05, still: true});
  });
  // filing something: the click can't be heard once the page has gone, so the next page plays it
  document.addEventListener('submit', e => {
    const b = e.submitter; if (b && b.id && /^btn(Approve|Re|Mb)$/.test(b.id)) sessionStorage.setItem('orch.sfx', 'confirm');
  });
  try { const p = sessionStorage.getItem('orch.sfx'); if (p) { sessionStorage.removeItem('orch.sfx'); init(); setTimeout(() => play(p, {still: true}), 350); } } catch (e) {}

  // the SOUND key on the faceplate and any controls on the settings page
  function sync() {
    document.querySelectorAll('.snd').forEach(b => { b.setAttribute('aria-pressed', enabled()); b.classList.toggle('lit', enabled()); });
    const c = document.getElementById('sndOn'); if (c) c.checked = enabled();
  }
  document.addEventListener('click', e => { const b = e.target.closest && e.target.closest('.snd'); if (b) sfx.set(!enabled()); });
  document.addEventListener('DOMContentLoaded', () => {
    sync(); init();
    const c = document.getElementById('sndOn'), v = document.getElementById('sndVol'), t = document.getElementById('sndTest');
    if (c) c.addEventListener('change', () => { localStorage.setItem('orch.snd', c.checked ? '1' : '0'); sync(); });
    if (v) { v.value = localStorage.getItem('orch.vol') || 60; v.addEventListener('input', () => sfx.setVolume(v.value)); }
    if (t) t.addEventListener('click', () => { ['down', 'up', 'detent', 'on', 'confirm', 'chime'].forEach((n, i) => setTimeout(() => play(n), i * 260)); });
  });
})();
