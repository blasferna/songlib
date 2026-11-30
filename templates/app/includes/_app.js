{% load i18n %}
/* App-wide helpers: toasts, theme toggle, tabs, popover menus, share dialog. */
(function () {
  'use strict';
  var SL = window.SongLib = window.SongLib || {};
  var T = {
    copied: "{% filter escapejs %}{% trans 'Link copied' %}{% endfilter %}",
    copy: "{% filter escapejs %}{% trans 'Copy' %}{% endfilter %}",
    revoked: "{% filter escapejs %}{% trans 'The link was disabled. Anyone who had it can no longer listen.' %}{% endfilter %}",
    confirmRevoke: "{% filter escapejs %}{% trans 'Click again to disable the link for everyone' %}{% endfilter %}",
    error: "{% filter escapejs %}{% trans 'Something went wrong. Please try again.' %}{% endfilter %}",
    listen: "{% filter escapejs %}{% trans 'Listen' %}{% endfilter %}"
  };

  function csrf() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : '';
  }
  SL.csrf = csrf;

  // ── toasts ─────────────────────────────────────────────────────────
  SL.toast = function (msg, kind) {
    var box = document.querySelector('.messages');
    if (!box) {
      box = document.createElement('ul');
      box.className = 'messages';
      document.body.appendChild(box);
    }
    var li = document.createElement('li');
    li.className = kind || 'success';
    li.textContent = msg;
    li.addEventListener('click', function () { li.remove(); });
    box.appendChild(li);
    setTimeout(function () {
      li.style.transition = 'opacity 0.4s, transform 0.4s';
      li.style.opacity = '0';
      li.style.transform = 'translateX(100%)';
      setTimeout(function () { li.remove(); }, 400);
    }, 4000);
  };

  // ── theme ──────────────────────────────────────────────────────────
  document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var html = document.documentElement;
      var explicit = html.getAttribute('data-theme');
      var systemDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
      var isDark = explicit ? explicit === 'dark' : systemDark;
      var next = isDark ? 'light' : 'dark';
      html.setAttribute('data-theme', next);
      try { localStorage.setItem('songlib-theme', next); } catch (e) { /* ignore */ }
    });
  });

  // ── tabs ───────────────────────────────────────────────────────────
  document.querySelectorAll('[role="tablist"]').forEach(function (list) {
    var tabs = list.querySelectorAll('[role="tab"]');
    tabs.forEach(function (tab) {
      tab.addEventListener('click', function () {
        tabs.forEach(function (t) {
          var on = t === tab;
          t.setAttribute('aria-selected', on ? 'true' : 'false');
          var panel = document.getElementById(t.getAttribute('aria-controls'));
          if (panel) panel.hidden = !on;
        });
        if (tab.dataset.tabParam) {
          var url = new URL(window.location.href);
          if (tab.dataset.tabParam === 'default') url.searchParams.delete('tab');
          else url.searchParams.set('tab', tab.dataset.tabParam);
          history.replaceState(null, '', url.toString());
        }
      });
    });
  });

  // ── popover menus: close on outside click / Escape ─────────────────
  document.addEventListener('click', function (e) {
    document.querySelectorAll('details.menu[open]').forEach(function (d) {
      if (!d.contains(e.target) || e.target.closest('.menu-list a, .menu-list button')) d.removeAttribute('open');
    });
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') document.querySelectorAll('details.menu[open]').forEach(function (d) { d.removeAttribute('open'); });
  });

  // ── share dialog ───────────────────────────────────────────────────
  var dialog = document.getElementById('shareDialog');
  if (!dialog) return;
  var urlInput = document.getElementById('shareUrl');
  var titleEl = document.getElementById('shareTitle');
  var copyBtn = document.getElementById('shareCopy');
  var wa = document.getElementById('shareWhatsapp');
  var nativeBtn = document.getElementById('shareNative');
  var revokeBtn = document.getElementById('shareRevoke');
  var currentLink = null;
  var currentTrigger = null;

  if (!navigator.share) nativeBtn.hidden = true;

  function openFor(trigger) {
    var body = new FormData();
    body.append('target', trigger.dataset.shareTarget);
    body.append('id', trigger.dataset.shareId);
    trigger.classList.add('is-busy');
    fetch('{% url "sharelink_create" %}', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf() },
      body: body
    }).then(function (r) {
      if (!r.ok) throw new Error();
      return r.json();
    }).then(function (link) {
      currentLink = link;
      currentTrigger = trigger;
      titleEl.textContent = link.title;
      urlInput.value = link.url;
      wa.href = 'https://wa.me/?text=' + encodeURIComponent('🎧 ' + link.title + ' — ' + link.url);
      copyBtn.textContent = T.copy;
      document.querySelectorAll('[data-share-target="' + trigger.dataset.shareTarget + '"][data-share-id="' + trigger.dataset.shareId + '"]').forEach(function (b) {
        b.classList.add('is-shared');
      });
      dialog.showModal();
      urlInput.select();
    }).catch(function () {
      SL.toast(T.error, 'error');
    }).then(function () {
      trigger.classList.remove('is-busy');
    });
  }

  document.addEventListener('click', function (e) {
    var trigger = e.target.closest('[data-share-target]');
    if (trigger) { e.preventDefault(); openFor(trigger); }
  });

  copyBtn.addEventListener('click', function () {
    var done = function () { copyBtn.textContent = '✓'; SL.toast(T.copied); };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(urlInput.value).then(done, function () { urlInput.select(); document.execCommand('copy'); done(); });
    } else {
      urlInput.select();
      document.execCommand('copy');
      done();
    }
  });

  nativeBtn.addEventListener('click', function () {
    if (!currentLink) return;
    navigator.share({ title: currentLink.title, text: T.listen + ': ' + currentLink.title, url: currentLink.url }).catch(function () {});
  });

  var revokeLabel = revokeBtn.textContent;
  dialog.addEventListener('close', function () {
    revokeBtn.textContent = revokeLabel;
    delete revokeBtn.dataset.armed;
  });

  revokeBtn.addEventListener('click', function () {
    if (!currentLink) return;
    if (!revokeBtn.dataset.armed) {
      revokeBtn.dataset.armed = '1';
      revokeBtn.textContent = T.confirmRevoke;
      return;
    }
    fetch(currentLink.revoke_url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf() }
    }).then(function (r) {
      if (!r.ok) throw new Error();
      if (currentTrigger) {
        document.querySelectorAll('[data-share-target="' + currentTrigger.dataset.shareTarget + '"][data-share-id="' + currentTrigger.dataset.shareId + '"]').forEach(function (b) {
          b.classList.remove('is-shared');
        });
      }
      dialog.close();
      SL.toast(T.revoked);
    }).catch(function () { SL.toast(T.error, 'error'); });
  });

  dialog.querySelectorAll('[data-close]').forEach(function (b) {
    b.addEventListener('click', function () { dialog.close(); });
  });
  dialog.addEventListener('click', function (e) {
    if (e.target === dialog) dialog.close();
  });
})();
