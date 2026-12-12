const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('desktop', {
  restart: () => ipcRenderer.invoke('restart-editor'),
  choose: (kind) => ipcRenderer.invoke('choose-path', kind),
  showDirectory: (path) => ipcRenderer.invoke('show-directory', path),
});
