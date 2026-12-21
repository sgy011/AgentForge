(function () {
  const $ = (id) => document.getElementById(id);
  let studio = { model: {}, mcp: [], skills: [] };
  const mcpStatus = {}; // id -> { ok, tools, error }
  let mcpEditId = null; // null = new, string = editing existing

  function toast(msg, err) {
    if (typeof window.toast === 'function') window.toast(msg, err);
  }

  async function api(path, opts) {
    const r = await fetch(path, Object.assign({ credentials: 'same-origin' }, opts || {}));
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || ('请求失败 ' + r.status));
    return j;
  }

  function switchTab(name) {
    document.querySelectorAll('[data-studio-tab]').forEach((b) => {
      b.classList.toggle('active', b.getAttribute('data-studio-tab') === name);
    });
    document.querySelectorAll('[data-studio-pane]').forEach((p) => {
      p.classList.toggle('active', p.getAttribute('data-studio-pane') === name);
    });
  }
  window.__studioSwitchTab = switchTab;

  document.querySelectorAll('[data-studio-tab]').forEach((b) => {
    b.addEventListener('click', () => switchTab(b.getAttribute('data-studio-tab')));
  });

  function fillQuotaTip() {
    const el = $('studioQuotaTip');
    if (!el) return;
    const q = studio.token_quota || null;
    if (!q) {
      el.textContent = '';
      return;
    }
    if (q.exempt) {
      el.textContent = '当前账号不限平台免费额度。';
      el.style.color = 'var(--teal,#0a8f7a)';
      return;
    }
    if (q.has_byok) {
      el.textContent = '已启用自有 API，不消耗平台免费额度拦截。';
      el.style.color = 'var(--teal,#0a8f7a)';
      return;
    }
    const used = q.used != null ? q.used : 0;
    const limit = q.limit != null ? q.limit : 10000;
    const rem = q.remaining != null ? q.remaining : Math.max(0, limit - used);
    if (q.over_quota) {
      el.textContent = `免费额度已用尽（${used}/${limit} Tokens）。请开启「使用我的模型」并填写 API Key。`;
      el.style.color = '#b54a3a';
    } else {
      el.textContent = `平台免费额度：已用 ${used} / ${limit} Tokens，剩余约 ${rem}。用尽后需接入自己的 API。`;
      el.style.color = 'var(--teal,#0a8f7a)';
    }
  }

  function fillModel() {
    const m = studio.model || {};
    if ($('studioUseCustom')) $('studioUseCustom').checked = !!m.use_custom;
    if ($('studioBaseUrl')) $('studioBaseUrl').value = m.base_url || '';
    if ($('studioModelName')) $('studioModelName').value = m.model_name || '';
    if ($('studioApiKey')) $('studioApiKey').value = '';
    if ($('studioApiKey')) $('studioApiKey').placeholder = m.has_key ? '已保存 Key，留空不修改' : 'sk-...';
    fillQuotaTip();
  }

  function initialLetter(name) {
    const s = String(name || '').trim();
    if (!s) return '+';
    const ch = s[0];
    return /[a-zA-Z0-9]/.test(ch) ? ch.toUpperCase() : s.slice(0, 1);
  }

  function mcpTarget(item) {
    return (item && item.url) || '';
  }

  function mcpSubtitle(item) {
    const st = mcpStatus[item.id] || {};
    if (st.error) return 'Error — ' + st.error;
    if (typeof st.tools === 'number') {
      return st.tools + ' tools enabled';
    }
    const target = mcpTarget(item);
    if (!item.enabled) return 'HTTP · 已关闭';
    return 'HTTP' + (target ? ' · ' + target : '');
  }

  function closeMcpEditor() {
    mcpEditId = null;
    const ed = $('studioMcpEditor');
    if (ed) ed.hidden = true;
    document.querySelectorAll('#studioMcpList .studio-list-item.is-active').forEach((el) => {
      el.classList.remove('is-active');
    });
  }

  function openMcpEditor(item) {
    const ed = $('studioMcpEditor');
    if (!ed) return;
    mcpEditId = item && item.id ? item.id : null;
    $('studioMcpEditorTitle').textContent = mcpEditId ? 'Edit MCP Server' : 'New MCP Server';
    $('mcpEditName').value = (item && item.name) || '';
    $('mcpEditTransport').value = 'http';
    $('mcpEditTarget').value = item ? mcpTarget(item) : '';
    ed.hidden = false;
    renderMcpList();
    $('mcpEditName')?.focus();
  }

  function mcpRow(item) {
    const row = document.createElement('div');
    row.className = 'studio-list-item' + (mcpEditId && mcpEditId === item.id ? ' is-active' : '');
    row.dataset.id = item.id || '';
    const enabled = item.enabled !== false;
    const st = mcpStatus[item.id] || {};
    let dot = enabled ? 'ok' : 'off';
    if (st.error) dot = 'err';
    else if (st.ok) dot = 'ok';
    const subClass = st.error ? 'studio-item-sub is-err' : 'studio-item-sub';
    row.innerHTML =
      '<div class="studio-avatar">' + initialLetter(item.name) + '<span class="dot ' + dot + '"></span></div>' +
      '<div class="studio-item-main">' +
      '<div class="studio-item-title"></div>' +
      '<div class="' + subClass + '"></div>' +
      '</div>' +
      '<div class="studio-item-actions">' +
      '<button type="button" class="studio-icon-btn" data-act="del" title="删除" aria-label="删除">' +
      '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">' +
      '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg></button>' +
      '<button type="button" class="studio-switch' + (enabled ? ' on' : '') + '" data-act="toggle" ' +
      'aria-pressed="' + (enabled ? 'true' : 'false') + '" title="启用/关闭"></button>' +
      '</div>';
    row.querySelector('.studio-item-title').textContent = item.name || '未命名';
    row.querySelector('.studio-item-sub').textContent = mcpSubtitle(item);
    return row;
  }

  function mcpAddRow() {
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'studio-list-item is-add';
    row.dataset.act = 'add';
    row.innerHTML =
      '<div class="studio-avatar is-plus">+</div>' +
      '<div class="studio-item-main">' +
      '<div class="studio-item-title">New MCP Server</div>' +
      '<div class="studio-item-sub">Add a Custom MCP Server</div>' +
      '</div>';
    return row;
  }

  function skillRow(item) {
    const row = document.createElement('div');
    row.className = 'studio-list-item';
    row.dataset.id = item.id || '';
    const enabled = item.enabled !== false;
    const desc = item.description || (item.source_file ? ('来自 ' + item.source_file) : '已上传的 Skill');
    row.innerHTML =
      '<div class="studio-item-main">' +
      '<div class="studio-item-title"></div>' +
      '<div class="studio-item-sub"></div>' +
      '</div>' +
      '<div class="studio-item-actions">' +
      '<button type="button" class="studio-icon-btn" data-act="del" title="删除" aria-label="删除">' +
      '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">' +
      '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg></button>' +
      '<button type="button" class="studio-switch' + (enabled ? ' on' : '') + '" data-act="toggle" ' +
      'aria-pressed="' + (enabled ? 'true' : 'false') + '" title="启用/关闭"></button>' +
      '</div>';
    row.querySelector('.studio-item-title').textContent = item.name || '未命名';
    row.querySelector('.studio-item-sub').textContent = desc;
    return row;
  }

  function renderMcpList() {
    const box = $('studioMcpList');
    if (!box) return;
    box.innerHTML = '';
    (studio.mcp || []).forEach((item) => box.appendChild(mcpRow(item)));
    box.appendChild(mcpAddRow());
  }

  function renderSkillList() {
    const box = $('studioSkillList');
    if (!box) return;
    box.innerHTML = '';
    const list = studio.skills || [];
    if (!list.length) {
      const empty = document.createElement('div');
      empty.className = 'studio-list-item is-add';
      empty.style.cursor = 'default';
      empty.innerHTML =
        '<div class="studio-item-main">' +
        '<div class="studio-item-title">还没有 Skill</div>' +
        '<div class="studio-item-sub">点击右上角 + New 上传 SKILL.md</div>' +
        '</div>';
      box.appendChild(empty);
      return;
    }
    list.forEach((item) => box.appendChild(skillRow(item)));
  }

  function renderLists() {
    renderMcpList();
    renderSkillList();
  }

  async function loadStudio() {
    try {
      studio = await api('/api/studio');
      fillModel();
      renderLists();
    } catch (_) {
      fillQuotaTip();
    }
  }

  async function savePartial(patch, msgEl, silent) {
    const body = {
      model: Object.assign({}, studio.model || {}, patch.model || {}),
      mcp: patch.mcp != null ? patch.mcp : (studio.mcp || []),
      skills: patch.skills != null ? patch.skills : (studio.skills || []),
    };
    if (patch.model && !patch.model.api_key) delete body.model.api_key;
    const saved = await api('/api/studio', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    studio = saved;
    fillModel();
    renderLists();
    if (msgEl) {
      msgEl.textContent = '已保存';
      msgEl.classList.add('is-ok');
    }
    if (!silent) toast('已保存');
    return saved;
  }

  $('studioSaveModel')?.addEventListener('click', async () => {
    const msg = $('studioModelMsg');
    try {
      await savePartial({
        model: {
          use_custom: !!$('studioUseCustom').checked,
          base_url: $('studioBaseUrl').value.trim(),
          model_name: $('studioModelName').value.trim(),
          api_key: $('studioApiKey').value.trim(),
        },
      }, msg);
    } catch (e) {
      if (msg) msg.textContent = e.message;
    }
  });

  $('presetKimi')?.addEventListener('click', async () => {
    if ($('studioUseCustom')) $('studioUseCustom').checked = false;
    const msg = $('studioModelMsg');
    try {
      await savePartial({
        model: {
          use_custom: false,
          base_url: $('studioBaseUrl').value.trim(),
          model_name: $('studioModelName').value.trim(),
          api_key: '',
        },
      }, msg);
      if (msg) msg.textContent = '已恢复服务器默认。';
    } catch (e) {
      if (msg) msg.textContent = e.message;
    }
  });

  $('presetQwen')?.addEventListener('click', () => {
    if ($('studioUseCustom')) $('studioUseCustom').checked = true;
    if ($('studioBaseUrl')) $('studioBaseUrl').value = 'https://maas.qianwenaiapi.com/compatible-mode/v1';
    if ($('studioModelName')) $('studioModelName').value = 'qwen3.8-max';
    const msg = $('studioModelMsg');
    if (msg) msg.textContent = '已填入 Qwen 示例，请粘贴 API Key 后保存。';
    $('studioApiKey')?.focus();
  });

  $('studioUploadSkill')?.addEventListener('click', () => $('studioSkillFile')?.click());
  $('studioSkillFile')?.addEventListener('change', async () => {
    const input = $('studioSkillFile');
    const msg = $('studioSkillMsg');
    const files = input && input.files ? [...input.files] : [];
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f));
    try {
      const r = await fetch('/api/studio/skills/upload', {
        method: 'POST',
        credentials: 'same-origin',
        body: fd,
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) throw new Error(j.error || ('上传失败 ' + r.status));
      studio = j;
      fillModel();
      renderLists();
      const names = (j.added || []).join('、') || 'Skill';
      if (msg) {
        msg.textContent = '已上传：' + names;
        msg.classList.add('is-ok');
      }
      toast('已上传 Skill');
    } catch (e) {
      if (msg) {
        msg.textContent = e.message || '上传失败';
        msg.classList.remove('is-ok');
      }
      toast(e.message || '上传失败', true);
    } finally {
      if (input) input.value = '';
    }
  });

  $('studioMcpList')?.addEventListener('click', async (e) => {
    const addBtn = e.target.closest('[data-act="add"]');
    if (addBtn) {
      openMcpEditor(null);
      return;
    }
    const actBtn = e.target.closest('[data-act]');
    const row = e.target.closest('.studio-list-item');
    if (!row || row.classList.contains('is-add')) return;
    const id = row.dataset.id || '';
    const item = (studio.mcp || []).find((m) => m.id === id);
    if (!item) return;

    if (actBtn && actBtn.getAttribute('data-act') === 'toggle') {
      e.stopPropagation();
      item.enabled = !item.enabled;
      try {
        await savePartial({ mcp: studio.mcp }, $('studioMcpMsg'), true);
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    if (actBtn && actBtn.getAttribute('data-act') === 'del') {
      e.stopPropagation();
      if (!confirm('删除 MCP「' + (item.name || '') + '」？')) return;
      studio.mcp = (studio.mcp || []).filter((m) => m.id !== id);
      delete mcpStatus[id];
      closeMcpEditor();
      try {
        await savePartial({ mcp: studio.mcp }, $('studioMcpMsg'), true);
        toast('已删除');
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    openMcpEditor(item);
  });

  $('studioMcpEditorCancel')?.addEventListener('click', () => closeMcpEditor());

  $('studioMcpEditorSave')?.addEventListener('click', async () => {
    const msg = $('studioMcpMsg');
    const name = ($('mcpEditName')?.value || '').trim();
    const target = ($('mcpEditTarget')?.value || '').trim();
    if (!name) {
      if (msg) msg.textContent = '请填写名称';
      return;
    }
    if (!target || !/^https?:\/\//i.test(target)) {
      if (msg) msg.textContent = '请填写 http/https MCP 地址（stdio 已禁用）';
      return;
    }
    const payload = {
      id: mcpEditId || '',
      name,
      transport: 'http',
      url: target,
      command: '',
      enabled: true,
    };
    if (mcpEditId) {
      const idx = (studio.mcp || []).findIndex((m) => m.id === mcpEditId);
      if (idx >= 0) {
        payload.enabled = studio.mcp[idx].enabled !== false;
        studio.mcp[idx] = Object.assign({}, studio.mcp[idx], payload);
      } else {
        studio.mcp = (studio.mcp || []).concat([payload]);
      }
    } else {
      studio.mcp = (studio.mcp || []).concat([payload]);
    }
    try {
      await savePartial({ mcp: studio.mcp }, msg);
      closeMcpEditor();
    } catch (e) {
      if (msg) msg.textContent = e.message;
    }
  });

  $('studioMcpEditorTest')?.addEventListener('click', async () => {
    const msg = $('studioMcpMsg');
    try {
      // 先保存当前编辑内容再测
      const name = ($('mcpEditName')?.value || '').trim();
      const target = ($('mcpEditTarget')?.value || '').trim();
      if (!name) throw new Error('请先填写名称');
      if (!target || !/^https?:\/\//i.test(target)) throw new Error('请填写 http/https MCP 地址（stdio 已禁用）');
      const payload = {
        id: mcpEditId || '',
        name,
        transport: 'http',
        url: target,
        command: '',
        enabled: true,
      };
      if (mcpEditId) {
        const idx = (studio.mcp || []).findIndex((m) => m.id === mcpEditId);
        if (idx >= 0) studio.mcp[idx] = Object.assign({}, studio.mcp[idx], payload);
        else studio.mcp.push(payload);
      } else {
        studio.mcp = (studio.mcp || []).concat([payload]);
      }
      await savePartial({ mcp: studio.mcp }, null, true);
      const saved = (studio.mcp || []).find((m) => m.name === name) || (studio.mcp || []).slice(-1)[0];
      mcpEditId = saved && saved.id ? saved.id : mcpEditId;
      const j = await api('/api/studio/mcp/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: mcpEditId }),
      });
      const tools = j.tools || [];
      mcpStatus[mcpEditId] = { ok: true, tools: tools.length, error: '' };
      renderMcpList();
      toast('已连接，工具：' + (tools.join('、') || '无'));
      if (msg) {
        msg.textContent = tools.length ? (tools.length + ' tools enabled') : '已连接';
        msg.classList.add('is-ok');
      }
    } catch (e) {
      if (mcpEditId) mcpStatus[mcpEditId] = { ok: false, tools: 0, error: e.message || 'Show Output' };
      renderMcpList();
      toast(e.message, true);
      if (msg) {
        msg.textContent = e.message;
        msg.classList.remove('is-ok');
      }
    }
  });

  $('studioSkillList')?.addEventListener('click', async (e) => {
    const actBtn = e.target.closest('[data-act]');
    const row = e.target.closest('.studio-list-item');
    if (!row || !actBtn) return;
    const id = row.dataset.id || '';
    const item = (studio.skills || []).find((s) => s.id === id);
    if (!item) return;
    if (actBtn.getAttribute('data-act') === 'toggle') {
      item.enabled = !item.enabled;
      try {
        await savePartial({ skills: studio.skills }, $('studioSkillMsg'), true);
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    if (actBtn.getAttribute('data-act') === 'del') {
      if (!confirm('删除 Skill「' + (item.name || '') + '」？')) return;
      studio.skills = (studio.skills || []).filter((s) => s.id !== id);
      try {
        await savePartial({ skills: studio.skills }, $('studioSkillMsg'), true);
        toast('已删除');
      } catch (err) {
        toast(err.message, true);
      }
    }
  });

  function fmtSize(n) {
    const v = Number(n) || 0;
    if (v < 1024) return v + ' B';
    if (v < 1048576) return (v / 1024).toFixed(1) + ' KB';
    return (v / 1048576).toFixed(1) + ' MB';
  }

  let activeProject = { id: '', name: '' };
  let openFile = null;

  const FOLDER_SVG =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.35" aria-hidden="true">' +
    '<path d="M2.5 5.5h4l1.2 1.3H13.5v5.7a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1V5.5z" stroke-linejoin="round"/>' +
    '</svg>';

  function renderTree(files, projectId, projectName, filterText) {
    const q = String(filterText || '').trim().toLowerCase();
    const filtered = q
      ? files.filter((f) => String(f.name || '').toLowerCase().includes(q))
      : files;
    const root = { dirs: {}, files: [] };
    filtered.forEach((f) => {
      const parts = String(f.name || '').split('/');
      let node = root;
      parts.slice(0, -1).forEach((part) => {
        if (!node.dirs[part]) node.dirs[part] = { dirs: {}, files: [] };
        node = node.dirs[part];
      });
      node.files.push(f);
    });

    function draw(node) {
      const box = document.createElement('div');
      box.className = 'ws-tree';
      Object.keys(node.dirs)
        .sort()
        .forEach((name) => {
          const wrap = document.createElement('div');
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'ws-dir';
          btn.innerHTML =
            '<span class="ws-ico">' + FOLDER_SVG + '</span><span class="ws-label"></span>';
          btn.querySelector('.ws-label').textContent = name;
          const kids = document.createElement('div');
          kids.className = 'ws-children';
          kids.hidden = false;
          kids.appendChild(draw(node.dirs[name]));
          btn.addEventListener('click', () => {
            kids.hidden = !kids.hidden;
          });
          wrap.appendChild(btn);
          wrap.appendChild(kids);
          box.appendChild(wrap);
        });
      node.files
        .sort((a, b) => String(a.name).localeCompare(String(b.name)))
        .forEach((f) => {
          const row = document.createElement('div');
          row.className = 'ws-file-row';
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'ws-file';
          btn.dataset.path = f.name;
          const base = f.name.split('/').pop();
          btn.innerHTML =
            '<span class="ws-ico is-dot">·</span><span class="ws-label"></span>';
          btn.querySelector('.ws-label').textContent = base;
          btn.title = f.name;
          if (openFile && openFile.name === f.name) btn.classList.add('is-active');
          btn.addEventListener('click', () => openProjectFile(f, projectId));
          const del = document.createElement('button');
          del.type = 'button';
          del.className = 'ws-file-del';
          del.title = '删除';
          del.setAttribute('aria-label', '删除 ' + base);
          del.textContent = '×';
          del.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            deleteProjectFileUI(f.name, projectId);
          });
          row.appendChild(btn);
          row.appendChild(del);
          box.appendChild(row);
        });
      return box;
    }

    const wrap = document.createElement('div');
    wrap.className = 'ws-repo-root';
    const repoBtn = document.createElement('button');
    repoBtn.type = 'button';
    repoBtn.className = 'ws-repo';
    repoBtn.innerHTML =
      '<span class="ws-ico">' + FOLDER_SVG + '</span><span class="ws-label"></span>';
    repoBtn.querySelector('.ws-label').textContent = projectName || 'Repository';
    const kids = document.createElement('div');
    kids.className = 'ws-children';
    kids.hidden = false;
    if (!filtered.length) {
      const empty = document.createElement('div');
      empty.className = 'fmeta';
      empty.style.padding = '4px 10px 8px';
      empty.style.fontSize = '12px';
      empty.style.color = '#6b6b6b';
      empty.textContent = q ? '无匹配文件' : '文件夹为空，可点右上角添加';
      kids.appendChild(empty);
    } else {
      kids.appendChild(draw(root));
    }
    repoBtn.addEventListener('click', () => {
      kids.hidden = !kids.hidden;
    });
    wrap.appendChild(repoBtn);
    wrap.appendChild(kids);
    return wrap;
  }

  // —— 轻量 Markdown 渲染（无外部依赖；先转义再还原白名单标签，防注入）——
  function mdToHtml(src) {
    const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const blocks = [];
    let text = esc(String(src || '')).replace(/\r\n/g, '\n');
    // 围栏代码块先摘出来
    text = text.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
      blocks.push('<pre><code>' + code.replace(/\n$/, '') + '</code></pre>');
      return '\u0000B' + (blocks.length - 1) + '\u0000';
    });
    const inline = (s) => s
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    const lines = text.split('\n');
    const out = [];
    let list = null;       // 'ul' | 'ol'
    let para = [];
    let inQuote = false;
    const flushPara = () => { if (para.length) { out.push('<p>' + inline(para.join('<br/>')) + '</p>'); para = []; } };
    const flushList = () => { if (list) { out.push('</' + list + '>'); list = null; } };
    const flushQuote = () => { if (inQuote) { out.push('</blockquote>'); inQuote = false; } };
    for (const raw of lines) {
      const line = raw.trimEnd();
      const bm = line.match(/^\u0000B(\d+)\u0000$/);
      if (bm) { flushPara(); flushList(); flushQuote(); out.push(blocks[+bm[1]]); continue; }
      const h = line.match(/^(#{1,4})\s+(.*)$/);
      if (h) { flushPara(); flushList(); flushQuote(); out.push('<h' + h[1].length + '>' + inline(h[2]) + '</h' + h[1].length + '>'); continue; }
      if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) { flushPara(); flushList(); flushQuote(); out.push('<hr/>'); continue; }
      const q = line.match(/^&gt;\s?(.*)$/);
      if (q) { flushPara(); flushList(); if (!inQuote) { out.push('<blockquote>'); inQuote = true; } out.push('<p>' + inline(q[1]) + '</p>'); continue; }
      flushQuote();
      const ul = line.match(/^\s*[-*+]\s+(.*)$/);
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ul || ol) {
        flushPara();
        const want = ul ? 'ul' : 'ol';
        if (list !== want) { flushList(); out.push('<' + want + '>'); list = want; }
        out.push('<li>' + inline((ul || ol)[1]) + '</li>');
        continue;
      }
      flushList();
      if (!line.trim()) { flushPara(); continue; }
      para.push(line);
    }
    flushPara(); flushList(); flushQuote();
    return out.join('\n');
  }

  async function openProjectFile(f, projectId) {
    openFile = f;
    document.querySelectorAll('.ws-file').forEach((el) => {
      el.classList.toggle('is-active', el.dataset.path === f.name);
    });
    const nameEl = $('wsEditorName');
    const body = $('wsEditorBody');
    const preview = $('wsEditorPreview');
    const saveBtn = $('wsEditorSave');
    const runBtn = $('wsEditorRun');
    const outEl = $('wsEditorOut');
    const mdBtn = $('wsEditorMd');
    const mdView = $('wsEditorMdView');
    const editor = $('workspaceEditor');
    if (editor) editor.hidden = false;
    if (nameEl) nameEl.textContent = f.name;
    if (outEl) {
      outEl.hidden = true;
      outEl.textContent = '';
      outEl.classList.remove('is-err');
    }
    if (mdView) mdView.hidden = true;
    if (mdBtn) { mdBtn.hidden = true; mdBtn.textContent = '预览'; }
    const lower = String(f.name || '').toLowerCase();
    const isImg = /\.(png|jpe?g|gif|webp|svg|bmp|ico)$/.test(lower);
    const isMd = /\.md$/.test(lower);
    const canRun = /\.(py|js|mjs|cjs|ts|rb|php|go)$/.test(lower);
    if (isImg) {
      if (body) body.hidden = true;
      if (preview) {
        preview.hidden = false;
        preview.src = f.url;
      }
      if (saveBtn) saveBtn.hidden = true;
      if (runBtn) runBtn.hidden = true;
      if (mdBtn) mdBtn.hidden = true;
      return;
    }
    if (mdBtn) mdBtn.hidden = !isMd;
    if (mdBtn && isMd) {
      mdBtn.onclick = () => {
        if (!body || !mdView) return;
        const show = mdView.hidden;
        if (show) {
          mdView.innerHTML = mdToHtml(body.value);
          mdView.hidden = false;
          body.hidden = true;
          mdBtn.textContent = '编辑';
        } else {
          mdView.hidden = true;
          body.hidden = false;
          mdBtn.textContent = '预览';
        }
      };
    }
    if (preview) {
      preview.hidden = true;
      preview.removeAttribute('src');
    }
    if (body) {
      body.hidden = false;
      body.value = '加载中…';
    }
    if (saveBtn) saveBtn.hidden = false;
    // 「运行代码」功能未开放时不展示入口（能力由 /api/meta 下发）
    const runAllowed = window.__afStudioCodeRun === true;
    if (runBtn) runBtn.hidden = !(canRun && runAllowed);
    try {
      const r = await fetch(f.url, { credentials: 'same-origin' });
      if (!r.ok) throw new Error('无法打开文件');
      const text = await r.text();
      if (body) body.value = text;
    } catch (e) {
      if (body) body.value = '';
      toast(e.message || '打开失败', true);
    }
    if (saveBtn) {
      saveBtn.onclick = async () => {
        try {
          await api('/api/studio/project/file', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              project_id: projectId,
              path: f.name,
              content: body ? body.value : '',
            }),
          });
          toast('已保存 ' + f.name);
        } catch (err) {
          toast(err.message || '保存失败', true);
        }
      };
    }
    if (runBtn) {
      runBtn.onclick = async () => {
        if (runBtn.disabled) return;
        // 双重校验：能力未开放时直接提示，不发起请求
        if (window.__afStudioCodeRun !== true) {
          toast('「运行代码」功能尚未开放', true);
          return;
        }
        runBtn.disabled = true;
        const prevLabel = runBtn.textContent;
        runBtn.textContent = '运行中…';
        if (outEl) {
          outEl.hidden = false;
          outEl.classList.remove('is-err');
          outEl.textContent = '保存并运行…';
        }
        try {
          await api('/api/studio/project/file', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              project_id: projectId,
              path: f.name,
              content: body ? body.value : '',
            }),
          });
          const result = await api('/api/studio/project/run', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              project_id: projectId,
              file: f.name,
              timeout: 60,
            }),
          });
          const lines = [];
          lines.push('$ ' + (result.display_command || result.command || f.name));
          if (result.stdout) lines.push(result.stdout.replace(/\s+$/, ''));
          if (result.stderr) lines.push(result.stderr.replace(/\s+$/, ''));
          if (result.error && result.exit_code == null) lines.push(result.error);
          lines.push(
            typeof result.exit_code === 'number'
              ? '[exit ' + result.exit_code + ']'
              : (result.message || '')
          );
          if (outEl) {
            outEl.textContent = lines.filter(Boolean).join('\n');
            outEl.classList.toggle('is-err', !result.passed);
            outEl.scrollTop = outEl.scrollHeight;
          }
          toast(result.passed ? '运行成功' : '运行结束（有错误）', !result.passed);
        } catch (err) {
          if (outEl) {
            outEl.hidden = false;
            outEl.classList.add('is-err');
            outEl.textContent = (err && err.message) || '运行失败';
          }
          toast((err && err.message) || '运行失败', true);
        } finally {
          runBtn.disabled = false;
          runBtn.textContent = prevLabel || '运行';
        }
      };
    }
  }

  let _lastTreeFiles = [];
  let _lastTreePid = '';
  let _lastTreeName = '';

  function paintFileTree() {
    const list = $('fileRailList');
    if (!list || !_lastTreePid) return;
    const filter = ($('fileRailFilter') && $('fileRailFilter').value) || '';
    list.innerHTML = '';
    list.appendChild(renderTree(_lastTreeFiles, _lastTreePid, _lastTreeName, filter));
  }

  async function deleteProjectFileUI(relPath, projectId) {
    const path = String(relPath || '').trim();
    const pid = String(projectId || '').trim();
    if (!path || !pid) return;
    const ok = window.confirm(
      '确认删除「' + path + '」？\n文件将移入回收站（约 7 天后清理）。'
    );
    if (!ok) return;
    try {
      const url =
        '/api/studio/project/file?project_id=' +
        encodeURIComponent(pid) +
        '&path=' +
        encodeURIComponent(path) +
        '&confirmed=1';
      const r = await fetch(url, { method: 'DELETE', credentials: 'same-origin' });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) throw new Error(j.error || '删除失败');
      toast(j.message || '已移入回收站');
      if (openFile && openFile.name === path) {
        openFile = null;
        const editor = $('workspaceEditor');
        if (editor) editor.hidden = true;
      }
      await refreshProjectFiles(pid, _lastTreeName || activeProject.name || '');
    } catch (e) {
      toast((e && e.message) || '删除失败', true);
    }
  }

  async function refreshProjectFiles(projectId, projectName) {
    const list = $('fileRailList');
    const rail = $('fileRail');
    const title = $('fileRailTitle');
    const hint = $('fileRailHint');
    if (!list) return;
    activeProject = { id: projectId || '', name: projectName || '' };
    if (title) title.textContent = 'Repositories';
    if (rail) rail.hidden = false;
    if (hint) hint.hidden = true;
    if (!projectId) {
      _lastTreeFiles = [];
      _lastTreePid = '';
      _lastTreeName = '';
      list.innerHTML =
        '<div class="fmeta" style="padding:12px;font-size:12px;color:#6b6b6b">' +
        '还没有工作文件夹。<br/>点击右上角文件夹图标上传。' +
        '</div>';
      return;
    }
    list.innerHTML = '<div class="fmeta" style="padding:8px 12px;font-size:12px;color:#6b6b6b">加载中…</div>';
    try {
      const j = await api('/api/studio/project/files?project_id=' + encodeURIComponent(projectId));
      _lastTreeFiles = j.files || [];
      _lastTreePid = projectId;
      _lastTreeName = projectName || (j.project && j.project.name) || 'Repository';
      paintFileTree();
    } catch (e) {
      list.innerHTML =
        '<div class="fmeta" style="padding:8px 12px">' + (e.message || '加载失败') + '</div>';
    }
  }

  window.__afRefreshProjectFiles = refreshProjectFiles;
  window.__afGetActiveProject = () => activeProject;
  window.__afBindProjectWindow = function (proj) {
    // 由主页面在新建/追加工作区后回调：刷新列表
    if (proj && proj.id) refreshProjectFiles(proj.id, proj.name || '');
  };

  async function uploadToWorkSpace(fileList, asFolder) {
    const files = Array.isArray(fileList)
      ? fileList.filter(Boolean)
      : Array.from(fileList || []).filter(Boolean);
    if (!files.length) {
      toast('未选择到文件', true);
      return;
    }
    if (!activeProject.id && typeof window.__afGetActiveWindow === 'function') {
      const w = window.__afGetActiveWindow();
      if (w && w.projectId) activeProject = { id: w.projectId, name: w.projectName || '' };
    }
    const fd = new FormData();
    let folderName = '';
    files.forEach((f) => {
      const rel = asFolder ? (f.webkitRelativePath || f.name) : f.name;
      if (asFolder && !folderName) folderName = String(rel).split(/[\\/]/)[0] || '';
      fd.append('files', f, f.name);
      fd.append('relpaths', rel);
    });
    if (folderName) fd.append('folder_name', folderName);
    const pid = activeProject.id || '';
    if (pid) fd.append('project_id', pid);
    toast(pid ? '正在添加到工作文件夹…' : '正在创建工作文件夹…');
    try {
      const r = await fetch('/api/studio/project/upload', {
        method: 'POST',
        credentials: 'same-origin',
        body: fd,
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) throw new Error(j.error || '上传失败');
      const proj = j.project || {};
      if (typeof window.__afOnProjectUploaded === 'function') {
        window.__afOnProjectUploaded(proj, { append: !!pid, folderName });
      } else {
        refreshProjectFiles(proj.id, proj.name || folderName || activeProject.name);
      }
      toast(pid ? '已添加到工作文件夹' : '已创建工作文件夹');
    } catch (e) {
      toast((e && e.message) || '上传失败', true);
    }
  }

  $('btnAddWorkFolder')?.addEventListener('click', () => $('workFolderInput')?.click());
  $('btnAddWorkFiles')?.addEventListener('click', () => $('workFilesInput')?.click());
  $('workFolderInput')?.addEventListener('change', async () => {
    const input = $('workFolderInput');
    const list = Array.from((input && input.files) || []);
    if (input) input.value = '';
    await uploadToWorkSpace(list, true);
  });
  $('workFilesInput')?.addEventListener('change', async () => {
    const input = $('workFilesInput');
    const list = Array.from((input && input.files) || []);
    if (input) input.value = '';
    await uploadToWorkSpace(list, false);
  });

  $('fileRailToggle')?.addEventListener('click', () => {
    const list = $('fileRailList');
    const chev = $('fileRailChevron');
    if (!list) return;
    const collapsed = list.classList.toggle('is-collapsed');
    if (chev) chev.textContent = collapsed ? '▸' : '▾';
  });
  $('btnRepoFilter')?.addEventListener('click', () => {
    const wrap = $('fileRailFilterWrap');
    if (!wrap) return;
    wrap.classList.toggle('show');
    if (wrap.classList.contains('show')) $('fileRailFilter')?.focus();
  });
  $('btnSwitchWorkspace')?.addEventListener('click', () => {
    if (typeof window.__afOpenWorkspacePicker === 'function') {
      window.__afOpenWorkspacePicker();
    }
  });
  $('fileRailFilter')?.addEventListener('input', () => paintFileTree());

  $('fileRailClose')?.addEventListener('click', () => {
    if ($('fileRail')) $('fileRail').hidden = true;
    const app = document.querySelector('.app');
    if (app) app.classList.remove('is-workspace');
    if ($('workspaceEditor')) $('workspaceEditor').hidden = true;
  });

  $('btnAccountSettings')?.addEventListener('click', () => {
    loadStudio();
  });

  // —— 新建文档 / 代码文件（保存在当前创作空间内）——
  $('btnNewWorkFile')?.addEventListener('click', async () => {
    if (!activeProject || !activeProject.id) {
      toast('请先创建或进入一个创作空间', true);
      return;
    }
    const name = (prompt('新建文件名（支持子目录路径，例如：main.py、docs/项目说明.md）') || '').trim();
    if (!name) return;
    if (name.startsWith('/') || name.includes('..') || /[\\:*?"<>|]/.test(name.split('/')[0])) {
      toast('路径不合法', true);
      return;
    }
    try {
      await api('/api/studio/project/file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_id: activeProject.id, path: name, content: '' }),
      });
      toast('已创建 ' + name);
      await refreshProjectFiles(activeProject.id, activeProject.name);
      openProjectFile(
        {
          name: name,
          url:
            '/api/studio/project/file?project_id=' +
            encodeURIComponent(activeProject.id) +
            '&path=' +
            encodeURIComponent(name),
        },
        activeProject.id
      );
    } catch (err) {
      toast(err.message || '创建失败', true);
    }
  });

  loadStudio();
})();
