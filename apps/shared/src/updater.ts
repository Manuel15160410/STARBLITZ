/**
 * Piezas puras del actualizador (sin red ni sistema de archivos, probadas en Node): comparar versiones SemVer y
 * validar el manifiesto de actualización; desde la FASE 8 también la verificación de la firma Ed25519 del manifiesto
 * (WebCrypto, disponible en Node y en el navegador) y la decisión de oferta (canal, downgrade, misma versión).
 * La descarga reanudable, el diálogo de instalación y el registro viven en apps/desktop/electron/updater.ts.
 * Ver docs/updates/ACTUALIZADOR.md y docs/DISTRIBUCION-PUBLICA.md §5.
 */

export interface UpdateAsset { platform: 'windows' | 'android'; url: string; size: number; sha256: string; name: string }
export interface UpdateManifest { version: string; notes: string; published: string; prerelease: boolean; assets: UpdateAsset[] }

const SEMVER = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z.-]+)?$/;

export function parseVersion(v: string): { core: [number, number, number]; pre: string[] } | null {
  const m = SEMVER.exec(v.trim());
  if (!m) return null;
  return { core: [Number(m[1]), Number(m[2]), Number(m[3])], pre: m[4] ? m[4].split('.') : [] };
}

/** -1, 0 o 1 según SemVer 2.0 (una versión con prerelease es MENOR que la estable: 1.1.0-rc.1 < 1.1.0). `null` si no es válida. */
export function compareVersions(a: string, b: string): -1 | 0 | 1 | null {
  const x = parseVersion(a), y = parseVersion(b);
  if (!x || !y) return null;
  for (let i = 0; i < 3; i++) if (x.core[i] !== y.core[i]) return x.core[i] < y.core[i] ? -1 : 1;
  if (!x.pre.length && !y.pre.length) return 0;
  if (!x.pre.length) return 1;
  if (!y.pre.length) return -1;
  for (let i = 0; i < Math.max(x.pre.length, y.pre.length); i++) {
    const p = x.pre[i], q = y.pre[i];
    if (p === undefined) return -1;
    if (q === undefined) return 1;
    if (p === q) continue;
    const pn = /^\d+$/.test(p), qn = /^\d+$/.test(q);
    if (pn && qn) return Number(p) < Number(q) ? -1 : 1;
    if (pn !== qn) return pn ? -1 : 1; // los identificadores numéricos van antes que los alfanuméricos
    return p < q ? -1 : 1;
  }
  return 0;
}

/** ¿`candidate` es una actualización de `current`? Los prerelease solo se ofrecen si `allowPrerelease`. */
export function isUpdate(current: string, candidate: string, allowPrerelease = false): boolean {
  const p = parseVersion(candidate);
  if (!p || (p.pre.length && !allowPrerelease)) return false;
  return compareVersions(current, candidate) === -1;
}

const HEX64 = /^[0-9a-f]{64}$/;

