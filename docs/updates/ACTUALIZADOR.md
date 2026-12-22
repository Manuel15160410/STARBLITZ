# Actualizador de STARBLITZ (FASE 8)

Cómo funciona la actualización de la aplicación de escritorio, cómo se firma el manifiesto y cómo probarlo en local.
Estado: implementado en la app (client + CI); pendiente de las decisiones del titular (repositorio de distribución, secreto de firma, certificado de código). Ver §7.

## 1. Qué hace (y qué no hace)

1. **Comprobar.** Bajo demanda (*Ajustes → Sistema → Comprobar ahora*) o, si el usuario lo activa, **una vez al día como máximo** (`updater.json` en la carpeta de datos; nunca más de una vez por 24 h). Por defecto la comprobación automática está **desactivada**.
2. **Verificar antes de ofrecer.** La app descarga `latest.json` y `latest.json.sig` y **verifica la firma Ed25519** con la clave pública incrustada en la app (`UPDATER_MANIFEST_PUBLIC_KEY_B64` en `apps/shared/src/updater.ts`). Sin firma válida, **se ignora la actualización** y queda registrado el motivo.
3. **Decidir.** Nunca se ofrece un downgrade ni la misma versión. Los `prerelease` solo se ofrecen en el canal «beta». `minAppVersion` puede exigir un salto previo.
4. **Descargar con progreso y reanudación** (Range) a `<datos>/updates/` (carpeta privada de la app). Un corte de red conserva lo recibido y el siguiente intento continúa desde ahí. El archivo nunca supera el tamaño declarado en el manifiesto; si lo supera se aborta y se descarta.
5. **SHA-256** del archivo contra el manifiesto. Si no coincide, el temporal **se borra** y no se instala nada. La huella se comprueba también al reutilizar un instalador ya descargado y **justo antes de ejecutarlo**.
6. **Instalar SOLO con confirmación explícita.** El diálogo muestra versión actual, versión nueva, tamaño y notas. El instalador NSIS se lanza tal cual; Windows pedirá confirmación/UAC. **No hay actualización silenciosa garantizada.** Cualquier fallo deja la instalación intacta y **nunca** borra los datos del usuario (la app solo toca su propia carpeta de datos).

## 2. Flujo completo

```
Ajustes → «Comprobar ahora» ─┐
(automática, máx. 1/día) ────┤
                              ▼
                 fetch latest.json + latest.json.sig (HTTPS)
                              │
                ¿firma Ed25519 válida? ── no ──► registrar y NO ofrecer
                              │ sí
                ¿versión > actual? ───── no ──► «Ya estás al día» / registrar
                              │ sí
                Tarjeta «Nueva actualización disponible»
                (versión, tamaño, notas; «Actualizar ahora» / «Recordármelo después» / «Ver cambios»)
                              │ «Actualizar ahora»
                              ▼
          Descarga a <datos>/updates/ (reanudable) → SHA-256
                     │ coincide                     │ no coincide
                     ▼                              ▼
        Diálogo de confirmación             Borrar temporal + registrar
                     │ (usuario acepta)
                     ▼
        Lanzar instalador NSIS (confirmación + UAC)
```

Cada paso queda registrado en `<datos>/logs/actualizador.log` (se rota al superar 256 KB) e historial en `updater.json` (últimas 10 comprobaciones, visibles en Ajustes → Sistema).

## 3. latest.json y su firma

`latest.json` (lo genera CI al etiquetar una release):

```json
{
  "version": "1.2.0",
  "url": "https://github.com/<owner>/<repo>/releases/download/v1.2.0/STARBLITZ-Setup-1.2.0.exe",
  "sha256": "<sha256 del instalador, minúsculas>",
  "size": 12345678,
  "notes": "Novedades de la versión…",
  "channel": "stable | beta",
  "date": "2026-12-14T00:00:00.000Z"
}
```

- `channel`: `beta` si la etiqueta lleva sufijo (`v1.2.0-rc.1`), si no `stable`.
- `latest.json.sig`: **base64 de la firma Ed25519** de los bytes exactos de `latest.json` (no del JSON re-serializado). Fichero de una línea.
- `url` apunta al instalador NSIS (el único artefacto instalable que publica el workflow).

La app trata cualquier manifiesto que no pase la verificación como inexistente. Un `.sig` ausente ⇒ la app lo ignora y lo registra.

## 4. Cómo firma CI (y por qué la clave no está en el repo)

