# Actualizador de STARBLITZ (fase 8)

La app busca versiones nuevas en las Releases de GitHub, comprueba su autenticidad, las descarga y las instala. Si la versión nueva no arranca,
vuelve la anterior con sus datos.

> La versión con Electron conserva su actualizador antiguo hasta que se retire. Esta guía describe el de la app con Tauri.

## Cómo funciona

1. **Buscar.** A petición, o una vez al día si la persona lo activa. Solo se consulta la lista pública de versiones; no se envía ningún dato.
2. **Elegir** la más nueva que admita el canal:

   | Canal | Versiones | Ejemplo de etiqueta |
   |---|---|---|
   | Estable (por defecto) | Solo finales | `v1.2.0` |
   | Beta | Finales, `-beta` y `-rc` | `v1.3.0-beta.1` |
   | Desarrollo | Todas | `v1.4.0-dev.3` |

   Nunca se ofrece la misma versión, una anterior ni una que ya falló en ese equipo.
3. **Comprobar `latest.json`**: su firma (`latest.json.sig`) y que corresponde a esa versión. Sin firma válida, no hay oferta.
4. **Avisar** con versión actual y nueva, tamaño y cambios: «Actualizar ahora», «Recordármelo después» o «Consultar cambios».
5. **Descargar** el instalador. Si se corta, continúa donde quedó.
6. **Comprobar el instalador**: SHA-256 y firma de Tauri Updater, que lleva dentro el número de versión: un instalador antiguo no puede pasar por nuevo.
7. **Instalar**, si no hay ningún trabajo en marcha. Solo se instala sin preguntar, al abrir la app, si la persona activó esa opción.
8. **Confirmar o deshacer.** El instalador aparta la versión actual, abre la nueva y espera su confirmación, 3 minutos como mucho. Si no llega, recupera la
   anterior. Si la nueva había convertido la base de datos, también se recupera la copia hecha justo antes.

Código: `updates.rs`, `downloads.rs` y `main.rs` en `apps/desktop/src-tauri/src/`, y `scripts/nsis/installer.nsi`.

## Clave de firma (una sola vez, la crea el titular)

Sin clave pública, la app se compila **sin actualizador**. La clave privada no debe estar nunca en el repositorio, en un chat ni en un correo.

1. En tu PC, con Node instalado, en una carpeta fuera del repositorio:

   ```bash
   npx @tauri-apps/cli@2.13.1 signer generate -w starblitz.key
   ```

   Pide una contraseña y crea `starblitz.key` (privada) y `starblitz.key.pub` (pública).
2. Guarda una copia de `starblitz.key` y su contraseña en un sitio seguro. **Si las pierdes, las apps ya instaladas no podrán actualizarse** y habrá que
   reinstalar a mano.
3. En GitHub, *Settings → Environments → release → Environment secrets*, crea:
   - `TAURI_SIGNING_PRIVATE_KEY`: el contenido de `starblitz.key`.
   - `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`: la contraseña.
4. Copia el contenido de `starblitz.key.pub`, que es público, a `apps/desktop/src-tauri/updater.pub`.

## Publicar una actualización

`tools/update-manifest.mjs` firma el instalador y crea `latest.json` y `latest.json.sig`; los tres van en la Release. Si las notas tienen un apartado
`### Seguridad crítica`, la app destaca la actualización.

## Pruebas

- `cargo test` (`updates.rs`, `storage.rs`): canales, versiones anteriores, manifiesto alterado o de otra versión, pospuesta, fallida y vuelta atrás de los
  datos. En `downloads.rs`: corte y reanudación, archivo corrupto.
- Flujo `tauri`, trabajo *actualizar* (`scripts/ci/probar-actualizacion.ps1`), en Windows real: de la 0.0.3 a la 0.0.4 y una 0.0.5 que no arranca y se
  deshace.

## Límites

- La firma demuestra que la actualización es tuya; no evita el aviso de SmartScreen de Windows, que exige un certificado de firma de código de pago.
- El modo portátil no se actualiza solo.
- Si se va la luz mientras se copian los archivos, hay que volver a ejecutar el instalador. Los datos no se tocan.
