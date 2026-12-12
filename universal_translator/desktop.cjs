const { app, BrowserWindow, dialog, Menu, nativeTheme, session, ipcMain, shell } = require('electron');
const { spawn } = require('node:child_process');
const { randomBytes } = require('node:crypto');
const { existsSync } = require('node:fs');
const { createUpdates, connectFeed } = require('./updates.cjs');
const { stat, writeFile, rm } = require('node:fs/promises');
const { join } = require('node:path');
const { createInterface } = require('node:readline');

const token = randomBytes(32).toString('hex');
let child;
let window;

function startWorkbench() {
  const python = process.env.GAME_TRANSLATOR_PYTHON || 'python';
  const backend = app.isPackaged ? join(process.resourcesPath, 'backend', 'translator-backend.exe') : python;
  const launcherArgs = app.isPackaged ? [] : ['-m', 'universal_translator.server'];
  child = spawn(backend, [...launcherArgs, '--desktop', '--port', '0'], {
    cwd: app.isPackaged ? process.resourcesPath : join(__dirname, '..'),
    env: { ...process.env, GAME_TRANSLATOR_DESKTOP_TOKEN: token },
    stdio: ['pipe', 'pipe', 'ignore'],
    windowsHide: true
  });
  return new Promise((resolve, reject) => {
    const output = createInterface({ input: child.stdout });
    const timeout = setTimeout(() => reject(new Error('等待本机翻译服务启动超时。')), 60000);
    child.once('error', () => reject(new Error('无法启动本机翻译服务。')));
    child.once('exit', code => reject(new Error(`本机翻译服务启动失败（${code}）。`)));
    child.stdin.on('error', () => {});
    output.on('line', line => {
      const match = /^READY (\d+)$/.exec(line);
      if (match) {
        clearTimeout(timeout);
        resolve('http://127.0.0.1:' + match[1]);
      }
    });
    child.once('spawn', () => child.unref());
    child.once('close', () => output.close());
    output.once('close', () => clearTimeout(timeout));
  });
}

async function openWindow() {
  nativeTheme.themeSource = 'light';
  const origin = await startWorkbench();
  const isolatedSession = session.fromPartition('translation-workbench');
  isolatedSession.webRequest.onBeforeSendHeaders({ urls: [origin + '/*'] }, (details, callback) => {
    details.requestHeaders['X-Workbench-Token'] = token;
    callback({ requestHeaders: details.requestHeaders });
  });
  isolatedSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  Menu.setApplicationMenu(null);
  ipcMain.handle('choose-path', async (event, kind) => {
    if (event.sender !== window?.webContents || new URL(event.senderFrame.url).origin !== origin) return '';
    const file = kind === 'mod' || kind === 'database';
    const result = await dialog.showOpenDialog(window, {
      title: kind === 'database' ? '选择旧工作台数据库' : file ? '选择单个模组' : '选择目录',
      properties: file ? ['openFile'] : ['openDirectory', 'createDirectory'],
      ...(file ? { filters: [kind === 'database' ? { name: '翻译数据库', extensions: ['sqlite3','sqlite','db'] } : { name: 'Minecraft 模组', extensions: ['jar','zip'] }] } : {})
    });
    return result.canceled ? '' : result.filePaths[0];
  });
  ipcMain.handle('show-directory', async (event, dir) => {
    if (event.sender !== window?.webContents || new URL(event.senderFrame.url).origin !== origin) return;
    if ((await stat(dir)).isDirectory()) await shell.openPath(dir);
  });
  ipcMain.handle('restart-editor', async (event) => {
    if (event.sender !== window?.webContents || new URL(event.senderFrame.url).origin !== origin) return;
    app.relaunch();
    app.quit();
  });
  window = new BrowserWindow({
    width: 1480, height: 930, minWidth: 900, minHeight: 620, show: false,
    title: 'HoshiMew · 星喵译坊', backgroundColor: '#ffffff',
    icon: join(__dirname, 'app.ico'),
    webPreferences: { preload: join(__dirname, 'preload.cjs'), session: isolatedSession, contextIsolation: true, sandbox: true, nodeIntegration: false }
  });
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.on('will-navigate', (event, url) => {
    if (new URL(url).origin !== origin) event.preventDefault();
  });
  window.once('ready-to-show', () => window.show());
  window.on('closed', () => { window = undefined; });
  if (app.isPackaged) {
    const { autoUpdater } = require('electron-updater');
    const optOut = join(app.getPath('userData'), 'skip-editor-updates');
    const updates = createUpdates(autoUpdater, app.getVersion(), !existsSync(optOut),
      enabled => enabled ? rm(optOut, { force: true }) : writeFile(optOut, '1'),
      value => window?.webContents.send('editor-update-state', value),
      await connectFeed(autoUpdater, origin, token));
    ipcMain.handle('editor-update', (event, action) => {
      if (event.sender !== window?.webContents || event.senderFrame !== window.webContents.mainFrame ||
          new URL(event.senderFrame.url).origin !== origin) return;
      return updates(action);
    });
    setTimeout(() => updates('background'), 8000).unref();
    setInterval(() => updates('background'), 6 * 60 * 60 * 1000).unref();
  }
  await window.loadURL(origin);
}

if (app.isPackaged && !app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (window?.isMinimized()) window.restore();
    window?.focus();
  });
  app.whenReady().then(openWindow).catch(error => {
    dialog.showErrorBox('HoshiMew · 星喵译坊', error.message);
    app.quit();
  });
  app.on('window-all-closed', () => app.quit());
  app.on('will-quit', () => {
    if (child?.exitCode === null) {
      child.stdin.end();
      child.stdout.destroy();
    }
  });
}
