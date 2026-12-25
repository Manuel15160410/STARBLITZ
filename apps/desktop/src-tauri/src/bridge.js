// Puente entre la interfaz y Rust, con la misma forma que el de Electron (`electron/preload.ts`). La interfaz nunca toca el sistema de archivos.
(() => {
  if (window.top !== window) return;
  const invoke = (cmd, args, options) => window.__TAURI_INTERNALS__.invoke(cmd, args, options);
  let flush = async () => {};
  Object.defineProperty(window, '__starblitzFlush', { value: () => Promise.resolve().then(() => flush()).catch(() => {}).finally(() => invoke('app_flushed')) });
  const updater = () => {
    const ask = (op, args = {}) => invoke('updater', { request: { op, ...args } });
    const listeners = new Set();
    Object.defineProperty(window, '__starblitzUpdater', { value: (state) => listeners.forEach((cb) => cb(state)) });
    return Object.freeze({
      snapshot: () => ask('snapshot'), check: () => ask('check'), install: () => ask('install'), postpone: () => ask('postpone'),
      settings: () => ask('settings'), setSettings: (patch) => ask('set_settings', patch), history: () => ask('history'),
      onState: (cb) => { listeners.add(cb); return () => listeners.delete(cb); },
    });
  };
  const bridge = {
    platform: __PLATFORM__,
    engineInfo: () => invoke('engine_info'),
    appInfo: () => invoke('app_info'),
    openExternal: (url) => invoke('open_external', { url }),
    openDataDir: (sub) => invoke('open_data_dir', { logs: sub === 'logs' }),
    saveFiles: async (files, kind) => {
      if (!files.length || !(await invoke('save_pick', { names: files.map((f) => f.name), kind }))) return { saved: [] };
      for (const [i, f] of files.entries()) await invoke('save_write', new Uint8Array(f.data), { headers: { 'x-index': String(i) } });
      return { saved: await invoke('save_done') };
    },
    ...(__UPDATER__ ? { updater: updater() } : {}),
    onFlushBeforeClose: (fn) => { flush = fn; },
  };
  Object.defineProperty(window, 'starblitz', { value: Object.freeze(bridge) });
})();