- En GitHub → *Settings → Secrets and variables → Actions* → `UPDATER_MANIFEST_PRIVATE_KEY_B64` con la clave privada Ed25519 en base64 (PKCS#8 DER).
- En el job `borrador` de `.github/workflows/release.yml`, tras reunir los assets, se genera `latest.json` y, **solo si el secreto existe**, se firma con `node tools/sign-manifest.mjs assets/latest.json --out assets/latest.json.sig`.
- Si el secreto **no** existe, se sube `latest.json` **sin** `.sig` y se emite un `::warning::` en el log. Las apps publicadas ignorarán ese manifiesto: es el comportamiento correcto (no se puede verificar, no se instala).
- La clave privada **nunca** entra al repositorio ni a la documentación. En local vive en `.cache/keys/updater-manifest.key.b64` (git-ignorado), solo para pruebas.

### Generar el par de claves (una vez, fuera del repo)

```bash
node -e "const {generateKeyPairSync}=require('node:crypto');const {privateKey,publicKey}=generateKeyPairSync('ed25519');console.log('PRIV='+privateKey.export({type:'pkcs8',format:'der'}).toString('base64'));console.log('PUB='+publicKey.export({type:'spki',format:'der'}).toString('base64'))"
```

Guarda `PRIV=…` como secreto `UPDATER_MANIFEST_PRIVATE_KEY_B64` y pega `PUB=…` en `apps/shared/src/updater.ts` (`UPDATER_MANIFEST_PUBLIC_KEY_B64`).

Para comprobar que la pública incrustada corresponde a tu privada sin revelar nada:

```bash
node -e "const {createPublicKey,createPrivateKey}=require('node:crypto');const {readFileSync}=require('node:fs');const priv=createPrivateKey({key:Buffer.from(readFileSync('.cache/keys/updater-manifest.key.b64','utf8').trim(),'base64'),format:'der',type:'pkcs8'});console.log(createPublicKey(priv).export({type:'spki',format:'der'}).toString('base64'))"
```

Debe imprimir exactamente `MCowBQYDK2VwAyEAF3/htwsT0jzlJGehum5CV9iDC9Yt1sWudAxXC8sQma8=`.

## 5. Probar en local

```bash
# 1) Generar un manifiesto de prueba (apúntalo a un instalador real o falso)
cat > /tmp/latest.json <<'EOF'
{
  "version": "9.9.9",
  "url": "https://example.invalid/STARBLITZ-Setup-9.9.9.exe",
  "sha256": "<sha256-del-archivo>",
  "size": 123,
  "notes": "Manifiesto de prueba",
  "channel": "stable",
  "date": "2026-12-14T00:00:00.000Z"
}
EOF
sha256sum /ruta/a/STARBLITZ-Setup-9.9.9.exe   # 2) sustituir sha256 y size

# 3) Firmar con la clave local (o con el env var, como en CI)
node tools/sign-manifest.mjs /tmp/latest.json          # imprime la firma base64 (usa .cache/keys/...)
UPDATER_MANIFEST_PRIVATE_KEY_B64=$(cat .cache/keys/updater-manifest.key.b64) node tools/sign-manifest.mjs /tmp/latest.json

# 4) Verificar con la clave pública incrustada
node -e "const {createPublicKey,verify}=require('node:crypto');const fs=require('node:fs');const pub=createPublicKey({key:Buffer.from('MCowBQYDK2VwAyEAF3/htwsT0jzlJGehum5CV9iDC9Yt1sWudAxXC8sQma8=','base64'),format:'der',type:'spki'});const ok=verify(null,fs.readFileSync('/tmp/latest.json'),pub,Buffer.from(fs.readFileSync('/tmp/latest.json.sig','utf8').trim(),'base64'));console.log('firma válida:', ok)"
```

Para probar el flujo completo del servicio (comprobación → descarga → verificación → diálogo → lanzamiento) existen pruebas automatizadas en `apps/desktop/test/updater.test.ts` y `apps/shared/test/updater.test.ts`, con servidor y claves efímeras.

Para probar la app de verdad contra un endpoint propio, modifica temporalmente `DEFAULT_ENDPOINT` en `apps/desktop/electron/updater.ts`, sirve `latest.json` + `.sig` + instalador por HTTPS en una dirección local (p. ej. con `npx serve` tras un proxy TLS) y abre la app. **No** lo apuntes a un endpoint publico sin firma.

## 6. Qué protege cada capa

| Capa | Qué impide | Qué NO impide |
|---|---|---|
| HTTPS + misma URL que la release | Interceptación trivial | Compromiso del repo/secreto |
| Firma Ed25519 del manifiesto | Manifiesto manipulado por un tercero | Compromiso de la clave privada |
| SHA-256 del instalador | Descarga corrupta o manipulada | Manifiesto y artefacto firmados por un atacante con la clave |
| Confirmación del usuario + UAC | Instalación silenciosa no deseada | Que el usuario acepte un instalador malicioso que parezca legítimo |
| Sin downgrade / misma versión | Reversión forzada del programa | El usuario instalando manualmente una versión vieja |

## 7. Pendiente del titular (decisión, no código)

- Decidir el repositorio/endpoint final de distribución (`STARBLITZ-RELEASES` o las Releases de este repo) y, si cambia, actualizar `DEFAULT_ENDPOINT`.
- Crear y custodiar `UPDATER_MANIFEST_PRIVATE_KEY_B64` (y rotarla si se filtra).
- Certificado de firma de código para Windows (elimina el aviso de SmartScreen; ortogonal a la firma del manifiesto).
- Publicar releases siempre como *prerelease* hasta que la puerta de calidad (§6 de DISTRIBUCION-PUBLICA) esté verde.
