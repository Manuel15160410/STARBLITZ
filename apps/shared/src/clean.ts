/**
 * Imagen limpia desfasada. Al reconstruir, un texto sin traducción válida conserva su original (`original_kept`) y no se
 * rotula encima. Si después la persona lo traduce, la traducción no se ve ni se exporta hasta volver a reconstruir la página.
 * Se deduce de los datos guardados (no de la sesión), así que también vale al reabrir el proyecto o exportar sin pasar por el editor.
 */
import type { Page, Region } from './types';

/** ¿Reconstruir borraría ahora este original conservado? Mismo criterio que `plan_clean` / `planClean`. */
function canReplaceOriginal(r: Region): boolean {
  if (!r.erase || !r.flags.includes('original_kept')) return false;
  if (r.status === 'edited' || r.status === 'approved') return true;
  return !!r.translation.trim() && !['refused', 'untranslated', 'no_fit'].some((f) => r.flags.includes(f));
}

export function needsReclean(page: Page): boolean {
  return page.has_clean && page.regions.some(canReplaceOriginal);
}

/** Reconstruye las páginas desfasadas antes de exportar. Si una falla, falla la exportación: no se omiten textos en silencio. */
export async function recleanStale(pages: Page[], reclean: (page: Page) => Promise<Page>, signal?: AbortSignal): Promise<Page[]> {
  const out: Page[] = [];
  for (const page of pages) {
    if (signal?.aborted) throw new DOMException('Exportación cancelada', 'AbortError');
    out.push(needsReclean(page) ? await reclean(page) : page);
  }
  return out;
}
