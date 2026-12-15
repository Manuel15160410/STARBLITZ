import { generateKeyPairSync, sign as edSign } from 'node:crypto';
import { describe, expect, it } from 'vitest';
import {
  compareVersions, decideUpdate, formatUpdateSize, isUpdate, MAX_DOWNLOAD_BYTES, parseLatestManifest,
  parseManifest, parseVersion, readBodyWithLimit, sameDigest, verifyManifestSignature,
} from '../src/updater';

const SHA = 'a'.repeat(64);
const asset = (extra = {}) => ({ platform: 'windows', url: 'https://example.org/STARBLITZ-Setup-1.1.0.exe', size: 1000, sha256: SHA, ...extra });

describe('versiones SemVer', () => {
  it('ordena estables, parches y mayores', () => {
    expect(compareVersions('1.0.0', '1.0.1')).toBe(-1);
    expect(compareVersions('1.2.0', '1.10.0')).toBe(-1);
    expect(compareVersions('2.0.0', '1.99.99')).toBe(1);
    expect(compareVersions('v1.0.0', '1.0.0')).toBe(0);
    expect(compareVersions('1.0.0+build5', '1.0.0')).toBe(0);
  });
  it('un prerelease es menor que su versión estable y se ordena como SemVer 2.0', () => {
    expect(compareVersions('1.1.0-rc.1', '1.1.0')).toBe(-1);
    expect(compareVersions('1.1.0', '1.1.0-rc.1')).toBe(1);
    expect(compareVersions('1.1.0-rc.2', '1.1.0-rc.10')).toBe(-1);
    expect(compareVersions('1.1.0-alpha', '1.1.0-alpha.1')).toBe(-1);
    expect(compareVersions('1.1.0-1', '1.1.0-alpha')).toBe(-1); // numérico antes que alfanumérico
  });
  it('rechaza versiones inválidas', () => {
    expect(parseVersion('1.0')).toBeNull();
    expect(parseVersion('abc')).toBeNull();
    expect(compareVersions('1.0', '1.0.0')).toBeNull();
  });
  it('solo ofrece prerelease si se permite', () => {
    expect(isUpdate('1.0.0', '1.1.0')).toBe(true);
    expect(isUpdate('1.0.0', '1.1.0-rc.1')).toBe(false);
    expect(isUpdate('1.0.0', '1.1.0-rc.1', true)).toBe(true);
    expect(isUpdate('1.1.0', '1.1.0')).toBe(false);
    expect(isUpdate('1.1.0', '1.0.9')).toBe(false);
    expect(isUpdate('1.0.0', 'basura')).toBe(false);
  });
});

describe('manifiesto de actualización', () => {
  it('acepta un manifiesto correcto y lo normaliza', () => {
    const r = parseManifest({ version: 'v1.1.0', notes: 'Novedades', assets: [asset({ sha256: SHA.toUpperCase() })] });
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.manifest.version).toBe('1.1.0');
      expect(r.manifest.assets[0].sha256).toBe(SHA);
      expect(r.manifest.assets[0].name).toBe('STARBLITZ-Setup-1.1.0.exe');
      expect(r.manifest.prerelease).toBe(false);
    }
  });
  it('rechaza HTTP, huellas malas, tamaños inválidos, plataformas desconocidas y manifiestos vacíos', () => {
    const bad = (m: unknown) => parseManifest(m).ok;
    expect(bad(null)).toBe(false);
    expect(bad({ version: '1.1.0', assets: [] })).toBe(false);
    expect(bad({ version: '1.1', assets: [asset()] })).toBe(false);
    expect(bad({ version: '1.1.0', assets: [asset({ url: 'http://example.org/x.exe' })] })).toBe(false);
    expect(bad({ version: '1.1.0', assets: [asset({ sha256: 'zz' })] })).toBe(false);
    expect(bad({ version: '1.1.0', assets: [asset({ size: 0 })] })).toBe(false);
    expect(bad({ version: '1.1.0', assets: [asset({ platform: 'ios' })] })).toBe(false);
  });
  it('compara huellas sin distinguir mayúsculas y rechaza las mal formadas', () => {
    expect(sameDigest(SHA, SHA.toUpperCase())).toBe(true);
    expect(sameDigest(SHA, 'b'.repeat(64))).toBe(false);
    expect(sameDigest('abc', 'abc')).toBe(false);
  });
});

const validManifest = (over: Record<string, unknown> = {}) => ({
  version: '1.1.0',
  url: 'https://example.org/STARBLITZ-Setup-1.1.0.exe',
  sha256: SHA,
  size: 123_456_789,
  notes: 'Correcciones',
  channel: 'stable',
  minAppVersion: '1.0.0',
  date: '2026-12-14T00:00:00Z',
  ...over,
});

describe('manifiesto plano latest.json (FASE 8)', () => {
  it('acepta un manifiesto correcto y lo normaliza', () => {
    const r = parseLatestManifest(validManifest({ version: 'v1.1.0' }));
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.manifest.version).toBe('1.1.0');
      expect(r.manifest.channel).toBe('stable');
      expect(r.manifest.prerelease).toBe(false);
    }
  });

  it('rechaza lo que no cuadra: versión, URL insegura, huella, tamaño, canal y tamaño desmedido', () => {
    const bad = (m: unknown) => parseLatestManifest(m).ok;
    expect(bad(null)).toBe(false);
    expect(bad(validManifest({ version: '1.1' }))).toBe(false);
    expect(bad(validManifest({ url: 'http://example.org/x.exe' }))).toBe(false);
    expect(bad(validManifest({ sha256: 'zz' }))).toBe(false);
    expect(bad(validManifest({ size: 0 }))).toBe(false);
    expect(bad(validManifest({ size: MAX_DOWNLOAD_BYTES + 1 }))).toBe(false);
    expect(bad(validManifest({ channel: 'nightly' }))).toBe(false);
    expect(bad(validManifest({ minAppVersion: 'no-es-version' }))).toBe(false);
  });

  it('detecta prereleases por la versión, aunque el canal venga como stable', () => {
    const r = parseLatestManifest(validManifest({ version: '1.2.0-rc.1', channel: 'stable' }));
    expect(r.ok && r.manifest.prerelease).toBe(true);
  });
});

