/**
 * Servicio de actualización de STARBLITZ Desktop (proceso principal, FASE 8).
 *
 * Reglas del proyecto (docs/DISTRIBUCION-PUBLICA.md §5 y docs/updates/ACTUALIZADOR.md):
 * - Todo manifiesto se verifica con Ed25519 (clave pública incrustada) y su archivo con SHA-256;
 *   sin firma válida la actualización se IGNORA y no se ofrece.
 * - Protección contra downgrade y contra «actualizar» a la misma versión (decideUpdate, en shared).
 * - La instalación SOLO ocurre con confirmación explícita del usuario (diálogo con versión actual/nueva,
 *   tamaño y notas); el instalador NSIS se lanza tal cual: confirmación + UAC, nunca silencioso.
 * - Cualquier fallo deja la instalación intacta y jamás borra datos del usuario (solo archivos
 *   temporales descargados por este propio servicio).
 * - La comprobación automática está DESACTIVADA por defecto y, si se activa, como mucho una vez al día.
 */
import { dialog, ipcMain, shell } from 'electron';
import { appendFileSync, createReadStream, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createHash, type Hash } from 'node:crypto';
import { open as openFile } from 'node:fs/promises';
import path from 'node:path';
// Importación directa del módulo (no del barril del paquete): el proceso principal no puede arrastrar
// módulos de la UI (fuentes, DOM) que no existen en Node.
import {
  MAX_DOWNLOAD_BYTES, MAX_MANIFEST_BYTES, MAX_SIGNATURE_BYTES,
  decideUpdate, parseLatestManifest, readBodyWithLimit, sameDigest, verifyManifestSignature,
  type LatestManifest, type UpdateChannel, type UpdateCheckEntry, type UpdaterOffer, type UpdaterPhase,
  type UpdaterProgress, type UpdaterSettings, type UpdaterSnapshot,
} from '../../shared/src/updater';

/** Endpoint por defecto (Releases públicas de este repositorio, sin credenciales). Puede repuntarse al
 *  repositorio público de distribución (STARBLITZ-RELEASES) cuando exista: decisión del titular. */
const DEFAULT_ENDPOINT = 'https://github.com/Manuel15160410/STARBLITZ/releases/latest/download/latest.json';
const FETCH_TIMEOUT_MS = 15_000;
const AUTO_CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000; // como mucho una comprobación automática al día
const LOOP_PERIOD_MS = 6 * 60 * 60 * 1000; // el temporizador despierta cada 6 h y decide si toca comprobar
const FIRST_CHECK_DELAY_MS = 45_000; // la primera automática no compite con el arranque del motor
const HISTORY_LIMIT = 10;
const LOG_LIMIT_BYTES = 256 * 1024;
const NOTES_MAX_DIALOG = 1200;

export interface InstallConfirmInfo { currentVersion: string; newVersion: string; size: number; notes: string }

export interface UpdateServiceOptions {
  dataDir: string; // carpeta de datos de la app (userData o portable): ajustes, descargas y registro
  currentVersion: string;
  endpoint?: string;
  /** Solo para pruebas: clave pública con la que se verifica (por defecto, la incrustada en shared). */
  publicKeyB64?: string;
  fetchImpl?: typeof fetch;
  now?: () => number;
  confirm?: (info: InstallConfirmInfo) => Promise<boolean>;
  launch?: (installerPath: string) => Promise<unknown>;
}

