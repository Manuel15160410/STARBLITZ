/** Una página ilegible no impide usar su proyecto (mismos casos que engine/tests/test_damaged_page.py). */
import { describe, expect, it } from 'vitest';
import { defaultStyle, newProject, newRegion } from '../../src/engine/core/schema';
import { todoFor } from '../../src/engine/pipeline/processor';
import { MemoryStorage } from '../../src/engine/store/docs';
import { ProjectStore } from '../../src/engine/store/projects';

const region = (k: number) => ({ ...newRegion({ id: `region000${k}`, order: k, kind: 'dialogue', bbox: [0, 0, 9, 9], lines: [], vertical: false, line_size: 9, bubble: null,
  layout_box: [0, 0, 9, 9], source_text: 'HI', ocr_confidence: 1, ocr_engine: 't', max_chars: 40, style: defaultStyle(), erase: true, render: true }), translation: `Hola ${k}`, status: 'edited' as const });

async function book() {
  const storage = new MemoryStorage();
  const store = new ProjectStore(storage, async (b) => b, async () => ({ width: 400, height: 600 }));
  const project = newProject({ id: await store.newProjectId(), name: 'Obra', source_lang: 'ja', target_variant: 'es-419', reading_direction: 'rtl',
    direction_auto: false, honorifics: 'adapt', sfx: 'keep', translation_profile: 'natural' });
  await store.create(project);
  for (let i = 0; i < 3; i++) {
    const page = await store.addPage(project, new Blob(['x'], { type: 'image/png' }), { ext: 'png', filename: `${i}.png`, width: 400, height: 600, sha1: `s${i}`, dhash: '0'.repeat(16), duplicate_of: null });
    Object.assign(page, { regions: [region(0), region(1)], status: 'cleaned' });
    await store.savePage(project.id, page);
  }
  await store.save(project);
  const key = `page/${project.id}/${project.page_ids[1]}`;
  return { storage, store, project, key };
}

describe('página dañada', () => {
  it.each([null, [], { id: 1 }, 'texto'])('el proyecto se abre y la página se puede rehacer (%j)', async (content) => {
    const { storage, store, project, key } = await book();
    await storage.putDoc(key, content);
    const pages = await store.pages(await store.get(project.id));
    expect(pages.map((p) => p.status)).toEqual(['cleaned', 'error', 'cleaned']);
    expect(pages[1]).toMatchObject({ id: project.page_ids[1], index: 1, width: 400, height: 600, ext: 'png', regions: [] });
    expect(pages[1].error).toContain('dañados');
    expect(todoFor(pages[1], ['analyze', 'translate', 'clean'], false)).toEqual(['analyze', 'translate', 'clean']);
    expect((await store.list())[0].page_count).toBe(3);
    expect(await storage.getDoc(key)).toEqual(content);
  });

  it('rescata los textos sanos y guarda copia de lo dañado antes de escribir', async () => {
    const { storage, store, project, key } = await book();
    const data = (await storage.getDoc<Record<string, unknown>>(key))!;
    (data.regions as Record<string, unknown>[])[0].bbox = 'roto';
    await storage.putDoc(key, data);
    const page = await store.getPage(project.id, project.page_ids[1]);
    expect(page.regions.map((r) => r.translation)).toEqual(['Hola 1']);
    expect(page.error).toContain('1 texto');
    Object.assign(page, { status: 'analyzed', error: '' });
    await store.savePage(project.id, page);
    expect((await store.getPage(project.id, page.id)).status).toBe('analyzed');
    expect(await storage.getDoc(`damaged/${project.id}/${page.id}`)).toEqual(data);
    await store.delete(project.id);
    expect(await storage.listDocKeys('')).toEqual([]);
  });

  it('si solo no se podía leer en ese momento, no se sobrescribe', async () => {
    const { storage, store, project, key } = await book();
    const good = await storage.getDoc(key);
    await storage.putDoc(key, {});
    const page = await store.getPage(project.id, project.page_ids[1]);
    await storage.putDoc(key, good);
    await expect(store.savePage(project.id, page)).rejects.toThrow();
    expect(await storage.getDoc(key)).toEqual(good);
  });

  it('una página perdida se ve y se puede eliminar; ordenar funciona; las desconocidas no existen', async () => {
    const { storage, store, project, key } = await book();
    await storage.deleteDoc(key);
    await store.reorder(project, [...project.page_ids].reverse());
    await store.save(project);
    expect((await store.pages(project))[1]).toMatchObject({ status: 'error', index: 1 });
    await storage.deleteByPrefix(`img/${project.id}/${project.page_ids[1]}/`);
    expect((await store.pages(project))[1].error).toContain('imagen');
    await store.deletePage(project, project.page_ids[1]);
    expect((await store.pages(project)).map((p) => p.status)).toEqual(['cleaned', 'cleaned']);
    await expect(store.getPage(project.id, 'gdesconocida')).rejects.toMatchObject({ code: 'not_found' });
  });
});