describe('firma Ed25519 del manifiesto (FASE 8)', () => {
  // Claves efímeras generadas DENTRO de la prueba: nunca se usan ni aparecen en el repositorio.
  const { privateKey, publicKey } = generateKeyPairSync('ed25519');
  const pubB64 = publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
  const other = generateKeyPairSync('ed25519');
  const otherPubB64 = other.publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
  const bytes = Buffer.from(JSON.stringify(validManifest()));
  const sig = edSign(null, bytes, privateKey).toString('base64');

  it('acepta una firma válida sobre los bytes exactos', async () => {
    await expect(verifyManifestSignature(new Uint8Array(bytes), sig, pubB64)).resolves.toBe(true);
  });

  it('rechaza una firma sobre un manifiesto manipulado', async () => {
    const tampered = Buffer.from(JSON.stringify(validManifest({ notes: 'malicioso' })));
    await expect(verifyManifestSignature(new Uint8Array(tampered), sig, pubB64)).resolves.toBe(false);
  });

  it('rechaza la firma de otra clave, basura y cadenas vacías', async () => {
    await expect(verifyManifestSignature(new Uint8Array(bytes), sig, otherPubB64)).resolves.toBe(false);
    await expect(verifyManifestSignature(new Uint8Array(bytes), '!!!no-base64!!!', pubB64)).resolves.toBe(false);
    await expect(verifyManifestSignature(new Uint8Array(bytes), '', pubB64)).resolves.toBe(false);
    await expect(verifyManifestSignature(new Uint8Array(bytes), Buffer.alloc(10).toString('base64'), pubB64)).resolves.toBe(false);
  });

  it('la clave pública incrustada importa como Ed25519 válida', async () => {
    // La privada NUNCA entra al repo; la correspondencia privada↔pública se verifica con la clave
    // del titular en local (ver docs/updates/ACTUALIZADOR.md), no en las pruebas automáticas.
    const mod = await import('../src/updater');
    await expect(mod.importUpdaterPublicKey()).resolves.toBeDefined();
    expect(mod.UPDATER_MANIFEST_PUBLIC_KEY_B64.length).toBeGreaterThan(20);
  });
});

describe('decisión de actualización (FASE 8)', () => {
  const m = (over: Record<string, unknown> = {}) => {
    const r = parseLatestManifest(validManifest(over));
    if (!r.ok) throw new Error('manifiesto de prueba inválido');
    return r.manifest;
  };
  it('ofrece una versión más nueva', () => {
    const d = decideUpdate('1.0.0', m());
    expect(d.ok).toBe(true);
  });
  it('rechaza downgrade y la misma versión', () => {
    expect(decideUpdate('1.2.0', m())).toMatchObject({ ok: false });
    expect(decideUpdate('1.1.0', m())).toMatchObject({ ok: false });
    if (decideUpdate('1.2.0', m()).ok) throw new Error('downgrade aceptado');
    expect(() => decideUpdate('1.2.0', m())).not.toThrow();
  });
  it('rechaza prerelease en canal estable salvo opt-in', () => {
    const pre = m({ version: '1.2.0-rc.1' });
    expect(decideUpdate('1.0.0', pre).ok).toBe(false);
    expect(decideUpdate('1.0.0', pre, { allowPrerelease: true }).ok).toBe(true);
  });
  it('respeta minAppVersion', () => {
    // la versión ofrecida es 1.2.0, pero exige tener al menos la 1.1.0
    expect(decideUpdate('1.0.0', m({ version: '1.2.0', minAppVersion: '1.1.0' }))).toMatchObject({ ok: false });
    expect(decideUpdate('1.1.0', m({ version: '1.2.0', minAppVersion: '1.1.0' }))).toMatchObject({ ok: true });
  });
});

describe('readBodyWithLimit', () => {
  it('lee un cuerpo pequeño completo', async () => {
    const data = new TextEncoder().encode('{"ok":true}');
    const out = await readBodyWithLimit(new Response(data), 1024);
    expect(new TextDecoder().decode(out)).toBe('{"ok":true}');
  });
  it('aborta cuando el cuerpo excede el límite', async () => {
    const big = new Uint8Array(2048);
    await expect(readBodyWithLimit(new Response(big), 1024)).rejects.toThrow(/límite/);
  });
  it('falla si no hay cuerpo', async () => {
    await expect(readBodyWithLimit(new Response(null), 1024)).rejects.toThrow();
  });
});

describe('formatUpdateSize', () => {
  it('formatea bytes, kB, MB y GB', () => {
    expect(formatUpdateSize(512)).toBe('512 B');
    expect(formatUpdateSize(2048)).toBe('2 kB');
    expect(formatUpdateSize(5 * 1024 * 1024)).toBe('5.0 MB');
    expect(formatUpdateSize(2 * 1024 * 1024 * 1024)).toBe('2.0 GB');
    expect(formatUpdateSize(0)).toBe('—');
  });
});
