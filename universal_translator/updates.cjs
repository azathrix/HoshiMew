'use strict';

// The renderer can request actions but cannot set the feed, version or installer path.
function createUpdates(updater, version, enabled, save, notify) {
  updater.autoDownload = false;
  updater.autoInstallOnAppQuit = false;
  updater.allowPrerelease = false;
  updater.allowDowngrade = false;
  let state = { version, enabled, phase: 'idle', latest: '', percent: 0 };
  function set(fields) {
    state = { ...state, ...fields };
    notify(state);
  }
  function failed(error) {
    const detail = String(error?.message || error);
    const message = /sha512|checksum/i.test(detail) ? '安装包校验失败，请重新检查更新。'
      : /ENOSPC/.test(detail) ? '磁盘空间不足，请清理后重试。'
      : /404|No published versions/i.test(detail) ? '尚未找到正式版更新，请稍后重试。'
      : '无法完成更新，请检查网络或稍后重试。';
    set({ phase: 'error', message });
  }
  updater.on('error', failed);
  updater.on('download-progress', ({ percent }) => {
    if (state.phase !== 'downloading') return;
    const value = Math.min(99, Math.max(0, Math.floor(percent)));
    if (value !== state.percent) set({ percent: value });
  });
  updater.on('update-downloaded', info => set({ phase: 'ready', latest: info.version, percent: 100 }));
  async function download() {
    set({ phase: 'downloading', percent: 0 });
    await updater.downloadUpdate();
  }
  async function command(action) {
    if (action === 'enable' || action === 'disable') {
      const enabled = action === 'enable';
      await save(enabled);
      set({ enabled });
    } else if (action === 'install' && state.phase === 'ready') {
      set({ phase: 'installing' });
      try { updater.quitAndInstall(true, true); } catch (error) { failed(error); }
    } else if (action === 'download' && state.phase === 'available') {
      try { await download(); } catch (error) { failed(error); }
    } else if (['check', 'background'].includes(action) &&
        ['idle', 'current', 'available', 'error'].includes(state.phase) &&
        (state.enabled || action === 'check')) {
      set({ phase: 'checking', latest: '', message: '', percent: 0 });
      try {
        const result = await updater.checkForUpdates();
        if (!result) throw Error('Updater unavailable');
        if (!result.isUpdateAvailable) {
          set({ phase: 'current' });
        } else {
          set({ phase: 'available', latest: result.updateInfo.version });
          if (state.enabled) await download();
        }
      } catch (error) { failed(error); }
    }
    return state;
  }
  return command;
}

module.exports = { createUpdates };
