/**
 * Puente mínimo y tipado entre la interfaz y el proceso principal.
 * La interfaz nunca recibe acceso a Node ni al sistema de archivos.
 */
import { contextBridge, ipcRenderer } from 'electron';
import type { UpdaterBridge, UpdaterSnapshot } from '@starblitz/shared';

contextBridge.exposeInMainWorld('starblitz', {
  platform: process.platform,
  engineInfo: () => ipcRenderer.invoke('engine:info'),
  appInfo: () => ipcRenderer.invoke('app:info'),
  openExternal: (url: string) => ipcRenderer.invoke('shell:openExternal', url),
  openDataDir: (sub?: 'logs') => ipcRenderer.invoke('shell:openDataDir', sub),
  saveFiles: (files: { name: string; data: ArrayBuffer }[], kind: string) => ipcRenderer.invoke('files:save', files, kind),
  /** Al cerrar la ventana, el proceso principal espera a que la interfaz guarde lo pendiente (máx. 5 s). */
  onFlushBeforeClose: (flush: () => Promise<void>) => {
    ipcRenderer.removeAllListeners('app:flush-before-close');
    ipcRenderer.on('app:flush-before-close', () => {
      flush().catch(() => undefined).finally(() => ipcRenderer.send('app:flushed'));
    });
  },
  updater: {
    snapshot: () => ipcRenderer.invoke('updater:snapshot'),
    check: () => ipcRenderer.invoke('updater:check'),
    install: () => ipcRenderer.invoke('updater:install'),
    postpone: () => ipcRenderer.invoke('updater:postpone'),
    settings: () => ipcRenderer.invoke('updater:settings'),
    setSettings: (patch) => ipcRenderer.invoke('updater:set-settings', patch),
    history: () => ipcRenderer.invoke('updater:history'),
    onState: (cb: (s: UpdaterSnapshot) => void) => {
      const listener = (_e: unknown, s: UpdaterSnapshot) => cb(s);
      ipcRenderer.on('updater:state', listener);
      return () => { ipcRenderer.removeListener('updater:state', listener); };
    },
  } satisfies UpdaterBridge,
});
