# S5000 Manager — paquete de desarrollo

Guspan · Habitaculo Perfecto Studios · Gustavo@com-3.es

Este es el **paquete maestro**. Todos los cambios y correcciones se hacen aquí y, a partir de aquí,
se genera el paquete de distribución (instalador) en la carpeta `DISTRIBUCION`, que está al lado.

## Contenido

| Carpeta / archivo | Qué es |
|---|---|
| `src/S5000_Manager.pyw` | El programa (código fuente, un solo archivo). |
| `docs/` | Manuales en español, inglés y francés (`Manual_S5000_Manager*.html`). |
| `assets/` | Icono (`s5000_icon.ico/.png`) y el script con el que se dibujó (`make_icon.py`). |
| `installer/S5000_Manager.nsi` | Script del instalador (NSIS). |
| `installer/wheels/` | Librerías USB (pyusb, libusb-package) que el instalador instala sin conexión. |
| `installer/LEEME.txt`, `README_EN.txt`, `LISEZMOI_FR.txt` | LÉEME de la distribución en español, inglés y francés (`{VERSION}` se sustituye al compilar). |
| `installer/*.bmp, installer.ico` | Imágenes e icono del asistente de instalación. |
| `tools/build.py` | Genera el ZIP de distribución (instalador + LÉEME + portable) con la nueva versión. |
| `tests/` | Pruebas automáticas usadas durante el desarrollo (sampler y USB simulados) y una pantalla real del S5000 en `tests/data`. |
| `VERSION` | Versión actual (p. ej. `1.27.0`). |
| `CHANGELOG.md` | Historial de cambios por versión. |

## Flujo de trabajo

1. Se modifica `src/S5000_Manager.pyw` (y, si hace falta, los manuales de `docs/`).
2. Se prueba (las pruebas de `tests/` se ejecutan con una pantalla virtual).
3. Se genera la distribución:

   ```
   py tools\build.py --note "Descripción del cambio"
   ```

   - Sube la versión (1.27.0 → 1.27.1), la escribe dentro del programa (`APP_BUILD`, visible en el
     título de la ventana y en Ayuda) y añade la nota al `CHANGELOG.md`.
   - Crea en `..\DISTRIBUCION` un solo archivo, `S5000_Manager_<versión>.zip`, con:
     - `S5000_Manager_Setup_<versión>.exe` — instalador (Escritorio + menú Inicio + desinstalador).
     - `LEEME.txt`, `README_EN.txt`, `LISEZMOI_FR.txt`.
     - `Portable\` — el programa sin instalar.
     - Borra la distribución de la versión anterior.
   - `--minor` sube la versión menor (1.27.x → 1.28.0); `--same` recompila sin cambiar la versión.

   Para compilar el instalador en Windows hace falta **NSIS** (https://nsis.sourceforge.io); sin él el ZIP lleva
   solo la versión portable. Normalmente la compilación la hace Claude al terminar cada cambio.

## El instalador

- Instala por usuario, sin administrador, en `%LOCALAPPDATA%\Programs\S5000 Manager`.
- Idiomas del asistente: español, inglés y francés.
- Comprueba Python 3 (ofrece la página de descarga si falta) e instala pyusb y libusb-package desde
  `wheels` (si fallan, lo intenta por internet).
- Crea "S5000 Manager" en el Escritorio y en el menú Inicio con `pythonw.exe` (sin ventana negra) y un
  icono con el número de versión en el nombre, para que Windows no muestre uno antiguo de su caché.
- Se registra en "Aplicaciones instaladas" con su desinstalador. Al desinstalar se conservan la
  configuración y las trazas del usuario.
- Actualizar = ejecutar el instalador nuevo encima (avisa si el programa está abierto).

## Notas

- La versión estable anterior (`S5000_Manager.pyw` en `GESTOR ARCHIVOS`) no forma parte de este paquete y no se toca.
- `S5000_Manager_v27.pyw` en `GESTOR ARCHIVOS` es la copia de trabajo que se usa para probar con el sampler;
  se mantiene igual que `src/S5000_Manager.pyw`.
