# Notas de entorno: Java y rutas de escritura

Hallazgo durante la compilación del APK en una sesión con sandbox de DSH (2026-12-13). No es un defecto del
repositorio: se documenta para no volver a diagnosticarlo desde cero.

## Síntoma

`scripts\build-android.ps1` falla en el paso «Instalar plataforma y herramientas del SDK» con:

```
Warning: Failed to download any source lists!
Warning: IO exception while downloading manifest
Warning: Failed to find package 'platform-tools'
ERROR: Instalar plataforma y herramientas del SDK falló (código de salida 1)
```

En `sdkmanager --verbose` el error real no era de red:

```
java.nio.file.AccessDeniedException: C:\Users\<usuario>\.android\cache\sdkbin-1_...-repository2-3_xml
```

Más tarde, al descargar los paquetes a mano, el ZIP de `build-tools_r34` se extraía con
`invalid stored block lengths`: el archivo quedaba truncado o corrupto.

## Causa

En un sandbox de DSH, **Java solo puede escribir dentro del directorio de trabajo de la sesión**. Los procesos
que sí pueden escribir fuera (node, pip, tar, PowerShell) enmascaran el problema, porque todo lo demás de la
compilación funciona. Java no puede escribir en `%TEMP%`, `%USERPROFILE%\.android`, `C:\` ni `C:\tmp`, pero sí en
la carpeta del proyecto.

`sdkmanager` escribe su caché en `%USERPROFILE%\.android\cache` y descarga los paquetes mediante Java, así que
falla; y cuando la descarga se intenta desde un proceso Java, el ZIP queda corrupto.

## Comprobación (30 segundos)

```powershell
# donde "Workspace" es la carpeta del proyecto
@'
import java.nio.file.*;
public class p { public static void main(String[] a) throws Exception {
  for (String d : new String[]{ System.getProperty("java.io.tmpdir"), "C:/tmp", "Workspace" }) {
    try { Files.write(Paths.get(d, "__jv.tmp"), "x".getBytes()); System.out.println("OK   " + d); Files.delete(Paths.get(d, "__jv.tmp")); }
    catch (Exception e) { System.out.println("FAIL " + d + " " + e.getClass().getSimpleName()); }
  }
}}
'@ | Set-Content p.java -Encoding UTF8
& "ruta\al\jdk\bin\java.exe" p.java
```

Si `%TEMP%` y `C:/tmp` dan `FAIL AccessDeniedException` y la carpeta del proyecto da `OK`, es este problema.

## Solución

Redirigir todas las rutas de escritura de Java al workspace antes de compilar:

```powershell
$env:ANDROID_SDK_HOME = "<workspace>\.cache\android\home"   # caché de sdkmanager
$env:GRADLE_USER_HOME  = "<workspace>\.cache\android\gradle"
$env:TMP               = "<workspace>\.cache\android\tmp"    # java.io.tmpdir
$env:TEMP              = $env:TMP
$env:JAVA_HOME         = "<workspace>\.cache\android\jdk"
```

Con eso, `build-android.ps1` pasa el paso del SDK sin más cambios.

Descargar los paquetes del SDK con PowerShell (`Invoke-WebRequest`) y extraerlos a mano, en vez de dejar que
`sdkmanager` los descargue con Java. Verificar el SHA-1 contra `repository2-3.xml` de
<https://dl.google.com/android/repository/repository2-3.xml> antes de extraer:

| Paquete | Archivo | SHA-1 (windows) |
|---|---|---|
| build-tools;34.0.0 | `build-tools_r34-windows.zip` | `62cfde1b6fcc3ad12a4d2ba1b537e752768bfd47` |
| platform-tools | `platform-tools_r37.0.4-win.zip` | `1f41bf0a29e264e62226a9800c7e5b7c0f2b39e8` |
| platforms;android-35 | `platform-35_r02.zip` | `0bb560a90a7a2cbd0dd8348224d518b638fe7949` |

**Ojo al extraer:** los ZIP de Google traen una carpeta interna con el nombre del paquete
(`platform-tools/platform-tools/…`, `platform-35/android-35/…`, `android-14/…` en build-tools), así que hay que
aplanar un nivel después de descomprimir. Si no, `aapt2.exe` y `android.jar` no aparecen donde los busca Gradle.

## Nota sobre `--licenses`

`sdkmanager --licenses` no acepta la entrada canalizada de fiable en PowerShell 5.1: hace falta responder `y`
una a una en una terminal interactiva. Las ocho licencias incluyen emuladores irrelevantes para este proyecto
(Glass, Google TV, XR, MIPS) que también hay que aceptar.