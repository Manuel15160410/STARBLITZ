/** Reconstruir una página desde el editor o antes de exportar. */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = { updateRegion: vi.fn(), cleanPage: vi.fn(), waitJob: vi.fn(), page: vi.fn() };
vi.mock('../src/store', () => ({ client: () => api, reportError: vi.fn() }));

import { useEditor } from '../src/editor/useEditor';
import { recleanPage } from '../src/reclean';

const stale = { id: 'g', has_clean: true, regions: [{ id: 'r1', translation: '', status: 'review', flags: ['original_kept'], erase: true }] };
const rebuilt = { ...stale, regions: [{ ...stale.regions[0], translation: 'Hola', status: 'edited', flags: [] }] };

describe('recleanPage', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.updateRegion.mockResolvedValue({});
    api.cleanPage.mockResolvedValue({ id: 'j' });
    api.waitJob.mockResolvedValue({ status: 'done' });
    api.page.mockResolvedValue(rebuilt);
    useEditor.getState().load({ id: 'p' } as never, [structuredClone(stale)] as never);
  });

  it('guarda primero lo que se acaba de escribir y deja el editor al día', async () => {
    useEditor.getState().patchRegion('r1', { translation: 'Hola' }, 'Texto');
    useEditor.getState().markClean('g', true);
    expect(await recleanPage('p', 'g')).toEqual(rebuilt);
    expect(api.updateRegion.mock.invocationCallOrder[0]).toBeLessThan(api.cleanPage.mock.invocationCallOrder[0]);
    expect(useEditor.getState().pages[0]).toEqual(rebuilt);
    expect(useEditor.getState().staleClean.g).toBe(false);
  });

  it('si lo escrito no se pudo guardar, no reconstruye con el texto antiguo', async () => {
    api.updateRegion.mockRejectedValue(new Error('motor caído'));
    useEditor.getState().patchRegion('r1', { translation: 'Hola' }, 'Texto');
    await expect(recleanPage('p', 'g')).rejects.toThrow(/sin guardar/);
    expect(api.cleanPage).not.toHaveBeenCalled();
    api.updateRegion.mockResolvedValue({});
    await (await import('../src/editor/useEditor')).flushPending();
  });

  it('un fallo de la tarea llega como error', async () => {
    api.waitJob.mockResolvedValue({ status: 'error', error: 'sin memoria' });
    await expect(recleanPage('p', 'g')).rejects.toThrow('sin memoria');
  });
});
