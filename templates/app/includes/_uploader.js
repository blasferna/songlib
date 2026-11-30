{% load i18n %}
/* Recording uploader: drop/choose audio files or record with the microphone,
 * compute a waveform in the browser, then upload straight to storage
 * (presigned S3 POST, or the local endpoint in development). */
(function () {
  'use strict';
  var T = {
    notAudio: "{% filter escapejs %}{% trans 'Only audio files can be uploaded:' %}{% endfilter %}",
    tooLarge: "{% filter escapejs %}{% trans 'File is too large:' %}{% endfilter %}",
    preparing: "{% filter escapejs %}{% trans 'Preparing…' %}{% endfilter %}",
    finishing: "{% filter escapejs %}{% trans 'Finishing…' %}{% endfilter %}",
    done: "{% filter escapejs %}{% trans 'Uploaded' %}{% endfilter %}",
    failed: "{% filter escapejs %}{% trans 'Upload failed' %}{% endfilter %}",
    network: "{% filter escapejs %}{% trans 'Network error' %}{% endfilter %}",
    upload: "{% filter escapejs %}{% trans 'Upload' %}{% endfilter %}",
    retry: "{% filter escapejs %}{% trans 'Retry' %}{% endfilter %}",
    remove: "{% filter escapejs %}{% trans 'Remove' %}{% endfilter %}",
    title: "{% filter escapejs %}{% trans 'Title' %}{% endfilter %}",
    type: "{% filter escapejs %}{% trans 'Type' %}{% endfilter %}",
    voice: "{% filter escapejs %}{% trans 'Voice part' %}{% endfilter %}",
    song: "{% filter escapejs %}{% trans 'Song' %}{% endfilter %}",
    fullShow: "{% filter escapejs %}{% trans 'Full show' %}{% endfilter %}",
    date: "{% filter escapejs %}{% trans 'Date' %}{% endfilter %}",
    uploadAll: "{% filter escapejs %}{% trans 'Upload all' %}{% endfilter %}",
    ready: "{% filter escapejs %}{% trans 'Ready' %}{% endfilter %}",
    recording: "{% filter escapejs %}{% trans 'Recording' %}{% endfilter %}",
    takeName: "{% filter escapejs %}{% trans 'Take' %}{% endfilter %}",
    micDenied: "{% filter escapejs %}{% trans 'Microphone access was denied or is not available.' %}{% endfilter %}",
    unsupported: "{% filter escapejs %}{% trans 'This browser cannot record audio.' %}{% endfilter %}",
    keepOpen: "{% filter escapejs %}{% trans 'Keep this screen open while recording.' %}{% endfilter %}",
    leave: "{% filter escapejs %}{% trans 'Uploads in progress will be lost.' %}{% endfilter %}"
  };
  var AUDIO_EXT = /\.(mp3|m4a|aac|wav|ogg|oga|opus|flac|webm|weba|aif|aiff)$/i;
  var PEAK_COUNT = 600;
  var DECODE_LIMIT = 60 * 1024 * 1024;

  function csrf() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : '';
  }

  function toast(msg, kind) {
    if (window.SongLib && window.SongLib.toast) window.SongLib.toast(msg, kind);
  }

  function postJSON(url, body) {
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(data.error || T.failed);
        return data;
      });
    });
  }

  function h(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'text') node.textContent = attrs[k];
      else if (k === 'className') node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) node.appendChild(c); });
    return node;
  }

  function select(name, options, value) {
    var s = h('select', { className: 'form-control', name: name });
    options.forEach(function (o) {
      var opt = h('option', { value: o.value === null ? '' : o.value, text: o.label });
      if (String(o.value) === String(value)) opt.selected = true;
      s.appendChild(opt);
    });
    return s;
  }

  function field(label, control, cls) {
    return h('div', { className: 'form-group ' + (cls || '') }, [
      h('label', { text: label }),
      control
    ]);
  }

  function isAudio(file) {
    return (file.type && file.type.indexOf('audio/') === 0) || AUDIO_EXT.test(file.name || '');
  }

  function niceTitle(name) {
    return (name || '').replace(/\.[^.]+$/, '').replace(/[_]+/g, ' ').replace(/\s+/g, ' ').trim();
  }

  // ── analysis (duration + waveform peaks) ───────────────────────────
  function mediaDuration(file) {
    return new Promise(function (resolve, reject) {
      var a = document.createElement('audio');
      var url = URL.createObjectURL(file);
      var done = function (ok) {
        URL.revokeObjectURL(url);
        if (ok && isFinite(a.duration) && a.duration > 0) resolve(a.duration); else reject();
      };
      a.preload = 'metadata';
      a.onloadedmetadata = function () { done(true); };
      a.onerror = function () { done(false); };
      setTimeout(function () { done(false); }, 15000);
      a.src = url;
    });
  }

  function peaksFromChannels(channels, length, n) {
    var block = Math.max(1, Math.floor(length / n));
    var stride = Math.max(1, Math.floor(block / 400));
    var out = [];
    var top = 0;
    for (var i = 0; i < n; i++) {
      var start = i * block;
      var end = Math.min(length, start + block);
      var peak = 0;
      for (var j = start; j < end; j += stride) {
        for (var c = 0; c < channels.length; c++) {
          var v = channels[c][j];
          if (v < 0) v = -v;
          if (v > peak) peak = v;
        }
      }
      out.push(peak);
      if (peak > top) top = peak;
    }
    return out.map(function (v) { return top ? +Math.pow(v / top, 0.85).toFixed(3) : 0; });
  }

  function decodePeaks(file) {
    var Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!Ctx || file.size > DECODE_LIMIT || !file.arrayBuffer) return Promise.reject();
    return file.arrayBuffer().then(function (buf) {
      return new Promise(function (resolve, reject) {
        var ctx;
        try { ctx = new Ctx(1, 1, 8000); } catch (e) { ctx = new Ctx(1, 1, 44100); }
        var settled = false;
        var ok = function (ab) {
          if (settled) return;
          settled = true;
          var chans = [];
          for (var c = 0; c < ab.numberOfChannels; c++) chans.push(ab.getChannelData(c));
          var n = Math.min(PEAK_COUNT, ab.length);
          resolve({ peaks: peaksFromChannels(chans, ab.length, n), duration: ab.duration });
        };
        var fail = function () { if (!settled) { settled = true; reject(); } };
        var p = ctx.decodeAudioData(buf, ok, fail);
        if (p && p.then) p.then(ok, fail);
      });
    });
  }

  function analyse(file, known) {
    known = known || {};
    var dur = known.duration ? Promise.resolve(known.duration) : mediaDuration(file);
    var peaks = known.peaks ? Promise.resolve({ peaks: known.peaks }) : decodePeaks(file);
    return Promise.all([
      dur.catch(function () { return null; }),
      peaks.catch(function () { return null; })
    ]).then(function (r) {
      var d = r[0] || (r[1] && r[1].duration) || null;
      return { duration: d, peaks: (r[1] && r[1].peaks) || [] };
    });
  }

  function drawMini(canvas, peaks) {
    var w = canvas.clientWidth;
    var hh = canvas.clientHeight;
    if (!w || !hh || !peaks.length) return;
    var dpr = window.devicePixelRatio || 1;
    canvas.width = w * dpr;
    canvas.height = hh * dpr;
    var ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.fillStyle = getComputedStyle(canvas).color;
    var n = Math.floor(w / 3);
    for (var i = 0; i < n; i++) {
      var a = Math.floor(i * peaks.length / n);
      var b = Math.max(a + 1, Math.floor((i + 1) * peaks.length / n));
      var v = 0;
      for (var j = a; j < b; j++) if (peaks[j] > v) v = peaks[j];
      var bh = Math.max(2, v * (hh - 2));
      ctx.fillRect(i * 3, (hh - bh) / 2, 2, bh);
    }
  }

  // ── uploader widget ────────────────────────────────────────────────
  function initUploader(root) {
    var cfgNode = document.getElementById(root.dataset.uploader);
    if (!cfgNode) return;
    var cfg = JSON.parse(cfgNode.textContent);
    var drop = root.querySelector('[data-dropzone]');
    var input = root.querySelector('[data-input]');
    var list = root.querySelector('[data-upload-list]');
    var bulk = root.querySelector('[data-bulk]');
    var items = [];
    var busy = 0;

    function pending() {
      return items.filter(function (it) { return it.state === 'ready' || it.state === 'error'; });
    }

    function updateBulk() {
      var n = pending().length;
      bulk.hidden = n < 2;
      var btn = bulk.querySelector('[data-upload-all]');
      if (btn) btn.textContent = T.uploadAll + ' (' + n + ')';
    }

    function finishIfDone() {
      if (busy > 0) return;
      var anyDone = items.some(function (it) { return it.state === 'done'; });
      var anyLeft = items.some(function (it) { return it.state !== 'done' && it.state !== 'removed'; });
      if (anyDone && !anyLeft) {
        var url = new URL(window.location.href);
        if (cfg.setlist) url.searchParams.set('tab', 'recordings');
        url.hash = 'recordings';
        var target = url.toString();
        setTimeout(function () {
          if (target.split('#')[0] === window.location.href.split('#')[0]) {
            history.replaceState(null, '', target);
            window.location.reload();
          } else {
            window.location.replace(target);
          }
        }, 450);
      }
    }

    function buildCard(item) {
      var title = h('input', { className: 'form-control', name: 'title', value: item.meta.title || niceTitle(item.file.name), maxlength: '200' });
      var kind = select('kind', cfg.kinds, cfg.defaultKind);
      var voice = select('voice_part', [{ value: '', label: '—' }].concat(cfg.voices), '');
      var date = h('input', { className: 'form-control', type: 'date', name: 'recorded_at', value: cfg.defaultDate });
      var fields = [field(T.title, title, 'field-title')];
      var songSel = null;
      if (cfg.setlist) {
        songSel = select('song', [{ value: '', label: T.fullShow }].concat(cfg.songs), '');
        fields.push(field(T.song, songSel));
      }
      fields.push(field(T.type, kind));
      var voiceField = field(T.voice, voice, 'field-voice');
      fields.push(voiceField);
      fields.push(field(T.date, date));
      var syncVoice = function () { voiceField.hidden = kind.value !== 'voice_guide'; };
      kind.addEventListener('change', syncVoice);
      syncVoice();

      var wave = h('canvas', { className: 'file-wave' });
      var progress = h('div', { className: 'upload-progress' }, [h('span')]);
      var status = h('span', { className: 'upload-status', text: T.ready });
      var go = h('button', { type: 'button', className: 'btn btn-primary btn-sm', text: T.upload });
      var rm = h('button', { type: 'button', className: 'btn btn-icon btn-sm', 'aria-label': T.remove, title: T.remove });
      rm.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" style="width:16px;height:16px"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

      var card = h('div', { className: 'upload-card' }, [
        h('div', { className: 'upload-card-head' }, [
          h('span', { className: 'tone-chip', 'data-tone': 'reference', text: (item.file.type || 'audio').replace('audio/', '').split(';')[0].toUpperCase() }),
          h('span', { className: 'file-name', text: item.file.name + ' · ' + (item.file.size / 1048576).toFixed(1) + ' MB' }),
          wave
        ]),
        h('div', { className: 'upload-fields' }, fields),
        h('div', { className: 'upload-card-foot' }, [progress, status, rm, go])
      ]);

      item.el = {
        card: card, title: title, kind: kind, voice: voice, date: date, song: songSel,
        wave: wave, bar: progress.firstChild, status: status, go: go, rm: rm
      };
      go.addEventListener('click', function () { upload(item); });
      rm.addEventListener('click', function () {
        if (item.state === 'uploading') return;
        item.state = 'removed';
        card.remove();
        updateBulk();
        finishIfDone();
      });
      return card;
    }

    function setProgress(item, f) {
      item.el.bar.style.width = Math.round(f * 100) + '%';
      item.el.status.textContent = Math.round(f * 100) + '%';
    }

    function lock(item, on) {
      ['title', 'kind', 'voice', 'date', 'song'].forEach(function (k) {
        if (item.el[k]) item.el[k].disabled = on;
      });
      item.el.go.disabled = on;
      item.el.rm.disabled = on;
    }

    function addFile(file, meta) {
      if (!isAudio(file)) { toast(T.notAudio + ' ' + file.name, 'error'); return; }
      if (file.size > cfg.maxBytes) { toast(T.tooLarge + ' ' + file.name, 'error'); return; }
      var item = { file: file, meta: meta || {}, state: 'ready' };
      item.analysis = analyse(file, meta);
      list.appendChild(buildCard(item));
      items.push(item);
      item.analysis.then(function (a) { drawMini(item.el.wave, a.peaks || []); });
      updateBulk();
      item.el.title.focus();
      return item;
    }

    function sendFile(item, up) {
      return new Promise(function (resolve, reject) {
        var fd = new FormData();
        Object.keys(up.fields || {}).forEach(function (k) { fd.append(k, up.fields[k]); });
        fd.append('file', item.file, item.file.name);
        var xhr = new XMLHttpRequest();
        xhr.open('POST', up.url);
        if (up.method === 'local') xhr.setRequestHeader('X-CSRFToken', csrf());
        xhr.upload.onprogress = function (e) { if (e.lengthComputable) setProgress(item, e.loaded / e.total); };
        xhr.onload = function () {
          if (xhr.status >= 200 && xhr.status < 300) resolve();
          else reject(new Error(T.failed + ' (' + xhr.status + ')'));
        };
        xhr.onerror = function () { reject(new Error(T.network)); };
        xhr.send(fd);
      });
    }

    function upload(item) {
      if (item.state !== 'ready' && item.state !== 'error') return Promise.resolve();
      item.state = 'uploading';
      busy++;
      lock(item, true);
      item.el.card.classList.remove('is-error');
      item.el.status.textContent = T.preparing;
      var body = {
        filename: item.file.name,
        content_type: item.file.type,
        size: item.file.size,
        title: item.el.title.value.trim(),
        kind: item.el.kind.value,
        voice_part: item.el.voice.value,
        recorded_at: item.el.date.value,
        song: cfg.song || (item.el.song ? item.el.song.value : '') || '',
        setlist: cfg.setlist || ''
      };
      return postJSON(cfg.uploadUrl, body)
        .then(function (res) {
          return sendFile(item, res.upload).then(function () { return res; });
        })
        .then(function (res) {
          item.el.status.textContent = T.finishing;
          return item.analysis.then(function (a) {
            return postJSON(res.complete_url, { duration: a.duration, peaks: a.peaks });
          });
        })
        .then(function () {
          item.state = 'done';
          item.el.card.classList.add('is-done');
          item.el.bar.style.width = '100%';
          item.el.status.textContent = T.done;
        })
        .catch(function (err) {
          item.state = 'error';
          item.el.card.classList.add('is-error');
          item.el.status.textContent = (err && err.message) || T.failed;
          lock(item, false);
          item.el.go.textContent = T.retry;
        })
        .then(function () {
          busy--;
          updateBulk();
          finishIfDone();
        });
    }

    input.addEventListener('change', function () {
      Array.prototype.forEach.call(input.files, function (f) { addFile(f); });
      input.value = '';
    });
    root.querySelector('[data-pick]').addEventListener('click', function () { input.click(); });
    bulk.querySelector('[data-upload-all]').addEventListener('click', function () {
      pending().forEach(upload);
    });

    ['dragenter', 'dragover'].forEach(function (ev) {
      drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add('is-over'); });
    });
    ['dragleave', 'drop'].forEach(function (ev) {
      drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove('is-over'); });
    });
    drop.addEventListener('drop', function (e) {
      Array.prototype.forEach.call((e.dataTransfer && e.dataTransfer.files) || [], function (f) { addFile(f); });
    });

    window.addEventListener('beforeunload', function (e) {
      if (busy > 0) { e.preventDefault(); e.returnValue = T.leave; return T.leave; }
    });

    var recBtn = root.querySelector('[data-record]');
    var dialog = root.querySelector('[data-recorder]');
    if (recBtn && dialog) {
      var recorder = initRecorder(dialog, function (file, meta) { addFile(file, meta); });
      recBtn.addEventListener('click', function () { recorder.open(); });
    }
  }

  // ── recorder ───────────────────────────────────────────────────────
  function pickMime() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return '';
    var types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
    for (var i = 0; i < types.length; i++) if (MediaRecorder.isTypeSupported(types[i])) return types[i];
    return '';
  }

  function extFor(mime) {
    if (mime.indexOf('mp4') !== -1) return '.m4a';
    if (mime.indexOf('ogg') !== -1) return '.ogg';
    return '.webm';
  }

  function resample(values, n) {
    if (values.length <= n) return values.slice();
    var out = [];
    for (var i = 0; i < n; i++) {
      var a = Math.floor(i * values.length / n);
      var b = Math.max(a + 1, Math.floor((i + 1) * values.length / n));
      var v = 0;
      for (var j = a; j < b; j++) if (values[j] > v) v = values[j];
      out.push(v);
    }
    return out;
  }

  function initRecorder(dialog, onTake) {
    var q = function (s) { return dialog.querySelector(s); };
    var timeEl = q('[data-rec-time]');
    var stateEl = q('[data-rec-state]');
    var canvas = q('[data-rec-canvas]');
    var hint = q('[data-rec-hint]');
    var live = q('[data-rec-live]');
    var review = q('[data-rec-review]');
    var player = q('[data-rec-audio]');
    var toggleBtn = q('[data-rec-toggle]');
    var st = {};

    function fmt(sec) {
      sec = Math.floor(sec);
      var m = Math.floor(sec / 60);
      var s = sec % 60;
      return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
    }

    function reset() {
      st = { levels: [] };
      dialog.classList.remove('is-recording');
      timeEl.textContent = '00:00';
      stateEl.textContent = T.ready;
      hint.textContent = T.keepOpen;
      live.hidden = false;
      review.hidden = true;
      if (player.src) { URL.revokeObjectURL(player.src); player.removeAttribute('src'); }
      var ctx = canvas.getContext('2d');
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }

    function drawLevels() {
      var w = canvas.clientWidth;
      var hh = canvas.clientHeight;
      var dpr = window.devicePixelRatio || 1;
      if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = hh * dpr; }
      var ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, hh);
      var n = Math.floor(w / 3);
      var lv = st.levels.slice(-n);
      ctx.fillStyle = '#e0ad5c';
      for (var i = 0; i < lv.length; i++) {
        var bh = Math.max(2, Math.min(1, lv[i] * 3) * (hh - 4));
        ctx.fillRect(w - (lv.length - i) * 3, (hh - bh) / 2, 2, bh);
      }
    }

    function tick() {
      if (!st.recorder || st.recorder.state !== 'recording') return;
      var buf = new Uint8Array(st.analyser.fftSize);
      st.analyser.getByteTimeDomainData(buf);
      var sum = 0;
      for (var i = 0; i < buf.length; i++) { var v = (buf[i] - 128) / 128; sum += v * v; }
      var now = Date.now();
      if (now - (st.lastLevel || 0) >= 100) {
        st.levels.push(Math.sqrt(sum / buf.length));
        st.lastLevel = now;
      }
      timeEl.textContent = fmt((now - st.started) / 1000);
      drawLevels();
      st.raf = requestAnimationFrame(tick);
    }

    function start() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
        hint.textContent = T.unsupported;
        return;
      }
      navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false }
      }).then(function (stream) {
        var mime = pickMime();
        var opts = mime ? { mimeType: mime, audioBitsPerSecond: 128000 } : undefined;
        st.stream = stream;
        st.mime = mime;
        st.chunks = [];
        st.recorder = new MediaRecorder(stream, opts);
        st.recorder.ondataavailable = function (e) { if (e.data && e.data.size) st.chunks.push(e.data); };
        st.recorder.onstop = finish;
        var AC = window.AudioContext || window.webkitAudioContext;
        st.audioCtx = new AC();
        st.analyser = st.audioCtx.createAnalyser();
        st.analyser.fftSize = 2048;
        st.audioCtx.createMediaStreamSource(stream).connect(st.analyser);
        st.started = Date.now();
        st.recorder.start(1000);
        dialog.classList.add('is-recording');
        stateEl.textContent = T.recording;
        if (navigator.wakeLock && navigator.wakeLock.request) {
          navigator.wakeLock.request('screen').then(function (l) { st.wake = l; }).catch(function () {});
        }
        tick();
      }).catch(function () {
        hint.textContent = T.micDenied;
      });
    }

    function stopTracks() {
      if (st.raf) cancelAnimationFrame(st.raf);
      if (st.stream) st.stream.getTracks().forEach(function (t) { t.stop(); });
      if (st.audioCtx && st.audioCtx.state !== 'closed') st.audioCtx.close();
      if (st.wake) { st.wake.release().catch(function () {}); st.wake = null; }
    }

    function stop() {
      st.duration = (Date.now() - st.started) / 1000;
      if (st.recorder && st.recorder.state !== 'inactive') st.recorder.stop();
      stopTracks();
      dialog.classList.remove('is-recording');
    }

    function finish() {
      if (st.discarded) return;
      var type = (st.recorder && st.recorder.mimeType) || st.mime || 'audio/webm';
      st.blob = new Blob(st.chunks, { type: type });
      player.src = URL.createObjectURL(st.blob);
      stateEl.textContent = fmt(st.duration || 0);
      live.hidden = true;
      review.hidden = false;
    }

    toggleBtn.addEventListener('click', function () {
      if (st.recorder && st.recorder.state === 'recording') stop(); else start();
    });
    q('[data-rec-discard]').addEventListener('click', reset);
    q('[data-rec-use]').addEventListener('click', function () {
      if (!st.blob) return;
      var type = st.blob.type.split(';')[0] || 'audio/webm';
      var stamp = new Date();
      var pad = function (n) { return (n < 10 ? '0' : '') + n; };
      var label = T.takeName + ' ' + stamp.getFullYear() + '-' + pad(stamp.getMonth() + 1) + '-' + pad(stamp.getDate()) +
        ' ' + pad(stamp.getHours()) + '.' + pad(stamp.getMinutes());
      var file = new File([st.blob], label + extFor(type), { type: type });
      var top = Math.max.apply(null, st.levels.concat([0.0001]));
      var peaks = resample(st.levels, 600).map(function (v) { return +Math.pow(v / top, 0.85).toFixed(3); });
      onTake(file, { duration: st.duration, peaks: peaks, title: label });
      dialog.close();
    });
    dialog.addEventListener('cancel', function (e) {
      if (st.recorder && st.recorder.state === 'recording') e.preventDefault();
    });
    dialog.addEventListener('close', function () {
      if (st.recorder && st.recorder.state === 'recording') { st.discarded = true; stop(); }
      reset();
    });
    dialog.querySelectorAll('[data-close]').forEach(function (b) {
      b.addEventListener('click', function () {
        if (st.recorder && st.recorder.state === 'recording') return;
        dialog.close();
      });
    });

    reset();
    return { open: function () { reset(); dialog.showModal(); } };
  }

  document.querySelectorAll('[data-uploader]').forEach(initUploader);
})();
