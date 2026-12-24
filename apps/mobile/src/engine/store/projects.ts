/**
 * Persistencia de proyectos en el dispositivo (equivalente a `projects/store.py`).
 *
 * Claves:  project/<pid>                  proyecto
 *          page/<pid>/<gid>               página (regiones incluidas)
 *          damaged/<pid>/<gid>            copia de una página dañada, guardada antes de rehacerla
 *          run/<pid>                      estado de la última ejecución
 *          series/<sid>                   serie: personajes y glosario comunes a varios capítulos
 *          img/<pid>/<gid>/<tipo>         imágenes: original, thumb, mask, clean, cthumb
 */
import { applyEdits, joinMemory, type Character, type GlossaryEntry, type Page, type Project, type ProjectSummary, type Region, type SeriesSummary } from '@starblitz/shared';
import { AppError, NotFoundError, ValidationError } from '../core/errors';
import { newId, validateId } from '../core/ids';
import { KeyedMutex } from '../core/mutex';
import { mergeStyle, defaultStyle, newPage, now, sanitizeRegion } from '../core/schema';
import type { DocStorage } from './docs';

export type ImageKind = 'original' | 'thumb' | 'mask' | 'clean' | 'cthumb';

export interface ThumbMaker {
  (original: Blob): Promise<Blob>;
}

/** Obra con varios capítulos (proyectos) que comparten personajes y glosario. */
export interface Series { id: string; name: string; created: number; updated: number; characters: Character[]; glossary: GlossaryEntry[] }
type Memory = Pick<Series, 'id' | 'characters' | 'glossary'>;

async function imageSize(image: Blob): Promise<{ width: number; height: number }> {
  const bitmap = await createImageBitmap(image);
  const size = { width: bitmap.width, height: bitmap.height };
  bitmap.close();
  return size;
}

const isBox = (v: unknown) => Array.isArray(v) && v.length === 4 && v.every((n) => Number.isFinite(n));
const isRegion = (r: Region | null) => !!r && typeof r === 'object' && typeof r.id === 'string' && typeof r.translation === 'string' && typeof r.source_text === 'string'
  && isBox(r.bbox) && isBox(r.layout_box) && Array.isArray(r.flags) && !!r.style && typeof r.style === 'object';

/** ¿Se puede usar la página tal como está guardada? */
function isPage(v: unknown): v is Page {
  const p = v as Page | null | undefined;
  return !!p && typeof p === 'object' && typeof p.id === 'string' && typeof p.status === 'string' && p.width > 0 && p.height > 0
    && Array.isArray(p.regions) && p.regions.every(isRegion);
}

export class ProjectStore {
  /** Memoria de la serie tal como se leyó con cada proyecto: al guardar solo se llevan los cambios hechos desde entonces. */
  private seriesBase = new WeakMap<Project, Memory>();
  private mutex = new KeyedMutex();
  /** Páginas reconstruidas en memoria porque sus datos no se pudieron leer. */
  private damaged = new WeakSet<Page>();

  constructor(readonly storage: DocStorage, private thumbs: ThumbMaker, private measure: (image: Blob) => Promise<{ width: number; height: number }> = imageSize) {}

  /** Ejecuta `fn` con el proyecto bloqueado: las modificaciones concurrentes de un mismo proyecto se encadenan. */
  mutate<T>(projectId: string, fn: () => Promise<T>): Promise<T> {
    return this.mutex.run(projectId, fn);
  }

  // -- claves -------------------------------------------------------------
  private kProject = (pid: string) => `project/${validateId(pid, 'proyecto')}`;
  private kPage = (pid: string, gid: string) => `page/${validateId(pid, 'proyecto')}/${validateId(gid, 'página')}`;
  private kImg = (pid: string, gid: string, kind: ImageKind) => `img/${validateId(pid, 'proyecto')}/${validateId(gid, 'página')}/${kind}`;
  private kRun = (pid: string) => `run/${validateId(pid, 'proyecto')}`;

  // -- proyectos ------------------------------------------------------------
  async list(): Promise<ProjectSummary[]> {
    const keys = await this.storage.listDocKeys('project/');
    const out: ProjectSummary[] = [];
    for (const key of keys) {
      const project = await this.storage.getDoc<Project>(key);
      if (!project || !Array.isArray(project.page_ids)) continue; // proyecto ilegible: se ignora
      out.push(await this.summary(project));
    }
    return out.sort((a, b) => b.updated - a.updated);
  }

