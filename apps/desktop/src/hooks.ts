/** Hooks compartidos por las vistas que leen ajustes o el estado de los modelos de traducción. */
import type { DeepPartial, LLMOverview, Settings, UpdateChannel, UpdateCheckEntry, UpdaterSettings, UpdaterSnapshot } from '@starblitz/shared';
import { useCallback, useEffect, useState } from 'react';
import { create } from 'zustand';
import { bridge } from './bridge';
import { client, reportError, useApp } from './store';

export function useSettings() {
  const [settings, setSettings] = useState<Settings | null>(null);
  useEffect(() => { client().settings().then(setSettings).catch(reportError); }, []);
  const update = useCallback(async (patch: DeepPartial<Settings>) => {
    try {
      setSettings(await client().updateSettings(patch));
      useApp.getState().refreshSystem();
    } catch (e) { reportError(e, 'No se pudo guardar el ajuste'); }
  }, []);
  return { settings, update };
}

export type UpdateSettings = (patch: DeepPartial<Settings>) => Promise<void>;

/** Estado de los modelos de traducción; se recarga solo cuando termina una descarga o una comparación. */
export function useLLM() {
  const [data, setData] = useState<LLMOverview | null>(null);
  const jobs = useApp((s) => s.jobs);
  const finished = Object.values(jobs).filter((j) => j.kind === 'llm_install' && (j.status === 'done' || j.status === 'cancelled' || j.status === 'error')).length;
  const reload = useCallback(() => client().llm().then(setData).catch(reportError), []);
  useEffect(() => { reload(); }, [reload, finished]);
  return { data, reload };
}

// ===== Actualizador (FASE 8): solo en la app de escritorio; en navegador bridge.updater no existe =====

interface UpdaterUiState {
  snapshot: UpdaterSnapshot | null;
  settings: UpdaterSettings | null;
  history: UpdateCheckEntry[];
}

const useUpdaterStore = create<UpdaterUiState>(() => ({ snapshot: null, settings: null, history: [] }));

export function useUpdater() {
  const state = useUpdaterStore();
  const refresh = useCallback(async () => {
    const u = bridge?.updater;
    if (!u) return;
    try {
      const [snapshot, settings, history] = await Promise.all([u.snapshot(), u.settings(), u.history()]);
      useUpdaterStore.setState({ snapshot, settings, history });
    } catch (e) { reportError(e, 'No se pudo consultar el actualizador'); }
  }, []);
  useEffect(() => {
    const u = bridge?.updater;
    if (!u) return;
    void refresh();
    // El proceso principal empuja cada cambio de estado; el historial se recarga al terminar cada paso.
    return u.onState((s) => {
      useUpdaterStore.setState({ snapshot: s });
      if (s.phase === 'idle' || s.phase === 'available' || s.phase === 'ready' || s.phase === 'error') void refresh();
    });
  }, [refresh]);
  return {
    canUpdate: !!bridge?.updater,
    ...state,
    refresh,
    check: () => bridge?.updater?.check() ?? Promise.resolve(null),
    install: () => bridge?.updater?.install() ?? Promise.resolve(null),
    postpone: () => bridge?.updater?.postpone() ?? Promise.resolve(null),
    saveSettings: (patch: { channel?: UpdateChannel; autoCheck?: boolean; autoInstall?: boolean }) => bridge?.updater?.setSettings(patch) ?? Promise.resolve(null),
  };
}
