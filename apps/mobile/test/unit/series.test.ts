/** Series en el teléfono: los capítulos comparten personajes y glosario (mismos casos que engine/tests/test_series.py). */
import { describe, expect, it } from 'vitest';
import type { GlossaryEntry, Project } from '@starblitz/shared';
import { newProject } from '../../src/engine/core/schema';
import { MemoryStorage } from '../../src/engine/store/docs';
import { ProjectStore } from '../../src/engine/store/projects';
import { prioritizeCharacters } from '../../src/engine/translate/plain';

const term = (source: string, target: string): GlossaryEntry => ({ source, target, note: '', locked: false });
const pairs = (p: Project) => p.glossary.map((g) => [g.source, g.target]);

function setup() {
  const storage = new MemoryStorage();
  const store = new ProjectStore(storage, async (b) => b);
  const chapter = async (name: string, series_id = '', glossary: GlossaryEntry[] = []) => {
    const p = newProject({ id: await store.newProjectId(), name, source_lang: 'ja', target_variant: 'es-419', reading_direction: 'rtl',
      direction_auto: false, honorifics: 'adapt', sfx: 'keep', translation_profile: 'natural' });
    await store.create({ ...p, series_id, glossary });
    return p.id;
  };
  const edit = async (id: string, fn: (p: Project) => void) => { const p = await store.get(id); fn(p); await store.save(p); };
  return { storage, store, chapter, edit };
}

describe('series', () => {
  it('los capítulos comparten memoria; los sueltos no', async () => {
    const { store, chapter, edit } = setup();
    const sid = (await store.createSeries('Mi obra')).id;
    const one = await chapter('1', sid), two = await chapter('2', sid), alone = await chapter('suelto');
    await edit(one, (p) => p.glossary.push(term('Zan', 'Corte')));
    expect(pairs(await store.get(two))).toEqual([['Zan', 'Corte']]);
    expect(pairs(await store.get(alone))).toEqual([]);
    expect(pairs(await store.get(await chapter('3', sid)))).toEqual([['Zan', 'Corte']]);
    expect((await store.list()).filter((p) => p.series_name === 'Mi obra')).toHaveLength(3);
    expect(await store.listSeries()).toMatchObject([{ name: 'Mi obra', project_count: 3, glossary: 1 }]);
  });

  it('guardar una copia antigua no deshace lo cambiado en otro capítulo', async () => {
    const { store, chapter, edit } = setup();
    const sid = (await store.createSeries('Mi obra')).id;
    const one = await chapter('1', sid), two = await chapter('2', sid);
    const old = await store.get(one);
    await edit(two, (p) => p.glossary.push(term('Zan', 'Corte')));
    await store.save(old);
    expect(pairs(await store.get(one))).toEqual([['Zan', 'Corte']]);
  });

  it('una copia modificada con carrySeries sí puede borrar', async () => {
    const { store, chapter } = setup();
    const sid = (await store.createSeries('Mi obra')).id;
    const one = await chapter('1', sid, [term('A', 'a')]), two = await chapter('2', sid);
    const p = await store.get(two);
    await store.save(store.carrySeries(p, { ...p, glossary: [] }));
    expect(pairs(await store.get(one))).toEqual([]);
  });

  it('entrar fusiona, salir conserva una copia y disolver no borra capítulos', async () => {
    const { store, chapter, edit } = setup();
    const sid = (await store.createSeries('Mi obra')).id;
    const one = await chapter('1', sid, [term('A', 'a')]), two = await chapter('2', '', [term('B', 'b')]);
    await edit(two, (p) => { p.series_id = sid; });
    expect(pairs(await store.get(one))).toEqual([['A', 'a'], ['B', 'b']]);
    await edit(two, (p) => { p.series_id = ''; });
    await edit(two, (p) => { p.glossary = []; });
    expect(pairs(await store.get(one))).toHaveLength(2);
    await store.deleteSeries(sid);
    expect(await store.listSeries()).toEqual([]);
    const left = await store.get(one);
    expect([left.series_id, pairs(left).length]).toEqual(['', 2]);
  });

  it('el mismo nombre reutiliza la serie', async () => {
    const { store } = setup();
    expect((await store.createSeries(' Mi obra ')).id).toBe((await store.createSeries('mi OBRA')).id);
  });

  it('los personajes de la página van primero', () => {
    const cast = [{ source: 'A子' }, { source: 'B男' }, { source: '愛子' }];
    expect(prioritizeCharacters(cast, ['愛子、来い！']).map((c) => c.source)).toEqual(['愛子', 'A子', 'B男']);
  });
});