interface PersistedState {
  channel?: UpdateChannel;
  autoCheck?: boolean;
  lastCheck?: string;
  lastAutoCheck?: string;
  postponed?: string;
  history?: UpdateCheckEntry[];
}

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** Diálogo nativo de confirmación: la instalación jamás arranca sin esta respuesta explícita. */
async function defaultConfirm(info: InstallConfirmInfo): Promise<boolean> {
  const notes = info.notes.length > NOTES_MAX_DIALOG ? `${info.notes.slice(0, NOTES_MAX_DIALOG)}…` : info.notes;
  const res = await dialog.showMessageBox({
    type: 'question',
    title: 'Instalar la actualización de STARBLITZ',
    message: `¿Instalar STARBLITZ ${info.newVersion}?`,
    detail: `Versión actual: ${info.currentVersion}\nNueva versión: ${info.newVersion}\nTamaño: ${(info.size / (1024 * 1024)).toFixed(1)} MB` +
      (notes ? `\n\nNovedades:\n${notes}` : ''),
    buttons: ['Instalar ahora', 'Cancelar'],
    defaultId: 1, // la opción segura por defecto es NO instalar
    cancelId: 1,
    noLink: true,
  });
  return res.response === 0;
}

export class UpdateService {
  private readonly endpoint: string;
  private readonly fetchImpl: typeof fetch;
  private readonly now: () => number;
  private channel: UpdateChannel = 'stable';
  private autoCheck = false;
  private lastCheck?: string;
  private lastAutoCheck?: string;
  private postponed?: string;
  private historyEntries: UpdateCheckEntry[] = [];
  private phase: UpdaterPhase = 'idle';
  private error?: string;
  private offer?: UpdaterOffer;
  private manifest?: LatestManifest;
  private installerPath?: string;
  private progress?: UpdaterProgress;
  private busy = false;
  private lastProgressAt = 0;
  private readonly listeners = new Set<(s: UpdaterSnapshot) => void>();
  private timers: ReturnType<typeof setTimeout>[] = [];

  constructor(private opts: UpdateServiceOptions) {
    this.endpoint = opts.endpoint ?? DEFAULT_ENDPOINT;
    this.fetchImpl = opts.fetchImpl ?? fetch.bind(globalThis);
    this.now = opts.now ?? Date.now;
    this.load();
  }

  // ===== Suscripción y estado =====

  onState(cb: (s: UpdaterSnapshot) => void): () => void {
    this.listeners.add(cb);
    return () => this.listeners.delete(cb);
  }

  snapshot(): UpdaterSnapshot {
    return {
      phase: this.phase,
      currentVersion: this.opts.currentVersion,
      channel: this.channel,
      autoCheck: this.autoCheck,
      offer: this.offer ? { ...this.offer } : undefined,
      progress: this.progress ? { ...this.progress } : undefined,
      error: this.error,
      postponed: this.postponed,
      installerReady: !!this.installerPath && existsSync(this.installerPath),
    };
  }

  private emit(): void {
    for (const cb of this.listeners) {
      try { cb(this.snapshot()); } catch { /* un oyente roto no tira el servicio */ }
    }
  }

  private setPhase(phase: UpdaterPhase): void {
    this.phase = phase;
    this.emit();
  }

  // ===== Registro y persistencia (solo dentro de los datos de la app) =====

  private log(line: string): void {
    try {
      const dir = path.join(this.opts.dataDir, 'logs');
      mkdirSync(dir, { recursive: true });
      const file = path.join(dir, 'actualizador.log');
      const entry = `[${new Date(this.now()).toISOString()}] ${line}\n`;
      try {
        if (statSync(file).size > LOG_LIMIT_BYTES) {
          // Rotación del PROPIO registro del actualizador: nunca se toca nada del usuario.
          const prev = readFileSync(file, 'utf8');
          writeFileSync(file, `…(rotado)…\n${prev.slice(-Math.floor(LOG_LIMIT_BYTES / 2))}`);
        }
      } catch { /* el registro aún no existía */ }
      appendFileSync(file, entry);
    } catch { /* el registro no puede romper el servicio */ }
  }

  private settingsPath(): string {
    return path.join(this.opts.dataDir, 'updater.json');
  }

