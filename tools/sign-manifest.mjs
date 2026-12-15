#!/usr/bin/env node
/**
 * Firma un manifiesto de actualización (latest.json) con Ed25519 y muestra la firma en base64.
 *
 * Uso:
 *   node tools/sign-manifest.mjs <ruta-latest.json> [--key-file <ruta>] [--out <ruta-latest.json.sig>]
 *
 * La firma se calcula sobre los bytes EXACTOS del archivo (la app verifica igual: nada se normaliza).
 *
 * Clave privada (PKCS#8 DER en base64, NUNCA en el repositorio ni en la documentación):
 *   1. Variable de entorno UPDATER_MANIFEST_PRIVATE_KEY_B64 (así la pasa el secreto de Actions).
 *   2. Parámetro --key-file.
 *   3. En local, y solo si existen, .cache/keys/updater-manifest.key.b64 o .cache/keys/updater-manifest.key
 *      (git-ignorados; ver docs/updates/ACTUALIZADOR.md).
 */
import { createPrivateKey, sign } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const LOCAL_KEY_FILES = ['.cache/keys/updater-manifest.key.b64', '.cache/keys/updater-manifest.key'];

function fail(msg) {
  console.error(`ERROR: ${msg}`);
  process.exit(1);
}

const args = process.argv.slice(2);
const positional = [];
let keyFile = null;
let out = null;
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--key-file') keyFile = args[++i];
  else if (args[i] === '--out') out = args[++i];
  else positional.push(args[i]);
}
const manifestPath = positional[0];
if (!manifestPath) fail('Falta la ruta del manifiesto: node tools/sign-manifest.mjs <ruta-latest.json> [--key-file <ruta>] [--out <ruta.sig>]');

// 1. Cargar la clave privada (sin imprimirla jamás).
let keyB64 = process.env.UPDATER_MANIFEST_PRIVATE_KEY_B64?.trim();
if (!keyB64 && keyFile) keyB64 = readFileSync(keyFile, 'utf8').trim();
if (!keyB64) {
  for (const rel of LOCAL_KEY_FILES) {
    try {
      keyB64 = readFileSync(path.join(repoRoot, rel), 'utf8').trim();
      keyFile = path.join(repoRoot, rel);
      break;
    } catch { /* siguiente candidata */ }
  }
}
if (!keyB64) {
  fail('No hay clave privada: define UPDATER_MANIFEST_PRIVATE_KEY_B64 (CI) o pasa --key-file <ruta>. ' +
    'En local puedes usar .cache/keys/updater-manifest.key.b64 (git-ignorado, ver docs/updates/ACTUALIZADOR.md).');
}
let privateKey;
try {
  privateKey = createPrivateKey({ key: Buffer.from(keyB64, 'base64'), format: 'der', type: 'pkcs8' });
  if (privateKey.asymmetricKeyType !== 'ed25519') fail('La clave no es Ed25519 (se esperaba PKCS#8 DER base64 de Ed25519).');
} catch (err) {
  fail(`La clave privada no se pudo cargar (¿PKCS#8 DER base64?): ${err.message}`);
}

// 2. Firmar los bytes exactos del manifiesto.
let manifestBytes;
try {
  manifestBytes = readFileSync(manifestPath);
} catch (err) {
  fail(`No se pudo leer «${manifestPath}»: ${err.message}`);
}
const signature = sign(null, manifestBytes, privateKey).toString('base64');

// 3. Salida: la firma base64 (y, si se pidió, el archivo .sig).
if (out) {
  const { writeFileSync } = await import('node:fs');
  writeFileSync(out, signature + '\n');
  console.log(`Firma escrita en ${out}`);
}
console.log(signature);
