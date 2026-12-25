/**
 * Pruebas del servicio de actualización (proceso principal) con Electron simulado y red simulada.
 * Claves Ed25519 efímeras generadas DENTRO de la prueba; nada de esto toca la red ni el disco del usuario.
 */
import { createHash, generateKeyPairSync, sign as edSign } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ showMessageBox: vi.fn(async () => ({ response: 0 })) }));

vi.mock('electron', () => ({
  dialog: { showMessageBox: mocks.showMessageBox },
  ipcMain: { handle: vi.fn() },
  shell: { openPath: vi.fn(async () => ''), openExternal: vi.fn() },
}));

import { UpdateService } from '../electron/updater';

const INSTALLER = Buffer.from('instalador-falso-de-prueba-para-el-actualizador');
const INSTALLER_SHA256 = createHash('sha256').update(INSTALLER).digest('hex');
const { privateKey, publicKey } = generateKeyPairSync('ed25519');
const OTHER_KEY = generateKeyPairSync('ed25519');
const PUB_B64 = publicKey.export({ type: 'spki', format: 'der' }).toString('base64');

const ENDPOINT = 'https://dist.example.test/latest.json';
const INSTALLER_URL = 'https://dist.example.test/STARBLITZ-Setup-1.1.0.exe';

function manifestFor(overrides: Record<string, unknown> = {}) {
  return {
    version: '1.1.0',
    url: INSTALLER_URL,
    sha256: INSTALLER_SHA256,
    size: INSTALLER.length,
    notes: 'Notas de la versión de prueba',
    channel: 'stable',
    minAppVersion: '1.0.0',
    date: '2026-12-14T00:00:00Z',
    ...overrides,
  };
}

/** Servidor falso: sirve el manifiesto, la firma y el instalador (con soporte de Range para la reanudación). */
function makeFetch(opts: { manifest?: Record<string, unknown>; signWith?: typeof privateKey; rawBody?: Buffer; callLog?: string[] }) {
  const json = opts.rawBody ?? Buffer.from(JSON.stringify(opts.manifest ?? manifestFor()));
  // latest.json.sig contiene la firma en base64 como texto (igual que escribe tools/sign-manifest.mjs)
  const sig = opts.rawBody ? 'ZmVybWEtdmFsZWRpaWRhLWhv' : edSign(null, json, opts.signWith ?? privateKey).toString('base64');
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    opts.callLog?.push(url);
    if (url === `${ENDPOINT}.sig`) return new Response(sig, { status: 200, headers: { 'content-type': 'text/plain' } });
    if (url === ENDPOINT) return new Response(json, { status: 200 });
    if (url === INSTALLER_URL) {
      const range = new Headers(init?.headers).get('range');
      const match = range ? /bytes=(\d+)-/.exec(range) : null;
      if (match) {
        const start = Number(match[1]);
        return new Response(INSTALLER.subarray(start), { status: 206, headers: { 'content-range': `bytes ${start}-${INSTALLER.length - 1}/${INSTALLER.length}` } });
      }
      return new Response(INSTALLER, { status: 200 });
    }
    return new Response('no encontrado', { status: 404 });
  }) as unknown as typeof fetch;
}

/** Espera a que una comprobación en curso termine (la red y los streams no se resuelven en un solo tick). */
async function waitForSettled(svc: UpdateService, timeoutMs = 2000) {
  const t0 = Date.now();
  for (;;) {
    const s = svc.snapshot();
    if (s.phase !== 'checking') return s;
    if (Date.now() - t0 > timeoutMs) throw new Error('La comprobación no terminó a tiempo');
    await new Promise((r) => setImmediate(r));
  }
}