  private load(): void {
    try {
      const state = JSON.parse(readFileSync(this.settingsPath(), 'utf8')) as PersistedState;
      this.channel = state.channel === 'beta' ? 'beta' : 'stable';
      this.autoCheck = state.autoCheck === true; // DESACTIVADA por defecto: solo se activa si el usuario lo hizo
      if (typeof state.lastCheck === 'string') this.lastCheck = state.lastCheck;
      if (typeof state.lastAutoCheck === 'string') this.lastAutoCheck = state.lastAutoCheck;
      if (typeof state.postponed === 'string') this.postponed = state.postponed;
      if (Array.isArray(state.history)) {
        this.historyEntries = state.history.filter((h) => h && typeof h.at === 'string' && typeof h.result === 'string').slice(0, HISTORY_LIMIT);
      }
    } catch { /* sin ajustes previos: valores por defecto */ }
  }

  private persist(): void {
    try {
      mkdirSync(this.opts.dataDir, { recursive: true });
      const state: PersistedState = {
        channel: this.channel, autoCheck: this.autoCheck, lastCheck: this.lastCheck,
        lastAutoCheck: this.lastAutoCheck, postponed: this.postponed, history: this.historyEntries,
      };
      writeFileSync(this.settingsPath(), JSON.stringify(state, null, 1));
    } catch { /* no bloquear el servicio por un fallo de disco */ }
  }

  private addHistory(result: string, detail?: string): void {
    const entry: UpdateCheckEntry = { at: new Date(this.now()).toISOString(), result, ...(detail ? { detail } : {}) };
    this.historyEntries = [entry, ...this.historyEntries].slice(0, HISTORY_LIMIT);
    this.persist();
  }

  // ===== Ajustes =====

  getSettings(): UpdaterSettings {
    return {
      channel: this.channel, autoCheck: this.autoCheck, lastCheck: this.lastCheck,
      lastAutoCheck: this.lastAutoCheck, postponed: this.postponed, history: [...this.historyEntries],
    };
  }

  history(): UpdateCheckEntry[] {
    return [...this.historyEntries];
  }

  async setSettings(patch: { channel?: UpdateChannel; autoCheck?: boolean }): Promise<UpdaterSettings> {
    if (patch && typeof patch === 'object') {
      if (patch.channel === 'stable' || patch.channel === 'beta') this.channel = patch.channel;
      if (typeof patch.autoCheck === 'boolean') this.autoCheck = patch.autoCheck;
      this.persist();
      this.log(`Ajustes: canal ${this.channel}, comprobación automática ${this.autoCheck ? 'activada' : 'desactivada'}.`);
      this.emit();
      if (this.autoCheck) void this.maybeAutoCheck().catch(() => undefined); // si toca, comprobará pronto
    }
    return this.getSettings();
  }

  // ===== Comprobación (manual y automática) =====

  async check(manual: boolean): Promise<UpdaterSnapshot> {
    // Con una descarga en curso o un instalador listo, la comprobación no tira el trabajo hecho.
    if (this.busy || this.phase === 'downloading' || this.phase === 'ready') return this.snapshot();
    if (this.phase === 'checking') return this.snapshot();
    this.busy = true;
    try {
      await this.doCheck(manual);
    } finally {
      this.busy = false;
    }
    return this.snapshot();
  }