  async summary(project: Project): Promise<ProjectSummary> {
    const pages = await this.pages(project);
    const regions = pages.flatMap((p) => p.regions);
    return {
      id: project.id, name: project.name, created: project.created, updated: project.updated, source_lang: project.source_lang,
      detected_lang: project.detected_lang, target_variant: project.target_variant, page_count: pages.length,
      cover_page_id: project.cover_page_id ?? project.page_ids[0] ?? null, regions: regions.length,
      translated: regions.filter((r) => r.translation.trim()).length, review: regions.filter((r) => r.status === 'review').length,
      approved_pages: pages.filter((p) => p.approved).length, cleaned_pages: pages.filter((p) => p.has_clean).length,
      last_job: project.last_job, series_id: project.series_id ?? '', series_name: project.series_id ? (await this.readSeries(project.series_id))?.name ?? '' : '',
    };
  }

  async newProjectId(): Promise<string> {
    for (;;) {
      const id = newId('p');
      if (!(await this.storage.getDoc(this.kProject(id)))) return id;
    }
  }

  async create(project: Project): Promise<Project> {
    await this.save(project);
    return project;
  }

  async get(projectId: string): Promise<Project> {
    const project = await this.storage.getDoc<Project>(this.kProject(projectId));
    if (!project) throw new NotFoundError('el proyecto');
    if (project.series_id) {
      const series = await this.readSeries(project.series_id);
      if (series) this.loadMemory(project, series);
      else project.series_id = ''; // la serie ya no existe: el capítulo sigue con su propia copia
    }
    return project;
  }

  async save(project: Project): Promise<void> {
    if (project.series_id) await this.shareMemory(project);
    project.updated = now();
    await this.storage.putDoc(this.kProject(project.id), project);
  }

  async delete(projectId: string): Promise<void> {
    await this.get(projectId);
    await this.mutate(projectId, async () => {
      const id = validateId(projectId, 'proyecto');
      await this.storage.deleteByPrefix(`page/${id}/`);
      await this.storage.deleteByPrefix(`img/${id}/`);
      await this.storage.deleteByPrefix(`damaged/${id}/`);
      await this.storage.deleteDoc(this.kRun(id));
      await this.storage.deleteDoc(this.kProject(id));
    });
  }

  // -- series ----------------------------------------------------------------
  private kSeries = (sid: string) => `series/${validateId(sid, 'identificador de la serie')}`;

  private async readSeries(sid: string): Promise<Series | undefined> {
    return this.storage.getDoc<Series>(this.kSeries(sid));
  }

  private loadMemory(project: Project, series: Series): void {
    project.characters = structuredClone(series.characters);
    project.glossary = structuredClone(series.glossary);
    this.seriesBase.set(project, { id: series.id, characters: structuredClone(series.characters), glossary: structuredClone(series.glossary) });
  }

  /** `next` es una copia modificada de `project`: hereda el punto de partida con el que se calculan sus cambios. */
  carrySeries(project: Project, next: Project): Project {
    const base = this.seriesBase.get(project);
    if (base) this.seriesBase.set(next, base);
    return next;
  }

  private async shareMemory(project: Project): Promise<void> {
    const sid = project.series_id!;
    // Orden de bloqueo: siempre proyecto y después serie.
    await this.mutate(`series/${sid}`, async () => {
      const series = await this.readSeries(sid);
      if (!series) return;
      const base = this.seriesBase.get(project);
      const joined = base?.id === sid; // si no, acaba de entrar en la serie
      const characters = joined ? applyEdits(series.characters, base.characters, project.characters) : joinMemory(series.characters, project.characters);
      const glossary = joined ? applyEdits(series.glossary, base.glossary, project.glossary) : joinMemory(series.glossary, project.glossary);
      const next: Series = { ...series, characters: structuredClone(characters), glossary: structuredClone(glossary) };
      if (JSON.stringify([next.characters, next.glossary]) !== JSON.stringify([series.characters, series.glossary])) {
        next.updated = now();
        await this.storage.putDoc(this.kSeries(sid), next);
      }
      this.loadMemory(project, next);
    });
  }

  private async allSeries(): Promise<Series[]> {
    const docs = await Promise.all((await this.storage.listDocKeys('series/')).map((k) => this.storage.getDoc<Series>(k)));
    return docs.filter((s): s is Series => !!s && Array.isArray(s.glossary) && Array.isArray(s.characters));
  }

  async listSeries(): Promise<SeriesSummary[]> {
    const used = (await this.list()).map((p) => p.series_id);
    return (await this.allSeries())
      .map((s) => ({ id: s.id, name: s.name, project_count: used.filter((id) => id === s.id).length, characters: s.characters.length, glossary: s.glossary.length }))
      .sort((a, b) => a.name.localeCompare(b.name, 'es'));
  }

  /** Crea la serie, o devuelve la que ya tiene ese nombre. */
  createSeries(name: string): Promise<Series> {
    const clean = name.trim();
    if (!clean || clean.length > 120) throw new ValidationError('invalid_name', 'El nombre de la serie debe tener entre 1 y 120 caracteres.');
    return this.mutate('series', async () => {
      const found = (await this.allSeries()).find((s) => s.name.toLowerCase() === clean.toLowerCase());
      if (found) return found;
      const series: Series = { id: newId('s'), name: clean, created: now(), updated: now(), characters: [], glossary: [] };
      await this.storage.putDoc(this.kSeries(series.id), series);
      return series;
    });
  }

