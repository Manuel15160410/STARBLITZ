/** Imagen limpia desfasada: un globo que conservó su original y ahora tiene traducción hay que reconstruirlo. */
import { describe, expect, it, vi } from 'vitest';
import { needsReclean, recleanStale } from '../src/clean';
import type { Page, Region } from '../src/types';

const region = (extra: Partial<Region> = {}) =>
  ({ id: 'r1', erase: true, render: true, translation: '', status: 'review', flags: ['original_kept', 'untranslated'], ...extra }) as Region;
const page = (regions: Region[], extra: Partial<Page> = {}) => ({ id: 'g1', has_clean: true, regions, ...extra }) as Page;

describe('needsReclean', () => {
  it('sí: la persona tradujo a mano un globo que conservó el original', () => {
    expect(needsReclean(page([region({ translation: 'Hola', status: 'edited' })]))).toBe(true);
  });

  it('sí: se retradujo y ahora hay una traducción válida', () => {
    expect(needsReclean(page([region({ translation: 'Hola', status: 'translated', flags: ['original_kept'] })]))).toBe(true);
  });

  it('no: sigue sin traducción válida (reconstruir no cambiaría nada)', () => {
    expect(needsReclean(page([region()]))).toBe(false);
    expect(needsReclean(page([region({ translation: 'Hola' })]))).toBe(false);
  });

  it('no: la traducción no cabe y nadie la ha cambiado', () => {
    expect(needsReclean(page([region({ translation: 'Larguísima', flags: ['original_kept', 'no_fit'] })]))).toBe(false);
  });

  it('no: globo ya borrado, texto que no se borra o página sin imagen limpia', () => {
    const edited = { translation: 'Hola', status: 'edited' as const };
    expect(needsReclean(page([region({ ...edited, flags: [] })]))).toBe(false);
    expect(needsReclean(page([region({ ...edited, erase: false })]))).toBe(false);
    expect(needsReclean(page([region(edited)], { has_clean: false }))).toBe(false);
  });
});

describe('recleanStale', () => {
  const stale = page([region({ translation: 'Hola', status: 'edited' })], { id: 'vieja' });
  const fine = page([region({ translation: 'Hola', status: 'edited', flags: [] })], { id: 'bien' });
  const rebuilt = page([region({ translation: 'Hola', status: 'edited', flags: [] })], { id: 'vieja', updated: 2 });

  it('reconstruye solo las páginas desfasadas y respeta el orden', async () => {
    const reclean = vi.fn(async () => rebuilt);
    expect(await recleanStale([fine, stale], reclean)).toEqual([fine, rebuilt]);
    expect(reclean.mock.calls).toEqual([[stale]]);
  });

  it('si la reconstrucción falla, el error llega a quien exporta', async () => {
    await expect(recleanStale([stale], async () => { throw new Error('motor caído'); })).rejects.toThrow('motor caído');
  });

  it('cancelar detiene el proceso', async () => {
    const abort = new AbortController();
    abort.abort();
    const reclean = vi.fn(async () => rebuilt);
    await expect(recleanStale([stale], reclean, abort.signal)).rejects.toMatchObject({ name: 'AbortError' });
    expect(reclean).not.toHaveBeenCalled();
  });
});