  private async doCheck(manual: boolean): Promise<void> {
    const at = new Date(this.now()).toISOString();
    this.lastCheck = at;
    if (!manual) this.lastAutoCheck = at; // aunque falle la red: la automática es como mucho una vez al día
    this.persist();
    this.error = undefined;
    this.setPhase('checking');
    try {
      const manifestBytes = await this.fetchLimited(this.endpoint, MAX_MANIFEST_BYTES);
      let signatureB64 = '';
      try {
        signatureB64 = new TextDecoder().decode(await this.fetchLimited(`${this.endpoint}.sig`, MAX_SIGNATURE_BYTES)).trim();
      } catch { signatureB64 = ''; }
      if (!signatureB64) throw new Error('El manifiesto no lleva firma (falta latest.json.sig): se ignora según el diseño.');
      const signatureOk = await verifyManifestSignature(manifestBytes, signatureB64, this.opts.publicKeyB64);
      if (!signatureOk) throw new Error('La firma del manifiesto no es válida: se ignora la actualización.');
      let raw: unknown;
      try {
        raw = JSON.parse(new TextDecoder().decode(manifestBytes));
      } catch {
        throw new Error('El manifiesto no es JSON válido.');
      }
      const parsed = parseLatestManifest(raw);
      if (!parsed.ok) throw new Error(`Manifiesto rechazado: ${parsed.reason}`);
      const m = parsed.manifest;
      const allowPrerelease = this.channel === 'beta';
      if (m.channel === 'beta' && !allowPrerelease) {
        this.noUpdate(`La versión ${m.version} es del canal beta y estás en el estable.`);
        return;
      }
      const decision = decideUpdate(this.opts.currentVersion, m, { allowPrerelease });
      if (!decision.ok) {
        this.noUpdate(decision.reason);
        return;
      }
      this.offer = { version: m.version, size: m.size, notes: m.notes, channel: m.channel, date: m.date, url: m.url, sha256: m.sha256 };
      this.manifest = m;
      if (this.postponed === m.version && !manual) {
        // El usuario ya dijo «recordármelo después»: no se molesta de nuevo de forma automática.
        this.offer = undefined;
        this.manifest = undefined;
        this.setPhase('idle');
        this.addHistory(`Actualización ${m.version} disponible (la pospusiste).`);
        return;
      }
      this.setPhase('available');
      this.addHistory(`Actualización ${m.version} disponible.`);
    } catch (err) {
      this.fail(messageOf(err));
    }
  }

  /** Resultado «sin actualización»: no es un error, se registra y se vuelve a idle. */
  private noUpdate(reason: string): void {
    this.offer = undefined;
    this.manifest = undefined;
    this.setPhase('idle');
    this.addHistory('Sin actualización', reason);
    this.log(`Sin actualización: ${reason}`);
  }

  /** Fallo real (red, firma, JSON, descarga…): la instalación queda intacta. */
  private fail(reason: string): void {
    this.error = reason;
    this.phase = 'error';
    this.addHistory('Error', reason);
    this.log(reason);
    this.emit();
  }

