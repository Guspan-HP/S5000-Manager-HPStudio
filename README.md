# S5000 Manager

**PC ↔ AKAI S5000 / S6000 file manager and remote panel over USB (IB-S56USB card)**
by **Guspan · Habitaculo Perfecto Studios**

[English](#english) · [Español](#español) · Français: see `docs/Manual_S5000_Manager_FR.html`

![SAMPLER tab](docs/screenshots/sampler_en.png)

---

## English

S5000 Manager is a free Windows application for owners of an **AKAI S5000 or S6000** sampler with the
**IB-S56USB** USB card. It manages the sampler's files from the PC and lets you see and operate its screen remotely.

### Features

- **SAMPLER tab** — live view of the S5000 screen with F1–F16, mode keys, keypad, data wheel and cursor. Click
  options directly on the screen, pick lines in lists, type names with the PC keyboard and hold Enter/Play to audition.
- **FILES tab** — PC ↔ Akai transfers: send WAV/AKP to RAM or straight to disk, bring files back to the PC, load files
  from the Akai disk into memory, move/copy between folders and disks, delete and rename.
- **Akai Explorer** — Windows-style explorer for the sampler disks (SCSI2SD, Gotek…), with drag & drop and shortcuts.
- **Inspector and audio editor** — waveform, loop and root note; cut, copy, paste, effects, loop editing with
  zero-crossing snap and crossfade.
- **CHOP** — split a WAV with several hits into numbered slices.
- **Programs (AKP) and multis (AKM)** — build them offline on the PC (auto-map for drum kits, chromatic instruments and
  velocity layers) and send them with their samples.
- **Akai S1000/S3000 CD images (ISO)** — browse, listen, export to WAV/AKP or send to the S5000.
- **MIDI keyboard** — play programs, multis, WAVs and CHOP slices from your keyboard, with a moving playhead.
- Automatic conversion to 16-bit when sending, dependency handling (programs travel with their samples), pause/stop,
  USB detection repair, USB traces and black box.
- Interface and manual in **English, Spanish and French**.

![FILES tab](docs/screenshots/files_en.png)

### Download and install

1. Install **Python 3.10 or later** from [python.org](https://www.python.org/downloads/windows/) and tick
   *"Add python.exe to PATH"*.
2. Download the latest `S5000_Manager_<version>.zip` from **[Releases](../../releases)** and unzip it.
3. Run `S5000_Manager_Setup_<version>.exe`. It installs per user (no admin rights), installs the USB libraries and
   creates the Desktop and Start menu shortcuts. A `Portable` folder is included if you prefer not to install.

The IB-S56USB card must use the **WinUSB** driver (if S56K Editor works on your PC, it already does). The installer is
not digitally signed: if Windows shows *"Windows protected your PC"*, click *More info → Run anyway*.

### Building from source

```
pip install pyusb libusb-package          # to run src/S5000_Manager.pyw directly
python tools/fetch_wheels.py              # downloads the USB libraries bundled by the installer
python tools/build.py --note "What changed"
```

`build.py` bumps the version, stamps it into the program and creates `../DISTRIBUCION/S5000_Manager_<version>.zip`
(installer + readmes + portable). The installer needs [NSIS](https://nsis.sourceforge.io) (`makensis`).

### Credits and license

The USB protocol was implemented from the documentation of the open-source projects **aksy** and **s5000-tools**, and
Akai's published SysEx specification. Released under the **GNU GPL v3.0 or later** (see `LICENSE`).

AKAI, S5000 and S6000 are trademarks of their respective owners. This project is not affiliated with or endorsed by
AKAI. S56K Editor is an independent program by its own author.

Contact, suggestions and bug reports: **Gustavo@com-3.es** or GitHub *Issues* (please attach the USB trace or black box
file from the `trazas` folder).

---

## Español

S5000 Manager es una aplicación gratuita para Windows pensada para quien tiene un sampler **AKAI S5000 o S6000** con la
tarjeta USB **IB-S56USB**. Gestiona los archivos del sampler desde el PC y permite ver y manejar su pantalla a distancia.

![Pestaña SAMPLER](docs/screenshots/sampler_es.png)

### Funciones

- **Pestaña SAMPLER**: la pantalla del S5000 en directo con F1–F16, teclas de modo, teclado numérico, rueda de datos y
  cursor. Pulsa las opciones directamente sobre la pantalla, elige líneas de las listas, escribe nombres con el teclado
  del PC y mantén Enter/Play para escuchar.
- **Pestaña ARCHIVOS**: transferencias PC ↔ Akai. Envía WAV/AKP a la RAM o directamente al disco, trae archivos al PC,
  carga en memoria desde el disco del Akai, mueve/copia entre carpetas y discos, borra y renombra.
- **Explorador Akai**: explorador tipo Windows para los discos del sampler (SCSI2SD, Gotek…), con arrastrar y soltar.
- **Inspector y editor de audio**: forma de onda, loop y nota raíz; cortar, copiar, pegar, efectos y edición del loop con
  ajuste a cruces por cero y fundido.
- **CHOP**: trocea un WAV con varios golpes en archivos numerados.
- **Programas (AKP) y multis (AKM)**: créalos en el PC sin el sampler (mapeo automático de kits, instrumentos cromáticos y
  capas de velocidad) y envíalos con sus samples.
- **Imágenes de CD Akai S1000/S3000 (ISO)**: explóralas, escúchalas, expórtalas a WAV/AKP o envíalas al S5000.
- **Teclado MIDI**: toca programas, multis, WAV y trozos de CHOP desde tu teclado, con la línea de reproducción.
- Conversión automática a 16 bits al enviar, dependencias (los programas viajan con sus samples), pausa/parada,
  reparación de la detección USB, trazas USB y caja negra.
- Interfaz y manual en **español, inglés y francés**.

![Pestaña ARCHIVOS](docs/screenshots/files_es.png)

### Descarga e instalación

1. Instala **Python 3.10 o posterior** desde [python.org](https://www.python.org/downloads/windows/) marcando
   *"Add python.exe to PATH"*.
2. Descarga el último `S5000_Manager_<versión>.zip` desde **[Releases](../../releases)** y descomprímelo.
3. Ejecuta `S5000_Manager_Setup_<versión>.exe`. Se instala para tu usuario (sin administrador), instala las librerías USB
   y crea los iconos del Escritorio y del menú Inicio. Si prefieres no instalar, usa la carpeta `Portable`.

La tarjeta IB-S56USB debe usar el controlador **WinUSB** (si S56K Editor funciona en tu PC, ya está bien). El instalador
no está firmado: si Windows muestra *«Windows protegió tu PC»*, pulsa *Más información → Ejecutar de todos modos*.

### Créditos y licencia

El protocolo USB se ha implementado a partir de la documentación de los proyectos libres **aksy** y **s5000-tools** y de
la especificación SysEx publicada por Akai. Se distribuye bajo la licencia **GNU GPL v3.0 o posterior** (ver `LICENSE`).

AKAI, S5000 y S6000 son marcas de sus respectivos propietarios. Este proyecto no está afiliado ni respaldado por AKAI.
S56K Editor es un programa independiente de su autor.

Contacto, sugerencias y fallos: **Gustavo@com-3.es** o *Issues* de GitHub (adjunta, si puedes, la traza USB o el archivo
de caja negra de la carpeta `trazas`).