  async requireSeries(sid: string): Promise<void> {
    if (!(await this.readSeries(sid))) throw new NotFoundError('la serie');
  }

  /** Disuelve la serie: los capítulos se conservan, cada uno con una copia de la memoria común. */
  async deleteSeries(sid: string): Promise<void> {
    await this.requireSeries(sid);
    for (const p of await this.list()) {
      if (p.series_id !== sid) continue;
      await this.mutate(p.id, async () => {
        const project = await this.get(p.id);
        project.series_id = '';
        await this.save(project);
      });
    }
    await this.storage.deleteDoc(this.kSeries(sid));
  }

  // -- ejecución ------------------------------------------------------------
  loadRun<T>(projectId: string): Promise<T | undefined> { return this.storage.getDoc<T>(this.kRun(projectId)); }
  saveRun(projectId: string, data: unknown): Promise<void> { return this.storage.putDoc(this.kRun(projectId), data); }

  // -- páginas ----------------------------------------------------------------
  async pageExists(projectId: string, pageId: string): Promise<boolean> {
    return !!(await this.storage.getDoc(this.kPage(projectId, pageId)));
  }

  async getPage(projectId: string, pageId: string): Promise<Page> {
    const raw = await this.readRaw(projectId, pageId);
    if (!isPage(raw)) return this.rebuildPage(projectId, pageId, raw);
    const page = raw;
    for (const r of page.regions) r.emphasis ??= []; // textos guardados antes de la negrita por palabra (si no, deshacer no la quitaría)
    return page;
  }

  /** Datos guardados de la página, sin comprobar; `undefined` si no se pueden leer. */
  private async readRaw(projectId: string, pageId: string): Promise<unknown> {
    try { return await this.storage.getDoc<unknown>(this.kPage(projectId, pageId)); } catch { return undefined; }
  }

  /** Una página ilegible no falla: se devuelve en estado «error», con lo que se pueda rescatar, para rehacerla o eliminarla. */
  private async rebuildPage(projectId: string, pageId: string, raw: unknown): Promise<Page> {
    const index = (await this.storage.getDoc<Project>(this.kProject(projectId)))?.page_ids?.indexOf(pageId) ?? -1;
    if (index < 0) throw new NotFoundError('la página');
    const data = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
    const regions = (Array.isArray(data.regions) ? data.regions : []).flatMap((r) => { try { return [sanitizeRegion(r as Region)]; } catch { return []; } });
    const original = await this.storage.getBlob(this.kImg(projectId, pageId, 'original')).catch(() => undefined);
    let size = { width: 800, height: 1200 };
    if (original) try { size = await this.measure(original); } catch { /* también está dañada la imagen: al procesar se avisará en esta página */ }
    let error = 'No se encuentra la imagen de esta página. Elimínala y vuelve a importarla.';
    if (original) {
      error = 'Los datos de esta página están dañados. Su imagen se conserva: procesa el proyecto para rehacerla.';
      if (regions.length) error += regions.length === 1 ? ' Se rescató 1 texto.' : ` Se rescataron ${regions.length} textos.`;
    }
    const page: Page = {
      ...newPage({ id: pageId, index, filename: typeof data.filename === 'string' ? data.filename : `Página ${index + 1}`,
        ext: /^image\/(png|webp)$/.exec(original?.type ?? '')?.[1] ?? 'jpg', ...size, sha1: '', dhash: '', duplicate_of: null }),
      regions, status: 'error', error,
    };
    this.damaged.add(page);
    return page;
  }

  async savePage(projectId: string, page: Page): Promise<void> {
    if (this.damaged.has(page)) {
      const raw = await this.readRaw(projectId, page.id);
      if (isPage(raw)) throw new AppError('page_changed', 'La página ya se puede leer. Vuelve a abrir el proyecto e inténtalo de nuevo.', 409);
      if (raw !== undefined) await this.storage.putDoc(`damaged/${projectId}/${page.id}`, raw);
      this.damaged.delete(page);
    }
    page.updated = now();
    await this.storage.putDoc(this.kPage(projectId, page.id), page);
  }

  async pages(project: Project): Promise<Page[]> {
    const out: Page[] = [];
    for (const gid of project.page_ids) out.push(await this.getPage(project.id, gid));
    return out;
  }

  async image(projectId: string, pageId: string, kind: ImageKind): Promise<Blob | undefined> {
    if (kind === 'cthumb') return this.cleanThumb(projectId, pageId);
    return this.storage.getBlob(this.kImg(projectId, pageId, kind));
  }