  private async fetchLimited(url: string, maxBytes: number): Promise<Uint8Array> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    try {
      const res = await this.fetchImpl(url, { signal: controller.signal, redirect: 'follow' });
      if (!res.ok) throw new Error(`HTTP ${res.status} al consultar ${url}`);
      return await readBodyWithLimit(res, maxBytes);
    } finally {
      clearTimeout(timer);
    }
  }

  startAutoCheckLoop(): void {
    this.stop();
    const first = setTimeout(() => { void this.maybeAutoCheck(); }, FIRST_CHECK_DELAY_MS);
    const loop = setInterval(() => { void this.maybeAutoCheck(); }, LOOP_PERIOD_MS);
    this.timers = [first, loop];
  }

  stop(): void {
    for (const t of this.timers) { clearTimeout(t); clearInterval(t); }
    this.timers = [];
  }

  async maybeAutoCheck(): Promise<void> {
    if (!this.autoCheck || this.busy) return;
    if (this.phase === 'checking' || this.phase === 'downloading' || this.phase === 'ready') return;
    const last = this.lastAutoCheck ? Date.parse(this.lastAutoCheck) : 0;
    if (Number.isFinite(last) && this.now() - last < AUTO_CHECK_INTERVAL_MS) return;
    await this.check(false);
  }

  // ===== Descarga reanudable con verificación SHA-256 =====

  private updatesDir(): string {
    // Carpeta privada dentro de los datos de la app: solo aquí escribe el actualizador.
    return path.join(this.opts.dataDir, 'updates');
  }

  private async hashFileInto(file: string, hash: Hash): Promise<void> {
    await new Promise<void>((resolve, reject) => {
      const stream = createReadStream(file);
      stream.on('data', (chunk) => hash.update(chunk));
      stream.on('error', reject);
      stream.on('end', () => resolve());
    });
  }

  /** ¿El archivo es exactamente el del manifiesto firmado? El tamaño solo no basta: hay que comprobar la huella. */
  private async matchesManifest(file: string, m: LatestManifest): Promise<boolean> {
    if (!existsSync(file) || statSync(file).size !== m.size) return false;
    const hash = createHash('sha256');
    await this.hashFileInto(file, hash);
    return sameDigest(hash.digest('hex'), m.sha256);
  }

  private emitProgress(received: number, total: number): void {
    const percent = total > 0 ? Math.min(100, Math.round((received / total) * 100)) : 0;
    const at = this.now();
    if (this.progress?.percent === percent && at - this.lastProgressAt < 800) return;
    this.progress = { received, total, percent };
    this.lastProgressAt = at;
    this.emit();
  }

  private async downloadUpdate(): Promise<void> {
    const m = this.manifest;
    if (!m) return;
    const dir = this.updatesDir();
    mkdirSync(dir, { recursive: true });
    const baseName = (path.basename(new URL(m.url).pathname) || `STARBLITZ-Setup-${m.version}.exe`).replace(/[^A-Za-z0-9._-]/g, '_');
    const finalPath = path.join(dir, baseName);
    const partPath = `${finalPath}.part`;

    if (await this.matchesManifest(finalPath, m)) {
      // Ya descargado en una sesión anterior y verificado ahora: no se baja de nuevo.
      this.installerPath = finalPath;
      this.emitProgress(m.size, m.size);
      this.setPhase('ready');
      return;
    }
    let offset = 0;
    if (existsSync(partPath)) {
      const size = statSync(partPath).size;
      if (size > m.size) rmSync(partPath); // resto de una descarga anterior distinta
      else if (size > 0) offset = size;
    }
    this.setPhase('downloading');
    this.emitProgress(offset, m.size);
    if (offset === m.size) {
      // Descarga completa que no llegó a renombrarse: pedir «bytes=<total>-» daría siempre HTTP 416.
      const hash = createHash('sha256');
      await this.hashFileInto(partPath, hash);
      return this.finishDownload(m, partPath, finalPath, baseName, hash);
    }
    this.log(`Descargando ${m.version} desde ${m.url}${offset > 0 ? ` (reanudando desde ${offset} bytes)` : ''}.`);

    let keepPart = true; // lo recibido antes de un corte de red sirve para continuar en el siguiente intento
    try {
      if (m.size > MAX_DOWNLOAD_BYTES) throw new Error('El archivo supera el límite de tamaño permitido.');
      const headers: Record<string, string> = {};
      if (offset > 0) headers.Range = `bytes=${offset}-`;
      const res = await this.fetchImpl(m.url, { redirect: 'follow', headers });
      if (res.status === 416) keepPart = false; // el servidor no puede continuar este temporal
      if (!res.ok || !res.body) throw new Error(`La descarga falló (HTTP ${res.status}).`);
      const resumed = offset > 0 && res.status === 206;
      if (!resumed) {
        offset = 0; // el servidor ignoró el Range: se empieza de cero
        rmSync(partPath, { force: true });
      }

      const hash = createHash('sha256');
      if (offset > 0) await this.hashFileInto(partPath, hash); // la huella cubre el archivo completo
      let received = offset;
      const handle = await openFile(partPath, offset > 0 ? 'a' : 'w');
      try {
        const reader = res.body.getReader();
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          if (received + value.byteLength > m.size) {
            keepPart = false;
            throw new Error('El archivo descargado supera el tamaño del manifiesto.');
          }
          await handle.write(value);
          hash.update(value);
          received += value.byteLength;
          this.emitProgress(received, m.size);
        }
      } finally {
        await handle.close();
      }
      if (received !== m.size) throw new Error(`Descarga incompleta: ${received} de ${m.size} bytes.`);
      return await this.finishDownload(m, partPath, finalPath, baseName, hash);
    } catch (err) {
      // Solo se descarta un temporal que ya no sirve (finishDownload borra el de huella incorrecta).
      if (!keepPart) rmSync(partPath, { force: true });
      throw err;
    }
  }

  private async finishDownload(
    m: LatestManifest, partPath: string, finalPath: string, baseName: string, hash: Hash,
  ): Promise<void> {
    const digest = hash.digest('hex');
    if (!sameDigest(digest, m.sha256)) {
      // Huella incorrecta: se borra el archivo temporal y no se guarda NADA (la instalación queda intacta).
      rmSync(partPath, { force: true });
      this.installerPath = undefined;
      throw new Error('La huella SHA-256 del archivo descargado no coincide con el manifiesto: se ha borrado y no se instala nada.');
    }
    renameSync(partPath, finalPath);
    this.installerPath = finalPath;
    this.log(`Descarga verificada (SHA-256 correcto): ${baseName}.`);
    this.setPhase('ready');
  }

  // ===== Instalación (solo con confirmación explícita) =====

  async install(): Promise<UpdaterSnapshot> {
    if (this.busy) return this.snapshot();
    this.busy = true;
    try {
      if (this.phase === 'available') {
        try {
          await this.downloadUpdate();
        } catch (err) {
          this.fail(messageOf(err));
          return this.snapshot();
        }
      }
      if (this.phase === 'ready') {
        try {
          await this.runInstall();
        } catch (err) {
          this.fail(`No se pudo iniciar la instalación: ${messageOf(err)}`);
        }
      }
    } finally {
      this.busy = false;
    }
    return this.snapshot();
  }

  private async runInstall(): Promise<void> {
    const m = this.manifest;
    const file = this.installerPath;
    if (!m || !file || !existsSync(file) || statSync(file).size !== m.size) {
      this.installerPath = undefined;
      this.setPhase('idle');
      throw new Error('El instalador verificado ya no está disponible: vuelve a comprobar actualizaciones.');
    }
    const confirm = this.opts.confirm ?? defaultConfirm;
    const ok = await confirm({ currentVersion: this.opts.currentVersion, newVersion: m.version, size: m.size, notes: m.notes });
    if (!ok) {
      this.log('Instalación cancelada por el usuario: no se ejecuta nada.');
      return;
    }
    // Última comprobación, justo antes de ejecutarlo: el archivo pudo cambiar desde que se descargó.
    if (!(await this.matchesManifest(file, m))) {
      rmSync(file, { force: true });
      this.installerPath = undefined;
      throw new Error('El instalador ya no coincide con el manifiesto firmado: se ha borrado y no se ejecuta nada. Vuelve a comprobar actualizaciones.');
    }
    const launch = this.opts.launch ?? ((f: string) => shell.openPath(f));
    await launch(file);
    // El instalador NSIS pide confirmación (y UAC): NO hay actualización silenciosa garantizada.
    this.log(`Instalador ${path.basename(file)} lanzado; el usuario completa la instalación con Windows.`);
  }

  /** «Recordármelo después»: guarda la versión y no vuelve a avisar automáticamente de ella. */
  postpone(): UpdaterSnapshot {
    if (this.phase === 'available' && this.offer) {
      this.postponed = this.offer.version;
      this.offer = undefined;
      this.manifest = undefined;
      this.setPhase('idle');
      this.addHistory(`Recordaré más tarde la versión ${this.postponed}.`);
    }
    return this.snapshot();
  }
}

// ===== IPC (mismo patrón que el resto del proceso principal) =====

export function registerUpdaterIpc(svc: UpdateService): void {
  ipcMain.handle('updater:snapshot', () => svc.snapshot());
  ipcMain.handle('updater:check', () => svc.check(true));
  ipcMain.handle('updater:install', () => svc.install());
  ipcMain.handle('updater:postpone', () => svc.postpone());
  ipcMain.handle('updater:settings', () => svc.getSettings());
  ipcMain.handle('updater:set-settings', (_e, patch: { channel?: UpdateChannel; autoCheck?: boolean }) => svc.setSettings(patch ?? {}));
  ipcMain.handle('updater:history', () => svc.history());
}
