const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('desktop', {
  choose: (kind) => ipcRenderer.invoke('choose-path', kind),
  showDirectory: (path) => ipcRenderer.invoke('show-directory', path),
});
