{% load i18n %}
/* SongLib audio player — one global "tape deck" bar.
 *
 * Pages declare tracks with Django's json_script filter, using an element id
 * that ends in "Tracks" (e.g. id="songTracks")
 * and play buttons with data-play="<id>". Buttons inside the same [data-queue]
 * container form the play queue. State survives page navigation through
 * sessionStorage (best effort: if the browser blocks autoplay, the track is
 * restored paused at the same position).
 */
(function () {
  'use strict';
  var SL = window.SongLib = window.SongLib || {};
  var T = {
    play: "{% filter escapejs %}{% trans 'Play' %}{% endfilter %}",
    pause: "{% filter escapejs %}{% trans 'Pause' %}{% endfilter %}",
    error: "{% filter escapejs %}{% trans 'This recording could not be played.' %}{% endfilter %}"
  };

  var root = document.getElementById('player');
  if (!root) return;

  var audio = document.getElementById('playerAudio');
  var el = {
    title: document.getElementById('playerTitle'),
    label: document.getElementById('playerLabel'),
    context: document.getElementById('playerContext'),
    disc: document.getElementById('playerDisc'),
    current: document.getElementById('playerCurrent'),
    duration: document.getElementById('playerDuration'),
    wave: document.getElementById('playerWave'),
    canvas: document.getElementById('playerCanvas'),
    hover: document.getElementById('playerHover'),
    toggle: document.getElementById('playerToggle'),
    speed: document.getElementById('playerSpeed'),
    loop: document.getElementById('playerLoop'),
    download: document.getElementById('playerDownload')
  };

  var persist = root.dataset.persist !== '0';
  var STORE = 'songlib-player-v1';
  var RATES = [1, 1.1, 1.25, 0.75, 0.9];
  var tracks = {};
  var queue = [];
  var index = -1;
  var rate = 1;
  var raf = null;
  var lastSave = 0;
  var scrubbing = false;

  // ── helpers ────────────────────────────────────────────────────────
  function fmt(sec) {
    if (!isFinite(sec) || sec < 0) sec = 0;
    sec = Math.floor(sec);
    var h = Math.floor(sec / 3600);
    var m = Math.floor((sec % 3600) / 60);
    var s = sec % 60;
    var ss = (s < 10 ? '0' : '') + s;
    if (h) return h + ':' + (m < 10 ? '0' : '') + m + ':' + ss;
    return m + ':' + ss;
  }

  function clamp(v) { return Math.max(0, Math.min(1, v)); }

  function current() { return queue[index] || null; }

  function duration() {
    var t = current();
    if (isFinite(audio.duration) && audio.duration > 0) return audio.duration;
    return (t && t.duration) || 0;
  }

  function accent() {
    return getComputedStyle(root).getPropertyValue('--deck-accent').trim() || '#e0ad5c';
  }

  function register(list) {
    (list || []).forEach(function (t) { if (t && t.id) tracks[t.id] = t; });
  }

  function registerFromDom(scope) {
    (scope || document).querySelectorAll('script[type="application/json"][id$="Tracks"]').forEach(function (node) {
      try { register(JSON.parse(node.textContent)); } catch (e) { /* ignore */ }
    });
  }

  // ── rendering ──────────────────────────────────────────────────────
  function draw() {
    var c = el.canvas;
    var w = c.clientWidth;
    var h = c.clientHeight;
    if (!w || !h) return;
    var dpr = window.devicePixelRatio || 1;
    if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
      c.width = Math.round(w * dpr);
      c.height = Math.round(h * dpr);
    }
    var ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    var t = current();
    var dur = duration();
    var p = dur ? clamp(audio.currentTime / dur) : 0;
    var playedX = p * w;
    var played = accent();
    var rest = 'rgba(243, 237, 229, 0.22)';
    var buffered = 'rgba(243, 237, 229, 0.34)';
    var bufEnd = 0;
    try {
      if (audio.buffered.length && dur) bufEnd = audio.buffered.end(audio.buffered.length - 1) / dur * w;
    } catch (e) { bufEnd = 0; }

    var peaks = (t && t.peaks) || [];
    if (!peaks.length) {
      var y = h / 2 - 1.5;
      ctx.fillStyle = rest;
      ctx.fillRect(0, y, w, 3);
      ctx.fillStyle = buffered;
      ctx.fillRect(0, y, bufEnd, 3);
      ctx.fillStyle = played;
      ctx.fillRect(0, y, playedX, 3);
      ctx.beginPath();
      ctx.arc(Math.max(4, playedX), h / 2, 5, 0, Math.PI * 2);
      ctx.fill();
      return;
    }

    var step = 3;
    var bar = 2;
    var n = Math.max(1, Math.floor(w / step));
    var len = peaks.length;
    for (var i = 0; i < n; i++) {
      var a = Math.floor(i * len / n);
      var b = Math.max(a + 1, Math.floor((i + 1) * len / n));
      var v = 0;
      for (var j = a; j < b && j < len; j++) if (peaks[j] > v) v = peaks[j];
      var bh = Math.max(2, v * (h - 4));
      var x = i * step;
      ctx.fillStyle = x < playedX ? played : (x < bufEnd ? buffered : rest);
      ctx.fillRect(x, (h - bh) / 2, bar, bh);
    }
  }

  function syncTime() {
    var dur = duration();
    el.current.textContent = fmt(audio.currentTime);
    el.duration.textContent = fmt(dur);
    var pct = dur ? clamp(audio.currentTime / dur) * 100 : 0;
    el.wave.setAttribute('aria-valuenow', Math.round(pct));
    var t = current();
    if (t) {
      document.querySelectorAll('[data-rec="' + t.id + '"] .rec-wave').forEach(function (w) {
        w.style.setProperty('--p', pct.toFixed(2) + '%');
      });
    }
    draw();
  }

  function syncRows() {
    var t = current();
    var playing = !audio.paused && !audio.ended;
    document.querySelectorAll('[data-rec]').forEach(function (row) {
      var is = !!t && String(t.id) === row.dataset.rec;
      row.classList.toggle('is-current', is);
      row.classList.toggle('is-playing', is && playing);
      if (!is) {
        var w = row.querySelector('.rec-wave');
        if (w) w.style.setProperty('--p', '0%');
      }
    });
    document.querySelectorAll('[data-play]').forEach(function (b) {
      var is = !!t && String(t.id) === b.dataset.play && playing;
      b.setAttribute('aria-pressed', is ? 'true' : 'false');
    });
  }

  function setPlaying(on) {
    root.classList.toggle('is-playing', on);
    document.body.classList.toggle('player-playing', on);
    el.toggle.setAttribute('aria-label', on ? T.pause : T.play);
    if ('mediaSession' in navigator) navigator.mediaSession.playbackState = on ? 'playing' : 'paused';
    if (on) loop(); else if (raf) { cancelAnimationFrame(raf); raf = null; }
    syncRows();
  }

  function loop() {
    if (raf) cancelAnimationFrame(raf);
    var tick = function () {
      syncTime();
      raf = audio.paused ? null : requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
  }

  function showMeta(t) {
    el.title.textContent = t.title || '—';
    el.title.title = t.title || '';
    el.label.textContent = t.label || '';
    el.label.dataset.tone = t.tone || 'reference';
    el.disc.dataset.tone = t.tone || 'reference';
    el.context.textContent = t.context || '';
    el.context.classList.remove('player-error');
    if (t.download) {
      el.download.href = t.download;
      el.download.hidden = false;
    } else {
      el.download.hidden = true;
    }
    if ('mediaSession' in navigator && window.MediaMetadata) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.title || '',
        artist: t.context || '',
        album: t.label || 'SongLib'
      });
    }
  }

  function show() {
    root.hidden = false;
    document.body.classList.add('has-player');
    requestAnimationFrame(draw);
  }

  // ── playback ───────────────────────────────────────────────────────
  function load(opts) {
    var t = current();
    if (!t) return;
    opts = opts || {};
    showMeta(t);
    audio.src = t.src;
    audio.playbackRate = rate;
    var startAt = opts.time || 0;
    if (!startAt && opts.fraction && t.duration) startAt = opts.fraction * t.duration;
    if (startAt) {
      var apply = function () {
        try { audio.currentTime = startAt; } catch (e) { /* ignore */ }
        audio.removeEventListener('loadedmetadata', apply);
      };
      audio.addEventListener('loadedmetadata', apply);
    } else if (opts.fraction) {
      var applyF = function () {
        if (isFinite(audio.duration)) audio.currentTime = opts.fraction * audio.duration;
        audio.removeEventListener('loadedmetadata', applyF);
      };
      audio.addEventListener('loadedmetadata', applyF);
    }
    show();
    syncTime();
    syncRows();
  }

  function start() {
    root.classList.add('is-loading');
    var p = audio.play();
    if (p && p.catch) {
      p.catch(function () {
        root.classList.remove('is-loading');
        setPlaying(false);
      });
    }
  }

  function playIds(ids, i, opts) {
    var list = ids.map(function (id) { return tracks[id]; }).filter(Boolean);
    if (!list.length) return;
    queue = list;
    index = Math.max(0, Math.min(i || 0, list.length - 1));
    load(opts);
    start();
    save(true);
  }

  function toggle() {
    if (!current()) return;
    if (audio.paused) start(); else audio.pause();
  }

  function go(delta) {
    if (!queue.length) return;
    if (delta < 0 && audio.currentTime > 3) {
      audio.currentTime = 0;
      return;
    }
    var next = index + delta;
    if (next < 0 || next >= queue.length) return;
    index = next;
    load();
    start();
    save(true);
  }

  function seekFraction(f) {
    var dur = duration();
    if (!dur) return;
    audio.currentTime = clamp(f) * dur;
    syncTime();
  }

  function skip(sec) {
    var dur = duration();
    audio.currentTime = Math.max(0, Math.min(dur || Infinity, audio.currentTime + sec));
    syncTime();
  }

  function close() {
    audio.pause();
    audio.removeAttribute('src');
    audio.load();
    queue = [];
    index = -1;
    root.hidden = true;
    document.body.classList.remove('has-player', 'player-playing');
    syncRows();
    try { sessionStorage.removeItem(STORE); } catch (e) { /* ignore */ }
  }

  // ── persistence ────────────────────────────────────────────────────
  function save(force) {
    if (!persist || !current()) return;
    var now = Date.now();
    if (!force && now - lastSave < 1000) return;
    lastSave = now;
    try {
      sessionStorage.setItem(STORE, JSON.stringify({
        queue: queue,
        index: index,
        time: audio.currentTime || 0,
        playing: !audio.paused && !audio.ended,
        rate: rate,
        loop: audio.loop
      }));
    } catch (e) { /* storage unavailable */ }
  }

  function restore() {
    if (!persist) return;
    var state = null;
    try { state = JSON.parse(sessionStorage.getItem(STORE) || 'null'); } catch (e) { state = null; }
    if (!state || !state.queue || !state.queue.length) return;
    queue = state.queue;
    index = Math.max(0, Math.min(state.index || 0, queue.length - 1));
    register(queue);
    rate = state.rate || 1;
    audio.loop = !!state.loop;
    el.speed.textContent = rate + '×';
    el.loop.setAttribute('aria-pressed', audio.loop ? 'true' : 'false');
    load({ time: state.time || 0 });
    if (state.playing) start();
  }

  // ── events ─────────────────────────────────────────────────────────
  audio.addEventListener('play', function () { setPlaying(true); save(true); });
  audio.addEventListener('playing', function () { root.classList.remove('is-loading'); setPlaying(true); });
  audio.addEventListener('pause', function () { root.classList.remove('is-loading'); setPlaying(false); save(true); syncTime(); });
  audio.addEventListener('waiting', function () { root.classList.add('is-loading'); });
  audio.addEventListener('canplay', function () { root.classList.remove('is-loading'); });
  audio.addEventListener('loadedmetadata', syncTime);
  audio.addEventListener('progress', draw);
  audio.addEventListener('timeupdate', function () { if (audio.paused) syncTime(); save(false); });
  audio.addEventListener('ended', function () {
    if (index < queue.length - 1) { go(1); return; }
    setPlaying(false);
    save(true);
  });
  audio.addEventListener('error', function () {
    if (!audio.getAttribute('src')) return;
    root.classList.remove('is-loading');
    setPlaying(false);
    el.context.textContent = T.error;
    el.context.classList.add('player-error');
  });

  root.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-act]');
    if (!btn) return;
    var act = btn.dataset.act;
    if (act === 'toggle') toggle();
    else if (act === 'prev') go(-1);
    else if (act === 'next') go(1);
    else if (act === 'back') skip(-10);
    else if (act === 'fwd') skip(10);
    else if (act === 'close') close();
    else if (act === 'speed') {
      rate = RATES[(RATES.indexOf(rate) + 1) % RATES.length];
      audio.playbackRate = rate;
      el.speed.textContent = rate + '×';
      save(true);
    } else if (act === 'loop') {
      audio.loop = !audio.loop;
      el.loop.setAttribute('aria-pressed', audio.loop ? 'true' : 'false');
      save(true);
    }
  });

  function waveFraction(e) {
    var r = el.wave.getBoundingClientRect();
    return clamp((e.clientX - r.left) / r.width);
  }

  el.wave.addEventListener('pointerdown', function (e) {
    scrubbing = true;
    el.wave.setPointerCapture(e.pointerId);
    seekFraction(waveFraction(e));
  });
  el.wave.addEventListener('pointermove', function (e) {
    var f = waveFraction(e);
    el.hover.style.left = (f * 100) + '%';
    if (scrubbing) seekFraction(f);
  });
  el.wave.addEventListener('pointerup', function () { scrubbing = false; save(true); });
  el.wave.addEventListener('pointercancel', function () { scrubbing = false; });
  el.wave.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowLeft') { e.preventDefault(); skip(-5); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); skip(5); }
  });

  function queueIdsFor(node, id) {
    var scope = node.closest('[data-queue]');
    if (!scope) return [id];
    var ids = [];
    scope.querySelectorAll('[data-play]').forEach(function (b) {
      var v = parseInt(b.dataset.play, 10);
      if (tracks[v] && ids.indexOf(v) === -1) ids.push(v);
    });
    return ids.length ? ids : [id];
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-play]');
    if (btn) {
      e.preventDefault();
      var id = parseInt(btn.dataset.play, 10);
      var t = current();
      if (t && t.id === id) { toggle(); return; }
      var ids = queueIdsFor(btn, id);
      playIds(ids, ids.indexOf(id));
      return;
    }
    var all = e.target.closest('[data-play-all]');
    if (all) {
      e.preventDefault();
      var scope = document.querySelector(all.dataset.playAll);
      if (!scope) return;
      var list = [];
      scope.querySelectorAll('[data-play]').forEach(function (b) {
        var v = parseInt(b.dataset.play, 10);
        if (tracks[v] && list.indexOf(v) === -1) list.push(v);
      });
      if (list.length) playIds(list, 0);
      return;
    }
    var seek = e.target.closest('[data-seek]');
    if (seek) {
      var sid = parseInt(seek.dataset.seek, 10);
      var r = seek.getBoundingClientRect();
      var f = clamp((e.clientX - r.left) / r.width);
      var cur = current();
      if (cur && cur.id === sid) { seekFraction(f); if (audio.paused) start(); return; }
      var qids = queueIdsFor(seek, sid);
      playIds(qids, qids.indexOf(sid), { fraction: f });
    }
  });

  document.addEventListener('keydown', function (e) {
    if (root.hidden || e.defaultPrevented) return;
    if (e.target !== document.body) return;
    if (e.code === 'Space' || e.key === ' ') { e.preventDefault(); toggle(); }
  });

  window.addEventListener('pagehide', function () { save(true); });
  window.addEventListener('resize', draw);

  if ('mediaSession' in navigator) {
    var ms = navigator.mediaSession;
    var handlers = {
      play: function () { start(); },
      pause: function () { audio.pause(); },
      previoustrack: function () { go(-1); },
      nexttrack: function () { go(1); },
      seekbackward: function () { skip(-10); },
      seekforward: function () { skip(10); },
      seekto: function (d) { if (d && isFinite(d.seekTime)) audio.currentTime = d.seekTime; }
    };
    Object.keys(handlers).forEach(function (k) {
      try { ms.setActionHandler(k, handlers[k]); } catch (e) { /* unsupported */ }
    });
  }

  SL.player = {
    register: register,
    registerFromDom: registerFromDom,
    playIds: playIds,
    toggle: toggle,
    current: current,
    refresh: function () { registerFromDom(); syncRows(); syncTime(); }
  };

  registerFromDom();
  if (root.dataset.standalone === '1') root.classList.add('is-standalone');
  restore();
  syncRows();
})();