  putImage(projectId: string, pageId: string, kind: ImageKind, blob: Blob): Promise<void> {
    return this.storage.putBlob(this.kImg(projectId, pageId, kind), blob);
  }

  /** Miniatura de la página reconstruida: se genera al pedirla y se renueva si la imagen limpia cambia. */
  private async cleanThumb(projectId: string, pageId: string): Promise<Blob | undefined> {
    const clean = await this.storage.getBlob(this.kImg(projectId, pageId, 'clean'));
    if (!clean) return undefined;
    const cached = await this.storage.getBlob(this.kImg(projectId, pageId, 'cthumb'));
    if (cached) return cached;
    const thumb = await this.thumbs(clean);
    await this.storage.putBlob(this.kImg(projectId, pageId, 'cthumb'), thumb);
    return thumb;
  }

  async putClean(projectId: string, pageId: string, blob: Blob): Promise<void> {
    await this.putImage(projectId, pageId, 'clean', blob);
    await this.storage.deleteBlob(this.kImg(projectId, pageId, 'cthumb')); // la miniatura antigua ya no vale
  }

  async addPage(project: Project, data: Blob, init: { ext: string; filename: string; width: number; height: number; sha1: string; dhash: string; duplicate_of: string | null }): Promise<Page> {
    const id = await this.newPageId(project.id);
    const page = newPage({ id, index: project.page_ids.length, ...init });
    await this.putImage(project.id, id, 'original', data);
    await this.putImage(project.id, id, 'thumb', await this.thumbs(data));
    await this.savePage(project.id, page);
    project.page_ids.push(id);
    return page;
  }

  private async newPageId(projectId: string): Promise<string> {
    for (;;) {
      const id = newId('g');
      if (!(await this.storage.getDoc(this.kPage(projectId, id)))) return id;
    }
  }

  async deletePage(project: Project, pageId: string): Promise<void> {
    if (!project.page_ids.includes(pageId)) throw new NotFoundError('la página');
    project.page_ids = project.page_ids.filter((p) => p !== pageId);
    await this.storage.deleteDoc(this.kPage(project.id, pageId));
    await this.storage.deleteByPrefix(`img/${project.id}/${pageId}/`);
    await this.storage.deleteDoc(`damaged/${project.id}/${pageId}`);
    if (project.cover_page_id === pageId) project.cover_page_id = null;
    await this.reindex(project);
  }

  async reorder(project: Project, ordered: string[]): Promise<void> {
    const a = [...ordered].sort(), b = [...project.page_ids].sort();
    if (a.length !== b.length || a.some((v, i) => v !== b[i])) {
      throw new ValidationError('invalid_order', 'El nuevo orden debe contener exactamente las mismas páginas.');
    }
    project.page_ids = [...ordered];
    await this.reindex(project);
  }

  async reindex(project: Project): Promise<void> {
    for (const [i, pid] of project.page_ids.entries()) {
      const page = await this.getPage(project.id, pid);
      if (page.index !== i && !this.damaged.has(page)) { // el orden de una dañada sale del proyecto, sin tocar sus datos
        page.index = i;
        await this.savePage(project.id, page);
      }
    }
  }

  /** Modifica un texto desde el editor. Editar la traducción la marca «editada» salvo que ya esté aprobada. */
  async updateRegion(projectId: string, pageId: string, regionId: string, patch: RegionPatchInput): Promise<Region> {
    return this.mutate(projectId, async () => {
      const page = await this.getPage(projectId, pageId);
      const i = page.regions.findIndex((r) => r.id === regionId);
      if (i < 0) throw new NotFoundError('el texto');
      const current = page.regions[i];
      const { style, ...rest } = patch;
      const merged: Region = { ...current };
      for (const [k, v] of Object.entries(rest)) if (v !== undefined && v !== null) (merged as unknown as Record<string, unknown>)[k] = v;
      // Igual que el motor del PC: el estilo recibido sustituye al anterior (los campos que falten toman su valor por defecto).
      if (style) merged.style = mergeStyle(defaultStyle(), style);
      if (patch.translation !== undefined && patch.translation !== null && (patch.status === undefined || patch.status === null) && current.status !== 'approved') {
        merged.status = 'edited';
      }
      merged.updated = now();
      page.regions[i] = merged;
      page.regions.sort((a, b) => a.order - b.order);
      await this.savePage(projectId, page);
      return merged;
    });
  }

  /** Espacio ocupado por las imágenes de los proyectos. */
  imageBytes(): Promise<number> { return this.storage.blobBytes('img/'); }
}

export type RegionPatchInput = Partial<Pick<Region, 'kind' | 'source_text' | 'translation' | 'speaker' | 'status' | 'erase' | 'render' | 'layout_box' | 'bbox' | 'order' | 'flags' | 'emphasis'>> & { style?: Partial<Region['style']> };
