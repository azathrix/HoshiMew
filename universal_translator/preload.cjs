const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('desktop', {
  update: action => ipcRenderer.invoke('editor-update', action),
  onUpdate: handler => ipcRenderer.on('editor-update-state', (_event, state) => handler(state)),
  restart: () => ipcRenderer.invoke('restart-editor'),
  choose: (kind) => ipcRenderer.invoke('choose-path', kind),
  showDirectory: (path) => ipcRenderer.invoke('show-directory', path),
});