describe('UpdateService (proceso principal)', () => {
  let dir: string;
  beforeEach(() => { dir = mkdtempSync(path.join(tmpdir(), 'updater-test-')); mocks.showMessageBox.mockClear(); });
  afterEach(() => { rmSync(dir, { recursive: true, force: true }); });

  const make = (fetchImpl: typeof fetch, extra: Record<string, unknown> = {}) =>
    new UpdateService({
      dataDir: dir, currentVersion: '1.0.0', endpoint: ENDPOINT,
      publicKeyB64: PUB_B64, fetchImpl, ...extra,
    } as ConstructorParameters<typeof UpdateService>[0]);

  it('manifiesto firmado: ofrece la actualización y la instala solo tras confirmación', async () => {
    const launch = vi.fn(async () => {});
    const svc = make(makeFetch({}), { confirm: async () => true, launch });
    const s1 = await svc.check(true);
    expect(s1.phase).toBe('available');
    expect(s1.offer?.version).toBe('1.1.0');
    const s2 = await svc.install();
    expect(s2.phase).toBe('ready');
    expect(launch).toHaveBeenCalledTimes(1);
    const installed = launch.mock.calls[0][0] as string;
    expect(installed).toMatch(/STARBLITZ-Setup-1\.1\.0\.exe$/);
    expect(readFileSync(installed)).toEqual(INSTALLER);
  });

  it('confirma mostrando versión actual/nueva, tamaño y notas', async () => {
    let seen: Record<string, unknown> | null = null;
    const svc = make(makeFetch({}), { confirm: async (info: Record<string, unknown>) => { seen = info; return false; } });
    await svc.check(true);
    await svc.install();
    expect(seen).toMatchObject({ currentVersion: '1.0.0', newVersion: '1.1.0', size: INSTALLER.length, notes: 'Notas de la versión de prueba' });
  });

  it('sin firma válida se ignora la actualización (aunque el JSON sea correcto)', async () => {
    const svc = make(makeFetch({ signWith: OTHER_KEY.privateKey }));
    const s = await svc.check(true);
    expect(s.phase).toBe('error');
    expect(s.offer).toBeUndefined();
    expect(s.error).toMatch(/firma/i);
  });

  it('JSON inválido aun con «firma» del cuerpo: error controlado, sin oferta', async () => {
    const svc = make(makeFetch({ rawBody: Buffer.from('esto no es json') }));
    const s = await svc.check(true);
    expect(s.phase).toBe('error');
    expect(s.offer).toBeUndefined();
  });

  it('misma versión y downgrade se rechazan aunque la firma sea válida', async () => {
    for (const version of ['1.0.0', '0.9.9']) {
      const svc = make(makeFetch({ manifest: manifestFor({ version }) }));
      const s = await svc.check(true);
      expect(s.phase).toBe('idle');
      expect(s.offer).toBeUndefined();
    }
  });

  it('la huella SHA-256 incorrecta borra el temporal y nunca lanza el instalador', async () => {
    const launch = vi.fn(async () => {});
    const bad = manifestFor({ sha256: 'a'.repeat(64) }); // manifiesto firmado correctamente, huella falsa
    const svc = make(makeFetch({ manifest: bad }), { confirm: async () => true, launch });
    await svc.check(true);
    const s = await svc.install();
    expect(s.phase).toBe('error');
    expect(s.error).toMatch(/SHA-256/);
    expect(launch).not.toHaveBeenCalled();
    const leftovers = existsSync(path.join(dir, 'updates'))
      ? readdirSync(path.join(dir, 'updates')).filter((f) => f.endsWith('.part'))
      : [];
    expect(leftovers).toEqual([]);
  });

  it('reanuda una descarga interrumpida (Range) y verifica la huella completa', async () => {
    const updatesDir = path.join(dir, 'updates');
    mkdirSync(updatesDir, { recursive: true });
    const half = Math.floor(INSTALLER.length / 2);
    writeFileSync(path.join(updatesDir, 'STARBLITZ-Setup-1.1.0.exe.part'), INSTALLER.subarray(0, half));
    const launch = vi.fn(async () => {});
    const svc = make(makeFetch({}), { confirm: async () => false, launch });
    await svc.check(true);
    const s = await svc.install();
    expect(s.phase).toBe('ready'); // confirmación en falso: no se lanza, pero queda verificado
    expect(launch).not.toHaveBeenCalled();
    expect(readFileSync(path.join(updatesDir, 'STARBLITZ-Setup-1.1.0.exe'))).toEqual(INSTALLER);
  });

  it('un corte de red conserva lo descargado y el siguiente intento continúa donde quedó', async () => {
    const ranges: (string | null)[] = [];
    const base = makeFetch({});
    let cut = true;
    const flaky = (async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) !== INSTALLER_URL) return base(input, init);
      ranges.push(new Headers(init?.headers).get('range'));
      if (!cut) return base(input, init);
      cut = false;
      let sent = false;
      return new Response(new ReadableStream({
        pull(c) {
          if (sent) { c.error(new Error('red caída')); return; }
          sent = true;
          c.enqueue(new Uint8Array(INSTALLER.subarray(0, 20)));
        },
      }), { status: 200 });
    }) as unknown as typeof fetch;
    const svc = make(flaky, { confirm: async () => false });
    await svc.check(true);
    expect((await svc.install()).phase).toBe('error');
    await svc.check(true);
    expect((await svc.install()).phase).toBe('ready');
    expect(ranges).toEqual([null, 'bytes=20-']);
    expect(readFileSync(path.join(dir, 'updates', 'STARBLITZ-Setup-1.1.0.exe'))).toEqual(INSTALLER);
  });

  it('una descarga ya completa pero sin renombrar se verifica sin volver a pedirla', async () => {
    mkdirSync(path.join(dir, 'updates'), { recursive: true });
    writeFileSync(path.join(dir, 'updates', 'STARBLITZ-Setup-1.1.0.exe.part'), INSTALLER);
    const callLog: string[] = [];
    const svc = make(makeFetch({ callLog }), { confirm: async () => false });
    await svc.check(true);
    expect((await svc.install()).phase).toBe('ready');
    expect(callLog).not.toContain(INSTALLER_URL); // pedir «bytes=<total>-» daría HTTP 416 para siempre
  });

  it('si el servidor rechaza la reanudación (416), el siguiente intento empieza de cero', async () => {
    const part = path.join(dir, 'updates', 'STARBLITZ-Setup-1.1.0.exe.part');
    mkdirSync(path.dirname(part), { recursive: true });
    writeFileSync(part, INSTALLER.subarray(0, 10));
    const base = makeFetch({});
    const strict = (async (input: RequestInfo | URL, init?: RequestInit) =>
      new Headers(init?.headers).has('range') ? new Response(null, { status: 416 }) : base(input, init)) as unknown as typeof fetch;
    const svc = make(strict, { confirm: async () => false });
    await svc.check(true);
    expect((await svc.install()).phase).toBe('error');
    await svc.check(true);
    expect((await svc.install()).phase).toBe('ready');
  });

  it('un instalador guardado con otro contenido (mismo nombre y tamaño) se descarga de nuevo', async () => {
    const file = path.join(dir, 'updates', 'STARBLITZ-Setup-1.1.0.exe');
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, Buffer.alloc(INSTALLER.length, 0x58));
    let launched: Buffer | undefined;
    const svc = make(makeFetch({}), { confirm: async () => true, launch: async (f: string) => { launched = readFileSync(f); } });
    await svc.check(true);
    await svc.install();
    expect(launched).toEqual(INSTALLER);
  });

  it('un instalador manipulado mientras se espera la confirmación no se ejecuta', async () => {
    const file = path.join(dir, 'updates', 'STARBLITZ-Setup-1.1.0.exe');
    const launch = vi.fn(async () => {});
    const confirm = async () => { writeFileSync(file, Buffer.alloc(INSTALLER.length, 0x58)); return true; };
    const svc = make(makeFetch({}), { confirm, launch });
    await svc.check(true);
    const s = await svc.install();
    expect(launch).not.toHaveBeenCalled();
    expect(s.phase).toBe('error');
    expect(existsSync(file)).toBe(false);
  });

  it('la comprobación automática respeta el máximo diario y la posposición', async () => {
    let now = Date.parse('2026-12-15T00:00:00Z');
    const calls: string[] = [];
    const svc = make(makeFetch({ callLog: calls }), { now: () => now });
    await svc.setSettings({ autoCheck: true }); // activa el interruptor; la 1ª comprobación se dispara sola
    await waitForSettled(svc);
    expect(calls.filter((u) => u === ENDPOINT).length).toBe(1);
    expect(svc.snapshot().phase).toBe('available');
    await svc.maybeAutoCheck(); // menos de 24 h después: ignorada
    await waitForSettled(svc);
    expect(calls.filter((u) => u === ENDPOINT).length).toBe(1);
    // «Recordármelo después» también silencia la comprobación automática de esa versión
    svc.postpone();
    expect(svc.snapshot().phase).toBe('idle');
    now += 25 * 60 * 60 * 1000;
    await svc.maybeAutoCheck();
    await waitForSettled(svc);
    expect(calls.filter((u) => u === ENDPOINT).length).toBe(2); // pasó 24 h: vuelve a comprobar, pero no ofrece
    expect(svc.snapshot().phase).toBe('idle');
    expect(svc.snapshot().offer).toBeUndefined();
  });

  it('la automática está desactivada por defecto', async () => {
    const svc = make(makeFetch({}));
    await svc.maybeAutoCheck();
    expect(svc.snapshot().phase).toBe('idle');
    expect(svc.getSettings().autoCheck).toBe(false);
  });
});
