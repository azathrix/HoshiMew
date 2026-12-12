'use strict';

async function initEditorUpdates(desktop) {
  if (!desktop?.update) return;
  let current = await desktop.update('status');
  if (!current) return;
  const button = $('update-menu');
  const titles = {
    idle: '从 GitHub Releases 获取正式版',
    checking: '正在检查更新…',
    current: '已是最新正式版',
    available: '发现新版本',
    downloading: '正在后台下载',
    ready: '更新已就绪',
    installing: '正在重启安装…',
    error: '更新未完成',
  };
  function render(value) {
    current = value;
    const { phase, percent, latest, enabled, message } = value;
    button.textContent = phase === 'ready' ? '重启更新' : phase === 'downloading' ? '下载 ' + percent + '%'
      : phase === 'available' ? '发现新版本' : '版本 ' + value.version;
    button.title = titles[phase] + ' · 编辑器更新';
    button.classList.toggle('primary', phase === 'ready' || phase === 'available');
    if (!$('editor-updates')) return;
    $('update-title').textContent = titles[phase] + (latest ? ' · v' + latest : '');
    $('auto-update').checked = enabled;
    $('update-note').textContent = phase === 'error' ? message
      : phase === 'ready' ? '安装包已校验。保存译文并暂停工程任务后，即可重启安装。'
      : phase === 'downloading' ? [value.source, '已下载 ' + percent + '%', value.switches ? '已切换下载源' : '', '中断后重试可续传'].filter(Boolean).join(' · ')
      : '安装前会等待你确认。游戏插件在「插件仓库」单独更新。';
    $('update-progress').hidden = phase !== 'downloading';
    $('update-progress').value = percent;
    $('update-action').textContent = phase === 'ready' ? '重启并安装' : phase === 'available' ? '下载更新'
      : phase === 'error' ? '重试' : '检查更新';
    $('update-action').disabled = ['checking', 'downloading', 'installing'].includes(phase);
  }
  desktop.onUpdate(render);
  $('local-version').hidden = true;
  button.hidden = false;
  render(current);
  click('update-menu', () => {
    popup('编辑器更新', '<section id="editor-updates"><div class="update-heading"><i class="logo"></i>' +
      '<div><b>星喵译坊 · v' + esc(current.version) + '</b><div id="update-title" role="status"></div></div></div>' +
      '<progress id="update-progress" max="100"></progress>' +
      '<label><input type="checkbox" id="auto-update"> 自动检查并在后台下载正式版</label>' +
      '<p id="update-note"></p><div class="formend"><button id="update-network">网络设置</button><button id="update-close">关闭</button>' +
      '<button id="update-action" class="primary"></button></div></section>');
    render(current);
    click('update-network', () => networkDialog(() => button.click()));
    click('update-close', () => $('modal').close());
    $('auto-update').onchange = run(async event => {
      try {
        await desktop.update(event.target.checked ? 'enable' : 'disable');
      } finally {
        event.target.checked = current.enabled;
      }
    });
    click('update-action', async () => {
      if (current.phase === 'ready') {
        if (state.dirty) throw Error('请先保存当前译文，再重启更新。');
        await send('check-restart', {});
        await desktop.update('install');
      } else {
        await desktop.update(current.phase === 'available' ? 'download' : 'check');
      }
    });
  });
}
initEditorUpdates(window.desktop).catch(() => notice('无法获取编辑器更新状态', true));
