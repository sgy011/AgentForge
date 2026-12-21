/**
 * AgentForge 全页文件拖放（独立脚本，避免主脚本报错导致无法放行）
 * v=20260916b
 */
(function () {
  'use strict';

  function allow(e) {
    e.preventDefault();
    try {
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    } catch (_) {}
  }

  function ensureOverlay() {
    var el = document.getElementById('mainDropOverlay');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'mainDropOverlay';
    el.className = 'main-drop-overlay';
    el.setAttribute('aria-hidden', 'true');
    el.innerHTML =
      '<strong>松开以添加文件</strong><span>支持多选，可同时上传多个文件</span>';
    (document.body || document.documentElement).appendChild(el);
    return el;
  }

  function setActive(on) {
    var overlay = ensureOverlay();
    if (document.body) {
      document.body.classList.toggle('is-file-drag', !!on);
    }
    overlay.setAttribute('aria-hidden', on ? 'false' : 'true');
  }

  function collectFiles(dt) {
    var files = [];
    if (!dt) return files;
    if (dt.files && dt.files.length) {
      for (var i = 0; i < dt.files.length; i++) files.push(dt.files[i]);
      return files;
    }
    if (dt.items && dt.items.length) {
      for (var j = 0; j < dt.items.length; j++) {
        var it = dt.items[j];
        if (it.kind === 'file') {
          var f = it.getAsFile();
          if (f) files.push(f);
        }
      }
    }
    return files;
  }

  var dropLock = false;

  function onDrop(e) {
    allow(e);
    setActive(false);
    if (dropLock) return;
    var files = collectFiles(e.dataTransfer);
    if (!files.length) return;
    dropLock = true;
    try {
      if (typeof window.__afOnFilesDropped === 'function') {
        Promise.resolve(window.__afOnFilesDropped(files)).finally(function () {
          setTimeout(function () { dropLock = false; }, 400);
        });
      } else {
        window.dispatchEvent(new CustomEvent('af-files-dropped', { detail: files }));
        setTimeout(function () { dropLock = false; }, 400);
      }
    } catch (_) {
      dropLock = false;
    }
  }

  function bind() {
    ensureOverlay();
    window.addEventListener('dragenter', function (e) { allow(e); setActive(true); }, true);
    window.addEventListener('dragover', function (e) { allow(e); setActive(true); }, true);
    window.addEventListener('dragleave', function (e) {
      allow(e);
      if (!e.relatedTarget || e.relatedTarget === document.documentElement) setActive(false);
    }, true);
    window.addEventListener('drop', onDrop, true);
    window.addEventListener('dragend', function () { setActive(false); });

    var overlay = document.getElementById('mainDropOverlay');
    if (overlay) {
      overlay.addEventListener('dragenter', allow);
      overlay.addEventListener('dragover', allow);
      overlay.addEventListener('drop', onDrop);
    }

    if (document.body) {
      document.body.setAttribute('data-drop-ready', '1');
      document.body.setAttribute('data-drop-ver', '20260916b');
    }
    window.__afDropReady = true;
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }
})();
