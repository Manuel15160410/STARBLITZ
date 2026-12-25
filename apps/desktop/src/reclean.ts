import type { Page } from '@starblitz/shared';
import { flushPending, pendingCount, useEditor } from './editor/useEditor';
import { client } from './store';

/** Vuelve a reconstruir la imagen limpia de una página con lo último que se escribió, y actualiza el editor si la tiene abierta. */
export async function recleanPage(projectId: string, pageId: string): Promise<Page> {
  await flushPending();
  if (pendingCount()) throw new Error('Hay cambios sin guardar. Espera a que se guarden e inténtalo de nuevo.');
  const job = await client().cleanPage(projectId, pageId);
  const done = await client().waitJob(job.id, undefined, 500);
  if (done.status !== 'done') throw new Error(done.error || 'No se pudo reconstruir.');
  const page = await client().page(projectId, pageId);
  useEditor.getState().replacePage(page);
  useEditor.getState().markClean(pageId, false);
  return page;
}
