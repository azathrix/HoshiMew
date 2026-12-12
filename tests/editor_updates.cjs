const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createUpdates } = require('../universal_translator/updates.cjs');

function fixture(enabled = true) {
  const updater = new EventEmitter();
  const history = [], preferences = [];
  let installs = 0;
  updater.checkForUpdates = async () => ({ isUpdateAvailable: true, updateInfo: { version: '2.0.0' } });
  updater.downloadUpdate = async () => {
    updater.emit('download-progress', { percent: 42.8 });
    updater.emit('update-downloaded', { version: '2.0.0' });
  };
  updater.quitAndInstall = () => { installs++; };
  const command = createUpdates(updater, '1.3.1', enabled, x => preferences.push(x), s => history.push(s));
  return { command, updater, history, preferences, installs: () => installs };
}

test('background download waits for explicit installation', async () => {
  const f = fixture();
  await f.command('install');
  await Promise.all([f.command('background'), f.command('check')]);
  assert.deepEqual(f.history.map(s => s.phase), ['checking', 'available', 'downloading', 'downloading', 'ready']);
  assert.equal(f.history[3].percent, 42);
  assert.equal(f.installs(), 0);
  assert.equal(f.updater.autoInstallOnAppQuit, false);
  await f.command('install');
  await f.command('install');
  assert.equal(f.installs(), 1);
});

test('disabled background checks leave manual downloads available', async () => {
  const f = fixture();
  await f.command('disable');
  assert.equal((await f.command('background')).phase, 'idle');
  assert.equal((await f.command('check')).phase, 'available');
  assert.equal((await f.command('download')).phase, 'ready');
  await f.command('enable');
  assert.deepEqual(f.preferences, [false, true]);
});

test('checksum failure cannot install, retry can report current', async () => {
  const f = fixture();
  f.updater.downloadUpdate = async () => { throw Error('sha512 checksum mismatch'); };
  assert.match((await f.command('background')).message, /校验失败/);
  await f.command('install');
  assert.equal(f.installs(), 0);
  f.updater.checkForUpdates = async () => ({ isUpdateAvailable: false });
  assert.equal((await f.command('check')).phase, 'current');
});
