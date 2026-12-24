#!/usr/bin/env node
/**
 * Prepara la actualización de una versión: firma el instalador y crea `latest.json` (formato de Tauri Updater) con su firma.
 *
 * Uso: node tools/update-manifest.mjs <versión> <instalador.exe> <url del instalador> <notas.md> <carpeta de salida>
 *
 * La clave privada llega por TAURI_SIGNING_PRIVATE_KEY (y su contraseña por TAURI_SIGNING_PRIVATE_KEY_PASSWORD): nunca está en el repositorio.
 * Si las notas tienen un apartado «### Seguridad crítica», la app destaca la actualización.
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream, readFileSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const [version, installer, url, notesFile, out] = process.argv.slice(2);
if (!out) { console.error('Uso: update-manifest.mjs <versión> <instalador.exe> <url> <notas.md> <carpeta de salida>'); process.exit(1); }
if (!process.env.TAURI_SIGNING_PRIVATE_KEY) { console.error('Falta TAURI_SIGNING_PRIVATE_KEY: sin firma, la app ignoraría la actualización.'); process.exit(1); }

const cli = createRequire(import.meta.url).resolve('@tauri-apps/cli/tauri.js');
/** Firma con la versión dentro: la app rechaza un instalador antiguo aunque se anuncie como nuevo. */
function sign(file) {
  execFileSync(process.execPath, [cli, 'signer', 'sign', '--app-version', version, file], { stdio: ['ignore', 'ignore', 'inherit'] });
  return readFileSync(`${file}.sig`, 'utf8').trim();
}

const hash = createHash('sha256');
for await (const chunk of createReadStream(installer)) hash.update(chunk);
const notes = readFileSync(notesFile, 'utf8').trim();
const manifest = {
  version, notes: notes.slice(0, 4000), pub_date: new Date().toISOString(), critical: /^### Seguridad crítica/m.test(notes),
  size: statSync(installer).size, sha256: hash.digest('hex'), platforms: { 'windows-x86_64': { url, signature: sign(installer) } },
};
const target = path.join(out, 'latest.json');
writeFileSync(target, JSON.stringify(manifest, null, 2) + '\n');
sign(target);
console.log(`${target} y ${target}.sig: versión ${version}, ${(manifest.size / 1048576).toFixed(1)} MB${manifest.critical ? ', crítica' : ''}`);