/** Valida la forma del manifiesto. Devuelve el manifiesto normalizado o el motivo del rechazo. */
export function parseManifest(raw: unknown): { ok: true; manifest: UpdateManifest } | { ok: false; reason: string } {
  if (!raw || typeof raw !== 'object') return { ok: false, reason: 'El manifiesto no es un objeto.' };
  const m = raw as Record<string, unknown>;
  if (typeof m.version !== 'string' || !parseVersion(m.version)) return { ok: false, reason: 'Versión no válida.' };
  if (!Array.isArray(m.assets) || !m.assets.length) return { ok: false, reason: 'No hay archivos.' };
  const assets: UpdateAsset[] = [];
  for (const a of m.assets as Record<string, unknown>[]) {
    if (!a || (a.platform !== 'windows' && a.platform !== 'android')) return { ok: false, reason: 'Plataforma desconocida.' };
    if (typeof a.url !== 'string' || !/^https:\/\//.test(a.url)) return { ok: false, reason: 'La URL debe ser HTTPS.' };
    const sha = typeof a.sha256 === 'string' ? a.sha256.toLowerCase() : '';
    if (!HEX64.test(sha)) return { ok: false, reason: 'SHA-256 no válido.' };
    if (typeof a.size !== 'number' || !Number.isFinite(a.size) || a.size <= 0) return { ok: false, reason: 'Tamaño no válido.' };
    assets.push({ platform: a.platform, url: a.url, size: a.size, sha256: sha, name: typeof a.name === 'string' ? a.name : a.url.split('/').pop() ?? '' });
  }
  return {
    ok: true,
    manifest: {
      version: m.version.replace(/^v/, ''), notes: typeof m.notes === 'string' ? m.notes : '',
      published: typeof m.published === 'string' ? m.published : '', prerelease: !!parseVersion(m.version)!.pre.length, assets,
    },
  };
}

/** Compara dos SHA-256 en hexadecimal sin distinguir mayúsculas. */
export function sameDigest(a: string, b: string): boolean {
  return HEX64.test(a.toLowerCase()) && a.toLowerCase() === b.toLowerCase();
}

// ===== FASE 8: manifiesto latest.json, firma Ed25519 y decisión de actualización =====

/**
 * Clave pública Ed25519 (SPKI DER, base64) con la que se firman los manifiestos de actualización.
 * Es la ÚNICA clave que la app contiene: la privada NUNCA entra al repositorio (secreto de Actions
 * UPDATER_MANIFEST_PRIVATE_KEY_B64 en CI; .cache/keys/updater-manifest.key.b64, git-ignorado, solo para pruebas locales).
 */
export const UPDATER_MANIFEST_PUBLIC_KEY_B64 = 'MCowBQYDK2VwAyEAF3/htwsT0jzlJGehum5CV9iDC9Yt1sWudAxXC8sQma8=';

/** Límites de tamaño: el manifiesto y la firma se leen con tope; la descarga nunca supera el tamaño del manifiesto ni este máximo. */
export const MAX_MANIFEST_BYTES = 256 * 1024;
export const MAX_SIGNATURE_BYTES = 4 * 1024;
export const MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024;

/** Manifiesto plano de `latest.json` (§5 de docs/DISTRIBUCION-PUBLICA.md). El esquema con `assets` de arriba sigue validándose igual. */
export interface LatestManifest {
  version: string;
  url: string;
  sha256: string;
  size: number;
  notes: string;
  channel: 'stable' | 'beta';
  minAppVersion: string;
  date: string;
  prerelease: boolean;
}

export function parseLatestManifest(raw: unknown): { ok: true; manifest: LatestManifest } | { ok: false; reason: string } {
  if (!raw || typeof raw !== 'object') return { ok: false, reason: 'El manifiesto no es un objeto.' };
  const m = raw as Record<string, unknown>;
  const version = typeof m.version === 'string' ? m.version.trim().replace(/^v/, '') : '';
  if (!parseVersion(version)) return { ok: false, reason: 'Versión no válida.' };
  if (typeof m.url !== 'string' || !/^https:\/\//.test(m.url)) return { ok: false, reason: 'La URL debe ser HTTPS.' };
  const sha256 = typeof m.sha256 === 'string' ? m.sha256.toLowerCase() : '';
  if (!HEX64.test(sha256)) return { ok: false, reason: 'SHA-256 no válido.' };
  if (typeof m.size !== 'number' || !Number.isFinite(m.size) || m.size <= 0) return { ok: false, reason: 'Tamaño no válido.' };
  if (m.size > MAX_DOWNLOAD_BYTES) return { ok: false, reason: 'El archivo supera el límite de tamaño.' };
  if (m.channel !== undefined && m.channel !== 'stable' && m.channel !== 'beta') return { ok: false, reason: 'Canal no válido.' };
  if (m.minAppVersion !== undefined && m.minAppVersion !== '' && (typeof m.minAppVersion !== 'string' || !parseVersion(m.minAppVersion)))
    return { ok: false, reason: 'Versión mínima no válida.' };
  return {
    ok: true,
    manifest: {
      version,
      url: m.url,
      sha256,
      size: m.size,
      notes: typeof m.notes === 'string' ? m.notes : '',
      channel: m.channel === 'beta' ? 'beta' : 'stable',
      minAppVersion: typeof m.minAppVersion === 'string' ? m.minAppVersion : '',
      date: typeof m.date === 'string' ? m.date : '',
      prerelease: parseVersion(version)!.pre.length > 0,
    },
  };
}

export type UpdateDecision = { ok: true; manifest: LatestManifest } | { ok: false; reason: string };

/**
 * Decide si un manifiesto ya validado y autenticado se ofrece como actualización de `current`:
 * sin downgrade ni «actualización» a la misma versión, y los prerelease solo para el canal beta.
 */
export function decideUpdate(current: string, latest: LatestManifest, opts: { allowPrerelease?: boolean } = {}): UpdateDecision {
  if (latest.prerelease && !opts.allowPrerelease) return { ok: false, reason: 'Prerelease no permitida en el canal estable.' };
  const cmp = compareVersions(current, latest.version);
  if (cmp === null) return { ok: false, reason: 'La versión instalada o la del manifiesto no son válidas.' };
  if (cmp === 0) return { ok: false, reason: 'Ya tienes esta versión.' };
  if (cmp === 1) return { ok: false, reason: 'La versión del manifiesto es anterior a la instalada (downgrade rechazado).' };
  if (latest.minAppVersion && compareVersions(current, latest.minAppVersion) === -1)
    return { ok: false, reason: `Esta versión requiere instalar antes ${latest.minAppVersion}.` };
  return { ok: true, manifest: latest };
}

/** Decodifica base64 a una vista `Uint8Array` sobre un ArrayBuffer recién creado: WebCrypto (importKey/verify)
 *  exige un BufferSource respaldado por ArrayBuffer, y un `Buffer` de Node (ArrayBufferLike) no lo cumple. */
function base64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  const bin = atob(b64); // atob existe en Node 16+ y en el navegador
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** Importa una clave pública Ed25519 (SPKI DER base64) para verificar con WebCrypto. */
export async function importUpdaterPublicKey(publicKeyB64: string = UPDATER_MANIFEST_PUBLIC_KEY_B64) {
  return globalThis.crypto.subtle.importKey('spki', base64ToBytes(publicKeyB64), 'Ed25519', false, ['verify']);
}

/**
 * Verifica la firma Ed25519 (base64) del manifiesto sobre sus bytes EXACTOS. Cualquier problema
 * (firma vacía, con formato incorrecto o de otra clave) devuelve `false`: sin firma válida se ignora la actualización.
 */
export async function verifyManifestSignature(
  manifestBytes: Uint8Array, signatureB64: string, publicKeyB64: string = UPDATER_MANIFEST_PUBLIC_KEY_B64,
): Promise<boolean> {
  try {
    if (!signatureB64 || !publicKeyB64) return false;
    const signature = base64ToBytes(signatureB64);
    if (signature.length !== 64) return false; // una firma Ed25519 mide 64 bytes
    const key = await importUpdaterPublicKey(publicKeyB64);
    // Copia los bytes del manifiesto a un ArrayBuffer propio: el parámetro llega como `Uint8Array`
    // (posiblemente un Buffer de Node) y WebCrypto requiere un BufferSource sobre ArrayBuffer.
    const data = new Uint8Array(manifestBytes.byteLength);
    data.set(manifestBytes);
    return await globalThis.crypto.subtle.verify('Ed25519', key, signature, data.buffer);
  } catch {
    return false;
  }
}

/** Lee el cuerpo de una respuesta con tope estricto de bytes (el manifiesto o la firma no pueden crecer sin control). */
export async function readBodyWithLimit(res: { body: ReadableStream<Uint8Array> | null }, maxBytes: number): Promise<Uint8Array> {
  if (!res.body) throw new Error('La respuesta no tiene cuerpo.');
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      try { await reader.cancel(); } catch { /* ya cancelado */ }
      throw new Error(`El contenido supera el límite de ${maxBytes} bytes.`);
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) { out.set(chunk, offset); offset += chunk.byteLength; }
  return out;
}

/** Tamaño legible para la interfaz («84.2 MB»), igual que el resto de cifras de la app. */
export function formatUpdateSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '—';
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} kB`;
  return `${Math.round(bytes)} B`;
}

// ===== Tipos compartidos entre el proceso principal (Electron) y la interfaz =====

export type UpdaterPhase = 'idle' | 'checking' | 'available' | 'downloading' | 'ready' | 'error';
/** `development` solo existe en la app con Tauri. */
export type UpdateChannel = 'stable' | 'beta' | 'development';

export interface UpdaterProgress { received: number; total: number; percent: number }

/** Oferta de actualización ya autenticada (firma verificada) y aceptada por canal/versión. */
export interface UpdaterOffer {
  /** Corrige un fallo de seguridad grave: se destaca. */
  critical?: boolean;
  version: string;
  size: number;
  notes: string;
  channel: UpdateChannel;
  date: string;
  url?: string;
  sha256?: string;
}

export interface UpdaterSnapshot {
  phase: UpdaterPhase;
  currentVersion: string;
  channel: UpdateChannel;
  autoCheck: boolean;
  offer?: UpdaterOffer;
  progress?: UpdaterProgress;
  error?: string;
  /** Versión pospuesta con «Recordármelo después»: la comprobación automática no vuelve a avisar de ella. */
  postponed?: string;
  /** El instalador ya está descargado y verificado (SHA-256 correcto). */
  installerReady?: boolean;
}

/** Entrada del historial breve de comprobaciones (se guarda en los datos de la app, nunca sale del equipo). */
export interface UpdateCheckEntry { at: string | number; result: string; detail?: string }

export interface UpdaterSettings {
  channel: UpdateChannel;
  autoCheck: boolean;
  /** Instalar al abrir la app lo ya descargado y verificado (solo Tauri). */
  autoInstall?: boolean;
  lastCheck?: string | number;
  lastAutoCheck?: string;
  postponed?: string;
  history: UpdateCheckEntry[];
}

/** API del actualizador expuesta al renderer por el preload (en navegador no existe: la interfaz lo detecta con `bridge?.updater`). */
export interface UpdaterBridge {
  snapshot(): Promise<UpdaterSnapshot>;
  check(): Promise<UpdaterSnapshot>;
  install(): Promise<UpdaterSnapshot>;
  postpone(): Promise<UpdaterSnapshot>;
  settings(): Promise<UpdaterSettings>;
  setSettings(patch: { channel?: UpdateChannel; autoCheck?: boolean; autoInstall?: boolean }): Promise<UpdaterSettings>;
  history(): Promise<UpdateCheckEntry[]>;
  onState(cb: (s: UpdaterSnapshot) => void): () => void;
}
