'use strict';

function pluginMark(id) {
  const glyphs = {
    latale: '<path d="m3 19 4-2 9-10 6-1M2 13l3-3 9-5 6 1" fill="none" stroke="currentColor" stroke-width="2.3"/><path fill="#ffc859" stroke="#8a6227" d="m13 3 2.5 6 6.5 2-6.5 2.5-2.5 6-2.5-6L4 11l6.5-2Z"/>',
    minecraft: '<path fill="#359578" d="m12 2 9 5v10l-9 5-9-5V7z"/><path fill="#7bcf87" d="m12 2 9 5-9 5-9-5Z"/><path fill="#226956" d="m12 12 9-5v10l-9 5z"/><path fill="#d9ffba" d="m5 8 2 1v3l-2-1zm4 2 2 1v2l-2-1z"/>',
  };
  return '<span class="plugin-mark ' + (id === 'minecraft' ? 'mc' : '') +
    '"><svg aria-hidden="true" viewBox="0 0 24 24">' +
    (glyphs[id] || '<path fill="currentColor" d="M3 3h18v18H3z"/>') + '</svg></span>';
}

async function pluginStore(options = {}) {
  popup('插件仓库', '<section id="plugin-store">' +
    '<div class="plugin-head"><div><strong>游戏插件</strong><small>GitHub · azathrix/HoshiMew</small></div>' +
    '<div><button id="plugin-network">网络设置</button> <button id="plugin-refresh">检查更新</button></div></div>' +
    '<div id="plugin-message" role="status"></div><div id="plugin-items"></div>' +
    '<div class="plugin-note">游戏插件可以读写本机文件。仅安装你信任的代码，下载和离线安装均校验官方 SHA-256。</div>' +
    '<div class="formend"><input id="plugin-file" type="file" accept=".zip" hidden>' +
    '<button id="plugin-zip">从 ZIP 安装</button><button id="plugin-folder">开发者目录</button>' +
    '<button id="plugin-restart" class="primary" hidden>重启生效</button><button id="plugin-close">完成</button></div></section>');
  const host = $('plugin-store'), message = $('plugin-message'), list = $('plugin-items');
  let busy = false, model, sequence = 0;
  const alive = () => host === $('plugin-store') && $('modal').open;
  function say(text, warn = false) {
    message.classList.toggle('warn', warn);
    message.textContent = text;
  }
  function openGame(id) {
    if (options.root) return openProject(options.root);
    createDialog(id);
    for (const [key, value] of options.draft || []) $(key).value = value;
  }
  function render(value) {
    model = value;
    state.profiles = value.profiles;
    if (!state.project) showHub();
    if (!alive()) return;
    const button = (action, label, primary = false) =>
      '<button data-plugin-action="' + action + '"' + (primary ? ' class="primary"' : '') + '>' + label + '</button>';
    list.innerHTML = value.items.map((p) => {
      const needed = options.required === p.id;
      const status = p.dev ? '开发模式' : p.pending ? '重启后生效' : !p.compatible ? '需更新编辑器' :
        p.upgrade ? '有新版本' : p.active ? '已安装' : p.installed ? '加载失败' : '未安装';
      const actions = [];
      if (!p.pending) {
        if (p.compatible && (!p.active || p.upgrade))
          actions.push(button('install', p.upgrade ? '更新至 ' + esc(p.version) : p.installed ? '修复' : '安装', true));
        if (p.active && (!options.root || needed) && (!state.project || options.root || options.creating))
          actions.push(button('use', options.root ? '继续打开工程' : '新建工程', !p.upgrade));
        if (p.rollback && !p.dev) actions.push(button('rollback', '切换到 ' + esc(p.rollback)));
        if (p.installed && !p.dev) actions.push(button('remove', '卸载'));
      }
      return '<article class="plugin-item' + (needed ? ' needed' : '') + '" data-id="' + esc(p.id) + '">' +
        pluginMark(p.id) + '<div class="plugin-info"><div><b>' + esc(p.name) + '</b><small>v' +
        esc(p.installed || p.version) + '</small></div><p>' + esc(p.description) + '</p>' +
        p.formats.map((f) => '<span>' + esc(f) + '</span>').join('') +
        '</div><div class="plugin-ops"><small class="' + (p.active ? 'installed' : '') + '">' +
        (needed ? '工程需要 · ' : '') + status + '</small><div>' + actions.join('') + '</div></div></article>';
    }).join('');
    $('plugin-restart').hidden = !window.desktop?.restart || !value.items.some(p => p.pending);
    if (value.errors.length) say(value.errors.join(' · '), true);
  }
  async function refresh() {
    const ticket = ++sequence;
    const btn = $('plugin-refresh');
    btn.disabled = true;
    btn.textContent = '正在检查…';
    try {
      const value = await send('plugin-refresh', {});
      if (!alive() || ticket !== sequence) return;
      const updates = value.items.filter(p => p.upgrade).length;
      say(updates ? updates + ' 个插件可以更新' : '已同步 GitHub 仓库');
      render(value);
    } catch (error) {
      if (ticket === sequence && alive()) say(error.message + '。当前显示本机清单。', true);
    } finally {
      btn.disabled = false;
      btn.textContent = '检查更新';
    }
  }
  async function change(action, p, archive) {
    if (busy) return;
    const title = p?.name || '本地插件';
    if (action === 'remove' && !confirm('卸载「' + title + '」？重启后将无法打开对应工程。译文、缓存和原件备份会保留。')) return;
    ++sequence;
    busy = true;
    const controls = [...host.querySelectorAll('button')];
    controls.forEach(b => b.disabled = true);
    host.setAttribute('aria-busy', 'true');
    say(action === 'install' ? '正在下载并校验 ' + title + '…' : '正在处理 ' + title + '…');
    const timer = action === 'install' && setInterval(async () => {
      if (!alive() || !busy) return;
      try {
        const info = await api('plugin-progress');
        if (info.total && alive() && busy) say([title, info.source,
          Math.floor(100 * info.received / info.total) + '%', info.switches ? '正在换源' : ''].filter(Boolean).join(' · '));
      } catch (error) {
        if (alive() && busy) say(error.message, true);
      }
    }, 500);
    try {
      const value = await send('plugin-' + action, archive ? { archive } : { id: p.id, sha256: p.sha256 });
      render(value);
      if (!alive()) return;
      const pending = value.items.some(v => v.pending);
      say(pending ? '变更已保存，重启后生效。当前工程可以继续使用。' : '安装完成，插件已启用。');
    } catch (error) {
      say(error.message, true);
    } finally {
      clearInterval(timer);
      controls.forEach(b => b.disabled = false);
      host.removeAttribute('aria-busy');
      busy = false;
    }
  }
  list.onclick = run(async (event) => {
    const target = event.target.closest('[data-plugin-action]');
    if (!target || busy) return;
    const item = model.items.find(p => p.id === target.closest('article').dataset.id);
    const action = target.dataset.pluginAction;
    if (action === 'use') return openGame(item.id);
    await change(action, item);
  });
  click('plugin-network', () => networkDialog(() => pluginStore(options)));
  click('plugin-refresh', refresh);
  click('plugin-folder', () => window.desktop ? window.desktop.showDirectory(state.pluginDirectory) : say(state.pluginDirectory));
  click('plugin-close', () => options.draft ? openGame(options.preferred) : $('modal').close());
  click('plugin-zip', () => $('plugin-file').click());
  $('plugin-file').onchange = run(async (event) => {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) return say('安装包不能超过 4 MB', true);
    const buffer = new Uint8Array(await file.arrayBuffer());
    let text = '';
    for (let i = 0; i < buffer.length; i += 16384) text += String.fromCharCode(...buffer.subarray(i, i + 16384));
    await change('import', null, btoa(text));
  });
  click('plugin-restart', async () => {
    if (state.dirty) return say('请先保存当前译文，再重启。', true);
    await send('check-restart', {});
    await window.desktop.restart();
  });
  const local = await api('plugin-list');
  if (!alive()) return;
  render(local);
  if (options.required) say('此工程需要对应游戏插件。安装后点击「继续打开工程」。');
  else if (options.creating) say('安装后点击「新建工程」即可开始。');
  else if (!local.errors.length) say('首次安装立即可用。更新和卸载将在重启后生效。');
  await refresh();
}
