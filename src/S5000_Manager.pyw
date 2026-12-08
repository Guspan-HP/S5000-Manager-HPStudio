#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# S5000 Manager — Copyright (C) 2026 Guspan · Habitaculo Perfecto Studios <Gustavo@com-3.es>
"""
S5000 Manager v27 - Explorador Independiente PC <-> Akai S5000 / S6000 (USB IB-S56USB)
Basado en la especificacion de protocolo USB de s5000-tools (VID:09E8 PID:005E).
"""

import os
import sys
import time
import struct
import base64
import tempfile
import threading
import queue
import math
import subprocess
import functools
import traceback
from pathlib import Path


def _hide_own_console():
    """
    Si se abrio con doble clic en un .py (python.exe), Windows crea una consola solo para el
    programa: la ocultamos. Si se lanzo desde una consola ya abierta (cmd), no se toca.
    Con la version .pyw (pythonw.exe) no hay consola en absoluto.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        procs = (ctypes.c_uint * 4)()
        if k32.GetConsoleProcessList(procs, 4) <= 1:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:
        pass


_hide_own_console()

# Sin consola (pythonw), stdout/stderr no existen: evitar fallos al escribir en ellos
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

# Icono propio en la barra de tareas de Windows (en vez del de Python)
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("S5000Manager.AkaiSampler")
    except Exception:
        pass

try:
    import winsound
except ImportError:
    winsound = None


def _windows_fine_timer():
    """Windows mide el tiempo por defecto en pasos de ~15,6 ms: los temporizadores de la interfaz
    (linea de reproduccion, pantalla remota, parpadeos) iban a saltos. Los grabadores de pantalla
    piden 1 ms para todo el sistema, por eso con ellos activados todo iba mas fluido. Lo pedimos
    nosotros mientras el programa esta abierto (Windows lo deshace solo al cerrarlo)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        import atexit
        from ctypes import wintypes
        # Windows 11 puede ignorar la peticion de 1 ms de un proceso ("ahorro de energia" / EcoQoS)
        # salvo que el proceso diga expresamente que la necesita: se desactiva ese ahorro para
        # nosotros (velocidad de ejecucion y resolucion del reloj).
        class _PPT(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                        ("StateMask", wintypes.ULONG)]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        st = _PPT(1, 0x1 | 0x4, 0)   # EXECUTION_SPEED | IGNORE_TIMER_RESOLUTION, ambos desactivados
        try:
            k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(st), ctypes.sizeof(st))
        except Exception:
            pass
        winmm = ctypes.WinDLL("winmm")
        if winmm.timeBeginPeriod(1) == 0:
            atexit.register(winmm.timeEndPeriod, 1)
    except Exception:
        pass


def windows_timer_ms():
    """Resolucion actual del reloj de Windows en ms (None fuera de Windows o si no se puede leer)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        mn, mx, cur = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
        ctypes.WinDLL("ntdll").NtQueryTimerResolution(ctypes.byref(mn), ctypes.byref(mx), ctypes.byref(cur))
        return cur.value / 10000.0
    except Exception:
        return None


_windows_fine_timer()

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s5000_manager_error.log")


def log_crash(exc_type, exc_value, exc_tb):
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
    # Sin consola no se veria nada: avisar con una ventana
    try:
        import tkinter as _tk
        from tkinter import messagebox as _mb
        r = _tk.Tk()
        r.withdraw()
        _mb.showerror("S5000 Manager", f"{exc_type.__name__}: {exc_value}\n\nDetalles en:\n{LOG_PATH}")
        r.destroy()
    except Exception:
        pass


sys.excepthook = log_crash

import usb.core
import usb.util
import libusb_package
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

VENDOR_ID = 0x09E8
PRODUCT_ID = 0x005E
EP_OUT = 0x02
EP_IN = 0x82
AKAI_MFR = 0x47
MODEL_ID = 0x5E
DEV_ID = 0x20
BUSY_BYTES = b"AkaI"


# =====================================================================
#  IDIOMA (Español / English)
#  La interfaz se escribe en español y se traduce al mostrarse: botones, etiquetas, menus,
#  dialogos, barra de estado y log pasan por tr(). Si falta una traduccion, se ve en español.
# =====================================================================
import json
import re as _re

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s5000_manager_config.json")
LANG = "es"
THEME = "formal"   # "formal" (estilo S56K Editor) o "classic" (colores originales)


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg: dict):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


# Textos completos (se traducen solo si el texto/linea coincide entero)
_EXACT = {
    'Tecla': 'Key',
    '🔊 Salida de audio del PC': '🔊 PC audio output',
    'Para elegir la tarjeta de sonido y usar ASIO hace falta el módulo «sounddevice».\nAhora se usa el reproductor sencillo de Windows (más latencia).': 'To choose the sound card and use ASIO, the «sounddevice» module is needed.\nThe simple Windows player is used for now (more latency).',
    '⬇ Instalar soporte de audio': '⬇ Install audio support',
    'Sistema (driver):': 'System (driver):',
    'Dispositivo:': 'Device:',
    'Búfer (muestras):': 'Buffer (samples):',
    'ASIO da la menor latencia (elige el driver de tu tarjeta, p. ej. «Focusrite USB ASIO»).\nCon ASIO otros programas no pueden usar la tarjeta a la vez: si la usa Reason o un DAW, elige WASAPI.\nBúfer más pequeño = menos retardo; si se oyen chasquidos, súbelo.': "ASIO gives the lowest latency (choose your card's driver, e.g. «Focusrite USB ASIO»).\nWith ASIO other programs cannot use the card at the same time: if Reason or a DAW is using it, choose WASAPI.\nSmaller buffer = less delay; if you hear clicks, raise it.",
    '▶ Probar': '▶ Test',
    'Configuración de audio': 'Audio settings',
    'Windows (sencillo)': 'Windows (simple)',
    '(dispositivo predeterminado)': '(default device)',
    'Guardado.': 'Saved.',
    'Guardado. Pulsa «Probar» para oírlo.': 'Saved. Press «Test» to hear it.',
    'retardo de salida': 'output delay',
    'Instalando sounddevice… (necesita Internet, tarda unos segundos)': 'Installing sounddevice… (needs Internet, takes a few seconds)',
    'Instalado. Cierra y vuelve a abrir S5000 Manager para elegir la tarjeta.': 'Installed. Close and reopen S5000 Manager to choose the card.',
    'Elegir la tarjeta de sonido y el driver (ASIO, WASAPI…) para escuchar con menos retardo': 'Choose the sound card and driver (ASIO, WASAPI…) to listen with less delay',
    'Clic: reproducir desde ese punto  ·  Arrastrar: seleccionar un trozo': 'Click: play from that point  ·  Drag: select a section',
    '▶ Una vez': '▶ Once',
    '🔁 En bucle': '🔁 Loop',
    'Reproduce la selección una vez (Espacio)': 'Plays the selection once (Space)',
    'Repite la selección hasta pulsar Stop (Esc quita la selección)': 'Repeats the selection until you press Stop (Esc clears the selection)',
    'Sin selección: el loop del sample se repite como en el sampler. Con una selección: la selección se repite en bucle hasta pulsar Stop.': 'No selection: the sample loop repeats like on the sampler. With a selection: the selection loops until you press Stop.',
    '⚠ keygroups solapados en {0}': '⚠ overlapping keygroups at {0}',
    'Frases / loops: una nota por sample a su tono original (desde C3)': 'Phrases / loops: one note per sample at its original pitch (from C3)',
    '⊙ Tono original': '⊙ Original pitch',
    'Quita «Seguir el teclado» en todas las zonas de este keygroup (o de todos, con Mayús): cada sample suena a su tono original en la tecla donde lo pongas.': 'Turns off keyboard tracking in every zone of this keygroup (or all of them, with Shift): each sample plays at its original pitch on whatever key you put it.',
    'Selecciona un keygroup (o pulsa con Mayús para todos).': 'Select a keygroup (or Shift-click for all of them).',
    # Ventana principal
    "● Desconectado (Cierra S56K Editor antes de conectar)": "● Disconnected (close S56K Editor before connecting)",
    "● Desconectado": "● Disconnected",
    "● Conectado: AKAI S5000": "● Connected: AKAI S5000",
    "Conectar Akai S5000 (USB)": "Connect Akai S5000 (USB)",
    "Desconectar USB": "Disconnect USB",
    "🗂 Explorador Akai": "🗂 Akai Explorer",
    " ORDENADOR (PC Windows) ": " COMPUTER (Windows PC) ",
    "↑ Subir": "↑ Up",
    "📂 Elegir carpeta...": "📂 Choose folder...",
    "Archivo / Carpeta": "File / Folder",
    "Tipo": "Type",
    "Tamaño": "Size",
    "▶ Play": "▶ Play",
    "⏹ Stop": "⏹ Stop",
    "🧹 Limpiar WAV": "🧹 Clean WAV",
    "📁 Limpiar carpeta": "📁 Clean folder",
    "PC → AKAI": "PC → AKAI",
    "Enviar a RAM →": "Send to RAM →",
    "Enviar y Guardar →\nen Disco Activo": "Send and Save →\nto Active Disk",
    "AKAI → PC": "AKAI → PC",
    "⬅ Traer al PC\n(Guardar en carpeta PC)": "⬅ Get to PC\n(Save to PC folder)",
    "MOVER / COPIAR EN AKAI": "MOVE / COPY ON AKAI",
    "✂ Mover seleccionados": "✂ Move selected",
    "📋 Copiar seleccionados": "📋 Copy selected",
    "📥 Pegar aquí (0)": "📥 Paste here (0)",
    " AKAI S5000 (Discos SCSI2SD y RAM) ": " AKAI S5000 (SCSI2SD disks and RAM) ",
    "Unidad:": "Drive:",
    "↻ Refresh": "↻ Refresh",
    "⌂ Raíz": "⌂ Root",
    "🧠 Ver RAM": "🧠 View RAM",
    "💾 Volver al disco": "💾 Back to disk",
    "Ruta activa: Sin conectar": "Active path: Not connected",
    "Ruta activa: RAM (Memoria Interna)": "Active path: RAM (Internal Memory)",
    "Nombre en Akai (máx. 16 car.)": "Name on Akai (max. 16 chars)",
    "Unidad": "Drive",
    "📁 Nueva Carpeta": "📁 New Folder",
    "✎ Renombrar": "✎ Rename",
    "🗑 Eliminar": "🗑 Delete",
    "🗑 Eliminar de RAM": "🗑 Delete from RAM",
    "RAM (Memoria Interna)": "RAM (Internal Memory)",
    "Idioma:": "Language:",
    "🌐 Idioma:": "🌐 Language:",
    "🖥 Crear acceso directo en el Escritorio": "🖥 Create Desktop shortcut",
    "🔗 Dependencias: ON": "🔗 Dependencies: ON",
    "🔗 Dependencias: OFF": "🔗 Dependencies: OFF",
    "🎛 Abrir S56K Editor": "🎛 Open S56K Editor",
    "🔍 Inspeccionar": "🔍 Inspect",
    "📝 Grabar traza USB": "📝 Record USB trace",
    "🔧 Reparar detección USB": "🔧 Repair USB detection",
    "❓ Ayuda": "❓ Help",
    "▶ Escuchar trozo": "▶ Listen to slice",
    "✖ Incluir / excluir": "✖ Include / exclude",
    "⤵ Unir con el siguiente": "⤵ Merge with next",
    "↺ Volver a detectar": "↺ Detect again",
    "Umbral de silencio (dB):": "Silence threshold (dB):",
    "Pausa mínima (ms):": "Minimum gap (ms):",
    "Sonido mínimo (ms):": "Minimum sound (ms):",
    "Margen antes (ms):": "Margin before (ms):",
    "después (ms):": "after (ms):",
    "Inicio (s)": "Start (s)",
    "Fin (s)": "End (s)",
    "Duración (s)": "Length (s)",
    "Guardar": "Save",
    "Nombre base:": "Base name:",
    "previo": "preview",
    '🖥 Sampler remoto': '🖥 Remote sampler',
    'Ver la pantalla del S5000 y manejar su panel frontal desde el PC': 'See the S5000 screen and operate its front panel from the PC',
    'Sampler remoto — pantalla y panel del S5000': 'Remote sampler — S5000 screen and panel',
    'Conectando con la pantalla…': 'Connecting to the screen…',
    'Actualizar en directo': 'Live update',
    '📷 Guardar imagen': '📷 Save image',
    'Esperando la pantalla del sampler…': 'Waiting for the sampler screen…',
    'TEXTO': 'TEXT',
    'Enviar nombre + Enter': 'Send name + Enter',
    'Abre en el sampler una ventana de nombre,\nescribe aquí y pulsa Enter.': 'Open a naming window on the sampler,\ntype here and press Enter.',
    'RUEDA DE DATOS': 'DATA WHEEL',
    'Rueda del ratón sobre la pantalla (Ctrl = rápido)': 'Mouse wheel over the screen (Ctrl = fast)',
    'CURSOR': 'CURSOR',
    'TECLADO': 'KEYPAD',
    'Enter/Play: mantenlo pulsado para escuchar.\nTeclas del PC: flechas = cursor, Intro = Enter,\nEsc = Exit, RePág/AvPág = rueda.': 'Enter/Play: hold it down to audition.\nPC keys: arrows = cursor, Return = Enter,\nEsc = Exit, PgUp/PgDn = wheel.',
    'El sampler no ha enviado la pantalla (reintentando…)': 'The sampler has not sent the screen (retrying…)',
    'En directo': 'Live',
    'Consejo: es mucho más rápido escucharlo en el propio sampler, con el teclado MIDI o con Enter/Play en la pestaña SAMPLER. Ya está cargado en su memoria.': 'Tip: it is much faster to listen to it on the sampler itself, with the MIDI keyboard or Enter/Play in the SAMPLER tab. It is already loaded in its memory.',
    'Sample grande': 'Large sample',
    '▶ Transferir y escuchar': '▶ Transfer and listen',
    '🎹 Dejarlo en el sampler': '🎹 Leave it on the sampler',
    'Clic en un trozo: escucharlo  ·  Botón derecho: cortar en ese punto  ·  Teclado MIDI (teclas blancas): C3 = trozo 1, D3 = trozo 2, E3 = trozo 3…': 'Click a slice: listen  ·  Right click: cut at that point  ·  MIDI keyboard (white keys): C3 = slice 1, D3 = slice 2, E3 = slice 3…',
    'ARCHIVOS': 'FILES',
    'Sin conectar': 'Not connected',
    'PANEL REMOTO DEL SAMPLER': 'SAMPLER REMOTE PANEL',
    'Conecta el Akai S5000 por USB (arriba a la derecha)\npara ver y manejar su pantalla en directo.': 'Connect the Akai S5000 over USB (top right)\nto see and operate its screen live.',
    'EN EL AKAI': 'ON THE AKAI',
    '▶ Cargar en memoria': '▶ Load into memory',
    'Carga los WAV, AKP o AKM elegidos del disco del Akai en su memoria, igual que LOAD en el frontal. Un programa trae sus samples y un multi sus programas.': 'Loads the selected WAV, AKP or AKM files from the Akai disk into its memory, like LOAD on the front panel. A program brings its samples and a multi its programs.',
    '⬅ Traer al PC': '⬅ Bring to PC',
    'Selecciona en el disco del Akai uno o varios WAV, AKP o AKM.\n(Lo que ya está en RAM no hace falta cargarlo.)': 'Select one or more WAV, AKP or AKM files on the Akai disk.\n(Items already in RAM do not need loading.)',
    'Error al cargar': 'Load error',
    'Escribir con el teclado del PC': 'Type with the PC keyboard',
    'Cuando el sampler pida un nombre, escribe directamente:\nletras y números van al sampler, Retroceso borra\ny Intro confirma. Esta caja sirve para pegar texto.': 'When the sampler asks for a name, just type:\nletters and digits go to the sampler, Backspace deletes\nand Return confirms. This box is for pasting text.',
    'Clic para seleccionar  ·  Rueda para cambiar el valor': 'Click to select  ·  Wheel to change the value',
    'Clic para elegir esta línea  ·  Rueda para cambiar el valor': 'Click to pick this line  ·  Wheel to change the value',
    'Sonar también en el PC al tocar el teclado MIDI': 'Also play on the PC when using the MIDI keyboard',
    'Desmárcalo si tu teclado también está conectado al MIDI IN del S5000: así no oirás el sonido dos veces (el del PC y el del sampler). Las teclas se siguen iluminando.': "Untick it if your keyboard is also connected to the S5000 MIDI IN, so you don't hear the sound twice (the PC's and the sampler's). Keys still light up.",
    'Nivel de la zona (−100 … +100; 0 = normal). Con −100 la zona casi no se oye en el S5000.': 'Zone level (−100 … +100; 0 = normal). At −100 the zone is barely audible on the S5000.',
    '🔧 Reparar AKP mudos (nivel −100)…': '🔧 Repair silent AKPs (level −100)…',
    'Reparar AKP': 'Repair AKP',
    'Tecl.': 'Track',
    'Seguir el teclado: marcado = el tono cambia con la nota (instrumentos); sin marcar = suena siempre igual (loops, golpes, frases)': 'Keyboard tracking: ticked = pitch follows the note (instruments); unticked = always plays the same (loops, hits, phrases)',
    "Modificado": "Modified",
    'Eliminar del PC los archivos o carpetas seleccionados (a la Papelera) · tecla Supr': 'Delete the selected files or folders from the PC (to the Recycle Bin) · Del key',
    'Selecciona en el panel del PC los archivos o carpetas que quieres eliminar.': 'Select the files or folders you want to delete in the PC panel.',
    'a la Papelera de reciclaje': 'to the Recycle Bin',
    'definitivamente': 'permanently',
    'Nuevo nombre:': 'New name:',
    'Abrir / Inspeccionar': 'Open / Inspect',
    '🎹 Crear programa con ellos': '🎹 Create program with them',
    '🎛 Crear multi con ellos': '🎛 Create multi with them',
    '🎛 Editar multi': '🎛 Edit multi',
    'Renombrar           F2': 'Rename              F2',
    '🗑 Eliminar            Supr': '🗑 Delete              Del',
    '↻ Actualizar': '↻ Refresh',
    '«Limpiar WAV» solo trabaja con archivos .WAV (crea copias sin metadatos extra en AKAI_READY). Para borrar archivos usa 🗑 o la tecla Supr.': '"Clean WAV" only works on .WAV files (it creates copies without extra metadata in AKAI_READY). To delete files use 🗑 or the Del key.',
    '🎹 MIDI': '🎹 MIDI',
    'Elegir el teclado MIDI de entrada': 'Choose the MIDI input keyboard',
    'Configuración MIDI': 'MIDI settings',
    '🎹 Entrada MIDI (teclado)': '🎹 MIDI input (keyboard)',
    'La entrada MIDI solo está disponible en Windows.': 'MIDI input is only available on Windows.',
    'Puerto de entrada:': 'Input port:',
    '(ninguno)': '(none)',
    'Al tocar se ilumina la tecla en el teclado de la ventana activa (programa, multi,\ninspector o editor) y suena el sample que corresponde a esa nota y velocidad.\nSi el puerto está en uso por otro programa (Reason, un DAW…), libéralo primero.': "Playing lights up the key on the active window's keyboard (program, multi,\ninspector or editor) and plays the sample for that note and velocity.\nIf the port is in use by another program (Reason, a DAW…), free it first.",
    'Recibido': 'Received',
    'canal': 'channel',
    'Escuchando': 'Listening',
    'MIDI desactivado': 'MIDI off',
    'Clic en una tecla (o toca tu teclado MIDI): escuchar lo que suena en esa nota': 'Click a key (or play your MIDI keyboard): hear what plays on that note',
    'Clic en una tecla (o toca tu teclado MIDI): suenan las partes de ese canal y esa zona del teclado': 'Click a key (or play your MIDI keyboard): the parts on that channel and keyboard range play',
    'ninguna parte en el canal': 'no part on channel',
    'ninguna parte': 'no part',
    'sin samples': 'no samples',
    '❓ Guía': '❓ Guide',
    '¿Primera vez? →': 'First time? →',
    'Guía rápida — Programas': 'Quick guide — Programs',
    'Guía rápida — Multis': 'Quick guide — Multis',
    'Guía para principiantes': "Beginner's guide",
    '📖 Abrir el apéndice del manual': '📖 Open the manual appendix',
    '🎛 Multi': '🎛 Multi',
    'Crear un multi AKM con los programas seleccionados, o editar el AKM seleccionado': 'Create an AKM multi from the selected programs, or edit the selected AKM',
    '🎛 Multi AKM': '🎛 AKM multi',
    'PROGRAMAS (AKP)': 'PROGRAMS (AKP)',
    '+ Parte': '+ Part',
    '🎹 Abrir': '🎹 Open',
    'PARTES': 'PARTS',
    '⚡ Reparto rápido ▾': '⚡ Quick setup ▾',
    'Capas: todas las partes en el canal A1': 'Layers: all parts on channel A1',
    'Canales: A1, A2, A3… (una parte por canal)': 'Channels: A1, A2, A3… (one part per channel)',
    'Split: repartir el teclado entre las partes': 'Split: share the keyboard between the parts',
    'Parte': 'Part',
    'Canal MIDI': 'MIDI channel',
    'Teclado': 'Keyboard',
    'Nivel': 'Level',
    'PARTE': 'PART',
    '🗑 Quitar parte': '🗑 Remove part',
    'Los programas deben estar en la misma carpeta que el multi (con sus WAV). Al enviar al disco se suben todos juntos; en el sampler, carga el multi y cargará sus programas.': 'Programs must be in the same folder as the multi (with their WAVs). Sending to disk uploads them all together; on the sampler, load the multi and it loads its programs.',
    '💾 Guardar AKM': '💾 Save AKM',
    'Multi': 'Multi',
    'Selecciona uno o varios programas de la lista.': 'Select one or more programs from the list.',
    'Escribe un nombre para el multi.': 'Type a name for the multi.',
    'El multi no tiene ninguna parte.': 'The multi has no parts.',
    'NUEVO MULTI': 'NEW MULTI',
    'Selecciona archivos .WAV, .AKP o .AKM.': 'Select .WAV, .AKP or .AKM files.',
    'Los multis (.AKM) solo se pueden guardar en disco: se envian a RAM sus programas y samples.': 'Multis (.AKM) can only be saved to disk: their programs and samples are sent to RAM.',
    '🎹 Programa': '🎹 Program',
    'Crear un programa AKP con los WAV seleccionados, o editar el AKP seleccionado': 'Create an AKP program from the selected WAVs, or edit the selected AKP',
    '🎹 Editar programa': '🎹 Edit program',
    '🎹 Programa AKP': '🎹 AKP program',
    'Nombre:': 'Name:',
    'Clic en una tecla: escuchar el sample que suena en esa nota': 'Click a key: hear the sample that plays on that note',
    'SAMPLES (WAV)': 'SAMPLES (WAV)',
    'Raíz': 'Root',
    '+ Añadir WAV…': '+ Add WAV…',
    '+ Keygroup': '+ Keygroup',
    'KEYGROUPS': 'KEYGROUPS',
    '⚡ Mapeo automático ▾': '⚡ Auto-map ▾',
    'Kit de batería: una nota por sample (desde C1)': 'Drum kit: one note per sample (from C1)',
    'Cromático: cada sample en su nota raíz': 'Chromatic: each sample on its root note',
    'Capas de velocidad: todos en todo el teclado': 'Velocity layers: all across the keyboard',
    'Usar los samples seleccionados (o todos si no hay)': 'Uses the selected samples (or all if none)',
    'Unir pares estéreo -L / -R': 'Join -L / -R stereo pairs',
    'Notas': 'Notes',
    'Zona 1': 'Zone 1',
    'Zona 2': 'Zone 2',
    'Zona 3': 'Zone 3',
    'Zona 4': 'Zone 4',
    'KEYGROUP': 'KEYGROUP',
    'Nota baja': 'Low note',
    'Nota alta': 'High note',
    'Sample': 'Sample',
    'Vel.↓': 'Vel.↓',
    'Vel.↑': 'Vel.↑',
    'Semit.': 'Semit.',
    'Cents': 'Cents',
    'Pan': 'Pan',
    '+ Nuevo': '+ New',
    '⧉ Duplicar': '⧉ Duplicate',
    'Pan: −50 izquierda · +50 derecha. La nota raíz y el loop los toma el sampler de cada WAV (prepáralos en el Editor).': 'Pan: −50 left · +50 right. The sampler takes the root note and loop from each WAV (prepare them in the Editor).',
    'Guardar y enviar a disco →': 'Save and send to disk →',
    'Guardar y enviar a RAM →': 'Save and send to RAM →',
    '💾 Guardar AKP': '💾 Save AKP',
    'Programa': 'Program',
    'No hay WAV en la carpeta. Añádelos con + Añadir WAV…': 'No WAVs in the folder. Add them with + Add WAV…',
    '¿Sustituir los keygroups actuales por el mapeo automático?': 'Replace the current keygroups with the auto-map?',
    'Selecciona uno o varios samples de la lista (Ctrl para varios).': 'Select one or more samples from the list (Ctrl for several).',
    'Añadir WAV': 'Add WAV',
    'Escribe un nombre para el programa.': 'Type a name for the program.',
    'El programa no tiene ningún keygroup con samples.': 'The program has no keygroup with samples.',
    'Guardado ✓': 'Saved ✓',
    'NUEVO PROGRAMA': 'NEW PROGRAM',
    'Selección → Loop': 'Selection → Loop',
    'Quitar loop': 'Remove loop',
    'Ajustar el loop a cruces por cero': 'Snap loop to zero crossings',
    'Fundido cruzado del loop…': 'Loop crossfade…',
    'Seleccionar el loop': 'Select the loop',
    'Recortar después del loop': 'Trim after the loop',
    '⟲ Sel.→Loop': '⟲ Sel.→Loop',
    'Convertir la selección en el loop del sample (Ctrl+L)': 'Turn the selection into the sample loop (Ctrl+L)',
    '🔁 Reproducir loop': '🔁 Play loop',
    'Nota raíz:': 'Root note:',
    'Fundido cruzado del loop': 'Loop crossfade',
    'Duración (ms)': 'Length (ms)',
    'El loop quedaba fuera del recorte y se ha quitado.': 'The loop was outside the trimmed part and has been removed.',
    'La edición afectaba al loop y se ha quitado. Vuelve a marcarlo con Selección → Loop.': 'The edit touched the loop, so it was removed. Mark it again with Selection → Loop.',
    'No hay loop: marca una selección y usa Selección → Loop.': 'No loop: select a region and use Selection → Loop.',
    'Hace falta audio antes del inicio del loop para el fundido cruzado.': 'The crossfade needs audio before the loop start.',
    "🔁 Reproducir con loop (como el sampler)": "🔁 Play with loop (like the sampler)",
    "Estereo": "Stereo",
    '✎ Editar': '✎ Edit',
    'Editor': 'Editor',
    'Archivo': 'File',
    'Edición': 'Edit',
    'Efectos': 'Effects',
    'Guardar': 'Save',
    'Guardar como…': 'Save as…',
    'Abrir en CHOP': 'Open in CHOP',
    'Deshacer': 'Undo',
    'Rehacer': 'Redo',
    'Cortar': 'Cut',
    'Copiar': 'Copy',
    'Pegar': 'Paste',
    'Eliminar': 'Delete',
    'Recortar a la selección': 'Trim to selection',
    'Seleccionar todo': 'Select all',
    'Amplitud': 'Amplitude',
    'Retardo': 'Delay',
    'Filtros': 'Filters',
    'Tiempo/Tono': 'Time/Pitch',
    'Especial': 'Special',
    'Amplificar…': 'Amplify…',
    'Normalizar…': 'Normalize…',
    'Fundido de entrada': 'Fade in',
    'Fundido de salida': 'Fade out',
    'Invertir polaridad': 'Invert polarity',
    'Silencio': 'Silence',
    'Eco…': 'Echo…',
    'Reverb…': 'Reverb…',
    'Paso bajo…': 'Low-pass…',
    'Paso alto…': 'High-pass…',
    'Quitar DC': 'Remove DC',
    'Cambiar tono y velocidad…': 'Change pitch and speed…',
    'Invertir (al revés)': 'Reverse',
    'Distorsión…': 'Distortion…',
    'Ganancia (dB)': 'Gain (dB)',
    'Nivel (%)': 'Level (%)',
    'Retardo (ms)': 'Delay (ms)',
    'Realimentación (%)': 'Feedback (%)',
    'Mezcla (%)': 'Mix (%)',
    'Tamaño (%)': 'Size (%)',
    'Frecuencia (Hz)': 'Frequency (Hz)',
    'Semitonos': 'Semitones',
    'Saturación': 'Drive',
    '▶ Previsualizar': '▶ Preview',
    'Cancelar': 'Cancel',
    'Aplicar': 'Apply',
    'Procesando…': 'Processing…',
    '✂ Cortar': '✂ Cut',
    '⧉ Copiar': '⧉ Copy',
    '📋 Pegar': '📋 Paste',
    '🗑 Eliminar': '🗑 Delete',
    '⇥ Recortar': '⇥ Trim',
    '⤢ Sel.': '⤢ Sel.',
    '⤢ Todo': '⤢ All',
    '💾 Guardar': '💾 Save',
    'Guardar como': 'Save as',
    'Reproducir la selección, o desde el cursor (Espacio)': 'Play the selection, or from the cursor (Space)',
    'Parar (Espacio)': 'Stop (Space)',
    'Deshacer (Ctrl+Z)': 'Undo (Ctrl+Z)',
    'Rehacer (Ctrl+Y)': 'Redo (Ctrl+Y)',
    'Ctrl+V: en el cursor, o sustituye la selección': 'Ctrl+V: at the cursor, or replaces the selection',
    'Supr': 'Del',
    'Dejar solo la selección (Ctrl+T)': 'Keep only the selection (Ctrl+T)',
    'Acercar (+ / Ctrl+rueda)': 'Zoom in (+ / Ctrl+wheel)',
    'Alejar (−)': 'Zoom out (−)',
    'Ajustar a la selección': 'Fit selection',
    'Ver todo': 'Show all',
    'Selecciona primero una parte de la onda (arrastrando con el ratón).': 'First select part of the waveform (drag with the mouse).',
    'No se puede eliminar todo el audio.': 'Cannot delete all of the audio.',
    'No hay audio copiado.': 'No audio has been copied.',
    'Hay cambios sin guardar. ¿Cerrar de todos modos?': 'There are unsaved changes. Close anyway?',
    "💿 ISO Akai": "💿 Akai ISO",
    "Abrir una imagen de CD Akai S1000/S3000 (.iso / .img) y extraer o enviar sus programas y samples": "Open an Akai S1000/S3000 CD image (.iso / .img) and extract or send its programs and samples",
    "Abrir imagen de CD Akai S1000/S3000": "Open Akai S1000/S3000 CD image",
    "Imagen Akai": "Akai image",
    "Volumen:": "Volume:",
    "Mostrar:": "Show:",
    "Todos los volúmenes": "All volumes",
    "Programas": "Programs",
    "Todo": "All",
    "Programa": "Program",
    "Volumen": "Volume",
    "▶ Escuchar": "▶ Listen",
    "🔍 Inspeccionar": "🔍 Inspect",
    "⬇ Exportar al PC": "⬇ Export to PC",
    "Enviar a RAM →": "Send to RAM →",
    "Enviar y guardar en disco →": "Send and save to disk →",
    "Cerrar": "Close",
    "Carpeta de destino en el PC:": "Destination folder on the PC:",
    "📂 Cambiar…": "📂 Change…",
    "Carpeta de destino": "Destination folder",
    "Ctrl / Mayús para seleccionar varios. Los programas se envían con sus samples. La imagen original no se modifica.": "Ctrl / Shift to select several. Programs are sent with their samples. The original image is never modified.",
    "Selecciona uno o varios programas o samples.": "Select one or more programs or samples.",
    "Este programa no tiene samples en la imagen.": "This program has no samples in the image.",
    "No parece una imagen de disco Akai S1000/S3000.": "This does not look like an Akai S1000/S3000 disk image.",
    "🎨 Apariencia:": "🎨 Look:",
    "Clásica": "Classic",
    "Clic en la forma de onda: reproducir desde ese punto": "Click the waveform: play from that point",
    "Fundidos anti-clic (3 ms)": "Anti-click fades (3 ms)",
    "Clic en un trozo: escucharlo  ·  Botón derecho: cortar en ese punto": "Click a slice: listen to it  ·  Right-click: cut at that point",
    "Ayuda": "Help",
    "Ayuda — Acerca de S5000 Manager": "Help — About S5000 Manager",
    "Gestor de archivos PC <-> AKAI S5000 / S6000 por USB": "PC <-> AKAI S5000 / S6000 file manager over USB",
    "Contacto, sugerencias y avisos de fallos": "Contact, suggestions and bug reports",
    "📖 Abrir el manual": "📖 Open the manual",
    "📂 Carpeta del programa": "📂 Program folder",
    "Cerrar": "Close",
    "Reparar detección USB": "Repair USB detection",
    "⏺ Grabando traza USB… (pulsa para parar)": "⏺ Recording USB trace… (click to stop)",
    "Traza USB": "USB trace",
    "Keygroup (notas)": "Keygroup (notes)",
    "En la carpeta": "In folder",
    "(vacio)": "(empty)",
    "S56K Editor abierto": "S56K Editor is open",
    "Busca S56K-Editor.exe": "Locate S56K-Editor.exe",
    "Programas": "Programs",
    "● USB en uso por S56K Editor": "● USB in use by S56K Editor",
    "(La RAM del sampler esta vacia)": "(The sampler RAM is empty)",
    # Tipos en listas
    "Carpeta": "Folder",
    "Sample RAM": "RAM Sample",
    "Program RAM": "RAM Program",
    "Sample WAV": "WAV Sample",
    "Program": "Program",
    "Multi": "Multi",
    "Archivo": "File",
    # Explorador
    "Explorador Akai S5000": "Akai S5000 Explorer",
    "✂ Cortar": "✂ Cut",
    "📋 Copiar": "📋 Copy",
    "📥 Pegar": "📥 Paste",
    "📁 Nueva carpeta": "📁 New folder",
    "☑ Todo": "☑ All",
    "▶ Escuchar": "▶ Listen",
    "⬆ Importar del PC": "⬆ Import from PC",
    "⬇ Exportar al PC": "⬇ Export to PC",
    "⬆ Importar del PC…": "⬆ Import from PC…",
    "⬇ Exportar al PC…": "⬇ Export to PC…",
    "⏹ Detener": "⏹ Stop",
    "⏸ Pausar": "⏸ Pause",
    "▶ Reanudar": "▶ Resume",
    "Nombre": "Name",
    "Abrir": "Open",
    "Cortar            Ctrl+X": "Cut               Ctrl+X",
    "Copiar            Ctrl+C": "Copy              Ctrl+C",
    "Pegar              Ctrl+V": "Paste             Ctrl+V",
    "Renombrar        F2": "Rename           F2",
    "Eliminar          Supr": "Delete            Del",
    "Nueva carpeta": "New folder",
    "Actualizar        F5": "Refresh           F5",
    "NUEVA CARPETA": "NEW FOLDER",
    # Dialogos (titulos)
    "Aviso": "Notice",
    "Error": "Error",
    "Error USB": "USB Error",
    "Error de audio": "Audio error",
    "Audio no disponible": "Audio not available",
    "Formato no compatible": "Unsupported format",
    "Formato no soportado": "Unsupported format",
    "Error al reproducir desde Akai": "Error playing from Akai",
    "Error de transferencia": "Transfer error",
    "Error al traer al PC": "Error getting file to PC",
    "Error al pegar": "Paste error",
    "Confirmar borrado": "Confirm delete",
    "Eliminar de la RAM": "Delete from RAM",
    "Nueva carpeta en Akai": "New folder on Akai",
    "Renombrar archivo": "Rename file",
    "Renombrar carpeta": "Rename folder",
    "Renombrar": "Rename",
    "Eliminar": "Delete",
    "Nueva carpeta ": "New folder ",
    "No permitido": "Not allowed",
    "Archivos existentes": "Existing files",
    "Error al eliminar": "Delete error",
    "Error al renombrar": "Rename error",
    "Error al escuchar": "Playback error",
    "Error al importar": "Import error",
    "Error al exportar": "Export error",
    "Importar al Akai": "Import to Akai",
    "Exportar al PC: elige carpeta": "Export to PC: choose a folder",
    "Audio y programas Akai": "Akai audio and programs",
    "Todos": "All",
    "Transferencia en curso": "Transfer in progress",
    "Preparando…": "Preparing…",
    "Pausando…": "Pausing…",
    "Deteniendo…": "Stopping…",
}

# Frases (se buscan dentro del texto; {0}, {1}... = partes variables)
_PHRASES = [
    ('Audio ({0}): {1}; se usa el reproductor de Windows.', 'Audio ({0}): {1}; using the Windows player.'),
    ('  Línea de reproducción: {0} actualizaciones/s (reloj de Windows: {1} ms)', '  Playhead: {0} updates/s (Windows timer: {1} ms)'),
    ('  Línea de reproducción: {0} actualizaciones/s', '  Playhead: {0} updates/s'),
    ('Selección {0}–{1} s ({2} s)', 'Selection {0}–{1} s ({2} s)'),
    ("{0}: unidad sin disco (nada que mostrar).", "{0}: drive with no disk (nothing to show)."),
    ("{0}: (sin disco)", "{0}: (no disk)"),
    ("'{0}' se queda en la memoria del Akai: escúchalo en la pestaña SAMPLER.", "'{0}' stays in the Akai memory: listen to it in the SAMPLER tab."),
    ("Escucha de '{0}' cancelada.", "Preview of '{0}' cancelled."),
    # --- Conexion / log general ---
    ("Listo. Asegurate de tener cerrado S56K Editor o ak.Sys antes de pulsar Conectar.",
     "Ready. Make sure S56K Editor or ak.Sys is closed before pressing Connect."),
    ("Puerto USB del Akai S5000 liberado.", "Akai S5000 USB port released."),
    ("Handshake ak.Sys completado (03 14 / 04 03 / 00 01 00).", "ak.Sys handshake completed (03 14 / 04 03 / 00 01 00)."),
    ("Error al conectar: {0}", "Connection error: {0}"),
    ("Discos detectados en el sampler: {0}", "Disks detected on the sampler: {0}"),
    ("Error listando discos (10 05): {0}", "Error listing disks (10 05): {0}"),
    ("Error seleccionando disco {0}: {1}", "Error selecting disk {0}: {1}"),
    ("No se detecta Akai S5000/S6000 en USB (VID:09E8 PID:005E). Cierra S56K Editor o ak.Sys.",
     "No Akai S5000/S6000 found on USB (VID:09E8 PID:005E). Close S56K Editor or ak.Sys."),
    ("USB no conectado.", "USB not connected."),
    # --- Rutas / listados ---
    ("Ruta activa: RAM (Memoria Interna)  —  {0} samples, {1} programs",
     "Active path: RAM (Internal Memory)  —  {0} samples, {1} programs"),
    ("Ruta activa: {0}", "Active path: {0}"),
    ("RAM actualizada: {0} samples, {1} programs.", "RAM refreshed: {0} samples, {1} programs."),
    ("Error leyendo RAM: {0}", "Error reading RAM: {0}"),
    ("{0}: {1} carpetas, {2} archivos.", "{0}: {1} folders, {2} files."),
    ("Error leyendo directorio en {0}: {1}", "Error reading directory on {0}: {1}"),
    ("Error abriendo carpeta '{0}': {1}", "Error opening folder '{0}': {1}"),
    ("Ya estas en la raiz o error subiendo: {0}", "Already at root, or error going up: {0}"),
    ("Error volviendo a raiz: {0}", "Error returning to root: {0}"),
    ("Error leyendo carpeta PC: {0}", "Error reading PC folder: {0}"),
    # --- Reproduccion ---
    ("▶ Reproduciendo: {0}", "▶ Playing: {0}"),
    ("Error reproduciendo '{0}': {1}", "Error playing '{0}': {1}"),
    ("No se pudo reproducir '{0}':", "Could not play '{0}':"),
    ("'{0}' no es un WAV valido (cabecera: {1})", "'{0}' is not a valid WAV (header: {1})"),
    ("El reproductor integrado requiere Windows (modulo winsound).", "The built-in player requires Windows (winsound module)."),
    ("Selecciona un archivo .WAV en el panel del PC.", "Select a .WAV file in the PC panel."),
    ("Solo se pueden reproducir archivos .WAV.", "Only .WAV files can be played."),
    ("Selecciona un sample o archivo .WAV en el panel de AKAI.", "Select a sample or .WAV file in the AKAI panel."),
    ("Selecciona un sample en RAM o un archivo .WAV del disco Akai.", "Select a RAM sample or a .WAV file on the Akai disk."),
    ("El archivo seleccionado en Akai no es un .WAV.", "The selected Akai file is not a .WAV."),
    ("Descargando preescucha de '{0}' desde Akai...", "Downloading preview of '{0}' from Akai..."),
    ("Descargando {0} de '{1}' desde Akai...", "Downloading {0} of '{1}' from Akai..."),
    ("'{0}' desde cache ({1} bytes)", "'{0}' from cache ({1} bytes)"),
    ("Descargado en {0} s ({1} KB/s)", "Downloaded in {0} s ({1} KB/s)"),
    ("Descargado en {0} s", "Downloaded in {0} s"),
    ("Error en preescucha de '{0}': {1}", "Preview error for '{0}': {1}"),
    ("No se pudo preescuchar '{0}':", "Could not preview '{0}':"),
    ("Volcado crudo de la ultima respuesta USB: {0}", "Raw dump of the last USB response: {0}"),
    ("No se pudo escribir el temporal de preescucha: {0}", "Could not write the preview temp file: {0}"),
    ("Descargando {0} para escuchar…", "Downloading {0} to listen…"),
    ("Nota: estas dentro de una imagen .iso montada en el SCSI2SD. Si el fallo persiste, carga el sample con LOAD desde el frontal del S5000, elige 'RAM (Memoria Interna)' en el desplegable y prueba Play desde ahi.",
     "Note: you are inside an .iso image mounted on the SCSI2SD. If the problem persists, load the sample with LOAD on the S5000 front panel, choose 'RAM (Internal Memory)' in the drop-down and try Play from there."),
    ("Nota: Estas dentro de una imagen virtual (.iso) montada en el SCSI2SD. El firmware del S5000 suele bloquear la descarga directa desde archivos .iso virtuales por USB.",
     "Note: you are inside a virtual image (.iso) mounted on the SCSI2SD. The S5000 firmware often blocks direct USB downloads from virtual .iso files."),
    ("Solucion directa: pulsa LOAD en el frontal del Akai S5000 para cargar el sample/programa en RAM, elige 'RAM (Memoria Interna)' en el desplegable superior y pulsa 'Traer al PC'.",
     "Workaround: press LOAD on the Akai S5000 front panel to load the sample/program into RAM, choose 'RAM (Internal Memory)' in the top drop-down and press 'Get to PC'."),
    # --- Limpieza WAV (panel PC) ---
    ("Selecciona primero un archivo .WAV en el panel izquierdo.", "First select a .WAV file in the left panel."),
    ("El elemento seleccionado no es un archivo .WAV.", "The selected item is not a .WAV file."),
    ("WAV limpio guardado en: {0}", "Clean WAV saved to: {0}"),
    ("No hay archivos .WAV directamente en la carpeta actual.", "There are no .WAV files directly in the current folder."),
    ("Limpiados {0} archivos WAV en {1}", "Cleaned {0} WAV files into {1}"),
    # --- Ventana principal: RAM / disco ---
    ("Conecta primero el Akai S5000 por USB.", "Connect the Akai S5000 via USB first."),
    ("Selecciona uno o varios samples o programs de la RAM.", "Select one or more samples or programs in RAM."),
    ("¿Eliminar {0} de la RAM del Akai?", "Delete {0} from the Akai RAM?"),
    ("Lo que no hayas guardado en disco se perdera. Los archivos del disco no se tocan.",
     "Anything not saved to disk will be lost. Files on disk are not touched."),
    ("Eliminado de RAM: {0}", "Deleted from RAM: {0}"),
    ("Error eliminando '{0}' de RAM: {1}", "Error deleting '{0}' from RAM: {1}"),
    ("RAM: {0}/{1} elemento(s) eliminados.", "RAM: {0}/{1} item(s) deleted."),
    ("Nombre de carpeta (max. 16 caracteres ASCII):", "Folder name (max. 16 ASCII characters):"),
    ("Carpeta creada en Akai: {0}", "Folder created on Akai: {0}"),
    ("Error creando carpeta: {0}", "Error creating folder: {0}"),
    ("Selecciona un archivo para renombrar.", "Select a file to rename."),
    ("Nuevo nombre para '{0}' (sin extension, max 12 car.):", "New name for '{0}' (no extension, max 12 chars):"),
    ("Nuevo nombre para la carpeta '{0}':", "New name for the folder '{0}':"),
    ("Nuevo nombre para '{0}' (sin extension):", "New name for '{0}' (no extension):"),
    ("Renombrado '{0}' -> '{1}'", "Renamed '{0}' -> '{1}'"),
    ("Error renombrando: {0}", "Error renaming: {0}"),
    ("¿Eliminar {0} elemento(s) seleccionado(s) del Akai S5000?", "Delete {0} selected item(s) from the Akai S5000?"),
    ("Eliminado de disco: {0}", "Deleted from disk: {0}"),
    ("Error eliminando '{0}': {1}", "Error deleting '{0}': {1}"),
    ("Selecciona uno o varios archivos .WAV o .AKP en el panel izquierdo.", "Select one or more .WAV or .AKP files in the left panel."),
    ("Selecciona archivos .WAV o .AKP.", "Select .WAV or .AKP files."),
    ("Espera: hay una operacion en curso.", "Please wait: an operation is in progress."),
    ("Espera: hay una transferencia en curso.", "Please wait: a transfer is in progress."),
    ("Espera: hay una transferencia en curso…", "Please wait: a transfer is in progress…"),
    ("Enviando '{0}' ({1} bytes) a RAM...", "Sending '{0}' ({1} bytes) to RAM..."),
    ("Transferido a RAM con exito: {0}", "Transferred to RAM successfully: {0}"),
    ("Fallo enviando '{0}' a RAM: {1}", "Failed sending '{0}' to RAM: {1}"),
    ("Selecciona uno de tus discos (AKAI HD1-HD4) en el desplegable superior.", "Select one of your disks (AKAI HD1-HD4) in the top drop-down."),
    ("Escribiendo '{0}' ({1} bytes) directamente en el disco activo...", "Writing '{0}' ({1} bytes) directly to the active disk..."),
    ("El Akai acepto la orden de guardar pero '{0}' no aparece en la carpeta del disco.", "The Akai accepted the save command but '{0}' does not appear in the disk folder."),
    ("Guardado y verificado en disco: {0}", "Saved and verified on disk: {0}"),
    ("Error subiendo/guardando '{0}': {1}", "Error uploading/saving '{0}': {1}"),
    ("Selecciona uno o varios archivos en el panel derecho del Akai.", "Select one or more files in the right (Akai) panel."),
    ("Extrayendo '{0}' hacia PC...", "Getting '{0}' to PC..."),
    ("Guardado en PC ({0} bytes): {1}", "Saved to PC ({0} bytes): {1}"),
    ("Error trayendo '{0}': {1}", "Error getting '{0}': {1}"),
    ("Fallo con '{0}':", "Failed with '{0}':"),
    ("Selecciona archivos dentro de un disco del Akai (AKAI HD1-HD4).", "Select files inside an Akai disk (AKAI HD1-HD4)."),
    ("Selecciona uno o varios archivos en el disco del Akai.", "Select one or more files on the Akai disk."),
    ("📥 Pegar aquí ({0} - Mover)", "📥 Paste here ({0} - Move)"),
    ("📥 Pegar aquí ({0} - Copiar)", "📥 Paste here ({0} - Copy)"),
    ("Mover en cola: {0} archivo(s) desde {1}", "Move queued: {0} file(s) from {1}"),
    ("Copiar en cola: {0} archivo(s) desde {1}", "Copy queued: {0} file(s) from {1}"),
    ("Omitido '{0}': origen y destino son la misma carpeta.", "Skipped '{0}': source and destination are the same folder."),
    ("Moviendo '{0}' -> {1}...", "Moving '{0}' -> {1}..."),
    ("Copiando '{0}' -> {1}...", "Copying '{0}' -> {1}..."),
    ("No se pudo verificar '{0}' en el destino.", "Could not verify '{0}' at the destination."),
    ("El original NO se ha borrado.", "The original has NOT been deleted."),
    ("Completado: {0}", "Done: {0}"),
    ("Error con '{0}': {1}", "Error with '{0}': {1}"),
    ("Fallo procesando '{0}':", "Failed processing '{0}':"),
    # --- Pausa / detener / progreso ---
    ("▶ Reanudando…", "▶ Resuming…"),
    ("⏸ Pausa solicitada: se detendra al terminar el archivo en curso.", "⏸ Pause requested: it will pause after the current file."),
    ("⏹ Deteniendo: se parara al terminar el archivo en curso…", "⏹ Stopping: it will stop after the current file…"),
    ("⏹ Operacion detenida por el usuario.", "⏹ Operation stopped by the user."),
    ("⏹ Borrado detenido por el usuario.", "⏹ Delete stopped by the user."),
    ("⏹ Importacion detenida por el usuario.", "⏹ Import stopped by the user."),
    ("⏹ Exportacion detenida por el usuario.", "⏹ Export stopped by the user."),
    ("Deteniendo (termina el archivo actual)…", "Stopping (finishing the current file)…"),
    ("Pausando al terminar el archivo actual…", "Pausing after the current file…"),
    ("⏸ EN PAUSA", "⏸ PAUSED"),
    ("⏸ En pausa", "⏸ Paused"),
    ("Total {0}%  ·  archivo {1} de {2}", "Total {0}%  ·  file {1} of {2}"),
    ("quedan ~{0}", "~{0} left"),
    # --- Explorador ---
    ("Varios: Ctrl+clic, Mayus+clic o arrastra desde zona vacia / columna Tipo",
     "Multiple: Ctrl+click, Shift+click or drag from an empty area / Type column"),
    ("Portapapeles: {0} elemento(s) para mover", "Clipboard: {0} item(s) to move"),
    ("Portapapeles: {0} elemento(s) para copiar", "Clipboard: {0} item(s) to copy"),
    ("{0} elemento(s), {1} seleccionado(s)", "{0} item(s), {1} selected"),
    ("{0} seleccionado(s)", "{0} selected"),
    ("{0} elemento(s) eliminados.", "{0} item(s) deleted."),
    ("{0} elemento(s)", "{0} item(s)"),
    ("Error leyendo carpetas: {0}", "Error reading folders: {0}"),
    ("Error abriendo {0}: {1}", "Error opening {0}: {1}"),
    ("El portapapeles esta vacio.", "The clipboard is empty."),
    ("No se puede mover la carpeta '{0}' dentro de si misma.", "Cannot move the folder '{0}' into itself."),
    ("No se puede copiar la carpeta '{0}' dentro de si misma.", "Cannot copy the folder '{0}' into itself."),
    ("Origen y destino son la misma carpeta: nada que hacer.", "Source and destination are the same folder: nothing to do."),
    ("No se pudo leer el destino:", "Could not read the destination:"),
    ("{0} archivo(s) ya existen en el destino:", "{0} file(s) already exist at the destination:"),
    ("¿Reemplazarlos?", "Replace them?"),
    ("(Si = reemplazar, No = omitirlos, Cancelar = no hacer nada)", "(Yes = replace, No = skip them, Cancel = do nothing)"),
    ("{0} archivo(s) ya existen aqui. ¿Reemplazarlos?", "{0} file(s) already exist here. Replace them?"),
    ("Moviendo {0} elemento(s) a {1}...", "Moving {0} item(s) to {1}..."),
    ("Copiando {0} elemento(s) a {1}...", "Copying {0} item(s) to {1}..."),
    ("Omitido '{0}': en este disco solo se pueden copiar .WAV y .AKP.", "Skipped '{0}': only .WAV and .AKP can be copied on this disk."),
    ("Moviendo {0}  →  {1}", "Moving {0}  →  {1}"),
    ("Copiando {0}  →  {1}", "Copying {0}  →  {1}"),
    ("'{0}' no aparece en el destino tras copiarlo.", "'{0}' does not appear at the destination after copying."),
    ("Calculando el numero de archivos…", "Counting files…"),
    ("Borrando carpeta original {0}", "Deleting original folder {0}"),
    ("Borrando original {0}", "Deleting original {0}"),
    ("'{0}': no se borra el original (hubo archivos omitidos).", "'{0}': the original is not deleted (some files were skipped)."),
    ("⏹ Detenido por el usuario. {0} archivo(s) ya estan en el destino. Lo que no se llego a mover sigue en el origen (una carpeta a medio mover se conserva completa en el origen)",
     "⏹ Stopped by the user. {0} file(s) are already at the destination. What was not moved yet is still at the source (a half-moved folder is kept complete at the source)"),
    ("⏹ Detenido por el usuario. ", "⏹ Stopped by the user. "),
    ("Movidos {0} archivo(s)", "Moved {0} file(s)"),
    ("Copiados {0} archivo(s)", "Copied {0} file(s)"),
    (", {0} omitido(s)", ", {0} skipped"),
    ("Error moviendo: {0}", "Error moving: {0}"),
    ("Error copiando: {0}", "Error copying: {0}"),
    ("Moviendo se interrumpio:", "Moving was interrupted:"),
    ("Copiando se interrumpio:", "Copying was interrupted:"),
    ("Los originales que no se llegaron a copiar no se han borrado.", "Originals that were not copied have not been deleted."),
    ("¿Eliminar {0} elemento(s) del disco del Akai?", "Delete {0} item(s) from the Akai disk?"),
    ("Las carpetas se borraran CON TODO SU CONTENIDO.", "Folders will be deleted WITH ALL THEIR CONTENTS."),
    ("Esta accion no se puede deshacer.", "This action cannot be undone."),
    ("Eliminando {0}", "Deleting {0}"),
    ("Eliminado: {0}", "Deleted: {0}"),
    ("Nombre de la carpeta (max. 16 caracteres):", "Folder name (max. 16 characters):"),
    ("Carpeta creada: {0}", "Folder created: {0}"),
    ("Importando {0}", "Importing {0}"),
    ("'{0}' no aparece en el disco tras importarlo.", "'{0}' does not appear on the disk after importing."),
    ("Importados {0} archivo(s) en {1}", "Imported {0} file(s) into {1}"),
    ("Importados {0} archivo(s).", "Imported {0} file(s)."),
    ("Exportando {0}", "Exporting {0}"),
    ("Exportados {0} archivo(s) a {1}", "Exported {0} file(s) to {1}"),
    ("Pegar dentro de '{0}'", "Paste into '{0}'"),
    ("Suelta sobre una carpeta (Ctrl = copiar)", "Drop on a folder (Ctrl = copy)"),
    ("Copiar aqui", "Copy here"),
    ("Mover aqui", "Move here"),
    ("Hay una transferencia en curso. Se completara en segundo plano.", "A transfer is in progress. It will finish in the background."),
    ("¿Cerrar el explorador igualmente?", "Close the explorer anyway?"),
    # --- Errores USB / formato (aparecen en dialogos y log) ---
    ("El Akai dejo de pedir bloques durante la transferencia.", "The Akai stopped requesting blocks during the transfer."),
    ("El Akai rechazo el archivo (formato o nombre no valido).", "The Akai rejected the file (invalid format or name)."),
    ("Respuesta inesperada del Akai: {0}", "Unexpected response from the Akai: {0}"),
    ("El Akai dejo de responder tras {0} bytes.", "The Akai stopped responding after {0} bytes."),
    ("El Akai indica archivo invalido o no encontrado.", "The Akai reports an invalid or missing file."),
    ("Respuesta USB inesperada: {0}", "Unexpected USB response: {0}"),
    ("Transferencia interrumpida en {0} bytes.", "Transfer interrupted at {0} bytes."),
    ("Sin respuesta del Akai para {0}", "No response from the Akai for {0}"),
    ("Error del sampler 0x{0} ({1}) en comando {2}", "Sampler error 0x{0} ({1}) on command {2}"),
    ("Error del sampler 0x{0} en comando {1}", "Sampler error 0x{0} on command {1}"),
    ("checksum invalido", "invalid checksum"), ("parametro fuera de rango", "parameter out of range"),
    ("codigo no documentado", "undocumented code"), ("orden no soportada", "command not supported"),
    ("elemento no encontrado", "item not found"), ("disco: ", "disk: "),
    ("error al guardar", "error during save"), ("protegido contra escritura", "write-protected"),
    ("espacio insuficiente", "insufficient space"), ("disco no preparado", "disk not ready"),
    ("El Akai acepto la carga pero el archivo no aparecio en RAM.", "The Akai accepted the load but the file did not appear in RAM."),
    ("Archivo incompleto: la cabecera RIFF indica {0} bytes y solo llegaron {1}.", "Incomplete file: the RIFF header says {0} bytes but only {1} arrived."),
    ("Archivo incompleto: el chunk '{0}' necesita {1} bytes y solo quedan {2}.", "Incomplete file: chunk '{0}' needs {1} bytes but only {2} remain."),
    ("El WAV recibido no contiene chunk 'data' (sin audio).", "The received WAV has no 'data' chunk (no audio)."),
    ("El Akai devolvio {0} bytes sin cabecera RIFF/WAVE.", "The Akai returned {0} bytes without a RIFF/WAVE header."),
    ("Descarga directa de disco no disponible ({0}); se usara la RAM en esta sesion.", "Direct disk download not available ({0}); RAM will be used this session."),
    ("Descarga directa de disco fallo: {0}", "Direct disk download failed: {0}"),
    ("Descarga directa de disco: OK, {0} bytes", "Direct disk download: OK, {0} bytes"),
    ("Descarga RAM handle {0}: OK, {1} bytes", "RAM download handle {0}: OK, {1} bytes"),
    ("'{0}' ya estaba en RAM", "'{0}' was already in RAM"),
    ("'{0}' -> handle en RAM {1}", "'{0}' -> RAM handle {1}"),
    ("  ⚠ '{0}' está VACÍO en la RAM del sampler (0 muestras): no hay audio que reproducir. Suele pasar al enviar un WAV que no es de 16 bits; bórralo de la RAM y vuelve a enviarlo.", "  ⚠ '{0}' is EMPTY in the sampler RAM (0 samples): there is no audio to play. This usually happens when sending a WAV that is not 16-bit; delete it from RAM and send it again."),
    ("Cargando en RAM (10 2A)...", "Loading into RAM (10 2A)..."),
    ("Cargando en RAM (10 2A)... (un sample muy grande puede tardar más de un minuto)", "Loading into RAM (10 2A)... (a very large sample can take over a minute)"),
    ("'{0}' es un sample grande (≈ {1} MB): el Akai ha tardado {2} en cargarlo en su memoria.", "'{0}' is a large sample (≈ {1} MB): the Akai took {2} to load it into its memory."),
    ("Transferirlo al PC para escucharlo llevará unos {0} (el USB de la tarjeta va a unos 300 KB/s).", "Transferring it to the PC to listen will take about {0} (the card's USB runs at about 300 KB/s)."),
    ("'{0}' se queda en la memoria del Akai: escúchalo en el sampler (teclado MIDI o Enter/Play en la pestaña SAMPLER).", "'{0}' stays in the Akai memory: listen to it on the sampler (MIDI keyboard or Enter/Play in the SAMPLER tab)."),
    ("Preescucha de '{0}' cancelada.", "Preview of '{0}' cancelled."),
    ("Esperando a que el Akai termine la orden anterior (hasta {0} s)…", "Waiting for the Akai to finish the previous command (up to {0} s)…"),
    ("Archivo grande ({0} MB): el Akai tardará en cargarlo (hasta {1} s)…", "Large file ({0} MB): the Akai will take a while to load it (up to {1} s)…"),
    ("Aviso: no se pudo borrar '{0}' de RAM: {1}", "Warning: could not delete '{0}' from RAM: {1}"),
    ("No se pudo obtener handle por nombre ({0}); uso indice {1}", "Could not get handle by name ({0}); using index {1}"),
    ("Explorador Independiente PC <-> Akai S5000 (USB)", "Standalone Explorer PC <-> Akai S5000 (USB)"),
    ("Acceso directo creado: {0}", "Shortcut created: {0}"),
    ("No se puede leer este WAV (formato no compatible).", "This WAV cannot be read (unsupported format)."),
    ("  ·  Estereo  ·  ", "  ·  Stereo  ·  "),
    (" · Estereo · ", " · Stereo · "),
    ("{0} canales  ·  ", "{0} channels  ·  "),
    ("Nota raiz: {0}", "Root note: {0}"),
    ("Program con {0} keygroup(s)  ·  {1} sample(s) distintos", "Program with {0} keygroup(s)  ·  {1} distinct sample(s)"),
    ("todos los samples estan en la carpeta", "all samples are in the folder"),
    ("faltan {0} sample(s) en la carpeta", "{0} sample(s) missing from the folder"),
    ("Descargando '{0}' para inspeccionar…", "Downloading '{0}' to inspect…"),
    ("No se pudo leer '{0}':", "Could not read '{0}':"),
    ("Dependencias: ON (los programs viajan con sus samples)", "Dependencies: ON (programs travel with their samples)"),
    ("Dependencias de '{0}': {1} de {2} sample(s) encontrados", "Dependencies of '{0}': {1} of {2} sample(s) found"),
    ("Faltan en la carpeta del PC: {0}", "Missing in the PC folder: {0}"),
    ("Dependencias de '{0}': {1} sample(s) mas a traer", "Dependencies of '{0}': {1} more sample(s) to get"),
    ("Dependencias de '{0}': {1} sample(s) mas a exportar", "Dependencies of '{0}': {1} more sample(s) to export"),
    (" (no estan aqui: {0})", " (not here: {0})"),
    (" (no estan en la carpeta: {0})", " (not in the folder: {0})"),
    ("Dependencias: OFF", "Dependencies: OFF"),
    ("S56K Editor ya esta abierto.", "S56K Editor is already open."),
    ("Traza USB detenida.", "USB trace stopped."),
    ("Caja negra guardada: {0}", "Black box saved: {0}"),
    ("Esta funcion solo esta disponible en Windows.", "This feature is only available on Windows."),
    ("El Akai ya esta conectado y funcionando: no hace falta reparar.", "The Akai is already connected and working: no repair needed."),
    ("No se pudo consultar el estado USB: {0}", "Could not query the USB state: {0}"),
    ("Windows ya detecta bien el AKAI: no hace falta reparar.", "Windows already detects the AKAI correctly: no repair needed."),
    ("Windows ya detecta bien el AKAI S5000.", "Windows already detects the AKAI S5000 correctly."),
    ("¿Conectar ahora?", "Connect now?"),
    ("Windows no ve el sampler (ni con error).", "Windows does not see the sampler at all (not even with an error)."),
    ("Comprueba que esta encendido, que ha terminado de arrancar y que el cable USB esta conectado.",
     "Check that it is switched on, has finished booting and the USB cable is plugged in."),
    ("¿Buscar cambios de hardware igualmente?", "Scan for hardware changes anyway?"),
    ("Se quitara el 'Dispositivo USB desconocido (Error de establecimiento de direccion)' y se volvera a buscar hardware, como harias a mano en el Administrador de dispositivos.",
     "The 'Unknown USB Device (Device Set Address Failed)' will be removed and hardware rescanned, as you would do by hand in Device Manager."),
    ("Windows te pedira permiso de administrador. ¿Continuar?", "Windows will ask for administrator permission. Continue?"),
    ("Reparando detección USB (quitar dispositivo fallido + buscar cambios de hardware)…",
     "Repairing USB detection (remove failed device + scan for hardware changes)…"),
    ("Quitado: {0}", "Removed: {0}"),
    ("Cargando '{0}' en la memoria del Akai...", "Loading '{0}' into the Akai memory..."),
    ("  Cargado en la memoria del Akai en {0} s", "  Loaded into the Akai memory in {0} s"),
    ("  '{0}' cargado: +{1} sample(s), +{2} programa(s) en RAM", "  '{0}' loaded: +{1} sample(s), +{2} program(s) in RAM"),
    ("Error cargando '{0}': {1}", "Error loading '{0}': {1}"),
    ("No se pudo cargar '{0}' en la memoria del Akai:\n{1}", "Could not load '{0}' into the Akai memory:\n{1}"),
    ("Carga terminada: {0} sample(s) y {1} programa(s) nuevos en la memoria del Akai. Puedes tocarlos con el teclado MIDI o verlos en 🧠 Ver RAM.", "Load finished: {0} new sample(s) and {1} program(s) in the Akai memory. Play them with the MIDI keyboard or see them in 🧠 View RAM."),
    ("Pantalla remota: {0} bytes de imagen ({1}×{2} px)", "Remote screen: {0} image bytes ({1}×{2} px)"),
    ("Imagen de la pantalla guardada: {0}", "Screen image saved: {0}"),
    ("Programa: {0} referencia(s) de sample adaptadas al nombre de sus WAV (se guardan así para que el S5000 las encuentre)", "Program: {0} sample reference(s) matched to their WAV names (saved that way so the S5000 finds them)"),
    ("Revisados {0} AKP: ninguno tiene zonas a nivel −100.", "Checked {0} AKP files: none has zones at level −100."),
    ("{0} de {1} AKP tienen zonas a nivel −100 ({2} zonas). ¿Ponerlas a nivel 0?", "{0} of {1} AKP files have zones at level −100 ({2} zones). Set them to level 0?"),
    ("Se guarda una copia .AKP.bak de cada archivo original.", "A .AKP.bak copy of each original file is kept."),
    ("AKP reparados: {0} (zonas puestas a nivel 0)", "AKP files repaired: {0} (zones set to level 0)"),
    ("{0} zona(s) de este programa tienen el nivel al mínimo (−100): en el S5000 no se oyen. Es un fallo típico de los AKP convertidos con ConvertWithMoss.", "{0} zone(s) of this program are at minimum level (−100): they are inaudible on the S5000. It is a typical fault of AKPs converted with ConvertWithMoss."),
    ("¿Ponerlas a nivel 0 (normal)? Después pulsa Guardar.", "Set them to level 0 (normal)? Then press Save."),
    ("¿Eliminar {0} elemento(s) a la Papelera de reciclaje?", "Delete {0} item(s) to the Recycle Bin?"),
    ("¿Eliminar {0} elemento(s) definitivamente?", "Delete {0} item(s) permanently?"),
    ("Eliminados del PC: {0} elemento(s)", "Deleted from the PC: {0} item(s)"),
    ("Renombrado: {0} → {1}", "Renamed: {0} → {1}"),
    ("Ya existe: {0}", "Already exists: {0}"),
    ("🎹 Teclado MIDI: {0}", "🎹 MIDI keyboard: {0}"),
    ("🎹 MIDI: {0}", "🎹 MIDI: {0}"),
    ("No se encuentra el puerto MIDI '{0}'. ¿Está conectado el teclado?", "MIDI port '{0}' not found. Is the keyboard connected?"),
    ("No se pudo abrir el puerto MIDI '{0}' (error {1}).", "Could not open MIDI port '{0}' (error {1})."),
    ("No se pudo tocar la nota: {0}", "Could not play the note: {0}"),
    ("Multi — {0}", "Multi — {0}"),
    ("{0} / {1} parte(s)", "{0} / {1} part(s)"),
    ("No se pudo leer el AKM:", "Could not read the AKM:"),
    ("Multi guardado: {0} ({1} parte(s))", "Multi saved: {0} ({1} part(s))"),
    ("Programas del multi '{0}': {1} de {2} encontrados", "Programs of multi '{0}': {1} of {2} found"),
    ("Programa — {0}", "Program — {0}"),
    ("{0} keygroup(s)  ·  {1} sample(s) en uso", "{0} keygroup(s)  ·  {1} sample(s) in use"),
    ("  ·  ⚠ faltan: {0}", "  ·  ⚠ missing: {0}"),
    ("No se pudo leer el AKP:", "Could not read the AKP:"),
    ("Estos samples no están disponibles:", "These samples are not available:"),
    ("¿Guardar de todos modos?", "Save anyway?"),
    ("Ya existe {0}. ¿Reemplazarlo?", "{0} already exists. Replace it?"),
    ("Programa guardado: {0}", "Program saved: {0}"),
    ("Loop ajustado a cruces por cero: {0} → {1}", "Loop snapped to zero crossings: {0} → {1}"),
    ("Fundido cruzado del loop: {0} ms", "Loop crossfade: {0} ms"),
    ("  {0} Reintentando ({1}/{2})...", "  {0} Retrying ({1}/{2})..."),
    ("Editor de audio — {0}", "Audio editor — {0}"),
    ("Efecto aplicado: {0}", "Effect applied: {0}"),
    ("Error aplicando el efecto:", "Error applying the effect:"),
    ("¿Sobrescribir el archivo original?", "Overwrite the original file?"),
    ("No se pudo guardar:", "Could not save:"),
    ("Guardado: {0}", "Saved: {0}"),
    ("Imagen Akai — {0}", "Akai image — {0}"),
    ("Akai S1000 / S3000  ·  {0} partición(es)  ·  {1} volumen(es)  ·  {2} archivo(s)  ·  solo lectura", "Akai S1000 / S3000  ·  {0} partition(s)  ·  {1} volume(s)  ·  {2} file(s)  ·  read only"),
    ("{0} seleccionado(s)  /  {1} mostrado(s)  /  {2} en total", "{0} selected  /  {1} shown  /  {2} in total"),
    ("Abriendo imagen Akai: {0}", "Opening Akai image: {0}"),
    ("  {0} partición(es), {1} volumen(es), {2} archivo(s)", "  {0} partition(s), {1} volume(s), {2} file(s)"),
    ("  No se pudo abrir: {0}", "  Could not open: {0}"),
    ("No se pudo abrir la imagen:", "Could not open the image:"),
    ("No se pudo leer '{0}':", "Could not read '{0}':"),
    ("Extraído de la imagen: {0}", "Extracted from image: {0}"),
    ("  '{0}': faltan {1} sample(s) en la imagen: {2}", "  '{0}': {1} sample(s) missing in the image: {2}"),
    ("Exportados {0} elemento(s) a:", "Exported {0} item(s) to:"),
    ("✂ CHOP  ·  {0}", "✂ CHOP  ·  {0}"),
    ("💾 Guardar {0} trozo(s)", "💾 Save {0} slice(s)"),
    ("({0} archivo(s))", "({0} file(s))"),
    ("Selecciona un archivo .WAV en el panel del PC.", "Select a .WAV file in the PC panel."),
    ("La carpeta ya existe y contiene {0} WAV:", "The folder already exists and contains {0} WAV file(s):"),
    ("¿Reemplazar su contenido?", "Replace its contents?"),
    ("CHOP: {0} trozo(s) de '{1}' guardados en {2}", "CHOP: {0} slice(s) of '{1}' saved to {2}"),
    ("Guardados {0} archivo(s) en:", "Saved {0} file(s) to:"),
    ("¿Mostrar esa carpeta en el panel del PC?", "Show that folder in the PC panel?"),
    ("Formato de {0} bits no compatible", "{0}-bit format not supported"),
    ("Realizado por {0}", "Made by {0}"),
    ("Protocolo USB basado en la documentacion de los proyectos libres aksy y s5000-tools.",
     "USB protocol based on the documentation of the open-source projects aksy and s5000-tools."),
    ("AKAI, S5000 y S6000 son marcas de sus respectivos propietarios.", "AKAI, S5000 and S6000 are trademarks of their respective owners."),
    ("No se encuentra el manual:", "The manual cannot be found:"),
    ("Copia 'Manual_S5000_Manager.html' en la carpeta del programa.", "Copy 'Manual_S5000_Manager_EN.html' into the program folder."),
    ("Carpeta de inicio del PC fijada: {0}", "PC start folder set: {0}"),
    ("Abrir siempre el programa en esta carpeta (pulsa otra vez para quitarlo)",
     "Always open the program in this folder (click again to remove)"),
    ("Carpeta de inicio del PC: vuelve a ser la carpeta personal.", "PC start folder: back to your home folder."),
    ("Con error: {0}", "With error: {0}"),
    ("No se encontro ningun dispositivo USB fallido que quitar.", "No failed USB device was found to remove."),
    ("USB: ningun dispositivo USB con error ni ningun AKAI presente", "USB: no USB device with errors and no AKAI present"),
    ("Windows detecta ahora el AKAI S5000 correctamente.", "Windows now detects the AKAI S5000 correctly."),
    ("Windows sigue sin detectar el AKAI correctamente.", "Windows still does not detect the AKAI correctly."),
    ("Prueba a desenchufar y volver a enchufar el cable USB con el sampler ya arrancado, usar un puerto trasero de la placa o un hub USB 2.0 con alimentacion, y repite.",
     "Try unplugging and replugging the USB cable once the sampler has booted, use a rear motherboard port or a powered USB 2.0 hub, and retry."),
    ("Reparacion USB no realizada: {0}", "USB repair not performed: {0}"),
    ("Reparacion cancelada o sin permisos de administrador.", "Repair cancelled or no administrator permission."),
    ("Si Windows muestra un 'Dispositivo USB desconocido', se puede reparar automaticamente.",
     "If Windows shows an 'Unknown USB Device', it can be repaired automatically."),
    ("¿Intentar reparar la detección USB?", "Try to repair USB detection?"),
    ("Traza guardada: {0} ({1} KB)", "Trace saved: {0} ({1} KB)"),
    ("Traza guardada en:", "Trace saved to:"),
    ("¿Abrir la carpeta de trazas?", "Open the traces folder?"),
    ("No se pudo crear la traza:", "Could not create the trace:"),
    ("Grabando traza USB en: {0}", "Recording USB trace to: {0}"),
    ("Reproduce ahora el problema y despues pulsa el boton otra vez para parar.",
     "Now reproduce the problem, then click the button again to stop."),
    ("No se pudo abrir S56K Editor:", "Could not open S56K Editor:"),
    ("S56K Editor abierto: USB cedido. Al cerrarlo, se reconectara solo.", "S56K Editor opened: USB released. It will reconnect automatically when you close it."),
    ("S56K Editor cerrado.", "S56K Editor closed."),
    ("Reconectando con el Akai…", "Reconnecting to the Akai…"),
    ("S56K Editor esta abierto y usa el USB del Akai.", "S56K Editor is open and using the Akai USB."),
    ("Cierralo antes de conectar. ¿Intentar conectar igualmente?", "Close it before connecting. Try to connect anyway?"),
    ("Acceso directo creado en el Escritorio.", "Shortcut created on the Desktop."),
    ("Abre la aplicacion sin la ventana de Python y con su icono.", "It opens the app without the Python window and with its icon."),
    ("No se pudo crear el acceso directo: {0}", "Could not create the shortcut: {0}"),
    ("No se pudo crear el acceso directo:", "Could not create the shortcut:"),
]



# Traducciones al frances (mismas claves en español que _EXACT / _PHRASES)
_EXACT_FR = {
    'Tecla': 'Touche',
    '🔊 Salida de audio del PC': '🔊 Sortie audio du PC',
    'Para elegir la tarjeta de sonido y usar ASIO hace falta el módulo «sounddevice».\nAhora se usa el reproductor sencillo de Windows (más latencia).': "Pour choisir la carte son et utiliser ASIO, le module « sounddevice » est nécessaire.\nLe lecteur simple de Windows est utilisé pour l'instant (plus de latence).",
    '⬇ Instalar soporte de audio': '⬇ Installer le support audio',
    'Sistema (driver):': 'Système (pilote) :',
    'Dispositivo:': 'Périphérique :',
    'Búfer (muestras):': 'Tampon (échantillons) :',
    'ASIO da la menor latencia (elige el driver de tu tarjeta, p. ej. «Focusrite USB ASIO»).\nCon ASIO otros programas no pueden usar la tarjeta a la vez: si la usa Reason o un DAW, elige WASAPI.\nBúfer más pequeño = menos retardo; si se oyen chasquidos, súbelo.': "ASIO donne la latence la plus faible (choisissez le pilote de votre carte, p. ex. « Focusrite USB ASIO »).\nAvec ASIO, les autres programmes ne peuvent pas utiliser la carte en même temps : si Reason ou une STAN l'utilise, choisissez WASAPI.\nTampon plus petit = moins de retard ; si vous entendez des clics, augmentez-le.",
    '▶ Probar': '▶ Tester',
    'Configuración de audio': 'Réglages audio',
    'Windows (sencillo)': 'Windows (simple)',
    '(dispositivo predeterminado)': '(périphérique par défaut)',
    'Guardado.': 'Enregistré.',
    'Guardado. Pulsa «Probar» para oírlo.': "Enregistré. Appuyez sur « Tester » pour l'entendre.",
    'retardo de salida': 'retard de sortie',
    'Instalando sounddevice… (necesita Internet, tarda unos segundos)': 'Installation de sounddevice… (nécessite Internet, quelques secondes)',
    'Instalado. Cierra y vuelve a abrir S5000 Manager para elegir la tarjeta.': 'Installé. Fermez et rouvrez S5000 Manager pour choisir la carte.',
    'Elegir la tarjeta de sonido y el driver (ASIO, WASAPI…) para escuchar con menos retardo': 'Choisir la carte son et le pilote (ASIO, WASAPI…) pour écouter avec moins de retard',
    'Clic: reproducir desde ese punto  ·  Arrastrar: seleccionar un trozo': 'Clic : jouer à partir de ce point  ·  Glisser : sélectionner un passage',
    '▶ Una vez': '▶ Une fois',
    '🔁 En bucle': '🔁 En boucle',
    'Reproduce la selección una vez (Espacio)': 'Joue la sélection une fois (Espace)',
    'Repite la selección hasta pulsar Stop (Esc quita la selección)': "Répète la sélection jusqu'à Stop (Échap efface la sélection)",
    'Sin selección: el loop del sample se repite como en el sampler. Con una selección: la selección se repite en bucle hasta pulsar Stop.': "Sans sélection : le loop du sample se répète comme sur le sampler. Avec une sélection : la sélection tourne en boucle jusqu'à Stop.",
    '⚠ keygroups solapados en {0}': '⚠ keygroups superposés sur {0}',
    'Frases / loops: una nota por sample a su tono original (desde C3)': 'Phrases / boucles : une note par sample à sa hauteur d\'origine (à partir de C3)',
    '⊙ Tono original': '⊙ Hauteur d\'origine',
    'Quita «Seguir el teclado» en todas las zonas de este keygroup (o de todos, con Mayús): cada sample suena a su tono original en la tecla donde lo pongas.': 'Désactive le suivi du clavier dans toutes les zones de ce keygroup (ou de tous, avec Maj) : chaque sample joue à sa hauteur d\'origine sur la touche où vous le placez.',
    'Selecciona un keygroup (o pulsa con Mayús para todos).': 'Sélectionnez un keygroup (ou Maj+clic pour tous).',
    'Consejo: es mucho más rápido escucharlo en el propio sampler, con el teclado MIDI o con Enter/Play en la pestaña SAMPLER. Ya está cargado en su memoria.': "Astuce : il est bien plus rapide de l'écouter sur le sampler lui-même, avec le clavier MIDI ou Enter/Play dans l'onglet SAMPLER. Il est déjà chargé dans sa mémoire.",
    'Sample grande': 'Gros sample',
    '▶ Transferir y escuchar': '▶ Transférer et écouter',
    '🎹 Dejarlo en el sampler': '🎹 Le laisser sur le sampler',
    '● Desconectado (Cierra S56K Editor antes de conectar)': '● Déconnecté (fermez S56K Editor avant de connecter)',
    '● Desconectado': '● Déconnecté',
    '● Conectado: AKAI S5000': '● Connecté : AKAI S5000',
    'Conectar Akai S5000 (USB)': "Connecter l'Akai S5000 (USB)",
    'Desconectar USB': "Déconnecter l'USB",
    '🗂 Explorador Akai': '🗂 Explorateur Akai',
    ' ORDENADOR (PC Windows) ': ' ORDINATEUR (PC Windows) ',
    '↑ Subir': '↑ Monter',
    '📂 Elegir carpeta...': '📂 Choisir un dossier...',
    'Archivo / Carpeta': 'Fichier / Dossier',
    'Tipo': 'Type',
    'Tamaño': 'Taille',
    '▶ Play': '▶ Lecture',
    '⏹ Stop': '⏹ Stop',
    '🧹 Limpiar WAV': '🧹 Nettoyer WAV',
    '📁 Limpiar carpeta': '📁 Nettoyer le dossier',
    'PC → AKAI': 'PC → AKAI',
    'Enviar a RAM →': 'Envoyer en RAM →',
    'Enviar y Guardar →\nen Disco Activo': 'Envoyer et enregistrer →\nsur le disque actif',
    'AKAI → PC': 'AKAI → PC',
    '⬅ Traer al PC\n(Guardar en carpeta PC)': '⬅ Rapatrier sur le PC\n(Enregistrer dans le dossier PC)',
    'MOVER / COPIAR EN AKAI': "DÉPLACER / COPIER SUR L'AKAI",
    '✂ Mover seleccionados': '✂ Déplacer la sélection',
    '📋 Copiar seleccionados': '📋 Copier la sélection',
    '📥 Pegar aquí (0)': '📥 Coller ici (0)',
    ' AKAI S5000 (Discos SCSI2SD y RAM) ': ' AKAI S5000 (disques SCSI2SD et RAM) ',
    'Unidad:': 'Unité :',
    '↻ Refresh': '↻ Actualiser',
    '⌂ Raíz': '⌂ Racine',
    '🧠 Ver RAM': '🧠 Voir la RAM',
    '💾 Volver al disco': '💾 Retour au disque',
    'Ruta activa: Sin conectar': 'Chemin actif : non connecté',
    'Ruta activa: RAM (Memoria Interna)': 'Chemin actif : RAM (mémoire interne)',
    'Nombre en Akai (máx. 16 car.)': "Nom sur l'Akai (16 car. max.)",
    'Unidad': 'Unité',
    '📁 Nueva Carpeta': '📁 Nouveau dossier',
    '✎ Renombrar': '✎ Renommer',
    '🗑 Eliminar': '🗑 Supprimer',
    '🗑 Eliminar de RAM': '🗑 Supprimer de la RAM',
    'RAM (Memoria Interna)': 'RAM (mémoire interne)',
    'Idioma:': 'Langue :',
    '🌐 Idioma:': '🌐 Langue :',
    '🖥 Crear acceso directo en el Escritorio': '🖥 Créer un raccourci sur le Bureau',
    '🔗 Dependencias: ON': '🔗 Dépendances : OUI',
    '🔗 Dependencias: OFF': '🔗 Dépendances : NON',
    '🎛 Abrir S56K Editor': '🎛 Ouvrir S56K Editor',
    '🔍 Inspeccionar': '🔍 Inspecter',
    '📝 Grabar traza USB': '📝 Enregistrer une trace USB',
    '🔧 Reparar detección USB': '🔧 Réparer la détection USB',
    '❓ Ayuda': '❓ Aide',
    '▶ Escuchar trozo': '▶ Écouter le morceau',
    '✖ Incluir / excluir': '✖ Inclure / exclure',
    '⤵ Unir con el siguiente': '⤵ Fusionner avec le suivant',
    '↺ Volver a detectar': '↺ Détecter à nouveau',
    'Umbral de silencio (dB):': 'Seuil de silence (dB) :',
    'Pausa mínima (ms):': 'Écart minimal (ms) :',
    'Sonido mínimo (ms):': 'Son minimal (ms) :',
    'Margen antes (ms):': 'Marge avant (ms) :',
    'después (ms):': 'après (ms) :',
    'Inicio (s)': 'Début (s)',
    'Fin (s)': 'Fin (s)',
    'Duración (s)': 'Durée (s)',
    'Guardar': 'Enregistrer',
    'Nombre base:': 'Nom de base :',
    'previo': 'aperçu',
    '🖥 Sampler remoto': '🖥 Sampler à distance',
    'Ver la pantalla del S5000 y manejar su panel frontal desde el PC': "Voir l'écran du S5000 et utiliser sa face avant depuis le PC",
    'Sampler remoto — pantalla y panel del S5000': 'Sampler à distance — écran et panneau du S5000',
    'Conectando con la pantalla…': "Connexion à l'écran…",
    'Actualizar en directo': 'Mise à jour en direct',
    '📷 Guardar imagen': "📷 Enregistrer l'image",
    'Esperando la pantalla del sampler…': "En attente de l'écran du sampler…",
    'TEXTO': 'TEXTE',
    'Enviar nombre + Enter': 'Envoyer le nom + Entrée',
    'Abre en el sampler una ventana de nombre,\nescribe aquí y pulsa Enter.': 'Ouvrez une fenêtre de nom sur le sampler,\ntapez ici et appuyez sur Entrée.',
    'RUEDA DE DATOS': 'MOLETTE DE DONNÉES',
    'Rueda del ratón sobre la pantalla (Ctrl = rápido)': "Molette de la souris sur l'écran (Ctrl = rapide)",
    'CURSOR': 'CURSEUR',
    'TECLADO': 'PAVÉ',
    'Enter/Play: mantenlo pulsado para escuchar.\nTeclas del PC: flechas = cursor, Intro = Enter,\nEsc = Exit, RePág/AvPág = rueda.': 'Enter/Play : maintenez-la pour écouter.\nTouches du PC : flèches = curseur, Entrée = Enter,\nÉchap = Exit, PgPréc/PgSuiv = molette.',
    'El sampler no ha enviado la pantalla (reintentando…)': "Le sampler n'a pas envoyé l'écran (nouvel essai…)",
    'En directo': 'En direct',
    'Clic en un trozo: escucharlo  ·  Botón derecho: cortar en ese punto  ·  Teclado MIDI (teclas blancas): C3 = trozo 1, D3 = trozo 2, E3 = trozo 3…': "Clic sur un morceau : l'écouter  ·  Clic droit : couper à cet endroit  ·  Clavier MIDI (touches blanches) : C3 = morceau 1, D3 = morceau 2, E3 = morceau 3…",
    'ARCHIVOS': 'FICHIERS',
    'Sin conectar': 'Non connecté',
    'PANEL REMOTO DEL SAMPLER': 'PANNEAU À DISTANCE DU SAMPLER',
    'Conecta el Akai S5000 por USB (arriba a la derecha)\npara ver y manejar su pantalla en directo.': "Connectez l'Akai S5000 en USB (en haut à droite)\npour voir et utiliser son écran en direct.",
    'EN EL AKAI': "SUR L'AKAI",
    '▶ Cargar en memoria': '▶ Charger en mémoire',
    'Carga los WAV, AKP o AKM elegidos del disco del Akai en su memoria, igual que LOAD en el frontal. Un programa trae sus samples y un multi sus programas.': "Charge dans la mémoire de l'Akai les WAV, AKP ou AKM sélectionnés sur son disque, comme LOAD sur la face avant. Un programme apporte ses samples et un multi ses programmes.",
    '⬅ Traer al PC': '⬅ Rapatrier sur le PC',
    'Selecciona en el disco del Akai uno o varios WAV, AKP o AKM.\n(Lo que ya está en RAM no hace falta cargarlo.)': "Sélectionnez un ou plusieurs WAV, AKP ou AKM sur le disque de l'Akai.\n(Ce qui est déjà en RAM n'a pas besoin d'être chargé.)",
    'Error al cargar': 'Erreur de chargement',
    'Escribir con el teclado del PC': 'Écrire avec le clavier du PC',
    'Cuando el sampler pida un nombre, escribe directamente:\nletras y números van al sampler, Retroceso borra\ny Intro confirma. Esta caja sirve para pegar texto.': 'Quand le sampler demande un nom, tapez directement :\nlettres et chiffres vont au sampler, Retour arrière efface\net Entrée valide. Cette case sert à coller du texte.',
    'Clic para seleccionar  ·  Rueda para cambiar el valor': 'Clic pour sélectionner  ·  Molette pour changer la valeur',
    'Clic para elegir esta línea  ·  Rueda para cambiar el valor': 'Clic pour choisir cette ligne  ·  Molette pour changer la valeur',
    'Sonar también en el PC al tocar el teclado MIDI': 'Jouer aussi sur le PC avec le clavier MIDI',
    'Desmárcalo si tu teclado también está conectado al MIDI IN del S5000: así no oirás el sonido dos veces (el del PC y el del sampler). Las teclas se siguen iluminando.': "Décochez-la si votre clavier est aussi relié au MIDI IN du S5000, pour ne pas entendre le son en double (celui du PC et celui du sampler). Les touches s'allument quand même.",
    'Nivel de la zona (−100 … +100; 0 = normal). Con −100 la zona casi no se oye en el S5000.': 'Niveau de la zone (−100 … +100 ; 0 = normal). À −100 la zone est presque inaudible sur le S5000.',
    '🔧 Reparar AKP mudos (nivel −100)…': '🔧 Réparer les AKP muets (niveau −100)…',
    'Reparar AKP': 'Réparer AKP',
    'Tecl.': 'Suivi',
    'Seguir el teclado: marcado = el tono cambia con la nota (instrumentos); sin marcar = suena siempre igual (loops, golpes, frases)': 'Suivi du clavier : coché = la hauteur suit la note (instruments) ; décoché = joue toujours pareil (boucles, coups, phrases)',
    'Modificado': 'Modifié',
    'Eliminar del PC los archivos o carpetas seleccionados (a la Papelera) · tecla Supr': 'Supprimer du PC les fichiers ou dossiers sélectionnés (vers la Corbeille) · touche Suppr',
    'Selecciona en el panel del PC los archivos o carpetas que quieres eliminar.': 'Sélectionnez dans le panneau du PC les fichiers ou dossiers à supprimer.',
    'a la Papelera de reciclaje': 'vers la Corbeille',
    'definitivamente': 'définitivement',
    'Nuevo nombre:': 'Nouveau nom :',
    'Abrir / Inspeccionar': 'Ouvrir / Inspecter',
    '🎹 Crear programa con ellos': '🎹 Créer un programme avec',
    '🎛 Crear multi con ellos': '🎛 Créer un multi avec',
    '🎛 Editar multi': '🎛 Modifier le multi',
    'Renombrar           F2': 'Renommer              F2',
    '🗑 Eliminar            Supr': '🗑 Supprimer              Suppr',
    '↻ Actualizar': '↻ Actualiser',
    '«Limpiar WAV» solo trabaja con archivos .WAV (crea copias sin metadatos extra en AKAI_READY). Para borrar archivos usa 🗑 o la tecla Supr.': '« Nettoyer WAV » ne fonctionne que sur les fichiers .WAV (il crée des copies sans métadonnées en trop dans AKAI_READY). Pour supprimer des fichiers, utilisez 🗑 ou la touche Suppr.',
    '🎹 MIDI': '🎹 MIDI',
    'Elegir el teclado MIDI de entrada': "Choisir le clavier MIDI d'entrée",
    'Configuración MIDI': 'Réglages MIDI',
    '🎹 Entrada MIDI (teclado)': '🎹 Entrée MIDI (clavier)',
    'La entrada MIDI solo está disponible en Windows.': "L'entrée MIDI n'est disponible que sous Windows.",
    'Puerto de entrada:': "Port d'entrée :",
    '(ninguno)': '(aucun)',
    'Al tocar se ilumina la tecla en el teclado de la ventana activa (programa, multi,\ninspector o editor) y suena el sample que corresponde a esa nota y velocidad.\nSi el puerto está en uso por otro programa (Reason, un DAW…), libéralo primero.': "Jouer allume la touche sur le clavier de la fenêtre active (programme, multi,\ninspecteur ou éditeur) et joue le sample de cette note et vélocité.\nSi le port est utilisé par un autre programme (Reason, un DAW…), libérez-le d'abord.",
    'Recibido': 'Reçu',
    'canal': 'canal',
    'Escuchando': "À l'écoute",
    'MIDI desactivado': 'MIDI désactivé',
    'Clic en una tecla (o toca tu teclado MIDI): escuchar lo que suena en esa nota': 'Cliquez une touche (ou jouez sur votre clavier MIDI) : écoutez ce qui sonne sur cette note',
    'Clic en una tecla (o toca tu teclado MIDI): suenan las partes de ese canal y esa zona del teclado': 'Cliquez une touche (ou jouez sur votre clavier MIDI) : les parties de ce canal et de cette plage de clavier sonnent',
    'ninguna parte en el canal': 'aucune partie sur le canal',
    'ninguna parte': 'aucune partie',
    'sin samples': 'aucun sample',
    '❓ Guía': '❓ Guide',
    '¿Primera vez? →': 'Première fois ? →',
    'Guía rápida — Programas': 'Guide rapide — Programmes',
    'Guía rápida — Multis': 'Guide rapide — Multis',
    'Guía para principiantes': 'Guide du débutant',
    '📖 Abrir el apéndice del manual': "📖 Ouvrir l'annexe du manuel",
    '🎛 Multi': '🎛 Multi',
    'Crear un multi AKM con los programas seleccionados, o editar el AKM seleccionado': "Créer un multi AKM avec les programmes sélectionnés, ou modifier l'AKM sélectionné",
    '🎛 Multi AKM': '🎛 Multi AKM',
    'PROGRAMAS (AKP)': 'PROGRAMMES (AKP)',
    '+ Parte': '+ Partie',
    '🎹 Abrir': '🎹 Ouvrir',
    'PARTES': 'PARTIES',
    '⚡ Reparto rápido ▾': '⚡ Réglage rapide ▾',
    'Capas: todas las partes en el canal A1': 'Couches : toutes les parties sur le canal A1',
    'Canales: A1, A2, A3… (una parte por canal)': 'Canaux : A1, A2, A3… (une partie par canal)',
    'Split: repartir el teclado entre las partes': 'Split : partager le clavier entre les parties',
    'Parte': 'Partie',
    'Canal MIDI': 'Canal MIDI',
    'Teclado': 'Clavier',
    'Nivel': 'Niveau',
    'PARTE': 'PARTIE',
    '🗑 Quitar parte': '🗑 Retirer la partie',
    'Los programas deben estar en la misma carpeta que el multi (con sus WAV). Al enviar al disco se suben todos juntos; en el sampler, carga el multi y cargará sus programas.': "Les programmes doivent être dans le même dossier que le multi (avec leurs WAV). L'envoi sur disque les transfère tous ensemble ; sur le sampler, chargez le multi et il charge ses programmes.",
    '💾 Guardar AKM': "💾 Enregistrer l'AKM",
    'Multi': 'Multi',
    'Selecciona uno o varios programas de la lista.': 'Sélectionnez un ou plusieurs programmes dans la liste.',
    'Escribe un nombre para el multi.': 'Donnez un nom au multi.',
    'El multi no tiene ninguna parte.': "Le multi n'a aucune partie.",
    'NUEVO MULTI': 'NOUVEAU MULTI',
    'Selecciona archivos .WAV, .AKP o .AKM.': 'Sélectionnez des fichiers .WAV, .AKP ou .AKM.',
    'Los multis (.AKM) solo se pueden guardar en disco: se envian a RAM sus programas y samples.': 'Les multis (.AKM) ne peuvent être enregistrés que sur disque : leurs programmes et samples sont envoyés en RAM.',
    '🎹 Programa': '🎹 Programme',
    'Crear un programa AKP con los WAV seleccionados, o editar el AKP seleccionado': "Créer un programme AKP avec les WAV sélectionnés, ou modifier l'AKP sélectionné",
    '🎹 Editar programa': '🎹 Modifier le programme',
    '🎹 Programa AKP': '🎹 Programme AKP',
    'Nombre:': 'Nom :',
    'Clic en una tecla: escuchar el sample que suena en esa nota': 'Cliquez une touche : écoutez le sample qui sonne sur cette note',
    'SAMPLES (WAV)': 'SAMPLES (WAV)',
    'Raíz': 'Racine',
    '+ Añadir WAV…': '+ Ajouter des WAV…',
    '+ Keygroup': '+ Keygroup',
    'KEYGROUPS': 'KEYGROUPS',
    '⚡ Mapeo automático ▾': '⚡ Mappage auto ▾',
    'Kit de batería: una nota por sample (desde C1)': 'Kit de batterie : une note par sample (à partir de C1)',
    'Cromático: cada sample en su nota raíz': 'Chromatique : chaque sample sur sa note racine',
    'Capas de velocidad: todos en todo el teclado': 'Couches de vélocité : sur tout le clavier',
    'Usar los samples seleccionados (o todos si no hay)': "Utilise les samples sélectionnés (ou tous s'il n'y en a aucun)",
    'Unir pares estéreo -L / -R': 'Réunir les paires stéréo -L / -R',
    'Notas': 'Notes',
    'Zona 1': 'Zone 1',
    'Zona 2': 'Zone 2',
    'Zona 3': 'Zone 3',
    'Zona 4': 'Zone 4',
    'KEYGROUP': 'KEYGROUP',
    'Nota baja': 'Note basse',
    'Nota alta': 'Note haute',
    'Sample': 'Sample',
    'Vel.↓': 'Vél.↓',
    'Vel.↑': 'Vél.↑',
    'Semit.': 'Demi-t.',
    'Cents': 'Cents',
    'Pan': 'Pan',
    '+ Nuevo': '+ Nouveau',
    '⧉ Duplicar': '⧉ Dupliquer',
    'Pan: −50 izquierda · +50 derecha. La nota raíz y el loop los toma el sampler de cada WAV (prepáralos en el Editor).': "Pan : −50 gauche · +50 droite. Le sampler prend la note racine et le loop de chaque WAV (préparez-les dans l'Éditeur).",
    'Guardar y enviar a disco →': 'Enregistrer et envoyer sur disque →',
    'Guardar y enviar a RAM →': 'Enregistrer et envoyer en RAM →',
    '💾 Guardar AKP': "💾 Enregistrer l'AKP",
    'Programa': 'Programme',
    'No hay WAV en la carpeta. Añádelos con + Añadir WAV…': 'Aucun WAV dans le dossier. Ajoutez-en avec + Ajouter des WAV…',
    '¿Sustituir los keygroups actuales por el mapeo automático?': 'Remplacer les keygroups actuels par le mappage automatique ?',
    'Selecciona uno o varios samples de la lista (Ctrl para varios).': 'Sélectionnez un ou plusieurs samples dans la liste (Ctrl pour plusieurs).',
    'Añadir WAV': 'Ajouter des WAV',
    'Escribe un nombre para el programa.': 'Donnez un nom au programme.',
    'El programa no tiene ningún keygroup con samples.': "Le programme n'a aucun keygroup avec des samples.",
    'Guardado ✓': 'Enregistré ✓',
    'NUEVO PROGRAMA': 'NOUVEAU PROGRAMME',
    'Selección → Loop': 'Sélection → Loop',
    'Quitar loop': 'Supprimer le loop',
    'Ajustar el loop a cruces por cero': 'Caler le loop sur les passages à zéro',
    'Fundido cruzado del loop…': 'Fondu du loop…',
    'Seleccionar el loop': 'Sélectionner le loop',
    'Recortar después del loop': 'Couper après le loop',
    '⟲ Sel.→Loop': '⟲ Sél.→Loop',
    'Convertir la selección en el loop del sample (Ctrl+L)': 'Transformer la sélection en loop du sample (Ctrl+L)',
    '🔁 Reproducir loop': '🔁 Jouer le loop',
    'Nota raíz:': 'Note racine :',
    'Fundido cruzado del loop': 'Fondu du loop',
    'Duración (ms)': 'Durée (ms)',
    'El loop quedaba fuera del recorte y se ha quitado.': 'Le loop était hors de la partie conservée et a été supprimé.',
    'La edición afectaba al loop y se ha quitado. Vuelve a marcarlo con Selección → Loop.': 'La modification touchait le loop, il a donc été supprimé. Marquez-le à nouveau avec Sélection → Loop.',
    'No hay loop: marca una selección y usa Selección → Loop.': 'Pas de loop : sélectionnez une zone et utilisez Sélection → Loop.',
    'Hace falta audio antes del inicio del loop para el fundido cruzado.': "Le fondu a besoin d'audio avant le début du loop.",
    '🔁 Reproducir con loop (como el sampler)': '🔁 Jouer avec le loop (comme le sampler)',
    'Estereo': 'Stéréo',
    '✎ Editar': '✎ Éditer',
    'Editor': 'Éditeur',
    'Archivo': 'Fichier',
    'Edición': 'Édition',
    'Efectos': 'Effets',
    'Guardar como…': 'Enregistrer sous…',
    'Abrir en CHOP': 'Ouvrir dans CHOP',
    'Deshacer': 'Annuler',
    'Rehacer': 'Rétablir',
    'Cortar': 'Couper',
    'Copiar': 'Copier',
    'Pegar': 'Coller',
    'Eliminar': 'Supprimer',
    'Recortar a la selección': 'Rogner à la sélection',
    'Seleccionar todo': 'Tout sélectionner',
    'Amplitud': 'Amplitude',
    'Retardo': 'Délai',
    'Filtros': 'Filtres',
    'Tiempo/Tono': 'Temps/Hauteur',
    'Especial': 'Spécial',
    'Amplificar…': 'Amplifier…',
    'Normalizar…': 'Normaliser…',
    'Fundido de entrada': "Fondu d'entrée",
    'Fundido de salida': 'Fondu de sortie',
    'Invertir polaridad': 'Inverser la polarité',
    'Silencio': 'Silence',
    'Eco…': 'Écho…',
    'Reverb…': 'Réverbération…',
    'Paso bajo…': 'Passe-bas…',
    'Paso alto…': 'Passe-haut…',
    'Quitar DC': 'Supprimer la composante continue',
    'Cambiar tono y velocidad…': 'Changer la hauteur et la vitesse…',
    'Invertir (al revés)': 'Inverser',
    'Distorsión…': 'Distorsion…',
    'Ganancia (dB)': 'Gain (dB)',
    'Nivel (%)': 'Niveau (%)',
    'Retardo (ms)': 'Délai (ms)',
    'Realimentación (%)': 'Réinjection (%)',
    'Mezcla (%)': 'Mélange (%)',
    'Tamaño (%)': 'Taille (%)',
    'Frecuencia (Hz)': 'Fréquence (Hz)',
    'Semitonos': 'Demi-tons',
    'Saturación': 'Saturation',
    '▶ Previsualizar': '▶ Pré-écoute',
    'Cancelar': 'Annuler',
    'Aplicar': 'Appliquer',
    'Procesando…': 'Traitement…',
    '✂ Cortar': '✂ Couper',
    '⧉ Copiar': '⧉ Copier',
    '📋 Pegar': '📋 Coller',
    '⇥ Recortar': '⇥ Rogner',
    '⤢ Sel.': '⤢ Sél.',
    '⤢ Todo': '⤢ Tout',
    '💾 Guardar': '💾 Enregistrer',
    'Guardar como': 'Enregistrer sous',
    'Reproducir la selección, o desde el cursor (Espacio)': 'Jouer la sélection, ou depuis le curseur (Espace)',
    'Parar (Espacio)': 'Stop (Espace)',
    'Deshacer (Ctrl+Z)': 'Annuler (Ctrl+Z)',
    'Rehacer (Ctrl+Y)': 'Rétablir (Ctrl+Y)',
    'Ctrl+V: en el cursor, o sustituye la selección': 'Ctrl+V : au curseur, ou remplace la sélection',
    'Supr': 'Suppr',
    'Dejar solo la selección (Ctrl+T)': 'Ne garder que la sélection (Ctrl+T)',
    'Acercar (+ / Ctrl+rueda)': 'Zoom avant (+ / Ctrl+molette)',
    'Alejar (−)': 'Zoom arrière (−)',
    'Ajustar a la selección': 'Ajuster à la sélection',
    'Ver todo': 'Tout afficher',
    'Selecciona primero una parte de la onda (arrastrando con el ratón).': "Sélectionnez d'abord une partie de la forme d'onde (glissez avec la souris).",
    'No se puede eliminar todo el audio.': "Impossible de supprimer tout l'audio.",
    'No hay audio copiado.': "Aucun audio n'a été copié.",
    'Hay cambios sin guardar. ¿Cerrar de todos modos?': 'Il y a des modifications non enregistrées. Fermer quand même ?',
    '💿 ISO Akai': '💿 ISO Akai',
    'Abrir una imagen de CD Akai S1000/S3000 (.iso / .img) y extraer o enviar sus programas y samples': 'Ouvrir une image CD Akai S1000/S3000 (.iso / .img) et en extraire ou envoyer les programmes et samples',
    'Abrir imagen de CD Akai S1000/S3000': 'Ouvrir une image CD Akai S1000/S3000',
    'Imagen Akai': 'Image Akai',
    'Volumen:': 'Volume :',
    'Mostrar:': 'Afficher :',
    'Todos los volúmenes': 'Tous les volumes',
    'Programas': 'Programmes',
    'Todo': 'Tout',
    'Volumen': 'Volume',
    '▶ Escuchar': '▶ Écouter',
    '⬇ Exportar al PC': '⬇ Exporter vers le PC',
    'Enviar y guardar en disco →': 'Envoyer et enregistrer sur disque →',
    'Cerrar': 'Fermer',
    'Carpeta de destino en el PC:': 'Dossier de destination sur le PC :',
    '📂 Cambiar…': '📂 Changer…',
    'Carpeta de destino': 'Dossier de destination',
    'Ctrl / Mayús para seleccionar varios. Los programas se envían con sus samples. La imagen original no se modifica.': "Ctrl / Maj pour en sélectionner plusieurs. Les programmes sont envoyés avec leurs samples. L'image d'origine n'est jamais modifiée.",
    'Selecciona uno o varios programas o samples.': 'Sélectionnez un ou plusieurs programmes ou samples.',
    'Este programa no tiene samples en la imagen.': "Ce programme n'a aucun sample dans l'image.",
    'No parece una imagen de disco Akai S1000/S3000.': 'Ceci ne ressemble pas à une image disque Akai S1000/S3000.',
    '🎨 Apariencia:': '🎨 Apparence :',
    'Clásica': 'Classique',
    'Clic en la forma de onda: reproducir desde ese punto': "Cliquez sur la forme d'onde : lecture à partir de ce point",
    'Fundidos anti-clic (3 ms)': 'Fondus anti-clic (3 ms)',
    'Clic en un trozo: escucharlo  ·  Botón derecho: cortar en ese punto': "Clic sur un morceau : l'écouter  ·  Clic droit : couper à cet endroit",
    'Ayuda': 'Aide',
    'Ayuda — Acerca de S5000 Manager': 'Aide — À propos de S5000 Manager',
    'Gestor de archivos PC <-> AKAI S5000 / S6000 por USB': 'Gestionnaire de fichiers PC <-> AKAI S5000 / S6000 par USB',
    'Contacto, sugerencias y avisos de fallos': 'Contact, suggestions et signalement de bugs',
    '📖 Abrir el manual': '📖 Ouvrir le manuel',
    '📂 Carpeta del programa': '📂 Dossier du programme',
    'Reparar detección USB': 'Réparer la détection USB',
    '⏺ Grabando traza USB… (pulsa para parar)': '⏺ Trace USB en cours… (cliquez pour arrêter)',
    'Traza USB': 'Trace USB',
    'Keygroup (notas)': 'Keygroup (notes)',
    'En la carpeta': 'Dans le dossier',
    '(vacio)': '(vide)',
    'S56K Editor abierto': 'S56K Editor est ouvert',
    'Busca S56K-Editor.exe': 'Localiser S56K-Editor.exe',
    '● USB en uso por S56K Editor': '● USB utilisé par S56K Editor',
    '(La RAM del sampler esta vacia)': '(La RAM du sampler est vide)',
    'Carpeta': 'Dossier',
    'Sample RAM': 'Sample en RAM',
    'Program RAM': 'Programme en RAM',
    'Sample WAV': 'Sample WAV',
    'Program': 'Program',
    'Explorador Akai S5000': 'Explorateur Akai S5000',
    '📋 Copiar': '📋 Copier',
    '📥 Pegar': '📥 Coller',
    '📁 Nueva carpeta': '📁 Nouveau dossier',
    '☑ Todo': '☑ Tout',
    '⬆ Importar del PC': '⬆ Importer depuis le PC',
    '⬆ Importar del PC…': '⬆ Importer depuis le PC…',
    '⬇ Exportar al PC…': '⬇ Exporter vers le PC…',
    '⏹ Detener': '⏹ Stop',
    '⏸ Pausar': '⏸ Pause',
    '▶ Reanudar': '▶ Reprendre',
    'Nombre': 'Nom',
    'Abrir': 'Ouvrir',
    'Cortar            Ctrl+X': 'Couper               Ctrl+X',
    'Copiar            Ctrl+C': 'Copier              Ctrl+C',
    'Pegar              Ctrl+V': 'Coller              Ctrl+V',
    'Renombrar        F2': 'Renommer           F2',
    'Eliminar          Supr': 'Supprimer            Suppr',
    'Nueva carpeta': 'Nouveau dossier',
    'Actualizar        F5': 'Actualiser           F5',
    'NUEVA CARPETA': 'NOUVEAU DOSSIER',
    'Aviso': 'Avis',
    'Error': 'Erreur',
    'Error USB': 'Erreur USB',
    'Error de audio': 'Erreur audio',
    'Audio no disponible': 'Audio non disponible',
    'Formato no compatible': 'Format non pris en charge',
    'Formato no soportado': 'Format non pris en charge',
    'Error al reproducir desde Akai': "Erreur de lecture depuis l'Akai",
    'Error de transferencia': 'Erreur de transfert',
    'Error al traer al PC': 'Erreur lors du rapatriement sur le PC',
    'Error al pegar': 'Erreur de collage',
    'Confirmar borrado': 'Confirmer la suppression',
    'Eliminar de la RAM': 'Supprimer de la RAM',
    'Nueva carpeta en Akai': "Nouveau dossier sur l'Akai",
    'Renombrar archivo': 'Renommer le fichier',
    'Renombrar carpeta': 'Renommer le dossier',
    'Renombrar': 'Renommer',
    'Nueva carpeta ': 'Nouveau dossier ',
    'No permitido': 'Non autorisé',
    'Archivos existentes': 'Fichiers existants',
    'Error al eliminar': 'Erreur de suppression',
    'Error al renombrar': 'Erreur de renommage',
    'Error al escuchar': 'Erreur de lecture',
    'Error al importar': "Erreur d'importation",
    'Error al exportar': "Erreur d'exportation",
    'Importar al Akai': "Importer vers l'Akai",
    'Exportar al PC: elige carpeta': 'Exporter vers le PC : choisissez un dossier',
    'Audio y programas Akai': 'Audio et programmes Akai',
    'Todos': 'Tout',
    'Transferencia en curso': 'Transfert en cours',
    'Preparando…': 'Préparation…',
    'Pausando…': 'Mise en pause…',
    'Deteniendo…': 'Arrêt…',
}

_PHRASES_FR = [
    ('Audio ({0}): {1}; se usa el reproductor de Windows.', 'Audio ({0}) : {1} ; le lecteur de Windows est utilisé.'),
    ('  Línea de reproducción: {0} actualizaciones/s (reloj de Windows: {1} ms)', '  Tête de lecture : {0} mises à jour/s (horloge Windows : {1} ms)'),
    ('  Línea de reproducción: {0} actualizaciones/s', '  Tête de lecture : {0} mises à jour/s'),
    ('Selección {0}–{1} s ({2} s)', 'Sélection {0}–{1} s ({2} s)'),
    ("{0}: unidad sin disco (nada que mostrar).", "{0} : lecteur sans disque (rien à afficher)."),
    ("{0}: (sin disco)", "{0} : (pas de disque)"),
    ("'{0}' se queda en la memoria del Akai: escúchalo en la pestaña SAMPLER.", "« {0} » reste dans la mémoire de l\'Akai : écoutez-le dans l\'onglet SAMPLER."),
    ("Escucha de '{0}' cancelada.", "Écoute de « {0} » annulée."),
    ('  Cargado en la memoria del Akai en {0} s', "  Chargé dans la mémoire de l'Akai en {0} s"),
    ('Listo. Asegurate de tener cerrado S56K Editor o ak.Sys antes de pulsar Conectar.', "Prêt. Vérifiez que S56K Editor ou ak.Sys est fermé avant d'appuyer sur Connecter."),
    ('Puerto USB del Akai S5000 liberado.', "Port USB de l'Akai S5000 libéré."),
    ('Handshake ak.Sys completado (03 14 / 04 03 / 00 01 00).', 'Poignée de main ak.Sys terminée (03 14 / 04 03 / 00 01 00).'),
    ('Error al conectar: {0}', 'Erreur de connexion : {0}'),
    ('Discos detectados en el sampler: {0}', 'Disques détectés sur le sampler : {0}'),
    ('Error listando discos (10 05): {0}', 'Erreur en listant les disques (10 05) : {0}'),
    ('Error seleccionando disco {0}: {1}', 'Erreur en sélectionnant le disque {0} : {1}'),
    ('No se detecta Akai S5000/S6000 en USB (VID:09E8 PID:005E). Cierra S56K Editor o ak.Sys.', 'Aucun Akai S5000/S6000 trouvé en USB (VID:09E8 PID:005E). Fermez S56K Editor ou ak.Sys.'),
    ('USB no conectado.', 'USB non connecté.'),
    ('Ruta activa: RAM (Memoria Interna)  —  {0} samples, {1} programs', 'Chemin actif : RAM (mémoire interne)  —  {0} samples, {1} programmes'),
    ('Ruta activa: {0}', 'Chemin actif : {0}'),
    ('RAM actualizada: {0} samples, {1} programs.', 'RAM actualisée : {0} samples, {1} programmes.'),
    ('Error leyendo RAM: {0}', 'Erreur de lecture de la RAM : {0}'),
    ('{0}: {1} carpetas, {2} archivos.', '{0} : {1} dossiers, {2} fichiers.'),
    ('Error leyendo directorio en {0}: {1}', 'Erreur de lecture du répertoire sur {0} : {1}'),
    ("Error abriendo carpeta '{0}': {1}", "Erreur à l'ouverture du dossier '{0}' : {1}"),
    ('Ya estas en la raiz o error subiendo: {0}', 'Déjà à la racine, ou erreur en remontant : {0}'),
    ('Error volviendo a raiz: {0}', 'Erreur en revenant à la racine : {0}'),
    ('Error leyendo carpeta PC: {0}', 'Erreur de lecture du dossier PC : {0}'),
    ('▶ Reproduciendo: {0}', '▶ Lecture : {0}'),
    ("Error reproduciendo '{0}': {1}", "Erreur de lecture de '{0}' : {1}"),
    ("No se pudo reproducir '{0}':", "Impossible de lire '{0}' :"),
    ("'{0}' no es un WAV valido (cabecera: {1})", "'{0}' n'est pas un WAV valide (en-tête : {1})"),
    ('El reproductor integrado requiere Windows (modulo winsound).', 'Le lecteur intégré nécessite Windows (module winsound).'),
    ('Selecciona un archivo .WAV en el panel del PC.', 'Sélectionnez un fichier .WAV dans le panneau PC.'),
    ('Solo se pueden reproducir archivos .WAV.', 'Seuls les fichiers .WAV peuvent être lus.'),
    ('Selecciona un sample o archivo .WAV en el panel de AKAI.', 'Sélectionnez un sample ou un fichier .WAV dans le panneau AKAI.'),
    ('Selecciona un sample en RAM o un archivo .WAV del disco Akai.', "Sélectionnez un sample en RAM ou un fichier .WAV sur le disque de l'Akai."),
    ('El archivo seleccionado en Akai no es un .WAV.', "Le fichier Akai sélectionné n'est pas un .WAV."),
    ("Descargando preescucha de '{0}' desde Akai...", "Téléchargement de l'aperçu de '{0}' depuis l'Akai..."),
    ("Descargando {0} de '{1}' desde Akai...", "Téléchargement de {0} de '{1}' depuis l'Akai..."),
    ("'{0}' desde cache ({1} bytes)", "'{0}' depuis le cache ({1} octets)"),
    ('Descargado en {0} s ({1} KB/s)', 'Téléchargé en {0} s ({1} Ko/s)'),
    ('Descargado en {0} s', 'Téléchargé en {0} s'),
    ("Error en preescucha de '{0}': {1}", "Erreur d'aperçu pour '{0}' : {1}"),
    ("No se pudo preescuchar '{0}':", "Impossible de pré-écouter '{0}' :"),
    ('Volcado crudo de la ultima respuesta USB: {0}', 'Copie brute de la dernière réponse USB : {0}'),
    ('No se pudo escribir el temporal de preescucha: {0}', "Impossible d'écrire le fichier temporaire de pré-écoute : {0}"),
    ('Descargando {0} para escuchar…', "Téléchargement de {0} pour l'écouter…"),
    ("Nota: estas dentro de una imagen .iso montada en el SCSI2SD. Si el fallo persiste, carga el sample con LOAD desde el frontal del S5000, elige 'RAM (Memoria Interna)' en el desplegable y prueba Play desde ahi.", 'Remarque : vous êtes dans une image .iso montée sur le SCSI2SD. Si le problème persiste, chargez le sample avec LOAD sur la face avant du S5000, choisissez « RAM (mémoire interne) » dans la liste et essayez Lecture depuis là.'),
    ('Nota: Estas dentro de una imagen virtual (.iso) montada en el SCSI2SD. El firmware del S5000 suele bloquear la descarga directa desde archivos .iso virtuales por USB.', 'Remarque : vous êtes dans une image virtuelle (.iso) montée sur le SCSI2SD. Le firmware du S5000 bloque souvent le téléchargement USB direct depuis les fichiers .iso virtuels.'),
    ("Solucion directa: pulsa LOAD en el frontal del Akai S5000 para cargar el sample/programa en RAM, elige 'RAM (Memoria Interna)' en el desplegable superior y pulsa 'Traer al PC'.", "Solution : appuyez sur LOAD sur la face avant de l'Akai S5000 pour charger le sample/programme en RAM, choisissez « RAM (mémoire interne) » dans la liste du haut et appuyez sur « Rapatrier sur le PC »."),
    ('Selecciona primero un archivo .WAV en el panel izquierdo.', "Sélectionnez d'abord un fichier .WAV dans le panneau de gauche."),
    ('El elemento seleccionado no es un archivo .WAV.', "L'élément sélectionné n'est pas un fichier .WAV."),
    ('WAV limpio guardado en: {0}', 'WAV nettoyé enregistré dans : {0}'),
    ('No hay archivos .WAV directamente en la carpeta actual.', "Il n'y a aucun fichier .WAV directement dans le dossier actuel."),
    ('Limpiados {0} archivos WAV en {1}', '{0} fichiers WAV nettoyés dans {1}'),
    ('Conecta primero el Akai S5000 por USB.', "Connectez d'abord l'Akai S5000 en USB."),
    ('Selecciona uno o varios samples o programs de la RAM.', 'Sélectionnez un ou plusieurs samples ou programmes en RAM.'),
    ('¿Eliminar {0} de la RAM del Akai?', "Supprimer {0} de la RAM de l'Akai ?"),
    ('Lo que no hayas guardado en disco se perdera. Los archivos del disco no se tocan.', "Tout ce qui n'est pas enregistré sur disque sera perdu. Les fichiers du disque ne sont pas touchés."),
    ('Eliminado de RAM: {0}', 'Supprimé de la RAM : {0}'),
    ("Error eliminando '{0}' de RAM: {1}", "Erreur en supprimant '{0}' de la RAM : {1}"),
    ('RAM: {0}/{1} elemento(s) eliminados.', 'RAM : {0}/{1} élément(s) supprimé(s).'),
    ('Nombre de carpeta (max. 16 caracteres ASCII):', 'Nom du dossier (16 caractères ASCII max.) :'),
    ('Carpeta creada en Akai: {0}', "Dossier créé sur l'Akai : {0}"),
    ('Error creando carpeta: {0}', 'Erreur de création du dossier : {0}'),
    ('Selecciona un archivo para renombrar.', 'Sélectionnez un fichier à renommer.'),
    ("Nuevo nombre para '{0}' (sin extension, max 12 car.):", "Nouveau nom pour '{0}' (sans extension, 12 car. max.) :"),
    ("Nuevo nombre para la carpeta '{0}':", "Nouveau nom pour le dossier '{0}' :"),
    ("Nuevo nombre para '{0}' (sin extension):", "Nouveau nom pour '{0}' (sans extension) :"),
    ("Renombrado '{0}' -> '{1}'", "Renommé '{0}' -> '{1}'"),
    ('Error renombrando: {0}', 'Erreur de renommage : {0}'),
    ('¿Eliminar {0} elemento(s) seleccionado(s) del Akai S5000?', "Supprimer {0} élément(s) sélectionné(s) de l'Akai S5000 ?"),
    ('Eliminado de disco: {0}', 'Supprimé du disque : {0}'),
    ("Error eliminando '{0}': {1}", "Erreur en supprimant '{0}' : {1}"),
    ('Selecciona uno o varios archivos .WAV o .AKP en el panel izquierdo.', 'Sélectionnez un ou plusieurs fichiers .WAV ou .AKP dans le panneau de gauche.'),
    ('Selecciona archivos .WAV o .AKP.', 'Sélectionnez des fichiers .WAV ou .AKP.'),
    ('Espera: hay una operacion en curso.', 'Patientez : une opération est en cours.'),
    ('Espera: hay una transferencia en curso.', 'Patientez : un transfert est en cours.'),
    ('Espera: hay una transferencia en curso…', 'Patientez : un transfert est en cours…'),
    ("Enviando '{0}' ({1} bytes) a RAM...", "Envoi de '{0}' ({1} octets) en RAM..."),
    ('Transferido a RAM con exito: {0}', 'Transféré en RAM avec succès : {0}'),
    ("Fallo enviando '{0}' a RAM: {1}", "Échec de l'envoi de '{0}' en RAM : {1}"),
    ('Selecciona uno de tus discos (AKAI HD1-HD4) en el desplegable superior.', 'Choisissez un de vos disques (AKAI HD1-HD4) dans la liste du haut.'),
    ("Escribiendo '{0}' ({1} bytes) directamente en el disco activo...", "Écriture de '{0}' ({1} octets) directement sur le disque actif..."),
    ("El Akai acepto la orden de guardar pero '{0}' no aparece en la carpeta del disco.", "L'Akai a accepté la commande d'enregistrement mais '{0}' n'apparaît pas dans le dossier du disque."),
    ('Guardado y verificado en disco: {0}', 'Enregistré et vérifié sur disque : {0}'),
    ("Error subiendo/guardando '{0}': {1}", "Erreur d'envoi/enregistrement de '{0}' : {1}"),
    ('Selecciona uno o varios archivos en el panel derecho del Akai.', 'Sélectionnez un ou plusieurs fichiers dans le panneau de droite (Akai).'),
    ("Extrayendo '{0}' hacia PC...", "Rapatriement de '{0}' sur le PC..."),
    ('Guardado en PC ({0} bytes): {1}', 'Enregistré sur le PC ({0} octets) : {1}'),
    ("Error trayendo '{0}': {1}", "Erreur en rapatriant '{0}' : {1}"),
    ("Fallo con '{0}':", "Échec avec '{0}' :"),
    ('Selecciona archivos dentro de un disco del Akai (AKAI HD1-HD4).', 'Sélectionnez des fichiers dans un disque Akai (AKAI HD1-HD4).'),
    ('Selecciona uno o varios archivos en el disco del Akai.', "Sélectionnez un ou plusieurs fichiers sur le disque de l'Akai."),
    ('📥 Pegar aquí ({0} - Mover)', '📥 Coller ici ({0} - Déplacer)'),
    ('📥 Pegar aquí ({0} - Copiar)', '📥 Coller ici ({0} - Copier)'),
    ('Mover en cola: {0} archivo(s) desde {1}', 'Déplacement en attente : {0} fichier(s) de {1}'),
    ('Copiar en cola: {0} archivo(s) desde {1}', 'Copie en attente : {0} fichier(s) de {1}'),
    ("Omitido '{0}': origen y destino son la misma carpeta.", "'{0}' ignoré : la source et la destination sont le même dossier."),
    ("Moviendo '{0}' -> {1}...", "Déplacement de '{0}' -> {1}..."),
    ("Copiando '{0}' -> {1}...", "Copie de '{0}' -> {1}..."),
    ("No se pudo verificar '{0}' en el destino.", "Impossible de vérifier '{0}' à la destination."),
    ('El original NO se ha borrado.', "L'original n'a PAS été supprimé."),
    ('Completado: {0}', 'Terminé : {0}'),
    ("Error con '{0}': {1}", "Erreur avec '{0}' : {1}"),
    ("Fallo procesando '{0}':", "Échec du traitement de '{0}' :"),
    ('▶ Reanudando…', '▶ Reprise…'),
    ('⏸ Pausa solicitada: se detendra al terminar el archivo en curso.', '⏸ Pause demandée : elle aura lieu après le fichier en cours.'),
    ('⏹ Deteniendo: se parara al terminar el archivo en curso…', '⏹ Arrêt : il aura lieu après le fichier en cours…'),
    ('⏹ Operacion detenida por el usuario.', "⏹ Opération arrêtée par l'utilisateur."),
    ('⏹ Borrado detenido por el usuario.', "⏹ Suppression arrêtée par l'utilisateur."),
    ('⏹ Importacion detenida por el usuario.', "⏹ Importation arrêtée par l'utilisateur."),
    ('⏹ Exportacion detenida por el usuario.', "⏹ Exportation arrêtée par l'utilisateur."),
    ('Deteniendo (termina el archivo actual)…', 'Arrêt (fin du fichier en cours)…'),
    ('Pausando al terminar el archivo actual…', 'Pause après le fichier en cours…'),
    ('⏸ EN PAUSA', '⏸ EN PAUSE'),
    ('⏸ En pausa', '⏸ En pause'),
    ('Total {0}%  ·  archivo {1} de {2}', 'Total {0}%  ·  fichier {1} sur {2}'),
    ('quedan ~{0}', '~{0} restant'),
    ('Varios: Ctrl+clic, Mayus+clic o arrastra desde zona vacia / columna Tipo', 'Plusieurs : Ctrl+clic, Maj+clic ou glisser depuis une zone vide / colonne Type'),
    ('Portapapeles: {0} elemento(s) para mover', 'Presse-papiers : {0} élément(s) à déplacer'),
    ('Portapapeles: {0} elemento(s) para copiar', 'Presse-papiers : {0} élément(s) à copier'),
    ('{0} elemento(s), {1} seleccionado(s)', '{0} élément(s), {1} sélectionné(s)'),
    ('{0} seleccionado(s)', '{0} sélectionné(s)'),
    ('{0} elemento(s) eliminados.', '{0} élément(s) supprimé(s).'),
    ('{0} elemento(s)', '{0} élément(s)'),
    ('Error leyendo carpetas: {0}', 'Erreur de lecture des dossiers : {0}'),
    ('Error abriendo {0}: {1}', "Erreur à l'ouverture de {0} : {1}"),
    ('El portapapeles esta vacio.', 'Le presse-papiers est vide.'),
    ("No se puede mover la carpeta '{0}' dentro de si misma.", "Impossible de déplacer le dossier '{0}' dans lui-même."),
    ("No se puede copiar la carpeta '{0}' dentro de si misma.", "Impossible de copier le dossier '{0}' dans lui-même."),
    ('Origen y destino son la misma carpeta: nada que hacer.', 'La source et la destination sont le même dossier : rien à faire.'),
    ('No se pudo leer el destino:', 'Impossible de lire la destination :'),
    ('{0} archivo(s) ya existen en el destino:', '{0} fichier(s) existent déjà à la destination :'),
    ('¿Reemplazarlos?', 'Les remplacer ?'),
    ('(Si = reemplazar, No = omitirlos, Cancelar = no hacer nada)', '(Oui = remplacer, Non = les ignorer, Annuler = ne rien faire)'),
    ('{0} archivo(s) ya existen aqui. ¿Reemplazarlos?', '{0} fichier(s) existent déjà ici. Les remplacer ?'),
    ('Moviendo {0} elemento(s) a {1}...', 'Déplacement de {0} élément(s) vers {1}...'),
    ('Copiando {0} elemento(s) a {1}...', 'Copie de {0} élément(s) vers {1}...'),
    ("Omitido '{0}': en este disco solo se pueden copiar .WAV y .AKP.", "'{0}' ignoré : seuls les .WAV et .AKP peuvent être copiés sur ce disque."),
    ('Moviendo {0}  →  {1}', 'Déplacement {0}  →  {1}'),
    ('Copiando {0}  →  {1}', 'Copie {0}  →  {1}'),
    ("'{0}' no aparece en el destino tras copiarlo.", "'{0}' n'apparaît pas à la destination après la copie."),
    ('Calculando el numero de archivos…', 'Comptage des fichiers…'),
    ('Borrando carpeta original {0}', "Suppression du dossier d'origine {0}"),
    ('Borrando original {0}', "Suppression de l'original {0}"),
    ("'{0}': no se borra el original (hubo archivos omitidos).", "'{0}' : l'original n'est pas supprimé (des fichiers ont été ignorés)."),
    ('⏹ Detenido por el usuario. {0} archivo(s) ya estan en el destino. Lo que no se llego a mover sigue en el origen (una carpeta a medio mover se conserva completa en el origen)', "⏹ Arrêté par l'utilisateur. {0} fichier(s) sont déjà à la destination. Ce qui n'a pas encore été déplacé reste à la source (un dossier à moitié déplacé est conservé complet à la source)"),
    ('⏹ Detenido por el usuario. ', "⏹ Arrêté par l'utilisateur. "),
    ('Movidos {0} archivo(s)', '{0} fichier(s) déplacé(s)'),
    ('Copiados {0} archivo(s)', '{0} fichier(s) copié(s)'),
    (', {0} omitido(s)', ', {0} ignoré(s)'),
    ('Error moviendo: {0}', 'Erreur de déplacement : {0}'),
    ('Error copiando: {0}', 'Erreur de copie : {0}'),
    ('Moviendo se interrumpio:', 'Le déplacement a été interrompu :'),
    ('Copiando se interrumpio:', 'La copie a été interrompue :'),
    ('Los originales que no se llegaron a copiar no se han borrado.', "Les originaux qui n'ont pas été copiés n'ont pas été supprimés."),
    ('¿Eliminar {0} elemento(s) del disco del Akai?', "Supprimer {0} élément(s) du disque de l'Akai ?"),
    ('Las carpetas se borraran CON TODO SU CONTENIDO.', 'Les dossiers seront supprimés AVEC TOUT LEUR CONTENU.'),
    ('Esta accion no se puede deshacer.', 'Cette action est irréversible.'),
    ('Eliminando {0}', 'Suppression de {0}'),
    ('Eliminado: {0}', 'Supprimé : {0}'),
    ('Nombre de la carpeta (max. 16 caracteres):', 'Nom du dossier (16 caractères max.) :'),
    ('Carpeta creada: {0}', 'Dossier créé : {0}'),
    ('Importando {0}', 'Importation de {0}'),
    ("'{0}' no aparece en el disco tras importarlo.", "'{0}' n'apparaît pas sur le disque après l'importation."),
    ('Importados {0} archivo(s) en {1}', '{0} fichier(s) importé(s) dans {1}'),
    ('Importados {0} archivo(s).', '{0} fichier(s) importé(s).'),
    ('Exportando {0}', 'Exportation de {0}'),
    ('Exportados {0} archivo(s) a {1}', '{0} fichier(s) exporté(s) vers {1}'),
    ("Pegar dentro de '{0}'", "Coller dans '{0}'"),
    ('Suelta sobre una carpeta (Ctrl = copiar)', 'Déposez sur un dossier (Ctrl = copier)'),
    ('Copiar aqui', 'Copier ici'),
    ('Mover aqui', 'Déplacer ici'),
    ('Hay una transferencia en curso. Se completara en segundo plano.', 'Un transfert est en cours. Il se terminera en arrière-plan.'),
    ('¿Cerrar el explorador igualmente?', "Fermer l'explorateur quand même ?"),
    ('El Akai dejo de pedir bloques durante la transferencia.', "L'Akai a cessé de demander des blocs pendant le transfert."),
    ('El Akai rechazo el archivo (formato o nombre no valido).', "L'Akai a refusé le fichier (format ou nom non valide)."),
    ('Respuesta inesperada del Akai: {0}', "Réponse inattendue de l'Akai : {0}"),
    ('El Akai dejo de responder tras {0} bytes.', "L'Akai a cessé de répondre après {0} octets."),
    ('El Akai indica archivo invalido o no encontrado.', "L'Akai signale un fichier non valide ou absent."),
    ('Respuesta USB inesperada: {0}', 'Réponse USB inattendue : {0}'),
    ('Transferencia interrumpida en {0} bytes.', 'Transfert interrompu à {0} octets.'),
    ('Sin respuesta del Akai para {0}', "Aucune réponse de l'Akai pendant {0}"),
    ('Error del sampler 0x{0} ({1}) en comando {2}', 'Erreur du sampler 0x{0} ({1}) sur la commande {2}'),
    ('Error del sampler 0x{0} en comando {1}', 'Erreur du sampler 0x{0} sur la commande {1}'),
    ('checksum invalido', 'somme de contrôle non valide'),
    ('parametro fuera de rango', 'paramètre hors limites'),
    ('codigo no documentado', 'code non documenté'),
    ('orden no soportada', 'commande non prise en charge'),
    ('elemento no encontrado', 'élément introuvable'),
    ('disco: ', 'disque : '),
    ('error al guardar', "erreur pendant l'enregistrement"),
    ('protegido contra escritura', 'protégé en écriture'),
    ('espacio insuficiente', 'espace insuffisant'),
    ('disco no preparado', 'disque non prêt'),
    ('El Akai acepto la carga pero el archivo no aparecio en RAM.', "L'Akai a accepté le chargement mais le fichier n'est pas apparu en RAM."),
    ('Archivo incompleto: la cabecera RIFF indica {0} bytes y solo llegaron {1}.', "Fichier incomplet : l'en-tête RIFF annonce {0} octets mais seuls {1} sont arrivés."),
    ("Archivo incompleto: el chunk '{0}' necesita {1} bytes y solo quedan {2}.", "Fichier incomplet : le bloc '{0}' a besoin de {1} octets mais il n'en reste que {2}."),
    ("El WAV recibido no contiene chunk 'data' (sin audio).", "Le WAV reçu n'a pas de bloc 'data' (pas d'audio)."),
    ('El Akai devolvio {0} bytes sin cabecera RIFF/WAVE.', "L'Akai a renvoyé {0} octets sans en-tête RIFF/WAVE."),
    ('Descarga directa de disco no disponible ({0}); se usara la RAM en esta sesion.', 'Téléchargement direct depuis le disque indisponible ({0}) ; la RAM sera utilisée pendant cette session.'),
    ('Descarga directa de disco fallo: {0}', 'Échec du téléchargement direct depuis le disque : {0}'),
    ('Descarga directa de disco: OK, {0} bytes', 'Téléchargement direct depuis le disque : OK, {0} octets'),
    ('Descarga RAM handle {0}: OK, {1} bytes', 'Téléchargement RAM handle {0} : OK, {1} octets'),
    ("'{0}' ya estaba en RAM", "'{0}' était déjà en RAM"),
    ("'{0}' -> handle en RAM {1}", "'{0}' -> handle RAM {1}"),
    ("  ⚠ '{0}' está VACÍO en la RAM del sampler (0 muestras): no hay audio que reproducir. Suele pasar al enviar un WAV que no es de 16 bits; bórralo de la RAM y vuelve a enviarlo.", "  ⚠ '{0}' est VIDE dans la RAM du sampler (0 échantillon) : il n'y a pas d'audio à jouer. Cela arrive en général en envoyant un WAV qui n'est pas en 16 bits ; supprimez-le de la RAM et renvoyez-le."),
    ('Cargando en RAM (10 2A)...', 'Chargement en RAM (10 2A)...'),
    ("'{0}' es un sample grande (≈ {1} MB): el Akai ha tardado {2} en cargarlo en su memoria.", "'{0}' est un gros sample (≈ {1} Mo) : l'Akai a mis {2} à le charger dans sa mémoire."),
    ("Transferirlo al PC para escucharlo llevará unos {0} (el USB de la tarjeta va a unos 300 KB/s).", "Le transférer sur le PC pour l'écouter prendra environ {0} (l'USB de la carte va à environ 300 Ko/s)."),
    ("'{0}' se queda en la memoria del Akai: escúchalo en el sampler (teclado MIDI o Enter/Play en la pestaña SAMPLER).", "'{0}' reste dans la mémoire de l'Akai : écoutez-le sur le sampler (clavier MIDI ou Enter/Play dans l'onglet SAMPLER)."),
    ("Preescucha de '{0}' cancelada.", "Aperçu de '{0}' annulé."),
    ('Cargando en RAM (10 2A)... (un sample muy grande puede tardar más de un minuto)', 'Chargement en RAM (10 2A)... (un très gros sample peut prendre plus d\'une minute)'),
    ('Esperando a que el Akai termine la orden anterior (hasta {0} s)…', 'Attente de la fin de la commande précédente de l\'Akai (jusqu\'à {0} s)…'),
    ('Archivo grande ({0} MB): el Akai tardará en cargarlo (hasta {1} s)…', 'Gros fichier ({0} Mo) : l\'Akai mettra du temps à le charger (jusqu\'à {1} s)…'),
    ("Aviso: no se pudo borrar '{0}' de RAM: {1}", "Attention : impossible de supprimer '{0}' de la RAM : {1}"),
    ('No se pudo obtener handle por nombre ({0}); uso indice {1}', "Impossible d'obtenir le handle par le nom ({0}) ; utilisation de l'index {1}"),
    ('Explorador Independiente PC <-> Akai S5000 (USB)', 'Explorateur autonome PC <-> Akai S5000 (USB)'),
    ('Acceso directo creado: {0}', 'Raccourci créé : {0}'),
    ('No se puede leer este WAV (formato no compatible).', 'Ce WAV ne peut pas être lu (format non pris en charge).'),
    ('  ·  Estereo  ·  ', '  ·  Stéréo  ·  '),
    (' · Estereo · ', ' · Stéréo · '),
    ('{0} canales  ·  ', '{0} canaux  ·  '),
    ('Nota raiz: {0}', 'Note racine : {0}'),
    ('Program con {0} keygroup(s)  ·  {1} sample(s) distintos', 'Programme avec {0} keygroup(s)  ·  {1} sample(s) différent(s)'),
    ('todos los samples estan en la carpeta', 'tous les samples sont dans le dossier'),
    ('faltan {0} sample(s) en la carpeta', '{0} sample(s) manquant(s) dans le dossier'),
    ("Descargando '{0}' para inspeccionar…", "Téléchargement de '{0}' pour l'inspecter…"),
    ("No se pudo leer '{0}':", "Impossible de lire '{0}' :"),
    ('Dependencias: ON (los programs viajan con sus samples)', 'Dépendances : OUI (les programmes voyagent avec leurs samples)'),
    ("Dependencias de '{0}': {1} de {2} sample(s) encontrados", "Dépendances de '{0}' : {1} sample(s) sur {2} trouvé(s)"),
    ('Faltan en la carpeta del PC: {0}', 'Manquants dans le dossier PC : {0}'),
    ("Dependencias de '{0}': {1} sample(s) mas a traer", "Dépendances de '{0}' : {1} sample(s) de plus à rapatrier"),
    ("Dependencias de '{0}': {1} sample(s) mas a exportar", "Dépendances de '{0}' : {1} sample(s) de plus à exporter"),
    (' (no estan aqui: {0})', ' (absents ici : {0})'),
    (' (no estan en la carpeta: {0})', ' (absents du dossier : {0})'),
    ('Dependencias: OFF', 'Dépendances : NON'),
    ('S56K Editor ya esta abierto.', 'S56K Editor est déjà ouvert.'),
    ('Traza USB detenida.', 'Trace USB arrêtée.'),
    ('Caja negra guardada: {0}', 'Boîte noire enregistrée : {0}'),
    ('Esta funcion solo esta disponible en Windows.', "Cette fonction n'est disponible que sous Windows."),
    ('El Akai ya esta conectado y funcionando: no hace falta reparar.', "L'Akai est déjà connecté et fonctionne : aucune réparation nécessaire."),
    ('No se pudo consultar el estado USB: {0}', "Impossible d'interroger l'état USB : {0}"),
    ('Windows ya detecta bien el AKAI: no hace falta reparar.', "Windows détecte déjà correctement l'AKAI : aucune réparation nécessaire."),
    ('Windows ya detecta bien el AKAI S5000.', "Windows détecte déjà correctement l'AKAI S5000."),
    ('¿Conectar ahora?', 'Se connecter maintenant ?'),
    ('Windows no ve el sampler (ni con error).', 'Windows ne voit pas du tout le sampler (même pas avec une erreur).'),
    ('Comprueba que esta encendido, que ha terminado de arrancar y que el cable USB esta conectado.', "Vérifiez qu'il est allumé, qu'il a fini de démarrer et que le câble USB est branché."),
    ('¿Buscar cambios de hardware igualmente?', 'Rechercher quand même les modifications matérielles ?'),
    ("Se quitara el 'Dispositivo USB desconocido (Error de establecimiento de direccion)' y se volvera a buscar hardware, como harias a mano en el Administrador de dispositivos.", "Le « Périphérique USB inconnu (échec de la définition de l'adresse du périphérique) » va être supprimé et le matériel sera analysé à nouveau, comme vous le feriez à la main dans le Gestionnaire de périphériques."),
    ('Windows te pedira permiso de administrador. ¿Continuar?', "Windows va demander l'autorisation d'administrateur. Continuer ?"),
    ('Reparando detección USB (quitar dispositivo fallido + buscar cambios de hardware)…', 'Réparation de la détection USB (suppression du périphérique en erreur + recherche de modifications matérielles)…'),
    ('Quitado: {0}', 'Supprimé : {0}'),
    ("Cargando '{0}' en la memoria del Akai...", "Chargement de '{0}' dans la mémoire de l'Akai..."),
    ("  '{0}' cargado: +{1} sample(s), +{2} programa(s) en RAM", "  '{0}' chargé : +{1} sample(s), +{2} programme(s) en RAM"),
    ("Error cargando '{0}': {1}", "Erreur de chargement de '{0}' : {1}"),
    ("No se pudo cargar '{0}' en la memoria del Akai:\n{1}", "Impossible de charger '{0}' dans la mémoire de l'Akai :\n{1}"),
    ('Carga terminada: {0} sample(s) y {1} programa(s) nuevos en la memoria del Akai. Puedes tocarlos con el teclado MIDI o verlos en 🧠 Ver RAM.', "Chargement terminé : {0} nouveau(x) sample(s) et {1} programme(s) dans la mémoire de l'Akai. Jouez-les avec le clavier MIDI ou voyez-les dans 🧠 Voir la RAM."),
    ('Pantalla remota: {0} bytes de imagen ({1}×{2} px)', "Écran à distance : {0} octets d'image ({1}×{2} px)"),
    ('Imagen de la pantalla guardada: {0}', "Image de l'écran enregistrée : {0}"),
    ('Programa: {0} referencia(s) de sample adaptadas al nombre de sus WAV (se guardan así para que el S5000 las encuentre)', 'Programme : {0} référence(s) de sample associée(s) au nom de leur WAV (enregistrées ainsi pour que le S5000 les trouve)'),
    ('Revisados {0} AKP: ninguno tiene zonas a nivel −100.', "{0} fichiers AKP vérifiés : aucun n'a de zones au niveau −100."),
    ('{0} de {1} AKP tienen zonas a nivel −100 ({2} zonas). ¿Ponerlas a nivel 0?', '{0} fichiers AKP sur {1} ont des zones au niveau −100 ({2} zones). Les mettre au niveau 0 ?'),
    ('Se guarda una copia .AKP.bak de cada archivo original.', "Une copie .AKP.bak de chaque fichier d'origine est conservée."),
    ('AKP reparados: {0} (zonas puestas a nivel 0)', 'Fichiers AKP réparés : {0} (zones mises au niveau 0)'),
    ('{0} zona(s) de este programa tienen el nivel al mínimo (−100): en el S5000 no se oyen. Es un fallo típico de los AKP convertidos con ConvertWithMoss.', "{0} zone(s) de ce programme sont au niveau minimal (−100) : elles sont inaudibles sur le S5000. C'est un défaut typique des AKP convertis avec ConvertWithMoss."),
    ('¿Ponerlas a nivel 0 (normal)? Después pulsa Guardar.', 'Les mettre au niveau 0 (normal) ? Appuyez ensuite sur Enregistrer.'),
    ('¿Eliminar {0} elemento(s) a la Papelera de reciclaje?', 'Mettre {0} élément(s) à la Corbeille ?'),
    ('¿Eliminar {0} elemento(s) definitivamente?', 'Supprimer définitivement {0} élément(s) ?'),
    ('Eliminados del PC: {0} elemento(s)', 'Supprimé du PC : {0} élément(s)'),
    ('Renombrado: {0} → {1}', 'Renommé : {0} → {1}'),
    ('Ya existe: {0}', 'Existe déjà : {0}'),
    ('🎹 Teclado MIDI: {0}', '🎹 Clavier MIDI : {0}'),
    ('🎹 MIDI: {0}', '🎹 MIDI : {0}'),
    ("No se encuentra el puerto MIDI '{0}'. ¿Está conectado el teclado?", "Port MIDI '{0}' introuvable. Le clavier est-il branché ?"),
    ("No se pudo abrir el puerto MIDI '{0}' (error {1}).", "Impossible d'ouvrir le port MIDI '{0}' (erreur {1})."),
    ('No se pudo tocar la nota: {0}', 'Impossible de jouer la note : {0}'),
    ('Multi — {0}', 'Multi — {0}'),
    ('{0} / {1} parte(s)', '{0} / {1} partie(s)'),
    ('No se pudo leer el AKM:', "Impossible de lire l'AKM :"),
    ('Multi guardado: {0} ({1} parte(s))', 'Multi enregistré : {0} ({1} partie(s))'),
    ("Programas del multi '{0}': {1} de {2} encontrados", "Programmes du multi '{0}' : {1} sur {2} trouvé(s)"),
    ('Programa — {0}', 'Programme — {0}'),
    ('{0} keygroup(s)  ·  {1} sample(s) en uso', '{0} keygroup(s)  ·  {1} sample(s) utilisé(s)'),
    ('  ·  ⚠ faltan: {0}', '  ·  ⚠ manquants : {0}'),
    ('No se pudo leer el AKP:', "Impossible de lire l'AKP :"),
    ('Estos samples no están disponibles:', 'Ces samples ne sont pas disponibles :'),
    ('¿Guardar de todos modos?', 'Enregistrer quand même ?'),
    ('Ya existe {0}. ¿Reemplazarlo?', '{0} existe déjà. Le remplacer ?'),
    ('Programa guardado: {0}', 'Programme enregistré : {0}'),
    ('Loop ajustado a cruces por cero: {0} → {1}', 'Loop calé sur les passages à zéro : {0} → {1}'),
    ('Fundido cruzado del loop: {0} ms', 'Fondu du loop : {0} ms'),
    ('  {0} Reintentando ({1}/{2})...', '  {0} Nouvel essai ({1}/{2})...'),
    ('Editor de audio — {0}', 'Éditeur audio — {0}'),
    ('Efecto aplicado: {0}', 'Effet appliqué : {0}'),
    ('Error aplicando el efecto:', "Erreur en appliquant l'effet :"),
    ('¿Sobrescribir el archivo original?', "Écraser le fichier d'origine ?"),
    ('No se pudo guardar:', "Impossible d'enregistrer :"),
    ('Guardado: {0}', 'Enregistré : {0}'),
    ('Imagen Akai — {0}', 'Image Akai — {0}'),
    ('Akai S1000 / S3000  ·  {0} partición(es)  ·  {1} volumen(es)  ·  {2} archivo(s)  ·  solo lectura', 'Akai S1000 / S3000  ·  {0} partition(s)  ·  {1} volume(s)  ·  {2} fichier(s)  ·  lecture seule'),
    ('{0} seleccionado(s)  /  {1} mostrado(s)  /  {2} en total', '{0} sélectionné(s)  /  {1} affiché(s)  /  {2} au total'),
    ('Abriendo imagen Akai: {0}', "Ouverture de l'image Akai : {0}"),
    ('  {0} partición(es), {1} volumen(es), {2} archivo(s)', '  {0} partition(s), {1} volume(s), {2} fichier(s)'),
    ('  No se pudo abrir: {0}', '  Ouverture impossible : {0}'),
    ('No se pudo abrir la imagen:', "Impossible d'ouvrir l'image :"),
    ("No se pudo leer '{0}':", "Impossible de lire '{0}' :"),
    ('Extraído de la imagen: {0}', "Extrait de l'image : {0}"),
    ("  '{0}': faltan {1} sample(s) en la imagen: {2}", "  '{0}' : {1} sample(s) absent(s) de l'image : {2}"),
    ('Exportados {0} elemento(s) a:', '{0} élément(s) exporté(s) vers :'),
    ('✂ CHOP  ·  {0}', '✂ CHOP  ·  {0}'),
    ('💾 Guardar {0} trozo(s)', '💾 Enregistrer {0} morceau(x)'),
    ('({0} archivo(s))', '({0} fichier(s))'),
    ('Selecciona un archivo .WAV en el panel del PC.', 'Sélectionnez un fichier .WAV dans le panneau PC.'),
    ('La carpeta ya existe y contiene {0} WAV:', 'Le dossier existe déjà et contient {0} fichier(s) WAV :'),
    ('¿Reemplazar su contenido?', 'Remplacer son contenu ?'),
    ("CHOP: {0} trozo(s) de '{1}' guardados en {2}", "CHOP : {0} morceau(x) de '{1}' enregistré(s) dans {2}"),
    ('Guardados {0} archivo(s) en:', '{0} fichier(s) enregistré(s) dans :'),
    ('¿Mostrar esa carpeta en el panel del PC?', 'Afficher ce dossier dans le panneau PC ?'),
    ('Formato de {0} bits no compatible', 'Format {0} bits non pris en charge'),
    ('Realizado por {0}', 'Réalisé par {0}'),
    ('Protocolo USB basado en la documentacion de los proyectos libres aksy y s5000-tools.', 'Protocole USB basé sur la documentation des projets libres aksy et s5000-tools.'),
    ('AKAI, S5000 y S6000 son marcas de sus respectivos propietarios.', 'AKAI, S5000 et S6000 sont des marques de leurs propriétaires respectifs.'),
    ('No se encuentra el manual:', 'Le manuel est introuvable :'),
    ("Copia 'Manual_S5000_Manager.html' en la carpeta del programa.", "Copiez 'Manual_S5000_Manager_FR.html' dans le dossier du programme."),
    ('Carpeta de inicio del PC fijada: {0}', 'Dossier PC de démarrage défini : {0}'),
    ('Abrir siempre el programa en esta carpeta (pulsa otra vez para quitarlo)', "Toujours ouvrir le programme dans ce dossier (cliquez à nouveau pour l'enlever)"),
    ('Carpeta de inicio del PC: vuelve a ser la carpeta personal.', 'Dossier PC de démarrage : retour à votre dossier personnel.'),
    ('Con error: {0}', 'Avec erreur : {0}'),
    ('No se encontro ningun dispositivo USB fallido que quitar.', "Aucun périphérique USB en erreur à supprimer n'a été trouvé."),
    ('USB: ningun dispositivo USB con error ni ningun AKAI presente', 'USB : aucun périphérique USB en erreur et aucun AKAI présent'),
    ('Windows detecta ahora el AKAI S5000 correctamente.', "Windows détecte maintenant correctement l'AKAI S5000."),
    ('Windows sigue sin detectar el AKAI correctamente.', "Windows ne détecte toujours pas correctement l'AKAI."),
    ('Prueba a desenchufar y volver a enchufar el cable USB con el sampler ya arrancado, usar un puerto trasero de la placa o un hub USB 2.0 con alimentacion, y repite.', 'Essayez de débrancher et rebrancher le câble USB une fois le sampler démarré, utilisez un port arrière de la carte mère ou un hub USB 2.0 alimenté, puis réessayez.'),
    ('Reparacion USB no realizada: {0}', 'Réparation USB non effectuée : {0}'),
    ('Reparacion cancelada o sin permisos de administrador.', "Réparation annulée ou pas d'autorisation d'administrateur."),
    ("Si Windows muestra un 'Dispositivo USB desconocido', se puede reparar automaticamente.", 'Si Windows affiche un « Périphérique USB inconnu », il peut être réparé automatiquement.'),
    ('¿Intentar reparar la detección USB?', 'Essayer de réparer la détection USB ?'),
    ('Traza guardada: {0} ({1} KB)', 'Trace enregistrée : {0} ({1} Ko)'),
    ('Traza guardada en:', 'Trace enregistrée dans :'),
    ('¿Abrir la carpeta de trazas?', 'Ouvrir le dossier des traces ?'),
    ('No se pudo crear la traza:', 'Impossible de créer la trace :'),
    ('Grabando traza USB en: {0}', 'Enregistrement de la trace USB dans : {0}'),
    ('Reproduce ahora el problema y despues pulsa el boton otra vez para parar.', 'Reproduisez maintenant le problème, puis cliquez à nouveau sur le bouton pour arrêter.'),
    ('No se pudo abrir S56K Editor:', "Impossible d'ouvrir S56K Editor :"),
    ('S56K Editor abierto: USB cedido. Al cerrarlo, se reconectara solo.', 'S56K Editor ouvert : USB libéré. La reconnexion sera automatique quand vous le fermerez.'),
    ('S56K Editor cerrado.', 'S56K Editor fermé.'),
    ('Reconectando con el Akai…', "Reconnexion à l'Akai…"),
    ('S56K Editor esta abierto y usa el USB del Akai.', "S56K Editor est ouvert et utilise l'USB de l'Akai."),
    ('Cierralo antes de conectar. ¿Intentar conectar igualmente?', 'Fermez-le avant de vous connecter. Essayer de se connecter quand même ?'),
    ('Acceso directo creado en el Escritorio.', 'Raccourci créé sur le Bureau.'),
    ('Abre la aplicacion sin la ventana de Python y con su icono.', "Il ouvre l'application sans la fenêtre Python et avec son icône."),
    ('No se pudo crear el acceso directo: {0}', 'Impossible de créer le raccourci : {0}'),
    ('No se pudo crear el acceso directo:', 'Impossible de créer le raccourci :'),
]


def _compile_phrases(table=None):
    out = []
    for es, en in (_PHRASES if table is None else table):
        parts = _re.split(r"\{(\d)\}", es)
        rx = ""
        for i, part in enumerate(parts):
            if i % 2 == 0:
                rx += _re.escape(part)
            else:
                last = (i == len(parts) - 2 and parts[-1] == "")
                rx += f"(?P<g{part}>[^\\n]*)" if last else f"(?P<g{part}>[^\\n]*?)"
        repl_tpl = en
        out.append((_re.compile(rx), repl_tpl, len(es)))
    out.sort(key=lambda t: -t[2])  # frases largas primero
    return out


_PHRASE_RX = _compile_phrases()
_PHRASE_RX_BY = {"en": _PHRASE_RX, "fr": _compile_phrases(_PHRASES_FR)}
_EXACT_BY = {"en": _EXACT, "fr": _EXACT_FR}
LANGS = (("es", "Español"), ("en", "English"), ("fr", "Français"))


def _exact():
    return _EXACT_BY.get(LANG, _EXACT)


def tr(text):
    """Traduce un texto de la interfaz al idioma activo (si no hay traduccion, lo deja como esta)."""
    if LANG == "es" or not isinstance(text, str) or not text:
        return text
    exact = _exact()
    if text in exact:
        return exact[text]
    lines = text.split("\n")
    res = []
    for line in lines:
        core = line.strip()
        if core in exact:
            res.append(line.replace(core, exact[core]))
            continue
        for rx, tpl, _n in _PHRASE_RX_BY.get(LANG, _PHRASE_RX):
            if rx.search(line):
                line = rx.sub(lambda m, t=tpl: t.format(*[m.group(f"g{i}") for i in range(len(m.groupdict()))]) if m.groupdict() else t, line)
        res.append(line)
    return "\n".join(res)



# =====================================================================
#  APARIENCIA "FORMAL" (inspirada en S56K Editor): azul noche, acento cian, botones sobrios
#  Se aplica al vuelo sobre los colores originales, asi el aspecto clasico sigue disponible.
# =====================================================================
FORMAL = {
    "bg": "#0b1219", "panel": "#0e1620", "field": "#070e15", "list": "#0d1620", "head": "#111c27",
    "border": "#1f2d3a", "text": "#d3dde6", "dim": "#6f8496", "accent": "#3ccfd8",
    "sel": "#123842", "btn": "#111b25", "btn_act": "#17303a",
}
_F_COLORS = {
    "#181c24": FORMAL["bg"], "#11151c": FORMAL["panel"], "#0d1117": FORMAL["field"], "#1f2430": FORMAL["list"],
    "#2b3242": "#16222d", "#30363d": FORMAL["border"], "#3b4458": "#22323f", "#1c2d1f": "#0f2a2c",
    "#e6edf3": FORMAL["text"], "#c9d1d9": "#b8c6d2", "#8b949e": FORMAL["dim"], "#6e7681": "#4d6070",
    "#58a6ff": FORMAL["accent"], "#79c0ff": FORMAL["accent"], "#7ee787": FORMAL["accent"],
    "#3fb950": "#3fd0a0", "#f85149": "#e5675f",
}
# Botones: (fondo, texto, borde)
_F_BTN_PRIMARY = ("#0f2b31", "#5fdbe2", "#1e5862")
_F_BTN_ACCENT = (FORMAL["btn"], "#5fdbe2", "#1e5862")
_F_BTN_NEUTRAL = (FORMAL["btn"], "#c5d1dc", "#24333f")
_F_BTN = {
    "#2ea043": _F_BTN_PRIMARY, "#238636": _F_BTN_PRIMARY,
    "#1f6feb": _F_BTN_ACCENT, "#58a6ff": _F_BTN_ACCENT,
    "#8957e5": _F_BTN_NEUTRAL, "#a371f7": _F_BTN_NEUTRAL, "#2b3242": _F_BTN_NEUTRAL, "#30363d": _F_BTN_NEUTRAL,
    "#da3633": (FORMAL["btn"], "#ff7b72", "#4a2a2e"),
    "#d29922": (FORMAL["btn"], "#e3b341", "#4a3b1e"),
}
_COLOR_KEYS = ("bg", "background", "fg", "foreground", "fill", "outline", "activebackground", "activeforeground",
               "highlightbackground", "highlightcolor", "troughcolor", "selectcolor", "insertbackground",
               "buttonbackground", "disabledforeground", "selectbackground", "selectforeground")


def _formal_opts(widget, d: dict, creating: bool) -> dict:
    """Traduce los colores clasicos a la paleta formal segun el tipo de widget."""
    is_canvas = isinstance(widget, tk.Canvas)
    is_btn = isinstance(widget, tk.Button) and not isinstance(widget, (tk.Checkbutton, tk.Radiobutton))
    if is_btn and creating:
        fnt = d.get("font")
        if fnt is None:
            d["font"] = ("Segoe UI", 9)
        elif isinstance(fnt, tuple) and "bold" in fnt:
            d["font"] = tuple(x for x in fnt if x != "bold")
    if creating and isinstance(widget, (tk.Checkbutton, tk.Scale)):
        d.setdefault("highlightthickness", 0)
    if creating and isinstance(widget, tk.Text):
        d.setdefault("highlightthickness", 1)
        d.setdefault("highlightbackground", FORMAL["border"])
        d.setdefault("highlightcolor", FORMAL["border"])
    bg = d.get("bg", d.get("background"))
    if is_btn and isinstance(bg, str) and bg.lower() in _F_BTN:
        b, f, br = _F_BTN[bg.lower()]
        d.pop("background", None)
        d.update(bg=b, fg=f, activebackground=FORMAL["btn_act"], activeforeground=FORMAL["accent"],
                 highlightbackground=br, highlightcolor=FORMAL["accent"], highlightthickness=1, bd=0,
                 disabledforeground="#3d4e5c")
        d.pop("foreground", None)
        if creating:
            d.setdefault("cursor", "hand2")
        fnt = d.get("font")
        if isinstance(fnt, tuple) and "bold" in fnt:   # botones sobrios: sin negrita
            d["font"] = tuple(x for x in fnt if x != "bold")
        return d
    for k in _COLOR_KEYS:
        v = d.get(k)
        if isinstance(v, str):
            lv = v.lower()
            if lv in _F_COLORS:
                d[k] = _F_COLORS[lv]
            elif lv == "white" and not is_canvas:
                d[k] = FORMAL["text"]
    if creating and isinstance(widget, tk.LabelFrame):
        d.update(bd=0, highlightthickness=1, highlightbackground=FORMAL["border"], highlightcolor=FORMAL["border"])
        fnt = d.get("font")
        if isinstance(fnt, tuple):
            d["font"] = (fnt[0], 9, "bold")
    if creating and isinstance(widget, (tk.Entry, tk.Spinbox)) and not isinstance(widget, ttk.Widget):
        d.setdefault("highlightthickness", 1)
        d.setdefault("highlightbackground", FORMAL["border"])
        d.setdefault("highlightcolor", FORMAL["accent"])
    return d


def apply_formal_ttk(root):
    """Estilo ttk (listas, combos, barras) de la apariencia formal."""
    F = FORMAL
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure("Treeview", background=F["list"], foreground=F["text"], fieldbackground=F["list"],
                 bordercolor=F["border"], lightcolor=F["list"], darkcolor=F["list"], rowheight=24)
    st.map("Treeview", background=[("selected", F["sel"])], foreground=[("selected", "#7fe6ec")])
    st.configure("Treeview.Heading", background=F["head"], foreground=F["dim"], bordercolor=F["border"],
                 lightcolor=F["head"], darkcolor=F["head"], relief="flat", font=("Segoe UI", 9, "bold"))
    st.map("Treeview.Heading", background=[("active", "#16242f")], foreground=[("active", F["accent"])])
    st.configure("TCombobox", fieldbackground=F["field"], background=F["btn"], foreground=F["text"],
                 arrowcolor=F["accent"], bordercolor=F["border"], lightcolor=F["field"], darkcolor=F["field"],
                 selectbackground=F["field"], selectforeground=F["text"])
    st.map("TCombobox", fieldbackground=[("readonly", F["field"])], foreground=[("readonly", F["text"])],
           selectbackground=[("readonly", F["field"])], selectforeground=[("readonly", F["text"])],
           bordercolor=[("focus", F["accent"])])
    root.option_add("*TCombobox*Listbox.background", F["list"])
    root.option_add("*TCombobox*Listbox.foreground", F["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", F["sel"])
    root.option_add("*TCombobox*Listbox.selectForeground", "#7fe6ec")
    for orient in ("Vertical", "Horizontal"):
        st.configure(f"{orient}.TScrollbar", background="#16222d", troughcolor=F["bg"], bordercolor=F["bg"],
                     lightcolor="#16222d", darkcolor="#16222d", arrowcolor=F["dim"], gripcount=0)
        st.map(f"{orient}.TScrollbar", background=[("active", "#1f3340")])
    st.configure("Akai.Horizontal.TProgressbar", troughcolor="#16222d", background=F["accent"],
                 bordercolor=F["panel"], lightcolor=F["accent"], darkcolor="#2aa7b0", thickness=10)
    return st


def _install_tk_translation():
    """Traduce automaticamente los textos que llegan a la pantalla."""
    orig_options = tk.Misc._options

    def _options(self, cnf, kw=None):
        creating = not getattr(self, "_w", None) or not getattr(self, "_s5k_made", False)
        def fix(d):
            if not d:
                return d
            d = dict(d)
            for k in ("text", "label"):
                if k in d and isinstance(d[k], str):
                    d[k] = tr(d[k])
            if THEME == "formal":
                d = _formal_opts(self, d, creating)
            return d
        if kw:   # unir antes de traducir colores para que bg/fg de un boton se vean juntos
            cnf = dict(cnf or {}); cnf.update(kw); kw = None
        res = orig_options(self, fix(cnf), None)
        try:
            self._s5k_made = True
        except Exception:
            pass
        return res
    tk.Misc._options = _options

    orig_title = tk.Wm.wm_title

    def wm_title(self, string=None):
        return orig_title(self, tr(string) if string is not None else None)
    tk.Wm.wm_title = wm_title
    tk.Wm.title = wm_title

    orig_heading = ttk.Treeview.heading

    def heading(self, column, option=None, **kw):
        if "text" in kw:
            kw["text"] = tr(kw["text"])
        return orig_heading(self, column, option, **kw)
    ttk.Treeview.heading = heading

    orig_insert = ttk.Treeview.insert

    def insert(self, parent, index, iid=None, **kw):
        if LANG != "es":
            if "values" in kw and kw["values"]:
                ex = _exact()
                kw["values"] = tuple(ex.get(v, v) if isinstance(v, str) else v for v in kw["values"])
            if isinstance(kw.get("text"), str) and kw["text"] in _exact():
                kw["text"] = _exact()[kw["text"]]
        return orig_insert(self, parent, index, iid, **kw)
    ttk.Treeview.insert = insert

    for fn_name in ("showinfo", "showwarning", "showerror", "askyesno", "askyesnocancel", "askokcancel"):
        orig = getattr(messagebox, fn_name)

        def wrapper(title=None, message=None, _orig=orig, **kw):
            return _orig(tr(title), tr(message), **kw)
        setattr(messagebox, fn_name, wrapper)

    orig_ask = simpledialog.askstring

    def askstring(title, prompt, **kw):
        if "initialvalue" in kw:
            kw["initialvalue"] = tr(kw["initialvalue"])
        return orig_ask(tr(title), tr(prompt), **kw)
    simpledialog.askstring = askstring

    for fn_name in ("askdirectory", "askopenfilenames", "askopenfilename"):
        orig = getattr(filedialog, fn_name)

        def fwrap(_orig=orig, **kw):
            if "title" in kw:
                kw["title"] = tr(kw["title"])
            if "filetypes" in kw:
                kw["filetypes"] = [(tr(a), b) for a, b in kw["filetypes"]]
            return _orig(**kw)
        setattr(filedialog, fn_name, fwrap)


_install_tk_translation()


# ---------------------------------------------------------------------
#  ICONO de la aplicacion
#  Si junto al script hay un "s5000_icon.ico" o "s5000_icon.png" (p.ej. una foto de tu S5000),
#  se usa ese; si no, el icono integrado (sampler de rack dibujado para esta app).
# ---------------------------------------------------------------------
APP_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_ICO = os.path.join(APP_DIR, "s5000_icon.ico")
ICON_PNG = os.path.join(APP_DIR, "s5000_icon.png")
_ICON_64 = (
    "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"
)
_ICON_32 = (
    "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"
    "YII="
)
_icon_refs = []


def ask_choice(parent, title, text, buttons, default=None):
    """Dialogo modal con varios botones: devuelve la clave del boton pulsado (None si se cierra)."""
    BG = "#181c24"
    d = tk.Toplevel(parent)
    d.title(title)
    d.configure(bg=BG)
    d.resizable(False, False)
    d.transient(parent)
    apply_app_icon(d)
    res = {"v": None}
    tk.Label(d, text=text, bg=BG, fg="#e6edf3", font=("Segoe UI", 10), justify=tk.LEFT,
             wraplength=520).pack(padx=22, pady=(20, 14), anchor="w")
    bar = tk.Frame(d, bg=BG)
    bar.pack(fill=tk.X, padx=18, pady=(0, 18))

    def pick(k):
        res["v"] = k
        d.destroy()
    first = None
    for k, label in buttons:
        b = tk.Button(bar, text=label, command=lambda k=k: pick(k), relief=tk.FLAT, padx=12, pady=6,
                      bg="#1f6feb" if k == default else "#2b3242", fg="white", font=("Segoe UI", 9, "bold"))
        b.pack(side=tk.LEFT, padx=4)
        if k == default or first is None:
            first = b
    d.bind("<Escape>", lambda e: pick(None))
    d.protocol("WM_DELETE_WINDOW", lambda: pick(None))
    d.update_idletasks()
    try:
        x = parent.winfo_rootx() + (parent.winfo_width() - d.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - d.winfo_height()) // 3
        d.geometry(f"+{max(0, x)}+{max(0, y)}")
    except tk.TclError:
        pass
    d.grab_set()
    first.focus_set()
    d.wait_window()
    return res["v"]


def make_flow(frame):
    """Convierte una barra de botones empaquetados en fila en una barra que salta de linea cuando
    la ventana es estrecha (asi no se corta ningun boton). Cada linea es un marco propio."""
    items = []
    for w in frame.pack_slaves():
        info = w.pack_info()
        px = info.get("padx", 0)
        if isinstance(px, (tuple, list)):
            pl, pr = int(px[0]), int(px[-1])
        else:
            pl = pr = int(px)
        items.append((w, pl, pr))
        w.pack_forget()
    state = {"sig": None, "rows": []}
    bg = frame.cget("bg")

    def relayout(_e=None):
        width = frame.winfo_width()
        if width <= 1:
            return
        rows, row, used = [], [], 0
        for w, pl, pr in items:
            need = w.winfo_reqwidth() + pl + pr
            if row and used + need > width:
                rows.append(row)
                row, used = [], 0
            row.append((w, pl, pr))
            used += need
        if row:
            rows.append(row)
        sig = tuple(len(r) for r in rows)
        if sig == state["sig"]:
            return
        state["sig"] = sig
        for w, _, _ in items:
            w.pack_forget()
        for f in state["rows"]:
            f.destroy()
        state["rows"] = []
        for rw in rows:
            f = tk.Frame(frame, bg=bg)
            f.pack(fill=tk.X, pady=1)
            state["rows"].append(f)
            for w, pl, pr in rw:
                w.pack(in_=f, side=tk.LEFT, padx=(pl, pr))
                w.lift(f)
    frame.bind("<Configure>", relayout, add="+")
    frame.after_idle(relayout)


def apply_app_icon(win):
    """Pone el icono a una ventana (principal o secundaria)."""
    try:
        if sys.platform == "win32" and os.path.isfile(ICON_ICO):
            win.iconbitmap(default=ICON_ICO)
            return
    except Exception:
        pass
    try:
        if os.path.isfile(ICON_PNG):
            img = tk.PhotoImage(file=ICON_PNG)
            f = max(1, max(img.width(), img.height()) // 256)
            if f > 1:
                img = img.subsample(f, f)
            imgs = [img]
        else:
            imgs = [tk.PhotoImage(data=_ICON_64), tk.PhotoImage(data=_ICON_32)]
        _icon_refs.extend(imgs)
        win.iconphoto(True, *imgs)
    except Exception:
        pass


def create_desktop_shortcut():
    """Crea 'S5000 Manager.lnk' en el Escritorio: abre la app sin consola y con su icono."""
    script = os.path.abspath(__file__)
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(pyw):
        exe = pyw
    icon = ICON_ICO if os.path.isfile(ICON_ICO) else exe

    def q(x):  # comilla simple escapada para PowerShell
        return x.replace("'", "''")
    exe, script, icon, app_dir = q(exe), q(script), q(icon), q(APP_DIR)
    ps = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'S5000 Manager.lnk'));"
        f"$s.TargetPath='{exe}';"
        f"$s.Arguments='\"{script}\"';"
        f"$s.WorkingDirectory='{app_dir}';"
        f"$s.IconLocation='{icon},0';"
        "$s.Description='S5000 Manager';"
        "$s.Save();"
        "Write-Output (Join-Path $d 'S5000 Manager.lnk')"
    )
    import subprocess
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "PowerShell error").strip())
    return r.stdout.strip()


# ---------------------------------------------------------------------
#  REPARAR DETECCION USB (Windows)
#  Cuando la tarjeta USB 1.1 del S5000 se anuncia mientras el sampler arranca, Windows a veces
#  falla al asignarle direccion y la deja como "Dispositivo USB desconocido (Error de
#  establecimiento de direccion)" = USB\VID_0000&PID_0002. Lo que se hace a mano en el
#  Administrador de dispositivos (desinstalar + buscar cambios de hardware) se automatiza con
#  pnputil /remove-device + /scan-devices (Windows 10 2004 o posterior, requiere administrador).
# ---------------------------------------------------------------------
# Un USB que falla al enumerarse aparece con identificadores distintos segun la version de Windows:
#   USB\SET_ADDRESS_FAILURE (Windows 11), USB\VID_0000&PID_0002, USB\VID_0000&PID_0000 / USB\UNKNOWN...
# Se reconoce por cualquiera de ellos, o por su nombre ("Dispositivo USB desconocido" / "Unknown USB Device").
_FAILED_USB_RX = r"VID_0000&PID_000|_FAILURE|USB\\UNKNOWN"
_FAILED_NAME_RX = r"desconocido|Unknown USB"

_PS_USB_CHECK = r"""
$r = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
  Where-Object { $_.InstanceId -like 'USB\*' -and ($_.Status -ne 'OK' -or $_.InstanceId -like 'USB\VID_09E8&PID_005E*') } |
  Select-Object InstanceId, FriendlyName, Status, @{n='HardwareID'; e={ ($_.HardwareID -join ';') }}
if ($r) { @($r) | ConvertTo-Json -Compress } else { '[]' }
"""

_PS_USB_REPAIR = r"""
$ErrorActionPreference = 'Continue'
$out = @()
$all = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'USB\*' }
foreach ($d in ($all | Where-Object { $_.Status -ne 'OK' })) {
  $out += "CON ERROR: $($d.InstanceId) | $($d.FriendlyName) | $($d.Status) | $($d.HardwareID -join ';')"
}
$bad = $all | Where-Object {
  $_.Status -ne 'OK' -and (
    (($_.InstanceId + ' ' + ($_.HardwareID -join ' ')) -match '""" + _FAILED_USB_RX.replace("'", "''") + r"""') -or
    ($_.FriendlyName -match '""" + _FAILED_NAME_RX + r"""') -or
    ($_.InstanceId -like 'USB\VID_09E8&PID_005E*') ) }
foreach ($d in $bad) {
  $out += "QUITADO: $($d.InstanceId) | $($d.FriendlyName)"
  $out += (pnputil /remove-device "$($d.InstanceId)" 2>&1 | Out-String)
}
if (-not $bad) { $out += "NADA QUE QUITAR" }
$out += (pnputil /scan-devices 2>&1 | Out-String)
for ($i = 0; $i -lt 12; $i++) {
  Start-Sleep -Seconds 1
  $ok = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
        Where-Object { $_.InstanceId -like 'USB\VID_09E8&PID_005E*' -and $_.Status -eq 'OK' }
  if ($ok) { break }
}
$out += ("AKAI_OK=" + [bool]$ok)
$out | Set-Content -Encoding UTF8 -Path $args[0]
"""


def is_failed_usb(instance_id: str, name: str, status: str, hwids: str = "") -> bool:
    """True si es un USB que no se ha podido enumerar (lo que hay que quitar y volver a detectar)."""
    if (status or "").upper() == "OK":
        return False
    text = f"{instance_id} {hwids}".upper()
    return bool(_re.search(_FAILED_USB_RX, text, _re.I) or _re.search(_FAILED_NAME_RX, name or "", _re.I)
                or text.startswith("USB\\VID_09E8&PID_005E"))


def _run_ps(script: str, timeout=60):
    import subprocess
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")  # sin problemas de comillas/saltos
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                       capture_output=True, text=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def usb_check_windows():
    """Estado (sin permisos de administrador): lista de (InstanceId, FriendlyName, Status)."""
    code, out, err = _run_ps(_PS_USB_CHECK, timeout=30)
    if code != 0:
        raise RuntimeError(err or out or "PowerShell error")
    data = json.loads(out or "[]")
    if isinstance(data, dict):
        data = [data]
    return [(d.get("InstanceId") or "", d.get("FriendlyName") or "", d.get("Status") or "", d.get("HardwareID") or "")
            for d in data]


def usb_repair_windows():
    """Quita los dispositivos USB fallidos y vuelve a buscar hardware (pide permiso de administrador)."""
    import tempfile as _tf
    ps1 = os.path.join(_tf.gettempdir(), "s5000_usb_repair.ps1")
    res = os.path.join(_tf.gettempdir(), "s5000_usb_repair_result.txt")
    with open(ps1, "w", encoding="utf-8-sig") as f:
        f.write(_PS_USB_REPAIR)
    try:
        os.remove(res)
    except OSError:
        pass

    def q(x):
        return x.replace("'", "''")
    launcher = (f"Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
                f"-ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"{q(ps1)}\" \"{q(res)}\"'")
    code, out, err = _run_ps(launcher, timeout=180)
    if code != 0 or not os.path.isfile(res):
        raise PermissionError("Reparacion cancelada o sin permisos de administrador." +
                              (f" ({err.splitlines()[0]})" if err else ""))
    with open(res, "r", encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    lines = text.splitlines()
    removed = [ln.split("QUITADO: ", 1)[1].strip() for ln in lines if ln.startswith("QUITADO: ")]
    errors = [ln.split("CON ERROR: ", 1)[1].strip() for ln in lines if ln.startswith("CON ERROR: ")]
    akai_ok = "AKAI_OK=True" in text
    return {"removed": removed, "errors": errors, "akai_ok": akai_ok, "raw": text}


# ---------------------------------------------------------------------
#  AUTORIA / AYUDA
# ---------------------------------------------------------------------
APP_VERSION = "v27"
APP_BUILD = "1.28.1"   # lo actualiza build.py en cada compilacion del instalador
APP_AUTHOR = "Guspan"
APP_STUDIO = "Habitaculo Perfecto Studios"
APP_CONTACT = "Gustavo@com-3.es"
MANUAL_PATH = os.path.join(APP_DIR, "Manual_S5000_Manager.html")        # español
MANUAL_PATH_EN = os.path.join(APP_DIR, "Manual_S5000_Manager_EN.html")  # ingles
MANUAL_PATH_FR = os.path.join(APP_DIR, "Manual_S5000_Manager_FR.html")  # frances


def manual_path():
    """Manual en el idioma activo del programa (si falta, el del otro idioma)."""
    order = {"en": (MANUAL_PATH_EN, MANUAL_PATH),
             "fr": (MANUAL_PATH_FR, MANUAL_PATH_EN, MANUAL_PATH)}.get(LANG, (MANUAL_PATH, MANUAL_PATH_EN))
    for p in order:
        if os.path.isfile(p):
            return p
    return order[-1]
_HP_LOGO = (
    "iVBORw0KGgoAAAANSUhEUgAAALQAAAC0CAMAAAAKE/YAAAABgFBMVEX///r0/vjx9uzs69zh8+vg49bP7enJ4NvV2MzQzcDE1c7D"
    "x7270Mqvzc64wrmpwsK7ua6wuK+nurantK2trqStpJiirKWhoJmVsbeVqKeYop2KoqeWm5iWl46LmJV/l5+Zi4CLiYODj4uChH93"
    "jJJ3hYhxf4V3fXmCdW1zdXJpdXpqcW92aWRnaWh0WlVmWlhcc4JaZ25dX2BQX2tZWFxaVFFPVVtEVWNRTlFPSU5SSUVPQ0NES1U5"
    "SFhDRUhBQkZROjpFOTw/PEA/MjY5O0I5Njo5MTU4LDAxOUYuMT4yMTYwLTQwKzIpKjUvKS06JCoxJCouIyorJSwrICgmJDAnIyon"
    "ICYvGiEpGyImHCQmFx8kHCUkGiEkFx8kEhofJDUgHioeHCkgHCIdGSUfGR8gFiAgFRwZFiIaFRseExwdEBseEBgdDhcZERsZEBgW"
    "EBoREB0bDBcXDBcaChMWChMYBxIXBg8XAgsRCxcPBxQQBw4OAwwRAQoQAAUHAAoEAALwWZ2/AABeVElEQVR42nW9B0PiyfK2jQEl"
    "KKIiqAiSM5KRjOSMSBIFFQPJHBiHoPDV37t/OLO75/0/fXbHPbOzM5dFdXV1pabdkFWtVirFSqVKfc3ni/g7k83PVjaNFU+nY+Fg"
    "MBiOxdKZbDoa8DltNqvd6XLjp9LZYrFSvbm763bv7uoVrGq9fnNDfr9Ks079/vlsvlKv3921e/fPb9R6f+//Xb/I+vzX+k3++v1F"
    "rd9fv7HI19n6/v6m4c+ZQYN6xpzFymARavy/TDoG6BiYA4FAMByORoM+p91qBXIgSIAJ7l39rI4v16lkqlikoOvVYiqVrQC1flOv"
    "pKOxPH7/eoNQPz/fP1LYH/0Pav361/r8h56C/U19/aK4/0J3Onc39WoFwoW8sPKZTDqT/lmxfxaY3W6XEwsiJsiuQDhTrJ41bm7u"
    "blP+ZK5av7lN7q9tWNN5fPf4LX0qlSVK/WO1GPZFi6Vivliqt3rd5+fH+4dHcP+B/h/uv+CE+s/XH3H/nkHf3jQh3yIESj757A9z"
    "LBaPhYFJCZdi9rnsVotRr7dYrHaHOxiKn1TPzuoEupfa395W+ir1W//2MlMezpegZ9WsZV9mDFGfXiUbcIWrlJIUK/W7VrvXA/UD"
    "Efdf6h8l+YP9P+sfbLJonWa5XCwSJQBcOp35kTL0Ieh2EaWlsKHDFotep9PrjVaHOxwv1BpY11fleqN+0/WvLbO4mkyxnLSINMel"
    "YonodT5o9xw36kQglUzAF6tCy6n9Uqo3CPfDPUVNwN/+Dy35Ue3/C/qblvT5olBgiJZssnQsSm038n8DLju1nHabxaLT/RB7wrF8"
    "6azeaNTrVzbhviXWrN8mlbwtzVEaSh/MX/YaJWpjpDOVdhvqDLWrZIKBOFETiL1I7Ulgt3r3988/2P8I/NcP+/9D1D/QZpXWHqP0"
    "F2JOg9QJ6VIK4XZarVAHnUqlVKrVWiPU2Bs5LpTOWq1W4+zs7JYImKPNFHOZWChy2k47rfZAhWy7PJFBLFO5vYNKZACdjUYzJfw3"
    "lXQgEIVssBduGsB+gil5hHY//sj7XyL/f+gHxU1TyrSemaRBHQ7ALtjtriBRYqdVr1PKyJID2eSJ5Eu181rt7MpmPkw16/WOb5PJ"
    "3DqIJaPBWPGudRO16I1uWItqPh2FeQynKzeNG+wVQOfT6Xy1cVMJ2ix2Qg2TQ0xhq9UmO5Kst7/rr578C/nXv6CBTdMag0Sho1HK"
    "RAQoW+Zwu6HDIBaLxTKpWmtyhCKF88v2RaNxVi2bl5ZYu+5mpZl1aDRHpymf0xnMQ25RvVrrgrGr4HsPBNwBQN/c5OPxDGxSFsz1"
    "YhSfnSMES1qq3+R8gSxM4GxTPjz8m5soyf9uyf9Cx09KkAz2GlGJWNBhNRKV0KkUYvHenogiPjouNS46V8mr2ztocm57bp7OPcil"
    "UtFs7bJ3nbRBwEWcGymdXO0GZ5ZYHZfLTbbeDWQMSQO7UszEAi6XJ1Iolapn1aJNZQmXqiXC3eoB/P7f4P/alZ8U9+//Ql83K7ko"
    "2ULktAsHrDoVJWCxWCQSSTUmbyRRqjWqkO/q6raFaGzZyuVKDiJJCDhcxXfh1ynVrgoEltLJ1K6betpld3jcTrszXMGhk49niyVY"
    "aKJ+EE28UCpCVUqllEWlC9caxHSfUeIm3PcPz39V5d/W5P8n6eYPtJscHRYdBLy7uwutkGsMDi/UuESMbqluW5qbW+QeNYv5VP74"
    "+Piy6bPo9IFq66LuV8nk9mq3/ZzTieX2Ysaq0zpCQafTnYYxJea0mCWKRxnUfOEkH/QFMielmAWSrl1UiREkLkCLAieKcv+PuP9j"
    "/v61E2mw/sU0DmarhajE7s7uLpRCbnAcRY5Pz+rNXO7srFov1Q9X5+aZkkgKXkew0WvdXdmUMqUL0K2gUix3Nh7uO0mdWKYPxJxG"
    "x3Ep5vP5bftYZlswCK3A7otnKE8matHZY6Vq2qZ3xgFNjvwziAVOQKtNCbxVL+eaPUrg/1ISQP9jrGm5SjnlswFYRkQMYrnB5Akl"
    "Ti8uGmf1JI46XQYGoZJxaTQHx8lDm0XvqLXuWldm8Z7MUYL1C8r2pPbqY9O8L9yRaa2BWOL8sZ607W8vLq6tbGwrdC6H1e4OA5ly"
    "aaI6pTF8dgb7GMDeJh7LTYWyMDAndxB4o4KTI5lrkXP+48cI/o+wv2hJ/6ENSrGHXQcJaw48oeOTWukEZ3T9rCmcm5ubl1fKmVi0"
    "+vbQu/VD4WWGEuRxpdvdFZmq7bteVLkn08fu4HawBdjF9uTVVdImXF5apNH5mzsyAV116AqF45ByBlY1C70wxs5qmYArVroAYhYb"
    "yekMZLAnz+r1YjqTSwV9wWyNnJdPIP/4P6hplJ2AYYNKYNednp7jDMBRi219U7/aptFoC5qYH5suDUG0/Ap8GOrCU7d7rdsVSBzV"
    "7tP1oWJPLLeG006J5rgMAW9vC4WrS4tMye7yjtW+Reeuru7b/MlUKh0LBmPZjE1njZ/VstFg5rx9l8bv7ICZdaWxcUqlfBS81ZPC"
    "yTl0u55O47N4pCT+391Imx0eUIkjmIkWpRMK4b4Ov8lNvRmUbEkOjg9xhBtjZK9E9/l8npxAdyx8vshaub9SrK3xxVCLcLV2/3q1"
    "Pzc/P0/fFHANkZJdoQzGHQbN4tzi8uqaUKmz2F3hbM5ncSUatXwsVrxol31Wi93tdbmC6RNs+JNMNBDON3oQcq9VCdphbC8viYfy"
    "8V8bQtNoABw5xllXKpIjrHFFdGJOAsuai51c4lu9Mu/DmIS68OCTik0eoJ+73TfbDl+gDtwk15YZWxq5XOtuXvnN24vzC/MLzJ1l"
    "yUchZtTpo7mg3qDZYizOrXA2d2V6a6hY9jsD+fNGKZs9a1TTPrvVXaimyRl5cgLTmEkUzh/enjspXyAeMB0cHZ9e3hNF+aMhP9Bw"
    "J07bvTYMbqVIToO7qzXoxLwEzr7PGTq77WDP7UCq3u5d9yGlWF/naQD9kiQ/KdYH0laJ5ihrEcvMirWluXkGnSeSS9kLmkw8btVZ"
    "YjmH1pB7T0hpTL5YKd9jWK+vk4HwCXY5PC7YWpfTFYe1hjHMZvPE1z1/eL6pXlecao0ncnR0dHr5cE+dO2+//kVNO7/s9e5ad9dJ"
    "XyBNriA3176tLfhsxLNTOhqtbvvavLG+LvB2u93HimKDsy7y3AwO11ZXNnfJDrx4vDo0C9dWl+bwrXLlYu3RsUNz4AqGrQqdNZ3z"
    "mAwyWyq1wVF7QyImV6g49EfzjcuLShnXOJyR7nCiVK/ArsRi+erZRa9VjrrcoeOQQQMpAxm6PbPfFPavGTWt3W7jxnVrXl1aXrNW"
    "q81yrnGJX50z4xjfNTa6T91bywaHK/A8d5/7HfMGh8NXB5v7S3SmRLa7J3Vc+VcXoU6LC3Sckwmr0R1PhDwmqMYmS2HNZbwuDVes"
    "2FcprbGE6UCzvLy6rbClcrko3JNYBqYDdoVcSdPxROkCRjrntBgNjuPTI6gz5UkRSVN3hh+zTahpuI3ig79am4OktkLkAhi/vr1t"
    "lFWbWJpa97n7ZOOwOVuObvclpdjehtT3jMGgXOM5de7s7Ai3l2hkzTMkp4UsrK8P0A6PnM+ns4T7ZovVaFjf3VvXWZyxmNUk57FZ"
    "LM6GUHUYCMABzsIfCePUwYWmWqu1borFatpqMBBVhtzI8UgW0Y+3+2b59oFgE1nTbgh1t6nABuIeuCw2i85Tv4W6mNfW17mS2tPT"
    "07Nvg83macM3V8KlJQZ3c4Mvd1SvYI3Na8uLczRsPCwu96BaPDvzOX3xbMjrle3y2currLWdXZkRPpfHZglmolaToZQw8Bjre0qd"
    "zoa7By4E6XA4FMFF6KLV9Fu0psjxkYMwt6nT8eGhR/34fJdL+Q/9xccfalqJMHduTxwHB8d1875CITNVO927joWDBejuUz+5zWZz"
    "9vTu4DZ9galRrq0LdIrt1dVlosYLXAlPc3TkMRxEqhddu94ZSCQiIa9gXSpfoLNYG3yZzFRIWHWHNrPFYtTawwmPVKRUSkQylSWY"
    "qxBHKhLPn91e5w5VYuxp+DXHp+dgvmjjWG+1L3pv97c5/6EPLkuR8qII9Fa802zm0vWnt/d208zf2eHLC7ihdw/X2Gy2KP/UfU2a"
    "t1fY7PU9tSNkMBydWtY4m6tzM52gw5926x2hYijkTRSDsg2FwmzzBUNeKZst4NJxxspETLlLzRHvsPhiOa4SdrvXYXUaJBqpXK62"
    "BTL5TDxxUiyncimnTgro0/Pzc9iWC7LwI26S5aQfh7YvXTp/++M+0egHqWTS74u3brvtW/PG5ua6JNHpdp/90An2lqvz4l9dWlpm"
    "czibe4bE48P5rW0VlmKBgl7gnp6cRK3uSCEUClmVmyzWMmuFs7OvqxrXOetypfYo4dAYrNo9zuYil8vbkxmNpnjGE/C5I3aZWiuX"
    "KnXOYCwRCdr1+nDaewDFOMc9o4a7HLk3X9zf3zZTuFE7ETXpYRf+OdFpB0GbjShyq/PUfrJhm62LEi+ATlHiVQcrtmX4dxo+TgdJ"
    "6Dp1qFhdBC1RYlhGSemig8MifhIJRcQrbMYiDpeFBYbQ7pKajjw+W7QcdITtRqtaMM/i7+HsZTpus8FoQK9QKbVGo1oqlil1eqMW"
    "frC3cArFOKtS4QcY7Av4YmX/4aHPh5tn6fKNIM/8VUB/JRUyKLKh0XnqPfu3ORzuVgjQgyvhCosJTXaFrVJ8akoWe11kVqwSW7Gw"
    "JQXT0dGByRE4FK46g/Ea9HidxWHTWNjP9HXOXi9fzTr3t/lwS9Qqtd4VUPKV9oCGuxXMpgHNgdTVeqPDsMXnE+ddpbe7IpfkUM6f"
    "4CjG3fm500wlD80qsxOnTu3h7fG+9zdM8os2TAr58II0gO4+prbZgPa8dF8P15aXGCz2pszoqUHNYMeXieNGhCw5ODLao+F4xOvw"
    "bs7RFqEetXw+tM5g8LboIo1GwmWaKlGbeW2RQWew1wVarUyqtft8qXjIYXI6Lc6Uc2EdpGqjlnvk0Yi2RGq9xWmVRsulk1I2GkOE"
    "Cn6832yGKTNbYo3Lx4deI+P3RWt/gg200ZVwg8/na0qwbe1rIYvN4Wnz3Sv4/HMLXA5nV26KlP3m/bWlxXl89DhAjo4jHqs9nCnk"
    "I16viEunq+2ATlTt60zukVQbKDhw+Pksin0Wk0lnstdlm+tyowc3/Fwk7rLq1Xpr1MWmi6AzfIbk7eMSh5/RCQXaMtsO/bY9ud0d"
    "DLptNvP+vs4XT5cu73vw4rI+s8oaefwRNm34qgL0pjTx/PLy8Gomiiyyx5L79Hm6xLDJXt+VOxW4as0vLNIXto6ISUokQlYnIjaF"
    "eCi0x+fjl+gC2fagKJVqvNZo9DbpT7osFuXOBpO3JdiCETHFSwWQlONxxH+sRmsgIFXLA3knvPez2knM63AFHSKJRqkwm5d4BqMV"
    "l+KgymLWBUoXbUJ81jgrBq1Gz+nPdeaDNhjMdp8XsddXHOZ0Focvt7riHog0s89aWaW8ipmFk2CvIFpTdBldsWK1kA9F+IuLrOXl"
    "5ZVN5/PzXesk5vRZfYf+nH4TH55KJzWFPBKJKVEqhAPpVCoYDrqsIa8nEtYHAvl8zK05KJ5kA0GXO+W2kj0ilzEYUiuCRY49pjdW"
    "7bXrJMQYL52DvHhCHeuterVxTxsM/WsczjrPeNMfHhKRMmHc1Hp36aSc8m8vLRJiYhIWGFzNwWm7Be/GxhQjNHeWh81g0NjzNBp8"
    "jw3Ty12vqt3kcFY2FT45Z53PUTt9gWbZ4/XafXphIKokdsJmhIUrBK0+X74UdmgcwaDPHgsGoi7X0fH9fcEhXuc5Em4Jc2HrtIGo"
    "TzyMeKIrAct90b5/fOxVyrlkNFOnDX5dYffBdwt0Xm0MnOUaIYe/JzUm4R0vz1FOBY/BPYANhewjmXw25mTR+C7ELPKJeIRBY9DJ"
    "N8WiS+CvOhlMaBGLJVTvynfXjc5AoFPxeOP6nbXlAIcjgqFQ2n2lRCjg8/lOzkKOAxKHdbvkRgS1PJFSvZM1Gh2xRFFr0MiTuVIx"
    "HnQ7HA5v4YKC7t1l/P5kOn1ySRt8dfZXiKHTRstV74Hn6FixAjnhykQOafoWSI1SgyceD3kdRyatWqvmzM8z1Z52rVQ4q65zBUx8"
    "ArjghDq55PYCmza/uLwi29OKtfGsMxnsVEKhhMslW1XRdzdhAJVOnbPw8Or3BSoXIe+BG6phxKZEnNDu8DbewnqX46RQNzo0YjOO"
    "1ij8kgiuBReti4uzPAmcBGJnOGVo42tYM9iMdbElULzt3BSzlHWb+zFu2Hchk9zoyMVCHgfxiNdXFulYbHmj3+2dGEyHTnfj5Nh7"
    "bITbsk+2nkgi5W45Cs9GXSAVfW3G4+ktD64oLI4MJ4lKSPdOb5WHyWj1IuI1GBzhjICmJ/dhu0tvGAWMLlfppGg8kEiUChW4D5Ml"
    "6oAs4oLpC8SyhQsSqKS97sMdpvPgJiuNgXK5cpLcp3YeQouEOBJPJKxqq6Ocjng8IeYCj7c4j3MPjux6+/muGPHgzy+nC+6sT8ha"
    "3A9pDImCR22I2PXK9U1LOVDOneSLIp7UUfLtyewRE4/NK6WUy8po+qwd8Ug0GldYPc82uuxG+S5DMw5Y3cFSKW41SI4iBrVcSbj9"
    "qTKJqCECHStdPlJBVlpzB+77gXGVs74rtebK1bPDRcpUMN2lTDQSicQjIavabsrF4h5vyCB37M3Pz/wOpvehfVGL+5PJcjobyFl9"
    "aZ0u5g7m7jLhRMii31hcl+2IxSqnLxNSy0WyqDMQbWW8DrdevccyRovnlxGT4ejIG9BL+fJIzi7akhzVZcZg7KQUNmokJ78eT49M"
    "GngnOrPFl8RlIVsl5oPEKh9oz1ls3Ef/GhREYMgA2r84R9m4+V3HceLI4znyiGRWUzaWgB2Q8ZP+OTqXx92SSCQFJCC6QX/Sl8rV"
    "A00dSyizBxFVr6YRr9kVO3Hw89krG7v7lhP7jlgbcEVTNxWvw6NX8jeVvmCsEI8nvIl83qi3uBPXeYfjwKti2APpwpnXJOGmWogN"
    "vD14RGq1TqdYtZdOLnrwsdvkAvZAy9++DDrdJNwjLk+TbzbrySViwijsddOR98C4MrdpMcVjRU/IQact7qsEcsfp8ZHXXXsrO7cX"
    "d8R7+ypn8kq/u8bSx8MxRNDDiXzKuKdm8WFJOBsbOrncUetHA6nczY33yIMMEjB0CNEHg5GzStFhtAfzTcQaDKYNRiBfKZy5DFtc"
    "aezsvBF36rVa7f7qPM1+hkhrBrG0CKGmeeu35LpFzu91afD2tp5cnqMWDeBzHK2DTaOJEYDOFrEV8c98n8HryqQy4VBYJ2TRGGwc"
    "Lqw1WSqoMYVc8WgaMd1Yw8SydwOLrHXcI3aUu8xTREQo6PpRxOEbDCZyHuSLUyQcv8t6EQ05uQl7DJqDHY6zWK8WvJotCdcxLLm0"
    "SEDI1ohNIEHtWMAi2Dq47F1e0kwVct/qKFhsNldgzNzdpVZpjDna3I+0aXSpiM6xBODG4ACUqEMBq8HjaqbSwYR6bnGRgQ0wR6Ix"
    "0l+hhHYHOZAKgu13psV5ZsC5Lje57PJ19sGwc7WPnGPurhpKmGTl+juTb9XpEbuJ8kvjtD2IfIzXa9Acp/XGQCwG7djaOqi5EUJW"
    "y9aoHcSII4MV9FkQxLq/vLygGfJdeEov5hUmjphdayaTXKUdEe/tR940GtfocSPwU0LyohdTS50HAV89lQ2Gwi4ZHJTFRSgBj284"
    "DbBpdG0wg7RsJXHEWVjgxJxR6yAW07qOgradZUswXe7UQyHNjiV/K2dIkX8yqtncRlTljmUJtMZw//l5eX5+eXqMYyxkVKvV4hWC"
    "PM+lbZSRTkC6IpzFKVOrAfrp+f0ZgQwW/LjFFUvAv0076FVdm4u0P7pN20u17rENzk7scIJtprCvHi0G8kZxJrjOlkAXDRrrsQC/"
    "dNMi1jtjxfb5pXaBsRdzZYKDWMXkdYj5HI46kynf3CSwmcXBnM+otnaOJUzRgX1zxYE74o3HIxW47xsXsBC/Lo8cuA1rZRwKmRc5"
    "mt+vZHE5KGZzVUBfXNA08QGy0x3b2iwUILH5hTTNrS3ZcfIXaX+EvaJP997a2Zgr4GTJHGH/WbDqrslpc0Kfzumt3SGyGJknUbz1"
    "3d0dWLmbtlEaeqi4ctFBrOgIeUS76yt6u9bu9IULp0qhKwptDt42vCaPRsZZUWdPLrqOA9GWINSrNS4/zl1qqVwt26AUg+u5HJpo"
    "umIWaTz4eySGjY0otd8MBu8p8846ftH81oHCLKRJ3hXLO4cpO3/5R0sWOWK1s9irZ1VztF2D138TbQarWhqN5ddHozeVcNh9rIaq"
    "cPhLi8us5W1zpTEaYeMAOlV0eRNVr924zpOTu5XVa1TbowHkz26LDsS8xRscbaFUP4sYJJIt+eXFZcGN7SeXbVCnBffgtJXyS2iu"
    "Isk9EgcEkZuHe5pUH73pXCfNex6HBG5ccpu/TZNcllNi1oYt5ZKxKOz55ZW1jR2lLy0HqDbhv83dFAv6hT210xKN3lWQc4yUu8Z5"
    "0fIcgd7ZDE/bjVggmgF01RNx3Iwe03TZDvwltcppijSqQXc0dZt1mDSOG5dMHUxlsl5ceHieXycuPSyGEro5T5ATWb9iTcKdD5Ey"
    "B1x2WyQU0ijR+HJXppzzq/gHv5pv963kGmttbusy93rlA7YlFrJyCDbcIBaUnmM1MubV0VSOlChE4gauz5mM3pURFw+yNjPrdLUY"
    "AUoBZyExeq7saYO56Guq4S0INp2D4LxIJZTJVDolt3XrQ0gsdxt3GTT2l8FTJl2uNGoRxF1O3dBlvXKDQmYeROK+/WWu6YNLTyAE"
    "VSVX9Fb7rJCI0OaW5UFcIRV8w8VV5+b8ant5ZY57Xsb9A0kT1kaoVv9R7kXiW8+tW524IKZy1ZvunYhv9TtTwTskeoOOVdaSRSQy"
    "FeBRsA2llJE/z3VVUoNcw+sRsDg6n4wND9Qq58xvRfWcQCBTvk17jVpNs3LWIlfWx9NIxIVkIIVMvAjDadanYODLe5vBLiGbVCKJ"
    "mWoigigvDLfE4vTZzELDxXWn1+jsL7MWGafN2yubzXfo3DXWsvVOYGeRkvY82ZTrzs5w8P58V88XAwybj0AXw2Etjb5x6PLru/m8"
    "13Fs2djYWOT7rIGr8nPi0riywVGmkG28TRi2NAY5b8XqKjdvE16DnOtoVJFzvv91EbbqtUCGxcD/oMuPWQWLqYkksp3CwmYpk6cS"
    "e3GCjMOFqQkpcCFT7khr153nuxfzMmNpIXHdkTHXZU6b1XBWLufKUe3m4j+Ge8N3/fTcrbd8czREQAPddD12op2n0ZNWn61bzAcd"
    "x2LEgfnLO2KhQuerntvXV0RunzuarhQjDq9GtL4izxZvnuCa4gqZqJYavXqUIBuJkYNg2KbLj9qlh6k5CnkjJy9HtL1KOl88yYe8"
    "iPIhXHZBO75M7e/KFOJNEaJhL4gsrTKW5r2vyXWpjCf2WbT1crPZDDgzQSU53ucpW7Khcsbu7ttG8NsyqW75Jn/mZkpjPmfQ2SkW"
    "w55j+8bKLoezt7KysblriXtEhoemLxjINIteOMxuMcvSLF/fZOwi3hYv8t6uurVytV4vp6QMXYbVq9U+DIZj75HX7h46aDrEPqJe"
    "3KoRNGtctNq0wcPV/gZ/h7+xlejcDrrtK+Hy8pxpEJPxtCKoorZ+i1xirpzLNdP6FQADe5G1KRQrrdm7XdqiLplD+U82U6zFds2+"
    "qL2bqwS8kfTALZsXL8Fd2uSIje6bTjkZCLoRb/SajN7JANeXYDQd1CIp7PlqB/SkyEH2RzEuf12cX17UHjUHoSOH1hgdGWj2bCqI"
    "YOopAuw4Wlot2sdDR4GoLuLmR53rwdNdx7y8TNMMmiLBTWAPaokotxOpqVwuk2uWLRwi6PlF1trGGoslL3rlumAqjxKfh4+0eN/s"
    "BHSm4vYebyqmARp/c2Vljb+7t+B4SllhGgMVAm03lG9HT5V66/m+BgV9DBvlPwc24ipb3o9fSPOgdKDW1nhCdilXcvUhmUNsLIhf"
    "W6pePLy9wYunfT68m1dJWJdHoJ/bFLRk0Akwg1Hnuk/B4uyqbT5gZyDw26aTT0S9uIRY4yJtUZr5vEQl0ttDrZRL8WXOoP0l3YR/"
    "zplbO1yjb6GeQY6rbyhoZO8lM4FqNe8xuSSuXPbmnsQvLo+PyUmiV4tZBHl+6+jjEcRkXZzXJKEjEi28+thadNoRky0i/lRqtN/6"
    "Hw+00fMbuQEA2vPUee+/v5qX6XO8fnOgXQ/4OPZ9mJdNpQWXzCSkXS53OgE+la6ABSRH6G6g139+uquX0ru0NX5SP0h1XREPZ3Fu"
    "za/W2R6LRoHIa5SL6Hx9LlCvJtwG9ZbIkUIhxf3nrxMHkNXqXRaAEYE1RGoXEPKM+jIhKXkWvAea6w8m8zheQAr9hJQvoN7so0/r"
    "Pz8QZxqOqbw46I/6V/uAZndv7joyNmvdvc+ULs0xdpUkck9Rl687wT2S3cfCnzW3Zknd9d97vcDc3AqM9tP1S7Ue4dDYeqc9aOtn"
    "AwGTQyrm09n6avrurgAHVCKQwpF47sassMp67R6DOC0LW57jsNXqzvY+HhBRvzx/OJKcexhGnun1dEHwBrtI8rE4X3DCXDzQ+u/t"
    "VzOBZvOsty+dq0Ph8vwcoz2sx2LyTatLwTy+WoPfzJfpSNp1ht3N6FZ/qOdZOypk6HudCp22goqbMjJN6cCeceCy2X2H/YzDajDl"
    "w/qVRWUK2e+zkMkg3dLc3976ULsAiyFizpPM45a3Bktp1crlxkCxdwlP7tEheTMsLDATw8i8qn7z0LuplmaHIsKhtH6/9+JfI9Qc"
    "WTCHEM0OizFPzx+mck4XygfM7KOOcHEZTr1AaTn0U1uy3HwZv9jXFueWwL28Id7f2di13ud32WKzn+zYs4fvW53y0Ok/fE87TAZT"
    "aTK+0Ytt0Xwx7dJKRZqHe5dsZ08mxwV8hnx0cRJDxAx+kkiwp7SlOheNN4NhKNnyHp1PPDRLBVZ98HxxNgu2U9DPFDSTzebrAsmo"
    "Uy/Ts+YT20u6Zg4lbjbO0dM+dYYvsHdVBLt82yH5sNGLb3OJ/PzSyuYGYqocY+e9Xuk8oRrz10cpELPYAP0Wc5tMJmssfTfuVopI"
    "0SZCR6ePbhkVld6kz5F425b3/CQeDsCFlu3t8jc5y4vLqqvbB7mnhbB44eHdMOeE5SrWu+/PbSqrcV6ijUb918NVFhH1plgPM5G0"
    "hoW0owGMiO7qOqDieF7Mc3M/2GpnjkqGUev9KSAGM/5ireCjmFtWpKgC0ouzu7uOcxPQ/ueYx+QwCVCZlbl5J0H835+XYTUp0dhd"
    "pxNiuujoshongUm9HKUbm8SM0Odpq8l7SeykcBx3bBkkC9FMNoesXb2Hgs+HRjYSoY3G4yvFCiwYLk5sOWyyX+Uy00zvg45ueUmW"
    "Sq4dDMxzixT2Iv0UuV0KGJm6p1a9N4gKl4GNpAwVwFnRlfv9d/zWL85lls6a9Hdx4TNsMdUoTUxXu8/DUTdshYLs7XJIxmCBITkC"
    "RCzssiKDId7jA3mBgeiUYYF1KwmflFxcpqHPY2RJCSJZdXzEcZwykPT14fYKi05drLhKvc2isJrnNO+3ldSVZXlxe1XzbltcnPkd"
    "K4UbqnaXMN/fd7s3N51Yan+ZUOODwKGzpgo2B6P3u66Mxdj0JZO9sFerkWxxXShlyneHtwGjVq9Vizj0GXLk4SxLNAM7UCYjlo9E"
    "ZxfYzklkQaqJB3hMecEZY7JLKGEhpcI4eWPE/zindXI+FWLn7Jk/KBSjdFB7uCh5v+kg65XSrcxJ3w6XfqhZ8X+gn59RQHFXj3b8"
    "OvHKIiVuOp0jRmo23X16US8uy1Ctd1GMmA4MIq67Xah1UkYZrlFaKYe+gGAgkyBngEyyAzLZ3gx5nixOcnzA4O0xJQkXR3DK4N8W"
    "y6QiuJkLe0n5AW7j5VTAqZfLj7QShBuvtjeEyIYcLnEfrl+jYqfP19zmvfmJlSDQy8EZNOSMwlyIunub7iQtWrtlA6KGxFk7ShUq"
    "Jl2Vlpq9q3aiHhTHg1RkunxAWdbm5q5ULuUuzNMZdKYmMZMyNAPIYjaSJfSFH+oF9eB0iy4JISFiGJ8uSFsQM3zNGJALFwh71Gix"
    "6+tc0iyKvF5/vvWutuGXbfIPV5nnt52ybjfriyo4l6llYpOBvey+Q4QAIQcImtKP1k2se+ULk3MSKWgEW5c3ZErZzuaOtduLuoMo"
    "iIiEQpHa77eMboOzyReJoMsMgnz8UM3GYz9SFsNXmiH/UK/n+hqJkc2U18bDowVjs9gsx4KIfx6XMrD2xSjNGSyjdoNz0Lnq9Go4"
    "G3Ggc62r9MLtbVkl9mVT5pXTq9XFGfWyo/UXGpXb3XbrNlNOpa6uys2n1yCUm8Le3dngsDaM1VH/471/efn4+ZXXbyJ+xeOzkU9g"
    "MthAPssiduu2U1LmLP6DPFss39BBx7Eeaj+NTQv2cjnlcrhDyOwWUXrj8zlpRtTsKnY2DM/NzlOto1heQarItb0IP/VVvKzMxmys"
    "4872H2h774bSjqcXAt276/bcsDdwW5vX1y+DlGKFwl7b5MAc8Z3l91G/dvpYte8hqbO5zsQBR5AT7SqQw0DG/hOv02lExUH9Dzjd"
    "MvTwEOw9eH8Zaxb8qYDLG0oQG4KQmy/gc9HUapVSvLMhebi+fbl4si0zWCtcu3DOO7juZLT2kNfPirwK/0J3KWgkwrAP71utW/66"
    "2oIIMg7J69vrziCnQtkIcs1rHPYKZ1dlSz31z1w4SpC8ZmLvMZG3iTSKKCcPUshSEZDnKWb6v4VNNw49Eo9Hc/TyMtpi+Kymo8uH"
    "RpEUWFSLpLiUpkIQGR+o6LRz+9J+SK4ycM6IhXOOSbOcR6Ym7l/xDvb/QFufZtBEO57ue41rFm1+U0dO9ytCDeyyBfXJKyxEHNY3"
    "92RKCza5bFfAYy4gpUiQS0TIyMwRKctwwFAnzM/6g0xn2IcOyYHm4Gg4GXEZBlekWL/vP7eqpNOC2GuaeXVzZ2dzY+u4e/OC0h8h"
    "QgUsztqiYTrpZpA9jflXHUPFDHqRQBPtoHQaYZNGZ1u6O0ffQdQ7mQP2NcG+Bvbq6srqxp4YyXClVi3eZSPdAT9BczntV6IBN3WW"
    "yGSblLX+B/ovM53hHhk0EdSKheUG5no8m8tkKnfPcO1u6vD1SiXa4SruRJsb3KNu8+X5At40RL2ysii/stxO73D++tcOhuY/kjZ2"
    "Z9BEPQj0YFs/DbIW6btW5J2APVOSjn1nlaxtWBLUGiD/zObC801Ms/Hx512YQt5bp88tMBkUKij/pR/EhoeHGs1JxCPgqq10KRIN"
    "edLSUW+/958bpMeAllpbIfcWruel+fTeePcT/WCtLEo7y4vKm3EmeLhtGNmWfiSt/wf6DSavNRTKxx3oA8HGUTST9u1g8uoTUthC"
    "nU7KRsECmysJfZb32NrRr89+yaXe4yP5x8CayXj2lajKPAXNyQ6kDreAp9Xrwgw1CvVJIw0qnSptXFtaZ1VaZ59FQR8BetD+gWYt"
    "iiZN1fKSOF3372s//0Av6XrE4hHotzdodWu0rxxfr5HL1yJ9z0mor5qdwWAwHnf8+2tYGz4el8vhSo4ugrt0Xjt+P+q/f7yVRHMU"
    "8ox69iMM+J6IMduVvHpXhLIN/SYvFGJYSVkZZE16bopnDygI79F+mUkFCodrenp6H/QH5lX8HoiA8fqv41sda3E3ZZN/+v9Aq9t3"
    "P9aDQD+3JyrZ5/X2EhV2XKQjYXB1+9IfVd3pl+Ggg4oc4bZPtMWTey+DfDrX8WschhHsP/d6XjqD8Zea/IBjUqBGUHym4HvdypbM"
    "yoe3NPUwfDnSsJAh0kZbR/Ws3R/RPv2rlKj3gs/94eDKvEJ+J9Yy5+6l07lOWVaXNpQfyeVFCntJefcPNKh7E7P4s7ONAxz/W2HN"
    "yVrdl3f4h9dRm+92+IL6i23nHi/0HhMzttwo5+oD+lf/7enOQUHDBM6gEXAVafnzNK5kBi0fxLZ4TE3h6X3iYKaKVJsFOoGo+pXS"
    "SbVNe6TKJZCj1WdRNOZXrKBGY3N3ZSU/eHrpNHPAFn5coSKI3GSXZI2b1r+g22MCLcSJMluqQevl5X1425kOfPuq5JBAC7aCSqbA"
    "WytlSw8z6OeHrolOkJkUNQM6ITBK6TSG48swT6mLfhhkCBIJuaY11XCe7iqkaQGFnUWq5OYM1uMBmQsCzRPZc8WMU8bfg2HdXFkO"
    "DTpXOn0qmTvcvrxaW5q5n+IzAg3FeP+Btog/EP37WSwVavdeXvq3vdFk2lSs7qvWtn17PLbAe4nSm/PGcz/cJ9C9roHO/Au9sLBu"
    "0jJodM35e0OySH0XzpFR3jJt8Rz331L+/VOvXkQ7Galor5J4b+OC9jwgNR5wDRC2iMGFQXnJBotOX3YMr5M6lTwVPdw+fd1emq3d"
    "6h0FTSHfP/dGNvHj61/oFSU+BUC3epNUbjJu6lCWDGjH5WkCuZ+D3l/oHqB/Fn2eYzRyafPy01Hr7ExE7U92eCR3OHiGLVP/a0tc"
    "qdx0gU3W7GYL6PHrPoGmatic2XrKtr+2DM1aMoxvY7qO2oo0/fGrcIny9Jf4+Qt01BBf+gUHzFNncCh8eFUss34krbhrA3rQak0t"
    "tkkzOPGtCQHtPbnUbJ0Ytkr95zBp5HvrdjV/oOlcrZ1PowkS42dU4VV5lK5vFrvSiEG0xTWNH7gq1IFX0EVDmpFK5Gp7hkTRGBVW"
    "FDSuiGqEPRXidZQesZY049uy2hmURnPboaHiB3rj4r5Hbi3kTMQd4PblUHj5qiSHKNbyiuKm+wNt001vV1EvIoT18NY+5IaRRNJ7"
    "fw7DePTf79vSH2iuMaan07ihcR/3v143zwU0i7HXqkhqhi2HJDIpsC1lWDxSb9xokG2IeA2gh/5t/IFseGHrKP1RqWR78j0Wa3dZ"
    "OnotR3U6mft62zMxE0ECmqVtDzq3nU6n2yNlk9cdv/D8VQVfg1or+4CG9QC0c03o3MZ2EPoEW96LNw2XvRW573fD41+/AH0hobOB"
    "zGZKx0MR3fE5vkeCDTehOJdBdF0+jEnuNQiJvY0jLCcsXjZPWpCQtMUmRIfJOe3WtoOsuGh3k9g9Pirtd9UuuSa3Khh1XtGTsRe9"
    "3TbNoAn3PEOd6VzjtCYLX/3CGmqIVuAhkb8B/fwyg7ZYVlevD9eELgEvePkhFSUe79v958yYqEevIWIQX4TN1g4GWu/0Hv2U7+/4"
    "8ILUt8I2TgLydylTUihceDipCmk4pO62xHQ0zkiwpuizOy0y/gaHHDEoRdjlyxIXtdft9dHra9OyYyx3hMaJ7c9eI9jy6FWZBK2b"
    "6GM5FJYGBJpaq8L63dPLe//pZWqzTcvbyPMJnQJe+PJD5BjjUJjkoQf9j7deVcCaaaR10JUW+qSX8p1c4h3kG2Fz3BOH5t0RKWh4"
    "HsPGdb9L+hizaVyNfyJMFzQ05pmFCNzSGRxqgdrwNnjdXukPX5vXudvy6752gsDIv7Dpe77cLGadI9CWv9D7NwR6VEnDQxw1ha8U"
    "tCB2/6Dx3N/309otxwSAb92TLYqOjQR4UVD7/NUn3wqgTfhpDpuXnphMg5KJuxWZinZz1ZdBt0710JLWWBLLu6Blopb9DRb2HpPD"
    "4xDfib/L16av9llnzWiuiMjdq0I+xqlJbbWZkVgm2ElqHQoLA9va6n+g+3cWZXQ6Le8PLRR0/L7een+PSVE3FB8jLvzYzfPARgyW"
    "exAT3f90B78/941M6my+HRi8XlQkjoddgTKHFsGn/vMdeo8ga9JUCpNntahkm/i0EOvViMkxw15Hsb9xfzn8mrLZMtXMrUoG6J+9"
    "NgMn2DKnD4WgFkAfwjEiLt3K2s9G7A4zCqFvck1B74my7fuWV8Bgamqt7JiItBtfJ9CQqXvgEb2//bSrPo60DA7cK/WgKuUyJBdN"
    "Od/B1+VS2IiVO+yEM9KRhJjvSY0m1ypl+t11vgil56RqkzrS+bvCZc8rCs339ekni/gX/FfiZa+s/OFeWZ5niC0Ws1lYGB5uABr/"
    "W1lTUNDDu7vpNLUvDEwJtEh0ch/awgW8NJ5Ui9BphPJDcPyofR8cOCTvJNr1/Pj+Ppoa4cWuc5yvbpEmdKZlsE2JdeR0qKbfYrvf"
    "v2+UcDTmEyc03C/kJrQeHJ1+jpNCDvWxQUV2WMaJannbolhTWsSXCC38s/5gL7LEOoWwOPBvr1Hrj6QBPcnkpqlthQK+h0jklaBE"
    "roCjaHRWAjTMSJA7W4LYwCTvIfSH/om7bswo4sDu8lMZjbeuZdDlZ9PQ5mGKdKSSpvBi66P/fodmGECjOlZkiByf/xpeH4KZQEO1"
    "+fwV+fj1SsUSW7ZXAS38LzSLqpQm2Pv/ga5T6gFo34byZuoXbgNawGQaargEt57G9bNx//2x1/JCoBR0ZmSQlwlROuvioSYQzOvq"
    "K6dcy6RL4v33sYMfiLrd4Zk/nc3XEfRvn5UADV0QmR5GzcN93GGInFmLixzOBkf8cf06Se4s75v3C9f7RGf/Z6Gkc3lpuzJM/kCv"
    "rinqTzPoqU9n3HRObdtCu0igKfTOEmgHeB+X6tDp517LDToCLaoMDdIgIhkBK39+ns0jix9MylEAGblv1RrfWmGS9NhTMwBIZ3ul"
    "8T76fKjS0GPB5+9prTI+ZfHYcObXDUao9m678/pabh5uLO8cvypWKRMxU+x/1ho4O74f6LUNxQ0FfXMz8SmmesXEQqBFqKzzSgwa"
    "w2hcJNAPvQsXhzeDvulrREadRQ9kJoXMW1fndCjru7woRTyRkVT3lCG9jLEMuSSW4H7gxjUeIXFGFo+3yVPhgrSMiL8GFeQ4H3eq"
    "L6+D65z/yrwReVUBmhx8LDj7/4He2d5YW/sLTUl6WK9Pgju7m6of6ARygoapSzMeZwn0Y7thB/Q6NETe7cvXxcrdhT/IwEj62FvH"
    "bxf4aLxnDyLnpH9HdY0G49SsBtJleNOn7QAZ8Z9NVKZem7f3RQfSXb5IgFjLZv7l5fX2NZm8UngG5rUZNF+3trRMZE79vboKTcZX"
    "8K5t4K/96vMzkk31+tTpu7U6Keg9UeGiLdeYkOYcpVsIlT22GlYCDWzt4Emyzochoni3oBvr+uQm0zvsheQGb/apJnBe94b9Rj4d"
    "dgchbDA3MCGiSEl6nVpbR7/8fsXmHpAXaPOcjdig01HK0F6ocAxtlC3GjYrrNLMWWas/xD8S/lmb+80ZdHuaSQ1fo0PL9j6Bbhck"
    "EoP3sf8dBfT7Y/tOT9QX0MbRnYBO6vwoZebzBOt7OTFTG34zyk2eg9B7YjeYS5W7/f5dkUy/SJwgkghv74z2l5lQn/lwI0B8fQ7O"
    "6UZg0CkbrcrolcI4nh0gKyvIL4h8iuWllbUfZop2myx82a88P+Nse7p7Hg1xURz8QN8npAeFz6+3arb/CZPXu1NzKPVdd036vHkg"
    "rxNm8td62MYwRQNvLoPJpIkMQ7vJShnu9NNo1MWJmAjFYyd35BLwL2gOz+A7VKBHiLHCmqdvOEavuWgqammatZ8/Zm1F3FHNLWhc"
    "uBSs/Yd5h1Dv7FdenpF1Gb33GvXOa+rVsi2z70lPGrVQ5LFgMuUn8Ew/AC3nzBTY+NzV8gR/1Jm/znZFWYLvQPgNpWOAnjjEuYCz"
    "nMtmCXavlE2giOHkot0m0D/UJGtrPTzcXqZyGYsb1lEHYQC/L2VT/voxa6u71SH6FRlG5/YM+4+Y0cWFqDSRNKA/oQTNaIpAKwCN"
    "2riHhEbieZ+MRp8EuiFdn2EK9lCe/4dZwGHYcxzm+dSdKWhgbDy9sUl8yBcEm0Wk+Sr3wEZxfCJRKl38o9PE3nGNh7ZDFZ2Upy+u"
    "6cedl9whamcOZW9XwjViJVbF1dsuStvnOHbL2tLKxo+gd36WovJMUnIkttEf3QSSKkAL5KXeiWbLUPjsj8cE+q19NoPmEw1Z5/F/"
    "xMxgmpxsZmH05aoU0LkUibSnxj0xb0uehQtcKWbP3scj5OBriQMPbfs/0AYfkvcWlWKZZ92Wfw6Gt4c6W84vfrhWUNBr4krv9vZl"
    "6F+Z47t0CDRS0Dv/gX7vj8ajfvd2MO0qdwCtbZgkGlTx/HoLxT6JpNtVEXYdWYDepESNKMcC3yqYZ3sbH5+uVtxRKIQSXoecjyqW"
    "9b0goMmgl1b/6/ORDCqg7a9t/iCTONNBw++P2myH5tDVtngU8A2byVQluX/RUYAO0MLiEy5bd4NX2/L8nh3RaCJtCliIvxRNCrqZ"
    "exqPXsopbESldU8qkKAhLZE3SB3xDwLdOhHxBGT9A81c4Kil9PktgyYxfnD0ThKhkEdAl0vx6xDYlqfT1PybYqnx/jV+aVVoV/tr"
    "/4I2nD/lAG2zha/2Nx9SaxuBl1w5pSi9mreJUNeEWbTN4XrYGXZUi8BWLi+vEWihcOcf6Oug3nk7Ht9CPZRWkdThNXgjBp78ZloH"
    "9NtDKy+YQQtmlo7PWWBq1SwaVwPL2B7XHE+ok9QwmKFnqQCKzpKbREbEnNPNOwRMG2/jcZ/2jcIamMwfaGno5vkWLe22ANqUExOE"
    "B8SpclKRGNgo6A1hmtzDcRO/aw2bqsVFqVWIpkMCDWyhqkltxN4gpxDaOmPYaZVVhE7phJErCE0HwxKBvm8lBH8Wn8dH6hZNARx0"
    "emPzaUwXXwnHQ8KztSDtTxOyTQZj3WKVapFmc/qkjqd6o1o663/RTr9ThHomatR9h9EL3kzaAh3bangymF7tr8pSqtDwcJui3om9"
    "dGfUnduncVOxiM/uUPgHWtl8fgN062k6sO0IbfhOAS0PWrmCyOdDLDYuEYt33/gHmscXMBa2DAIaTfThlTtEGuPTd8iRlzOY3q+3"
    "UVh1yOEh+YgGE+ehlbtgej4jcwNqDZrmdHql2FyHh0TZPJExnMe4nzKct9XgdPLaefUL14RhBBo2CPVO8L2H0MbLCyXt53FzRzV9"
    "VVHMgFZUqOQ4fn48bapW95UEWrvLdX0mPG6vt1+koG/iFLCIQHMYXIN0gcYzRaYGrzQcN/a/PEbugihxDjUI6lL+iAylGTqLTUZn"
    "GlOkQ7HdrhVoMs1pFH40RA3jDhdcim6hfPHu5SW1HU1ZEHC+7di23SP4xhsE2/1OogQUNII2d19B8/hWJfxZijIFfdMdv7yMhxik"
    "INQZ99aNo2nCYAi9uFtFGDy406GZmPewydb1eiaNbppGwn1DROPWhL6/9QtcD4yH1jEOW5KpDi512GI+5qbtMEZBX+A2LpXrhSxs"
    "4s11kQzoaElXGz2x4s1dSog2DLbrKpd7Nbu+/Rszpba/I8ZIwhQvJIXR7ftUX51/QxOdrnfGTVugMuzotnVWQeyz4IkkDEbXySj/"
    "+fFBoLd+lIOrD/BpC9La+DOUbxsuJFzTe7yt1p6fFgyotxG4UbVfpm7QqWuH7dAZwwlO+lh7tD25w6nAFpaaCtdiDuh3MT7FGi4W"
    "U/tIry3OG5qppkpaS64uk+NvzUrUg0CTNrun3qdP9fkv6Ayg3/v11iQn3NGlp7YdnVUUMTq2TFpH4X0yjI/Igdj18ig5C0SxPJu2"
    "Vfj6df8Zqjbkbo0pxuMlztulmoh0G9P3cle3GV8wCOqy2+kLFolGoyyvTdsVORJOhdR7/jVJ7XAowykQYSBDJmUmAd65BU+nk1qa"
    "F9nFxLqt6Z47T5SoyZgtSNqv+OiY/4F+nkFPY0K/2DKxCS1GhBJNJodrPBnmvUVEEADt+rF4zumIZ8B58dbvu+9KmG6gofMSvXaj"
    "L6JRMT3+NcLG5RQRdcaNaTI1NDGVqGJCgUiTiLtOvydXNjEx2LgQgFptDUTN+0trtrVF7uOtz789tyA3biyvrCpnMXVAE+zuS0Dx"
    "8Wr5FzRCXP363TS6ca0T/0C726PRdBAwmBoTxGUA7eDt7ZGdGJw8a99JrVv/w91rH3u5dMN9u9WdaOcZHGOYz9hFEhnieboupzKx"
    "k/OTQqFwUq3BguBiKzWd9icd1PVuUswUNcZI2HXoh4q/IqX4usS98q/RGGr1ypIM0PdQ53ekt0qZ+lNA8QbofYp5H+pBoBt306BQ"
    "saYb2vYBnSghLeIWIQQ6GVPudNfE2xOQeSLhSUVNtd33HxzvF3IGL3F/8fA8jtHpu9XJVM6QNyu3TyT603+5uHy4JHV51ECNGqCh"
    "DLGgamd276I8ER6aeNWYeGJeXA5dry6X1+aY7o5tmcazisWznBx+o4eS1ZJ5iiruXy37+0Iy6mVfmXknJ+IzLraqaa4yg44N+yGE"
    "1C/Hk5cbAt3qGiBpyFqansbUIzIqoP9gSvCYhtZ52+EYjQV0/jtCDSKmtVqsI/NA/rQ3tBJ9fH0+I2yKGAKNjHwRY/QL/8eHocSN"
    "uigy9yMlnFt0dBTwQxfnRc1X8+KCSFzEnIH3/kMxW+rlfNlKVNEbUMNpsBTKDGU97vpfad9k8kpBy6MROVJyb8PXsDX4iThv605N"
    "Qe/JK9OAdkyNk3jQCESJNopi5wXTEH2lOMbNncsNYw5GtY4JHYjlPFzWzvtfX5+9+lmtRNudrb096gt8GC5MCKj3EPXNTzBzyTQd"
    "XCF9McewDq+25zg3D4SrX3e7EbotB32KFqBl/4Ye3cSzo5frDqDFgDaQuSbvOaNIe3eLCkskL9U8kWhPtKeuT1z6MZnv8nkucDzU"
    "as8TzYJ2Kl/QT977UytDVs5So/duMDgI1rnWyJc+gI1Stz/QuyIMmUCFGY5GBPOIrPGN7OxeIZdvmgzhg6DbjxuaHG5XPqmRgqNB"
    "LF+7H5VtytbwEE19M+o0JenRIGpNI890bSHQUsPReQl9DKHxpIKg2H2rKheIyNLeTuzG8T20+vMiUksU2oOJgW5HBj/79TbJr7Nc"
    "aG4huSFcZu8uGjV0rOaLF7++vkcPtJmEd2ExxDubPx6IaINYPv7u2hxvuL+0HB8NpiokMBYZ1elr9/1nEOLovVtJv+SU9aFP8WcB"
    "mvpX47LOWHm90hGd1kRO3Tyu4fnO/QFoSLqqnkEbOxOjddQmHWTtQuH0rT8ci+jRBIN3/zYu8OgyRPGojBYZzUhyLWQGXKl2+ft7"
    "StsjigFADEtRb1BpLjioSg4Vw1FtL8qH20uyyQvC6pg7svLqE8TeX2bQMNO3mXpFWfkLva+I4cpCQgjPg4FTae1YAC0J1aRcTWFk"
    "12prVfxXvUZFSkFLrd2R1tXHUI927Tii4SGY88xjXDvovI/fXjadG49GUZ8+C3aQFhfMDiLoF6HjbxrRitku5JnsHJK8FTg+cpuU"
    "7dP6lxeFwqWN7nDiX95BBUr5kMYcIYY0eKdOctTmNZX5kV+pnFErAQ2drlS76Vgup1Oq9m1GjYEryn9kXVatuz2DzkOhCbTrpa8O"
    "Pl+0z09KRzwkmEWjNpfdNzAYchGqQ2I3vmiMyi2TMZJnP9CNhvcgckrb+4He5K/zjryYpWQ6nUx8MHyc9Q3xi5kUCq4Wx5PU6kZj"
    "Gm36lzYmI/QxvDzD83iBg1pWZkdJ1R/qWB/n5Kh4Ox2UA8GcTaVwGlEwOn3XW8NWV62fH5GES5ZSDpE0MOjK4yjvLsHTWEDWiBF5"
    "YK9PNCSDi4qPMNeYCmBiSTqTp+ZgYsISgfaajkunNPGuQECgecRlOo44LqeTK8sO5V9vrPDTZgKNu//19lpsRAS+1gX1y1MLKVDk"
    "EjsvKgKtUsyoo0Q9+pXbyUv56sqPoVR2gzzcREeZXhSfTrKIqb+1G3EAS0UieXh0Js2jWyvEJRVkyGt5L5mCaRgFJ3S2Xb2AAAhm"
    "Y2IWJTUIExkiAl1NlEiiCAfqj3qQKRmn0+mrjVwKqA25jRwcGrEV/eHwVbjqnryMk6us8HQ0HsDn7pI6JkBnRilIGgs/AhrbFNBB"
    "rTP1mtQpnFqrMSCzasONScbhfUM2v30TAjQkLXBPG/LqxUeevsCmrzu0bEbwlCn9HttYy7sGLp0rDwTOGifUwMQsWvTITpxV9V60"
    "aSLBuuAPNB/TMGzbmPT0E7vxYcrEujP3igoO5HWtk5chUgKO6XA8WBHkX5ADfeq+qOIEmig0aif/QE/Rw29PDi2AdjiNem1+Wkbg"
    "o0WgWzdeohwChqiYd6jzjskdsg/G8fSDx0wkGNpJH5liDZPJ06ITuPT1/dkgY0uw0It9UqOg4ZryUCAl35xBQ6/XN/gK8/aMmue6"
    "OkRQRl5FUO9VwdJPBsOrjRXjdDi5XqZpp+9PLSRCzfERthyoiaiJenz0y7cTFIPZfR2Lwqe1F1vD6UDLlUSmt73Pj7fWnQeXFg5D"
    "6uLTeAnu/Li9zrZOR6NzHqfnYVi/H79DXDpH6g4FwsFw/uHrC2HTfD7udRw4jgoYekTuLjQ+bpcG5cYPNQ5xye9J8ieuoLUcJjEe"
    "gePqNK8VyzpA326ztAR6bcU6Rblb87pjLoxTM40GNaXTo9zLNGC0ln0dnTKgdg0nQzt3y/QwGVceCHTLIeDRuUbZPE0y1tD4kwhn"
    "vTbpT0PM3YmBYf+8NNAZfGveaw+ScZqRxOPX1/tZEXM5PAcHEQwmxe2lR4NqaI6bwj+yBrYG1Ntr5GxUYxJfKonKRmnldX9J+z2A"
    "arPUUI/O9op+qmPFOuVblWt0vb8mpPahilKPUcY9aN5OXylouXvqFXA155O3x3H+/hNRj66bzpAb0Z3rmU41DNnUy+Y9jPtw6uxT"
    "KT0U4S6w90IFq94ejmdR2RnLN359fz2XsuiAwvQzqMfFpYcmMhz/ng4Um/z/UCMagluu3GJRqXxXEDbXe7WmQhBgqFgG9HAgXFFP"
    "LYt0023Hz2JYi/q1tX0i68D7PbmNh42+wbjju9WpAlq7Bprx9Ra6eB9n7hH1aLwYuFbZPN3wMe1P7YD2MAWf/WmQsfn2JTWa6PR1"
    "bSGi1eKmSiYZkxRR8YIc3VUq1XzWOj+SLNCOv2HjyKAw/l9sUI9BvclX2siARUvSv7/E0KRSg+EAWXLxZAj2FfnUtro8x4sN4Z5w"
    "7FHkN4Dte7snh8twZFe6xuVrnSqIvgXH42fEa6q9jeOPiHqcVR1qBm3rwDvujyBe7dTBkH5NE2y6+/sjj0T/nruE5he9lczDylMz"
    "jovVROH3N8KPONMbRQcTjUdAtu3v/IWmsGey3thVWjFOGMnCw5Rte4njhX1GYIGVn74MVSuyqW95FQka4+sAg7p44aAQiSLfc+/9"
    "/bPy9I18rbA4JNCawtdDwvHscXwOY/3Pj17pVktbONDMs8ej0VjEsALaAGkvSr8+HUz6ujwRt5LJry4qpUV1t9RCBi9U+/uzjXhe"
    "/E5Ao9NeDoH8H2b+D7VCSKDJBd5sTqZQiiJNDK6h25y7CapxxNMU5kctL89L73qdw9VFed62KvTd994A3R3HKhPnjk2nixoM5+eR"
    "iCcROR6Pw58IArebhq2jqYO++Tka9wUMx9TAcGgxnOfxQ0pn8e1EzGgysiIPR0oISbGVxxBK5BOlj++vt7OT2lueyaCphMD8FzTh"
    "RuCVUGNMjNNn2VWjW9F8COvHYhvuXlPwmwIYEyOe4JDEB7A6J+013zuKxRV7SuXsEehsZxh1BUevKoUlqjGen3gw3uz093fC9YVx"
    "RP3+qWYh3mDxP0ffbR7bCxVhoEC5EOFCzPFjE+kxwohdNxrVi1ST6kmodHZycpIvXGLOJszHc4JLQ4DWLNzZ/TczoH+ojU5MbCRJ"
    "cAzZSqYQJN0KDG2owNpcW9kZdIRrUaLYy65B53mc2l7cVPk6rbf3URqOMhrm8gOVJaYxnV94H08ffyckW5Gvj7fLjyOc2ukQQ/B7"
    "9F1dZ0e+RaTYLYT6Mb695qH6orQUdCZPyZkc4NRZWDo5//zADLLGe4i2bfieJEGNsxztsX9VhL+p+T3tHNqch05E/3w+YB9eYbw0"
    "W/NqRkkba3XnbiBcs02nV9urO7+G709DfDdr6RZqCsbR60nUonK6bzDlT2Ot3Rf6v0parrT29Xj5di6BKrDPvCzR1+g7z1k/e99i"
    "M3gkEy2NlBx6LcUMakeYKjD9mSRFCiZabcxpwtd264kmFh19T/zbEPU6m/sfJYGsX8nISqdTKQ/4fYcWW+rKvMbiZQ8RuFnbqY/2"
    "ty3T/uRqddU5HY5i7qcrZYo42uPo0+A6FewEyjpbXGst9R7PrOtcz/ev3uWHh4tcMls+MTGk3zhQ2ALcBRlSLZvJM56GMJvEHQuQ"
    "HlCt1hpMZ7MnJTIZEkVLNfTzYWbeealGjZslXt7RN+KLVAL0P6q9a/g9ffWD2WrxBYJE2hbflV+4zDYmUf4qfBkqtnVTXGqwAVFB"
    "sDuvfnvtkMKqsS457eauO4GKzgb1KLwF9tia04/Lh1/nEjqThxDqN3af5uvjW8rQT0MImtK5omDNZcQUmNCvr7c8GoSNmPyZTxgc"
    "pVnUoO05fkD3NQZ1XaKH8g3QO4Jjipq3+W9oMpfV9DF5TR6iYRqxqWAQw9QsliSOGpYg6lcGx4BWwU2F17rtm05Ua+sXwyGOlveR"
    "b1/fHSdtTkCHNcaEgbvlfUTfWz/EpJP02/n081vONHx/axjsxOTBxGUKMEfPZCTQmKrze/pVdeMfMC5C4iG9cSelgmaee9l6eP4g"
    "M9b7T31yR9wRnX4jAP0niMAjxARapnY/fg9Tfgy6DkbRjxiErM2+a//+KsfwPO2PFNvC/gQe4P626nuM74DcDnAZexvjruUcdqJl"
    "dKVqMGDEcHp6XLr4mHrYPM4eT/AIbZYyBBEe7ijfhS0MMPOeeylkTJG2mjzkJMkHvEGvKV5EROmkEeKiB0fzdvH4gamE399fvwGN"
    "NLbk9Hswo17nsnmEeJeCtrofvsdX/ihZQbWadD7YbDmko1fXHaMBor971engVbG9/wRoJYFGbqPXex6/2FSx6UBlC6pNmtBDAQPC"
    "T7+naTbHk18XfHyNP0Vs0u6y9XXEZPDUhZJdTzHbHRgSZNU6Lr+/H+LBMCoqitVG24ShSTSW5Pip/fbr99fHJwYMkwm98KMvv15t"
    "2ySCQOJL/0A7Au0ZddAu1wcxUwgb0uZrojiaJaqakeVnabud7e3968lM0qPJe/cdo3wRbrfoooCWe79RtXnq2WJL+jH53TTE3fv8"
    "Gn2JOLheiR4MDI7M/RBBcxRBtjvIgrwdid/fX2dk9HihmpCQXie+nME9vWtDq88paOoyDupvkgza/NEOKnwjkxutTlAPr5JoL4li"
    "TDbil9iRh87ktQ3CdmEm9doSh7+6vd+cKISAHleUm+va0tNdr9cfZ/Sqw6A88lA7LaBMc50thZcz9XBF46/R1AVmTWKLuas9OXUQ"
    "E0cxu7CIsF2O2Of392c1FktkopDzooAoyNbvegu7mUzbpOZN83dg4L5APVNrAcWM4XB6K2aTUdQxzAajVpIUldh8V0nF9poc0/JQ"
    "B7ItJJIG9KSyQTLmu8GnFvIEOOwPg5r4Y6EgYhDFM34heurgyr9HX1/TuD1kYHL3XA8RmDgiaILsdlMjwjECJWxIQHkf8+HY2EFj"
    "iYiCrKgMHxg58fCIIX9UCGGXMsuEmpwx0GrCjOImPYYwB8IUdZqijrohbIwRPbQlr1GKw3dB4hgorBiMlQRasUaFT/n2J9JN2SHQ"
    "hYdTDRuJQ45xioztxMTVTqEfv6anW0y+NnHuMc6YEcImyGQWO0alew0HIeL+f58VW/caHpn0sWeUHByEGmgZbj/QxDPq3Z1Nw+8x"
    "kTWpfeL/QGvJHLhgtPo1bFJidsPNhY6gB9x36LvOmbc3NVEzxiAnJ0OVUDXpbJPoqXB7f8d633sZATqgqX2EtrYE2dHddALobwPX"
    "+E2idxCz2P5w7DAaQG2cQXvJjHQgp8MmbyIRT5yPvx/qqH1iQUF0uGMqdRgrmi1gFgKZ9/5DffB7jMzsj35Q1GryOACmdFe/xtdE"
    "zi7MwSEqEo36YUhynUNMTPR0/Dlc0HVC3aS5va847DRtQsW+q/8yejIfug2PX4Yt6WQ6QnDiezweazjW7/avYxF7Tx65DDmMP8tE"
    "Qc9erIjDjSYBdITQ25gSf/GcW1qxSA5MShsGhbqDEckRjUx9/xPPOyDOPxXF293dEoip9wEweAjRh+LnuJOKkYcaYjPNJqp9GLzN"
    "YUyvtIBTfGwG9N2+QvWM3ebfV6lORqMXiz/g+CL5n4IUNemSb2xBOdv49XjA5clM56eYAI6ZfxAzMXcO8soKgjNxatBwjdTB1k4K"
    "5CGF1tu1e+tAbj50uT3eiInNPIKkZUTYRNw7M2rKeGA8m5gMptZTL6BgvNLn+DVH3vHA8OsMUW9YQezI3Kt/f3vDOBwMzELzZARn"
    "dDQeIqajUOj744HNH/ROkYBDKGZdwBd8jr++RMzIqYS7pw49hkwmoyNejOHiPnu1xO3F4N4E6dA6w40bytu7eLgk8/jbn5chtcyi"
    "NTg8RxLGjjlFI4M7xRQ2JWvkXvZJUoAEqCloSkEweb74+U2o06kcZjGnc5SOwGoHOxhPvS1PD83b5vHUvA/oEe6QZpUiPhkcJsOR"
    "qUsqRVJ/U8CTfo2/3qRHHu6W1Hp+7jURgxx+/P7di9mpgwXpUW+EXARRTYoJXWSI2K/fv+7R+/4xGryX8acl65IVM2pJqUnfYvEf"
    "zeZTLt862YhEp5WzJy+woVE42YcRgYRRReeye3OU1SbdgbmOXyHccV4pAO3fN1cmQxI+QxjvewZtFUv3dmQywaZ1+tn/OtVw97Sh"
    "jwTMsZXsPu8p3md5DIPZgdllEkkif4KSuIv28SUZhExmIP/q9b4ecbkggdpxEMzO7F/oH8WeuXxUToOC/tEPMuS/+EFMH3QFFz9v"
    "OUdpNhF27AXC3tc2XwfjgUplg6QH4ys8QPM18CUDoemNUqyKTh283dr35/cRWnXs5w8hnHw/B6Ddew5/4sxNmE0STwHQGB4ooWO0"
    "1ePHnzcvetQ45/teP4apL7EqTf4PNaXZxOU73J5Bi2TqmX74glFC/UxkTc2gR+l0JjPDxiq/Yoio2DUaE2V2TnD/bZrN5ueRL+oO"
    "TacIakw9vE3T9+9LDVeqDn0UvC7Hn2UnIwnha3zEYKUx6j+But0qmWG2dXrWfvxFvfTzDSWhHmy478dsAcz5pMl4gr/YlJIQl88m"
    "pPJPW9IfpfYRrUbtJKibqSLKvcncDDLyg+JGGvilacORmBmPzIp9y/NkGsR4vnqfQH9/TSVHWua66OPbs7Wldlw+RgLkuHbh7Pvh"
    "tjoKxNfAiKFgBNQ1DTlMuMel2t0jJP3xQZ75+YURsgQas0kLJzRUPInFf6mJrKVwQ2y4f23xBOTBDiN59AlKQSLcledvGGxUglPI"
    "aK6FaucoE9gcJMHrRPPX/r7YaMWIUvPt8DDqjXz/1qBHdZdf+pBsSQ2R3yVMp3b/LNdfiYcev79+ZYnFO0lsAXlOsMU9RSVN++Ox"
    "9pt6Ten37/4zoGOwiCe0GSxFPTMj4l3NJWS9wUMwdZ2y1KD2UdB43Onhe9JJ5X6W0dGc/QOwMy+dQ7PCUnnFDGuhEII2v2AjeiNT"
    "Ew+jMvYKR1sCren8IwLWGTVshcftcv1IHSry++sOQ0wRjJlDexE8pK1zEuG9+yBvWRE3Gr7IeQnIhdI/0LK/WrKr+RjDhPF3xJgR"
    "TXmNBDpNGtUqlfZ40kErcJGMDJKHyeig8g83EbZZ5UN8m8jZbJs8E0lPrSIRX39q2JIbI79qISguRUuYg4Te4/GQnws7IuD6yKTU"
    "kDNHTjykPS+ZaF88a8OF/qYesfo4Py94HEcHxHrgeOGJZP9wy8SG399DsxDDLHA3xuAQq9NN3rshyaZK5e5r+opO4BweeKLaGag1"
    "k/bLNeYY65pJFZmUeT3p2qKe0LRr1MePMETYfv6RwPjYoNdDViCIkdXQFPIt4JYSNB14EnBHn5pj5rxIQGa0GE2YXpmNJ9AG0H6I"
    "XAL6A4PpIhqNNkDbB+feBlci+/cSH/yGe70vx6MFWjVXZHe6ifmgGjDRSvU1ec2lwtHcP8x/sK8HORtm7F77LYfdyeTOHPV4sRE/"
    "DVy5IfRZi4QCbq/H4aB0g4Imj6bhx5gXo4DQFX/5VW8NQwIy4oBtNRwcSBzwRBL4fE8SD6RvAGP1EyZv8ZZm3kcV4p7sfxaovzpm"
    "mVwp3sUcZiLpYIyqFyeTFG5G34MyBUx+uEa/S+WHO1Xuw/qpdPEJbryoCIo6HONvj0RqcEDM5EmXsOnAhA3o9oZ+FubAhyL4BBDJ"
    "jcdCpVbvbqwHs9iEbmYpRhEHYLci+QrqPHCwnxfwK7P1I9oVAjX/Uuq/1Edw+fD8CQahaymvmuzEzGz8Q6X++TUs5yoUqtfU/LOo"
    "b+J2iMcOlJbquD/OKaIO70gjQi3Q74swPHuvN4QBpWQXegh1hEDHQAtpwtRBgysdUA+FczqDwSuS+Yh5CYS3DqqkwaXWqNWOHZ7j"
    "y+Mj2sQv/IMMbcDfP9SI4cBRlalUagJN2TxsxWKFwq7jcLwGdS5t1LibzX9jp8rvw5TFrI8NhklFFMW5EoPp9Hch4IXMHI7E1/g2"
    "7HLPtiORNIiRUskWSFkEhoLCPeo+d3wajQMDUohzEjGgwrGKrs9SrVorkQnmRw4v7RulJD/MhFr5l1oKNwQxSLwwgguu0z17sI/S"
    "j2qzUn2fjG8xAiETrVxXCO71dfOlQzQFCnM7apIQSTm5HzVpDAb3J84T8ghSMOw9+f6e9PH4FrEgHhRGRhIkC5QvlMiLaRcXeF2k"
    "99R7+jiSbhiR4tWbPAK2yuIiz9yRag+Q1w4MkTaNXGgV5HktFAGBWglqInEYEfkxodaRMT5GStTR3M9eJLnI/vcXjMgN9Hkm5KeO"
    "O09RYzVfhjm/xWaDpA2m4y+cJ+ROAv3FMED8d183YUKNGacaiZdiPiFBOhSifPz+xHsGb6NBM+kjNWIe5o7t0BbIEmgK+awRjyAl"
    "5/hGXZ5SKRNwBdJ/oIm4lTNqJbF6ZPp2OOOArMl4kDpJV/e/vwep3PUM+fY1KJYmOqRHn9KSm9EL3lCwBB2ej89EMAibRm1DPN/k"
    "LcCt+5UPE904ItW7EHX+5LRWO2/DQ4Kr0e+N+r3Hj/4LejRLyEX4fDHqBboS9fQVvjn0I6qJM7qP6lkk9+Qy8gAbjDOFjX8+pWRN"
    "3pCzumJOPvdoBk09BHnz/P09RD3XNUGOymSei8TNT8cfUZfnEco/YydflwnqMcjZ039hWGlH6OP793cvjinNkRBGWEPUpVPoB8Zd"
    "EWi4R19vxKnDempbbeSpO2QETggx9TJV7eKcppYTt24PnroAB4ySUFMLQlcrDZeEGu8/GF3OPZb65DhOXkCqU0+ogHoMr6+MMt+U"
    "atdxUSvEC3i38AbkpE0fDdej3PtXKUK0Ynb3i2PcBFFmcmR/j6pIXcUp01HTaE5xIaxdPFDQ31+fb8irgvvpDnGXKOkzIxuxMYv6"
    "ktY+rVJzORke4m0wsvuUf6kJs1ptuPxCqhy3uF2GIH6ZOQrNXoFD19INEuxP4/Gwk3Tq+Orj8+PjiCvY7pCP4A7ixhiNm0a/X4jM"
    "oAlxPBGPh0mvjddLvLrv5zz5yfhJXERnHhWgI6D+9fvzF3GQ4NQhvPbUcJKcfoJ0X9fOqJqrGhKJ5zStVmlAxMNGLlcEWkTO7n+W"
    "6fdo0tHzGTzP6XEiaI9UZtBUu9VN/RnldsIVKRlUnfAG8zFHvkf+3W2rg/soRkSc4eOnmmtixLABOk6JHS+dnYO6X8H7OlUTc4E5"
    "t3UaI3eWGub7/SKveyK+hGeKnqoB6D6u57iCkWkTZyjNo7qZEXyXHSB8bsaICLlStsuUqH5kTUXl1Y7vqniZe3CMx3e8sZjjtP4X"
    "mtKQybvPiJcDkFCNF/HOnzHSoj4H8oIWBs2fJOLU25uULSYZbnCT5wFj1gMkYb5HlUoCxY4M2pr9IBFJkJfxLogLTT3s+T167pwU"
    "8EF5Hbj/zvYhyX2iDJKmwygVGWWSZWrMPNkTYYb4LIWg1ep0GGYX8q8cwKIeHHgKGJqtKeC91PoPNd4nHb4cHtqPTI7ICd4bclr4"
    "B094+hPIgMY8upOQlyDHiIVALyHpQwB23mtwRCKFz9+TiYc9jwkZqsQW/Yj6LPBeZBtOP/FD8ReZQIeJWQeBHMIKpBCBen0EMyD1"
    "oJ4ZNxVCvEStZ2kPHZ7u0+GrXuv3Gw40ElMEE9jUnJVE9Y+ouwS61Tz0Hxoc8RiQbXhF7rhF3oWbSRpiclAFG3BaCidkIQCTTWA8"
    "4VEinkknPi8lmI1BYzoOmAtzjKM42ZSJAhH2JQwM4uePpzU8sGGP5rwJcrScnc2YAY2RrWpsRhI7oJ5wBLSOTLLTkRcHibwP/WbE"
    "5I8ONJiTqcsZjgbV5s3svR2CnT70Her1ePjQQpBrxyS6MoO+OD6K4HoTJy3UpRPqQKMqL08ShSLVMltMoZ2PJkBZOjqY5AdHlNon"
    "snir6IG60MKrw6hxb7nk0cTJJjyjqnpR1kszAk2tpaiTOBlR/4DiR4qaWhT0ofjAIJGKeOqYW2KQyZ469esZdPuuhZDCoU8p1qu0"
    "mACLI6LXIqqBBaE8jgaVFLk8YI9h42OVZuj4FvD4Z7p8zZjXaOiYCrqO6X9HR9RWjedP4NIhfIDZinhmw1MqHhw5EkhskU3YJnVa"
    "gCZvOKpl+47fX0M/ORr3JBo1mYuKRf6VVn3o95u5ki02zxXSiGQri6u74bfrzg/0XcyPOLtfsQHk09r55RsGYhLkNnkXtD/5HtfT"
    "VIdp6bRR+we7RKp7cPnpOHGvwnhDVUhjOjY4CoQaW5Yqg8V4wlOMdD8JoS0VJ8/xMSrzGlS5xwWNvPSKQh6LmVAfKpQiKXXHmkFT"
    "1D6/37/PYBvjBtHO8uLKBuZfaXq3ZMJYF4NVikggQdjmS3jo55ekNQufIB4XgqRLhdr4++sBPjyG4UbOMeCx9rPIH94inu2rAMwM"
    "u0lzFDEFcrEw6megIX8/mOOj2pFDE2hdYD6/N5xvUeoBSVv0epWKqK8OHvSrTaZRz+z0DBrUFPThTsgh2iTIK+RZAclpp92l0it3"
    "9WIQ+nN42HrAC26fv94fH6jfF9CNUj5RgxX4qJaQdKn1GpqD88Y5NacPUYxeu4ye+asUi8bDwx1HDlcKw45CcFcjacTzCsRXLdUu"
    "ekcHB4nLUu/4AH5i4pgSdPuSZqEeqCXP1OrgQb/aKPMMcKP2R0G0mPzjt71KmRwMV4WUgQxNoAZfEQ1p3cHHwGp+9D5Qg/JIve1F"
    "3p9qNbD7Cg0EHfv1Eo6EBEzQ8QP1x5K3vx7vKdfq1q870hwcaAIghkeVCG0dZWfQoIbCJUIFeEjtY5yr+VCiTepqLmpE0nAtYCuA"
    "foykkJmi1ssZW0ZKPbB8eENxcLhMKiUW5+ZFxx8Aw5gP8o7YbOJfCtC5z09krR6ptzvJi2R4O6ZGkoA1JCvGqMUtnZhctcsZ8+yN"
    "zP4T8WRf3zUHGm0w4nUFvOHCAZ44IMiFAvxnagNQanLRquHxjkQPH1/74vIDOo0LwoxOZzylqCHldYbsyEDpB5Y940/iISshYeYe"
    "/XrsvX20qSlBGPQxm5137bcl4TGMv349kPeLZ9Bt8ujt2UnpF/5Nv9V47l1cUrrRbj/Mng/8+uw0r576fqHa48HEM08GSX+jPTKL"
    "p5d+FpDhIrVa1XzpAV/a5+2HSxoMLBwiy4zadPk1vLIBeS91nTVRzHjpxpW4vkZpoB8vmh18/HpA/HJERhtRTeqzyYr3T1dNCnrU"
    "h0qT4ZIE/eIctbi1wskjcSXas7e0cAiTJw9JAfIveE0vtyMyzseCmLq3cMAV+VyueIE6iErUVaVGQZP/DKFfos94seiSQEPQf2St"
    "P/g9Le8wBN4O+gdMRD/Iv3annzEL5hD7zff7Ae450t/POD8o6OenB1K/2Xt7+xxhkc496g/CuTabjdlAYQkqcb++HqjjDD/5gHF0"
    "M2g4GSjiuoJIkvioDrhaH96vzp78iPnk5I+kZ/uP2CQyFRfW4wfaapzZN4+cvnWEmZ0RN27E+DkLidFHb0aTK2IikiPyhw3HM+h7"
    "Cpr6ASP/8AG8tx8fa0Qd89l4qPYwsxQNVAOdjr6/xn3qu2hHjiDqB6Iev78R8ZoMrvEuHbivC04fiVSczO5VM4OOS/gF9duQuu+L"
    "dgNVy3gakYKeLQuWjsnzwgeF06ANGiQUMyJ50fr7mKL2jz5JdfTksU6gexQuxnaSWsh78txAPEb0kZxrQXcIA5mJvW6YDIXWKcmv"
    "jci5UzqIQFpUxPz3ZQ8/O0E7bhPcr3cu3H5j+ePEae3iDucfbt81QEOjydGNjdA++7gkdqn9/wFCSfKXYCrqAAAAAABJRU5ErkJg"
    "gg=="
)


def open_manual(parent=None, anchor=None):
    """Abre el manual (HTML junto al programa) en el navegador, en el idioma activo."""
    path = manual_path()
    if not os.path.isfile(path):
        wanted = {"en": MANUAL_PATH_EN, "fr": MANUAL_PATH_FR}.get(LANG, MANUAL_PATH)
        messagebox.showwarning("Ayuda", f"No se encuentra el manual:\n{wanted}\n\n"
                                        "Copia 'Manual_S5000_Manager.html' en la carpeta del programa.")
        return
    try:
        target = path
        if anchor:   # una pagina puente que salta a la seccion (Windows pierde el #ancla al abrir archivos)
            url = "file:///" + os.path.abspath(path).replace("\\", "/").lstrip("/") + "#" + anchor
            target = os.path.join(tempfile.gettempdir(), "s5000_manual_ir.html")
            with open(target, "w", encoding="utf-8") as f:
                f.write(f'<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url={url}">'
                        f'<a href="{url}">Manual</a>')
        if sys.platform == "win32":
            os.startfile(target)
        else:
            import webbrowser
            webbrowser.open("file://" + target)
    except Exception as ex:
        messagebox.showerror("Error", str(ex))


class AboutDialog(tk.Toplevel):
    """Ventana de Ayuda / Acerca de: autoria, contacto, logo y acceso al manual."""

    def __init__(self, app):
        super().__init__(app)
        apply_app_icon(self)
        self.title("Ayuda — Acerca de S5000 Manager")
        self.configure(bg="#11151c")
        self.resizable(False, False)
        self.transient(app)
        BG = "#11151c"
        body = tk.Frame(self, bg=BG)
        body.pack(padx=24, pady=20)
        try:
            self._logo = tk.PhotoImage(data=_HP_LOGO)
            tk.Label(body, image=self._logo, bg=BG, borderwidth=0).grid(row=0, column=0, rowspan=6, padx=(0, 22), sticky="n")
        except Exception:
            pass
        tk.Label(body, text=f"S5000 MANAGER {APP_BUILD}", fg="#58a6ff", bg=BG,
                 font=("Segoe UI", 18, "bold")).grid(row=0, column=1, sticky="w")
        tk.Label(body, text="Gestor de archivos PC <-> AKAI S5000 / S6000 por USB", fg="#e6edf3", bg=BG,
                 font=("Segoe UI", 10)).grid(row=1, column=1, sticky="w", pady=(2, 12))
        tk.Label(body, text=f"Realizado por {APP_AUTHOR}", fg="#d29922", bg=BG,
                 font=("Segoe UI", 11, "bold")).grid(row=2, column=1, sticky="w")
        tk.Label(body, text=APP_STUDIO, fg="#d29922", bg=BG,
                 font=("Segoe UI", 11, "bold")).grid(row=3, column=1, sticky="w")
        mail = tk.Label(body, text=f"✉ {APP_CONTACT}", fg="#79c0ff", bg=BG, cursor="hand2",
                        font=("Segoe UI", 10, "underline"))
        mail.grid(row=4, column=1, sticky="w", pady=(8, 0))
        mail.bind("<Button-1>", lambda e: self._mail())
        tk.Label(body, text="Contacto, sugerencias y avisos de fallos", fg="#8b949e", bg=BG,
                 font=("Segoe UI", 9)).grid(row=5, column=1, sticky="nw")

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill=tk.X, padx=24, pady=(0, 10))
        tk.Button(btns, text="📖 Abrir el manual", command=lambda: open_manual(self), bg="#238636", fg="white",
                  relief=tk.FLAT, padx=12, pady=5, font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        tk.Button(btns, text="📂 Carpeta del programa", command=self._open_dir, bg="#2b3242", fg="white",
                  relief=tk.FLAT, padx=10, pady=5, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=8)
        tk.Button(btns, text="Cerrar", command=self.destroy, bg="#2b3242", fg="white",
                  relief=tk.FLAT, padx=14, pady=5, font=("Segoe UI", 9)).pack(side=tk.RIGHT)
        tk.Label(self, text="Protocolo USB basado en la documentacion de los proyectos libres aksy y s5000-tools.\n"
                            "AKAI, S5000 y S6000 son marcas de sus respectivos propietarios.",
                 fg="#6e7681", bg=BG, font=("Segoe UI", 8), justify=tk.LEFT).pack(anchor="w", padx=24, pady=(0, 14))
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        x = app.winfo_rootx() + (app.winfo_width() - self.winfo_width()) // 2
        y = app.winfo_rooty() + (app.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.focus_force()

    def _mail(self):
        import webbrowser
        webbrowser.open(f"mailto:{APP_CONTACT}?subject=S5000%20Manager%20{APP_BUILD}")

    def _open_dir(self):
        try:
            if sys.platform == "win32":
                os.startfile(APP_DIR)
        except Exception:
            pass


class Tooltip:
    """Texto de ayuda que aparece al dejar el raton sobre un widget."""

    def __init__(self, widget, text):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _e=None):
        if self.tip:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=tr(self.text), bg="#2b3242", fg="white", relief=tk.SOLID, borderwidth=1,
                 font=("Segoe UI", 9), padx=6, pady=3).pack()

    def hide(self, _e=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


# Tipo de unidad que devuelve el S5000 en la lista de discos (10 05):
# 0 = disquetera (p.ej. Gotek), 1 = disco duro, 2 = CD-ROM, 3 = disco extraible
DISK_ICONS = {0: "💾", 1: "💽", 2: "💿", 3: "💽"}


def disk_icon(d: dict) -> str:
    return DISK_ICONS.get(d.get("type"), "💽")


def disk_label(d: dict) -> str:
    return f"{disk_icon(d)} {d['name']} (ID {d['scsi_id']} | handle {d['handle']})"


def encode_u14(val: int) -> bytes:
    val = int(val) & 0x3FFF
    return bytes([(val >> 7) & 0x7F, val & 0x7F])


def decode_u14(data: bytes) -> int:
    if len(data) < 2:
        return 0
    return ((data[0] & 0x7F) << 7) | (data[1] & 0x7F)


def encode_str(text: str) -> bytes:
    clean = "".join(c if 32 <= ord(c) < 127 else "_" for c in text)
    return clean.encode("ascii", errors="ignore") + b"\x00"


def decode_strings(data: bytes):
    out = []
    cur = bytearray()
    for b in data:
        if b == 0:
            if cur:
                out.append(cur.decode("ascii", errors="replace"))
                cur.clear()
        else:
            cur.append(b)
    if cur:
        out.append(cur.decode("ascii", errors="replace"))
    return out


def clean_wav_bytes(wav_path: str) -> bytes:
    """Limpia chunks corruptos o metadatos fuera de rango dejando RIFF/fmt/data limpios."""
    with open(wav_path, "rb") as f:
        raw = f.read()
    if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return raw
    pos = 12
    fmt_chunk = None
    data_chunk = None
    smpl_chunk = None
    while pos + 8 <= len(raw):
        cid = raw[pos:pos + 4]
        csize = struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        cend = pos + 8 + csize
        if cend > len(raw):
            break
        payload = raw[pos + 8:cend]
        if cid == b"fmt ":
            fmt_chunk = payload[:16] if len(payload) >= 16 else payload
        elif cid == b"data":
            data_chunk = payload
        elif cid == b"smpl" and len(payload) >= 36:
            smpl_chunk = payload
        pos = cend + (csize % 2)
    if fmt_chunk is None or data_chunk is None:
        return raw
    # El S5000 solo entiende PCM de 16 bits (mono o estereo): si llega otro formato (24/32 bits, coma
    # flotante, 8 bits, WAVE_FORMAT_EXTENSIBLE, mas de 2 canales) se carga VACIO en la RAM.
    try:
        info = wav_info(raw)
        tag_raw = struct.unpack("<H", fmt_chunk[0:2])[0] if len(fmt_chunk) >= 2 else 1
        if info.get("ok") and (tag_raw != 1 or info["bits"] != 16 or info["channels"] > 2):
            chans = _wav_to_channels(raw, info)[:2]
            loop = None
            for ls, le in info.get("loops") or []:
                if ls < le < info["frames"]:
                    loop = (ls, le + 1)
                    break
            root = info.get("root")
            conv = _channels_to_wav(chans, info["rate"], 16, 1,
                                    root=root if root is not None and 0 <= root <= 127 else None, loop=loop)
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(conv)
            try:
                return clean_wav_bytes(tf.name)
            finally:
                os.remove(tf.name)
    except Exception:
        pass
    # Nota raiz y loop (chunk smpl): se conservan, pero reconstruidos y validados para el sampler
    smpl_clean = b""
    if smpl_chunk is not None and len(fmt_chunk) >= 14:
        align = max(1, struct.unpack("<H", fmt_chunk[12:14])[0])
        frames = len(data_chunk) // align
        root = struct.unpack("<I", smpl_chunk[12:16])[0]
        root = root if 0 <= root <= 127 else 60
        n = struct.unpack("<I", smpl_chunk[28:32])[0]
        loops = []
        for k in range(min(n, 4)):
            o = 36 + 24 * k
            if o + 24 > len(smpl_chunk):
                break
            ls, le = struct.unpack("<II", smpl_chunk[o + 8:o + 16])
            if ls < le < frames:
                loops.append((ls, le))
        smpl_clean = struct.pack("<IIIIIIIII", 0, 0, struct.unpack("<I", smpl_chunk[8:12])[0], root,
                                 struct.unpack("<I", smpl_chunk[16:20])[0], 0, 0, len(loops), 0)
        for k, (ls, le) in enumerate(loops):
            smpl_clean += struct.pack("<IIIIII", k, 0, ls, le, 0, 0)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk
    if len(fmt_chunk) % 2:
        body += b"\x00"
    # mismo orden que los WAV que exporta el propio S5000: fmt, smpl, data
    if smpl_clean:
        body += b"smpl" + struct.pack("<I", len(smpl_clean)) + smpl_clean
    body += b"data" + struct.pack("<I", len(data_chunk)) + data_chunk
    if len(data_chunk) % 2:
        body += b"\x00"
    return b"RIFF" + struct.pack("<I", len(body)) + body


DEBUG_DUMP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s5000_ultima_descarga.bin")
TRACE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s5000_traza_usb.txt")


SAMPLER_ERRORS = {
    0x000: "orden no soportada", 0x001: "formato de mensaje invalido (faltan datos)",
    0x002: "parametro fuera de rango", 0x003: "error desconocido", 0x004: "elemento no encontrado",
    0x005: "no se pudo crear el elemento", 0x006: "no se pudo borrar el elemento",
    0x081: "checksum invalido",
    0x101: "disco: disco seleccionado no valido", 0x102: "disco: error al cargar",
    0x103: "disco: elemento no encontrado", 0x104: "disco: no se pudo crear",
    0x105: "disco: carpeta no vacia", 0x106: "disco: no se pudo borrar", 0x107: "disco: error desconocido",
    0x108: "disco: error al guardar", 0x109: "disco: espacio insuficiente", 0x10A: "disco: error al guardar",
    0x10B: "disco: protegido contra escritura", 0x10C: "disco: handle de disco no valido",
    0x10D: "disco: disco vacio", 0x10E: "disco: operacion abortada", 0x10F: "disco: fallo al abrir",
    0x110: "disco: error de lectura", 0x111: "disco: disco no preparado", 0x112: "disco: error SCSI",
    0x181: "el keygroup no existe en el program actual",
}


def sampler_error_code(data: bytes) -> int:
    """Codigo de error de una respuesta 'E': dos bytes de 7 bits, el BAJO primero (como aksy y s5000-tools)."""
    if len(data) < 2:
        return data[0] if data else 0
    return ((data[1] & 0x7F) << 7) | (data[0] & 0x7F)


class OperationCancelled(Exception):
    """El usuario pulso Detener: la operacion para limpiamente al terminar el archivo en curso."""


class InvalidAudioData(RuntimeError):
    """Los bytes recibidos del Akai no forman un archivo RIFF (WAV/AKP) valido."""


def extract_riff(data: bytes, expected_form: bytes = None) -> bytes:
    """
    Busca una cabecera RIFF valida dentro de los bytes recibidos y devuelve solo el archivo.
    Corrige desalineaciones de cabecera USB (4 o 5 bytes de prefijo) y recorta basura final.
    Lanza InvalidAudioData con diagnostico si no hay un RIFF utilizable.
    """
    idx = data.find(b"RIFF", 0, 256)
    if idx == -1 or len(data) < idx + 12:
        raise InvalidAudioData(
            f"El Akai devolvio {len(data)} bytes sin cabecera RIFF/WAVE. "
            f"Primeros bytes: {data[:24].hex(' ')}"
        )
    form = data[idx + 8:idx + 12]
    if expected_form and form != expected_form:
        raise InvalidAudioData(
            f"Cabecera RIFF de tipo '{form.decode('ascii', 'replace')}', se esperaba "
            f"'{expected_form.decode('ascii')}' ({len(data)} bytes recibidos)."
        )
    riff_size = struct.unpack("<I", data[idx + 4:idx + 8])[0]
    if form != b"WAVE":
        # Los .AKP/.AKM de Akai traen el tamano RIFF a 0 (rareza del formato): el tamano real
        # se obtiene recorriendo sus chunks (prg, out, tune, lfo, mods, kgrp...).
        pos = idx + 12
        chunks = 0
        while pos + 8 <= len(data):
            cid = data[pos:pos + 4]
            if not all(32 <= c < 127 for c in cid):
                break
            csize = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            if pos + 8 + csize > len(data):
                raise InvalidAudioData(
                    f"Archivo incompleto: el chunk '{cid.decode('ascii', 'replace')}' necesita "
                    f"{csize} bytes y solo quedan {len(data) - pos - 8}.")
            pos += 8 + csize
            chunks += 1
        if chunks == 0:
            raise InvalidAudioData(f"Archivo {form.decode('ascii', 'replace')} sin contenido ({len(data)} bytes).")
        return data[idx:pos]
    end = idx + 8 + riff_size
    if riff_size < 4 or end > len(data):
        got = len(data) - idx
        # Tolerar solo un byte de relleno final; cualquier otra cosa es una descarga incompleta
        if riff_size < 4 or got < riff_size + 8 - 1:
            raise InvalidAudioData(
                f"Archivo incompleto: la cabecera RIFF indica {riff_size + 8} bytes y solo llegaron {got}."
            )
        return data[idx:]
    out = data[idx:end]
    if form == b"WAVE" and b"data" not in out:
        raise InvalidAudioData("El WAV recibido no contiene chunk 'data' (sin audio).")
    return out


def dump_debug(data: bytes):
    try:
        with open(DEBUG_DUMP_PATH, "wb") as f:
            f.write(data)
    except Exception:
        pass


AKAI_NAME_MAX = 20  # el S5000 admite nombres de sample/program de hasta 20 caracteres


def _recycle(path: str):
    """Envia un archivo o carpeta a la Papelera de reciclaje de Windows."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(path) + "\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    r = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if r != 0 or os.path.exists(path):
        raise OSError(f"no se pudo enviar a la Papelera (codigo {r}); ¿esta abierto en otro programa?")


def akai_safe_name(filename: str) -> str:
    stem, ext = os.path.splitext(filename)
    safe_stem = "".join(c if (c.isascii() and c.isalnum()) or c in ("_", "-", " ", ".", "#", "+")
                        else "_" for c in stem).strip()
    if not safe_stem:
        safe_stem = "SAMPLE"
    safe_stem = safe_stem[:AKAI_NAME_MAX].rstrip().upper()
    return safe_stem + ext.upper()


def _locked(fn):
    """Serializa el acceso al USB: una sola operacion a la vez (hilo de descarga + interfaz)."""
    @functools.wraps(fn)
    def wrapper(self, *a, **k):
        with self.lock:
            return fn(self, *a, **k)
    return wrapper


class PreviewCancelled(Exception):
    """El usuario no quiso esperar la transferencia de un sample grande (kept: se queda en la RAM del Akai)."""
    def __init__(self, kept=False):
        super().__init__("cancelado")
        self.kept = kept


class AkaiS5000USB:
    def __init__(self, logger=None):
        self.dev = None
        self.backend = None
        self.logger = logger
        self.lock = threading.RLock()
        # Ubicacion actual conocida en el sampler: (handle_disco, (carpeta, subcarpeta, ...)) o None
        # Si el path es None, se sabe el disco pero no la carpeta.
        self.cur_loc = None
        self.progress_cb = None  # callable(hechos, total)
        self.trace = None            # archivo de traza USB abierto (o None)
        self.trace_lock = threading.Lock()
        self._trace_t0 = 0.0
        # Caja negra: ultimas lineas de trafico USB siempre en memoria; se vuelcan a disco solas si el
        # sampler deja de responder o hay un error USB.
        import collections
        self.blackbox = collections.deque(maxlen=6000)
        self.blackbox_dir = None
        self._bb_t0 = time.time()
        self._bb_last_dump = 0.0
        self._last_cmd_t = 0.0
        self.disk_get_ok = None  # None = sin probar, True/False = resultado de la orden 0x41

    def _progress(self, done: int, total: int):
        if self.progress_cb:
            try:
                self.progress_cb(done, total)
            except Exception:
                pass

    def _log(self, msg: str):
        if self.logger:
            try:
                self.logger(msg)
            except Exception:
                pass

    def connect(self):
        self.disconnect()
        self.cur_loc = None
        self.backend = libusb_package.get_libusb1_backend()
        self.dev = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID, backend=self.backend)
        if self.dev is None:
            raise RuntimeError("No se detecta Akai S5000/S6000 en USB (VID:09E8 PID:005E). Cierra S56K Editor o ak.Sys.")
        try:
            if self.dev.is_kernel_driver_active(0):
                self.dev.detach_kernel_driver(0)
        except Exception:
            pass
        try:
            self.dev.set_configuration()
        except Exception:
            pass
        usb.util.claim_interface(self.dev, 0)
        try:
            self.dev.clear_halt(EP_OUT)
            self.dev.clear_halt(EP_IN)
        except Exception:
            pass

        # Handshake obligatorio de ak.Sys
        self.write_raw(bytes([0x03, 0x14]))
        self.write_raw(bytes([0x04, 0x03]))
        self.drain_in(timeout=120)

        # Otra aplicacion (p.ej. S56K Editor) puede haber dejado activada la verificacion de checksum:
        # entonces el sampler rechaza todo con el error 0x081. "00 04 00" (desactivarla) se envia CON
        # checksum: si estaba activada lo acepta, y si no lo estaba el byte extra se ignora.
        self.disable_checksum()
        # Desactivar confirmaciones "O" (00 01 00) y item sync (00 03 00)
        self.send_sysex(0x00, 0x01, bytes([0x00]), checksum=True)
        self.send_sysex(0x00, 0x03, bytes([0x00]), checksum=True)
        self.drain_in(timeout=120)

    def disconnect(self):
        if self.dev is not None:
            try:
                usb.util.release_interface(self.dev, 0)
            except Exception:
                pass
            try:
                usb.util.dispose_resources(self.dev)
            except Exception:
                pass
            self.dev = None

    def disable_checksum(self):
        """Desactiva la verificacion de checksum SysEx del sampler (00 04 00)."""
        self.trace_line("==", "Desactivando verificacion de checksum (00 04 00 + checksum)")
        self.drain_in(timeout=30)
        self.send_sysex(0x00, 0x04, bytes([0x00]), checksum=True)
        self.drain_in(timeout=150)

    def recover_bus(self):
        """Limpia el bus USB tras un comando no soportado o timeout sin desconectar."""
        if self.dev is None:
            return
        try:
            self.dev.clear_halt(EP_OUT)
            self.dev.clear_halt(EP_IN)
        except Exception:
            pass
        self.drain_in(timeout=120)

    # ------------------------------------------------------------------
    # TRAZA USB: registra todo lo que se envia y se recibe (para informes de fallos)
    # ------------------------------------------------------------------
    TRACE_HEX = 48  # bytes de cada paquete que se escriben en hexadecimal

    def start_trace(self, path: str, header_lines=()):
        self.stop_trace()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        f = open(path, "w", encoding="utf-8", buffering=1)
        self._trace_t0 = time.time()
        for line in header_lines:
            f.write(f"# {line}\n")
        f.write("#\n# Formato: tiempo(s)  direccion  bytes  contenido(hex)\n"
                "#   ->  PC envia al Akai     <-  Akai responde al PC\n"
                "#   ==  orden SysEx descifrada   !!  error   ##  mensaje del programa\n#\n")
        self.trace = f

    def stop_trace(self):
        with self.trace_lock:
            f, self.trace = self.trace, None
        if f:
            try:
                f.write(f"# fin de la traza ({time.strftime('%Y-%m-%d %H:%M:%S')})\n")
                f.close()
            except Exception:
                pass

    def trace_line(self, tag: str, text: str):
        self.blackbox.append(f"{time.strftime('%H:%M:%S')} {time.time() - self._bb_t0:10.3f}  {tag}  {text}")
        f = self.trace
        if f is None:
            return
        try:
            with self.trace_lock:
                if self.trace is not None:
                    self.trace.write(f"{time.time() - self._trace_t0:10.3f}  {tag}  {text}\n")
        except Exception:
            pass

    def _trace_pkt(self, tag: str, data: bytes, note: str = ""):
        h = data[:self.TRACE_HEX].hex(" ")
        if len(data) > self.TRACE_HEX:
            h += " …"
        if data == BUSY_BYTES:
            note = note or "(AkaI = ocupado)"
        self.trace_line(tag, f"{len(data):6d}  {h}" + (f"   {note}" if note else ""))

    def dump_blackbox(self, reason: str):
        """Vuelca la caja negra a trazas/s5000_cajanegra_*.txt (como mucho una vez cada 20 s)."""
        if not self.blackbox_dir or time.time() - self._bb_last_dump < 20:
            return None
        self._bb_last_dump = time.time()
        try:
            os.makedirs(self.blackbox_dir, exist_ok=True)
            path = os.path.join(self.blackbox_dir, time.strftime("s5000_cajanegra_%Y%m%d_%H%M%S.txt"))
            lines = list(self.blackbox)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"# S5000 Manager - caja negra (volcado automatico)\n# Motivo: {reason}\n"
                        f"# Fecha: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                        f"# Ultimas {len(lines)} lineas de trafico USB (hora, segundos, direccion, bytes, hex)\n#\n")
                f.write("\n".join(lines) + "\n")
            self._log(f"Caja negra guardada: {path}")
            return path
        except Exception:
            return None

    def write_raw(self, data: bytes):
        if self.dev is None:
            raise RuntimeError("USB no conectado.")
        try:
            self.dev.write(EP_OUT, data, timeout=2000)
        except Exception as ex:
            self._trace_pkt("!!", data, f"ERROR al enviar: {ex}")
            self.dump_blackbox(f"error USB al enviar: {ex}")
            raise
        self._trace_pkt("->", data)

    def read_raw(self, size: int = 4096, timeout: int = 1500) -> bytes:
        if self.dev is None:
            raise RuntimeError("USB no conectado.")
        try:
            arr = self.dev.read(EP_IN, size, timeout=timeout)
        except usb.core.USBTimeoutError:
            if timeout >= 1000:  # los sondeos cortos (vaciado del bus) no se apuntan
                self.trace_line("<-", f"     0  (sin respuesta en {timeout} ms)")
            return b""
        except Exception as ex:
            self.trace_line("!!", f"ERROR al leer: {ex}")
            self.dump_blackbox(f"error USB al leer: {ex}")
            raise
        data = bytes(arr)
        self._trace_pkt("<-", data)
        return data

    def _drain_until_quiet(self, quiet_s: float = 1.0, max_s: float = 30.0):
        """Descarta todo lo que llegue hasta que el bus quede en silencio quiet_s segundos."""
        end = time.time() + max_s
        last = time.time()
        while time.time() < end and time.time() - last < quiet_s:
            try:
                if self.read_raw(4096, timeout=200):
                    last = time.time()
            except Exception:
                self.recover_bus()
                break

    def drain_in(self, timeout: int = 80):
        while True:
            chunk = self.read_raw(4096, timeout=timeout)
            if not chunk:
                break

    def send_sysex(self, section: int, item: int, payload: bytes = b"", checksum: bool = False):
        body = payload
        if checksum:
            # checksum = (seccion + item + datos) & 0x7F, antes de F7 (s5000-tools, docs/protocol.md)
            body = payload + bytes([(section + item + sum(payload)) & 0x7F])
        msg = bytes([0xF0, AKAI_MFR, MODEL_ID, DEV_ID, 0x00, 0x00, section, item]) + body + bytes([0xF7])
        for i in range(0, len(msg), 61):
            piece = msg[i:i + 61]
            hdr = bytes([0x10, len(piece) & 0xFF, (len(piece) >> 8) & 0xFF])
            self.write_raw(hdr + piece)

    def read_sysex_reply(self, timeout_ms: int = 3500):
        """Lee una respuesta SysEx completa. Las respuestas grandes (p. ej. la lista de una carpeta con
        cientos de archivos) llegan durante varios segundos: mientras sigan llegando datos se espera,
        y solo se abandona tras un silencio largo."""
        buf = bytearray()
        now = time.time()
        first_wait = timeout_ms * 1.7 / 1000      # hasta el primer byte (misma tolerancia que antes)
        idle_wait = max(3.0, timeout_ms / 1000)   # silencio maximo entre trozos de una respuesta
        last = now
        hard_end = now + max(first_wait, 180)     # tope absoluto
        while time.time() < hard_end:
            pkt = self.read_raw(4096, timeout=250)
            if not pkt:
                if buf and 0xF7 in buf:
                    break
                if time.time() - last > (idle_wait if buf else first_wait):
                    break
                continue
            last = time.time()
            if pkt == BUSY_BYTES:
                continue
            if not buf:
                idx = pkt.find(0xF0)
                if idx == -1:
                    continue
                buf.extend(pkt[idx:])
            else:
                buf.extend(pkt)
            if 0xF7 in buf:
                end = buf.index(0xF7)
                frame = bytes(buf[:end + 1])
                if len(frame) >= 9 and frame[:3] == bytes([0xF0, AKAI_MFR, MODEL_ID]):
                    refs = ((frame[3] >> 5) & 0x03) + 1
                    at = 4 + refs
                    status = frame[at]
                    sec = frame[at + 1]
                    itm = frame[at + 2]
                    data = frame[at + 3:-1]
                    if status == 0x4F:  # 'O' ack
                        buf = buf[end + 1:]
                        continue
                    return status, sec, itm, data
                buf = buf[end + 1:]
        return None

    @_locked
    def sysex_cmd(self, section: int, item: int, payload: bytes = b"", expect_reply: bool = True, timeout_ms: int = 3500):
        if section == 0x10 and item == 0x01:
            raise RuntimeError("Comando 10 01 bloqueado por seguridad (reinicia OS 2.14).")
        # Si una orden larga (p. ej. cargar un sample enorme en RAM) se quedo sin respuesta, el sampler sigue
        # ocupado y no contesta a nada hasta terminarla: se espera a su respuesta atrasada antes de seguir.
        late = getattr(self, "_late_reply", None)
        if late:
            self._late_reply = None
            (lsec, litm), deadline = late
            wait_ms = int(max(0.0, deadline - time.time()) * 1000)
            if wait_ms > 0:
                self.trace_line("##", f"Esperando a que el sampler termine {lsec:02X} {litm:02X} (hasta {wait_ms // 1000} s)…")
                self._log(f"  Esperando a que el Akai termine la orden anterior (hasta {wait_ms // 1000} s)…")
                t_end = time.time() + wait_ms / 1000
                while time.time() < t_end:
                    r = self.read_sysex_reply(timeout_ms=int(max(500, (t_end - time.time()) * 1000)))
                    if r is None:
                        break
                    if (r[1], r[2]) == (lsec, litm):
                        self.trace_line("<-", f"Respuesta atrasada de {lsec:02X} {litm:02X} recibida")
                        break
        self.drain_in(timeout=30)
        # Ritmo minimo entre ordenes: el S5000 (sobre todo abriendo .iso del SCSI2SD) no agradece rafagas
        gap = time.time() - self._last_cmd_t
        if gap < 0.025:
            time.sleep(0.025 - gap)
        self._last_cmd_t = time.time()
        if True:
            txt = [t for t in decode_strings(payload) if t and all(32 <= ord(c) < 127 for c in t)] \
                if payload and payload[-1:] == b"\x00" else []
            self.trace_line("==", f"SYSEX {section:02X} {item:02X}  datos: {payload.hex(' ') or '-'}"
                                  + (f"  {txt!r}" if txt else ""))
        self.send_sysex(section, item, payload)
        if not expect_reply:
            return None
        t_end = time.time() + timeout_ms / 1000
        while True:
            rep = self.read_sysex_reply(timeout_ms=int(max(300, (t_end - time.time()) * 1000)))
            # una respuesta atrasada de otra orden no es la nuestra: se descarta y se sigue esperando
            if rep is not None and (rep[1], rep[2]) != (section, item) and rep[1] in range(0x00, 0x80):
                self.trace_line("##", f"Respuesta atrasada de {rep[1]:02X} {rep[2]:02X} descartada")
                if time.time() < t_end:
                    continue
                rep = None
            break
        if rep is None:
            self.trace_line("!!", f"SYSEX {section:02X} {item:02X}: sin respuesta en {timeout_ms} ms")
            self.dump_blackbox(f"el sampler no respondio a SYSEX {section:02X} {item:02X}")
            if (section, item) in ((0x10, 0x2A), (0x10, 0x40), (0x10, 0x41)):
                # cargas/escrituras de disco: el sampler sigue trabajando; la siguiente orden esperara su final
                self._late_reply = ((section, item), time.time() + 240)
            else:
                self._drain_until_quiet()   # que los restos de esa respuesta no se mezclen con la siguiente orden
            raise TimeoutError(f"Sin respuesta del Akai para {section:02X} {item:02X}")
        status, sec, itm, data = rep
        if status == 0x45:  # 'E'
            code = sampler_error_code(data)
            desc = SAMPLER_ERRORS.get(code, "codigo no documentado")
            self.trace_line("!!", f"SYSEX {section:02X} {item:02X}: ERROR del sampler 0x{code:03X} ({desc}) "
                                  f"bytes: {data[:2].hex(' ')}")
            if code == 0x081 and not getattr(self, "_chk_retry", False):
                # La verificacion de checksum se quedo activada (otra app): desactivarla y reintentar
                self._chk_retry = True
                try:
                    self.disable_checksum()
                    return self.sysex_cmd(section, item, payload, expect_reply, timeout_ms)
                finally:
                    self._chk_retry = False
            raise RuntimeError(f"Error del sampler 0x{code:03X} ({desc}) en comando {section:02X} {item:02X}")
        if True:
            self.trace_line("==", f"SYSEX {section:02X} {item:02X}: respuesta '{chr(status)}' {len(data)} bytes")
        return data

    def list_disks(self):
        data = self.sysex_cmd(0x10, 0x05)
        disks = []
        pos = 0
        while pos + 6 <= len(data):
            handle = decode_u14(data[pos:pos + 2])
            dtype = data[pos + 2]
            dformat = data[pos + 3]
            scsi_id = data[pos + 4]
            writable = data[pos + 5] != 0
            end = data.find(0x00, pos + 6)
            if end == -1:
                name = data[pos + 6:].decode("ascii", errors="replace")
                pos = len(data)
            else:
                name = data[pos + 6:end].decode("ascii", errors="replace")
                pos = end + 1
            disks.append({
                "handle": handle,
                "type": dtype,
                "format": dformat,
                "scsi_id": scsi_id,
                "writable": writable,
                "name": name or f"DISK_{handle}"
            })
        return disks

    @_locked
    def select_disk(self, handle: int):
        self.cur_loc = None
        self.sysex_cmd(0x10, 0x02, encode_u14(handle))
        self.cur_loc = (handle, None)

    def get_disk_path(self) -> str:
        data = self.sysex_cmd(0x10, 0x09)
        strs = decode_strings(data)
        return strs[0] if strs else ""

    HIDDEN_FOLDERS = ("system volume information", "$recycle.bin", "recycler", "recycled")

    def list_folders(self):
        cnt_data = self.sysex_cmd(0x10, 0x10)
        if decode_u14(cnt_data) == 0:
            return []
        data = self.sysex_cmd(0x10, 0x12)
        # Carpetas de sistema que Windows crea en las tarjetas FAT32: no tienen nada del Akai
        return [f for f in decode_strings(data) if f.strip().lower() not in self.HIDDEN_FOLDERS]

    def list_files(self):
        cnt_data = self.sysex_cmd(0x10, 0x20)
        if decode_u14(cnt_data) == 0:
            return []
        data = self.sysex_cmd(0x10, 0x22)
        return decode_strings(data)

    @_locked
    def open_folder(self, name: str):
        prev = self.cur_loc
        self.cur_loc = None
        self.sysex_cmd(0x10, 0x13, encode_str(name))
        if prev is not None:
            if name == "":
                self.cur_loc = (prev[0], ())
            elif prev[1] is not None:
                self.cur_loc = (prev[0], prev[1] + (name,))

    @_locked
    def parent_folder(self):
        prev = self.cur_loc
        if prev is not None and prev[1] == ():
            return  # ya en la raiz: "10 14" ahi solo daria error
        self.cur_loc = None
        self.sysex_cmd(0x10, 0x14)
        if prev is not None and prev[1]:
            self.cur_loc = (prev[0], prev[1][:-1])

    @_locked
    def nav_to(self, handle: int, parts):
        """Va a disco+carpeta. Si ya estamos ahi (o en un antecesor) se ahorra los pasos ya hechos."""
        parts = tuple(parts)
        if self.cur_loc == (handle, parts):
            return
        try:
            if self.cur_loc is None or self.cur_loc[0] != handle:
                self.select_disk(handle)
            cur = self.cur_loc[1] if self.cur_loc else None
            if cur is not None and len(cur) <= len(parts) and parts[:len(cur)] == cur:
                rest = parts[len(cur):]
            elif cur is not None and len(cur) == len(parts) + 1 and cur[:-1] == parts and len(cur) > 0:
                try:
                    self.parent_folder()
                    return
                except Exception:
                    self.cur_loc = (handle, None)  # algo no cuadraba: rehacer la ruta desde la raiz
                    self.open_folder("")
                    rest = parts
            else:
                self.open_folder("")
                rest = parts
            for part in rest:
                self.open_folder(part)
        except Exception:
            self.cur_loc = None
            raise

    def rename_folder(self, old_name: str, new_name: str):
        self.sysex_cmd(0x10, 0x18, encode_str(old_name) + encode_str(new_name))

    def create_folder(self, name: str):
        self.sysex_cmd(0x10, 0x16, encode_str(name))

    def delete_folder(self, name: str):
        self.sysex_cmd(0x10, 0x17, encode_str(name))

    def delete_file(self, name: str):
        self.sysex_cmd(0x10, 0x29, encode_str(name))

    def rename_file(self, old_name: str, new_name_no_ext: str):
        self.sysex_cmd(0x10, 0x28, encode_str(old_name) + encode_str(new_name_no_ext))

    def list_ram_samples(self):
        cnt_data = self.sysex_cmd(0x0E, 0x10)
        if decode_u14(cnt_data) == 0:
            return []
        data = self.sysex_cmd(0x0E, 0x12)
        return decode_strings(data)

    def list_ram_programs(self):
        # Programs en S5000/S6000: seccion 0x0A (0x0C son los Multis). 0A 10 = numero, 0A 19 = nombres
        cnt_data = self.sysex_cmd(0x0A, 0x10)
        if decode_u14(cnt_data) == 0:
            return []
        data = self.sysex_cmd(0x0A, 0x19)
        return decode_strings(data)

    @_locked
    def _usb_put(self, cmd: int, file_bytes: bytes, akai_filename: str):
        """
        Subida PC -> Akai (protocolo aksy, igual para RAM y disco):
          PC  -> cmd + tamano(4B big-endian) + "NOMBRE.EXT\0"
          AKAI-> 8 bytes: offset(4B) + tamano_bloque(4B)  -> PC envia ese trozo + 0x00
          AKAI-> 1 byte 0x00 (o 5 bytes) = terminado ; 1 byte 0x01 = archivo rechazado
        """
        total = len(file_bytes)
        self.drain_in(timeout=30)
        self.write_raw(bytes([cmd]) + struct.pack(">I", total) + encode_str(akai_filename))
        self._progress(0, total)
        while True:
            req = self.read_raw(64, timeout=8000)
            if not req:
                raise TimeoutError("El Akai dejo de pedir bloques durante la transferencia.")
            if req == BUSY_BYTES:
                continue
            if len(req) == 1:
                if req[0] == 0x00:
                    self.read_raw(64, timeout=300)
                    break
                if req[0] == 0x01:
                    raise RuntimeError("El Akai rechazo el archivo (formato o nombre no valido).")
                raise RuntimeError(f"Respuesta inesperada del Akai: {req.hex(' ')}")
            if len(req) == 5:
                break
            if len(req) >= 8:
                offset, size = struct.unpack(">II", req[:8])
                if size == 0:
                    self.read_raw(64, timeout=300)
                    break
                if offset >= total:
                    continue  # ultimo acuse; esperar el final
                chunk = file_bytes[offset:offset + size]
                for p_ in range(0, len(chunk), 4096):
                    self.write_raw(chunk[p_:p_ + 4096])
                self.write_raw(b"\x00")
                self._progress(offset + len(chunk), total)

    def send_item_to_ram(self, file_bytes: bytes, akai_filename: str, is_program: bool = False):
        self._usb_put(0x22 if is_program else 0x20, file_bytes, akai_filename)

    def put_file_to_disk(self, file_bytes: bytes, akai_filename: str):
        """Escribe el archivo directamente en la carpeta actual del disco activo (0x40), sin pasar por RAM."""
        self._usb_put(0x40, file_bytes, akai_filename)

    @staticmethod
    def encode_dword(val: int) -> bytes:
        """DWORD de sysex Akai: 4 bytes de 7 bits, el MENOS significativo primero (formato aksy)."""
        val = int(val)
        return bytes([val & 0x7F, (val >> 7) & 0x7F, (val >> 14) & 0x7F, (val >> 21) & 0x7F])

    def save_ram_item_to_current_disk(self, name: str, is_program: bool = False, overwrite: bool = True):
        """
        10 2C = Save Memory Item to Disk (carpeta actual del disco activo).
        <DWORD handle> <BYTE tipo: 1=Multi 2=Program 3=Sample> <BOOL sobrescribir> <BYTE guardar hijos>
        El handle se obtiene seleccionando el item por nombre (0E 05 + 0E 13 / 0A 05 + 0A 12).
        """
        handle = self._set_current_by_name(name, is_program)
        kind = 2 if is_program else 3
        payload = self.encode_dword(handle) + bytes([kind, 1 if overwrite else 0, 0])
        self._log(f"  Guardando '{name}' (handle {handle}) en disco: 10 2C {payload.hex(' ')}")
        # Guardar un sample grande en el disco puede tardar
        self.sysex_cmd(0x10, 0x2C, payload, timeout_ms=60000)

    def wait_file_on_disk(self, filename: str, timeout_s: float = 8.0) -> bool:
        """Comprueba que el archivo aparece en la carpeta actual del disco."""
        target = self.norm_name(filename)
        ext = os.path.splitext(filename)[1].lower()
        t_end = time.time() + timeout_s
        while True:
            try:
                for f in self.list_files():
                    if self.norm_name(f) == target and (not ext or f.lower().endswith(ext)):
                        return True
            except Exception:
                self.recover_bus()
            if time.time() >= t_end:
                return False
            time.sleep(0.5)

    # ------------------------------------------------------------------
    # DESCARGA AKAI -> PC  (protocolo segun aksy / aksyxusb.c)
    #   PC  -> peticion: 0x21 + handle(2B, big-endian)   sample en RAM
    #                    0x23 + handle                    program en RAM
    #                    0x41 + "NOMBRE.WAV\0"            archivo del disco/carpeta actual
    #   AKAI-> 4 bytes big-endian = tamano del siguiente bloque (0 = fin)
    #   AKAI-> bloque de datos de ese tamano
    #   PC  -> 0x00  ("continua")  ... y se repite
    #   "AkaI" = ocupado (ignorar). 1 byte 0x01 = archivo invalido / no encontrado.
    # ------------------------------------------------------------------
    @_locked
    def _usb_get_stream(self, request: bytes, label: str = "", first_wait_ms: int = 20000) -> bytes:
        self.drain_in(timeout=60)
        trace = [f"CMD  -> {request[:40].hex(' ')}  ({label})"]
        buf = bytearray()
        blocks = 0
        total_hint = 0
        try:
            self.write_raw(request)
            while True:
                # Esperar la cabecera de bloque (4 bytes)
                # Si el Akai manda "AkaI" (ocupado) seguimos esperando; si no dice NADA,
                # en la primera cabecera nos rendimos a los first_wait_ms.
                status = b""
                silent_ms = 0
                limit_ms = first_wait_ms if blocks == 0 else 20000
                while silent_ms < limit_ms:
                    pkt = self.read_raw(4096, timeout=250)
                    if not pkt:
                        silent_ms += 250
                        continue
                    if pkt == BUSY_BYTES:
                        silent_ms = 0
                        continue
                    status = pkt
                    break
                if not status:
                    trace.append("TIMEOUT esperando cabecera de bloque")
                    raise TimeoutError(f"El Akai dejo de responder tras {len(buf)} bytes.")
                if len(status) == 1 and status[0] == 0x01:
                    trace.append("<- 01 (archivo invalido / no encontrado)")
                    raise RuntimeError("El Akai indica archivo invalido o no encontrado.")
                if len(status) != 4:
                    trace.append(f"<- inesperado ({len(status)} b) {status[:32].hex(' ')}")
                    raise RuntimeError(f"Respuesta USB inesperada: {status[:16].hex(' ')}")
                size = struct.unpack(">I", status)[0]
                if blocks < 30:
                    trace.append(f"<- bloque {blocks}: {size} bytes")
                if size == 0:
                    break
                if size > 64 * 1024 * 1024 or len(buf) + size > 512 * 1024 * 1024:
                    raise RuntimeError(f"Tamano de bloque absurdo ({size}); abortando.")
                got = 0
                busy_until = 0.0
                while got < size:
                    want = max(512, size - got)
                    chunk = self.read_raw(want, timeout=5000)
                    if chunk == BUSY_BYTES:
                        # "AkaI" en mitad de un bloque: el sampler esta ocupado (p. ej. terminando de
                        # cargar desde disco). No es audio: se espera un poco mas sin anadirlo.
                        busy_until = busy_until or time.time() + 15
                        if time.time() < busy_until:
                            continue
                    if not chunk or chunk == BUSY_BYTES or (got + len(chunk) > size):
                        trace.append(f"TIMEOUT/corte dentro del bloque {blocks} ({got}/{size})")
                        raise TimeoutError(f"Transferencia interrumpida en {len(buf) + got} bytes.")
                    buf.extend(chunk)
                    got += len(chunk)
                    if total_hint:
                        self._progress(len(buf), total_hint)
                blocks += 1
                if blocks == 1 and len(buf) >= 8 and buf[:4] == b"RIFF":
                    total_hint = struct.unpack("<I", bytes(buf[4:8]))[0] + 8
                    self._progress(len(buf), total_hint)
                self.write_raw(b"\x00")  # continuar
        finally:
            trace.append(f"recibidos = {len(buf)} bytes en {blocks} bloques")
            try:
                with open(TRACE_PATH, "w", encoding="utf-8") as f:
                    f.write("\n".join(trace) + "\n")
            except Exception:
                pass
            dump_debug(bytes(buf))
        return bytes(buf)

    def _set_current_by_name(self, filename: str, is_program: bool) -> int:
        """0E 05 / 0A 05 (seleccionar por nombre) + 0E 13 / 0A 12 (indice actual). Devuelve el handle."""
        sec = 0x0A if is_program else 0x0E
        get_idx = 0x12 if is_program else 0x13
        name = filename
        if name.lower().endswith((".wav", ".akp")):
            name = name[:-4]
        self.sysex_cmd(sec, 0x05, encode_str(name))
        return decode_u14(self.sysex_cmd(sec, get_idx))

    def download_ram_item(self, index: int, is_program: bool = False, name: str = None) -> bytes:
        cmd = 0x23 if is_program else 0x21
        expected = b"APRG" if is_program else b"WAVE"
        handle = index
        if name:
            try:
                handle = self._set_current_by_name(name, is_program)
                self._log(f"  '{name}' -> handle en RAM {handle}")
            except Exception as ex:
                self._log(f"  No se pudo obtener handle por nombre ({ex}); uso indice {index}")
                self.recover_bus()
        attempts = 3
        for attempt in range(1, attempts + 1):
            try:
                raw = self._usb_get_stream(bytes([cmd]) + struct.pack(">H", handle), f"RAM handle {handle}")
                break
            except (TimeoutError, OSError) as ex:   # OSError incluye los errores USB (Pipe error...)
                if attempt == attempts:
                    raise
                # Transferencia cortada: limpiar el bus, dar tiempo al sampler y repetir desde el principio
                self._log(f"  {ex} Reintentando ({attempt + 1}/{attempts})...")
                self.recover_bus()
                time.sleep(1.0 * attempt)
                self.drain_in(timeout=300)
                if name:
                    try:
                        handle = self._set_current_by_name(name, is_program)
                    except Exception:
                        self.recover_bus()
        data = extract_riff(raw, expected)
        self._log(f"  Descarga RAM handle {handle}: OK, {len(data)} bytes")
        if not is_program:
            wi = wav_info(data)
            if wi.get("ok") and wi["frames"] == 0:
                self._log(f"  ⚠ '{name or handle}' está VACÍO en la RAM del sampler (0 muestras): no hay audio que "
                          f"reproducir. Suele pasar al enviar un WAV que no es de 16 bits; bórralo de la RAM y vuelve a enviarlo.")
        return data

    def download_disk_file(self, filename: str) -> bytes:
        """Descarga directa del archivo de la carpeta actual del disco (0x41), sin pasar por RAM."""
        is_prog = filename.lower().endswith(".akp")
        expected = b"APRG" if is_prog else (b"WAVE" if filename.lower().endswith(".wav") else None)
        # el sampler lee todo el archivo del disco antes de contestar: hay que esperarle o
        # abandona con «USB Write Timeout.»
        raw = self._usb_get_stream(bytes([0x41]) + encode_str(filename), f"disco '{filename}'", first_wait_ms=30000)
        data = extract_riff(raw, expected) if expected else raw
        self._log(f"  Descarga directa de disco: OK, {len(data)} bytes")
        return data

    @staticmethod
    def norm_name(name: str) -> str:
        """Normaliza nombres Akai: quita solo extensiones conocidas y colapsa espacios."""
        n = name.strip()
        if n.lower().endswith((".wav", ".akp", ".akm")):
            n = n[:-4]
        return " ".join(n.upper().split())

    def find_in_ram(self, filename: str, is_program: bool):
        target = self.norm_name(filename)
        items = self.list_ram_programs() if is_program else self.list_ram_samples()
        for i, item_name in enumerate(items):
            if self.norm_name(item_name) == target:
                return i, items
        return None, items

    @staticmethod
    def load_timeout_ms(size: int) -> int:
        """Tiempo maximo para que el S5000 cargue un archivo del disco en RAM. Medido: ~1 MB/s desde el
        SCSI2SD (53 MB en 58 s); se deja el doble de margen. Sin tamaño conocido se esperan 4 minutos
        (el S5000 no da el tamaño de los archivos del disco y no contesta a nada mientras carga)."""
        if not size:
            return 240000
        return int(min(600000, max(15000, 20000 + size / 500)))

    def load_disk_file_to_ram(self, filename: str, is_program: bool = False, size: int = 0) -> int:
        """10 2A + nombre (formato aksy). Comprueba que aparece en RAM y devuelve su indice."""
        _, before = self.find_in_ram(filename, is_program)
        # 10 2A <nombre con extension> <modo>: modo 0 = carga normal (docs de s5000-tools)
        self.sysex_cmd(0x10, 0x2A, encode_str(filename) + bytes([0]), timeout_ms=self.load_timeout_ms(size))
        for _ in range(20):
            idx, after = self.find_in_ram(filename, is_program)
            if idx is not None:
                return idx
            if len(after) > len(before):
                return len(after) - 1
            time.sleep(0.3)
        raise RuntimeError("El Akai acepto la carga pero el archivo no aparecio en RAM.")

    def list_ram_multis(self):
        try:
            cnt = decode_u14(self.sysex_cmd(0x0C, 0x10))
        except Exception:
            return []
        return [None] * cnt   # solo interesa el numero

    def load_disk_to_memory(self, filename: str, size: int = 0):
        """Carga en la memoria del sampler un archivo de la carpeta actual del disco (como LOAD en el frontal).
        Un programa carga tambien sus samples y un multi sus programas. Devuelve (samples, programas) nuevos."""
        s0, p0 = len(self.list_ram_samples()), len(self.list_ram_programs())
        self.sysex_cmd(0x10, 0x2A, encode_str(filename) + bytes([0]),
                       timeout_ms=max(60000, self.load_timeout_ms(size)))
        last, stable = None, 0
        for _ in range(60):          # los programas/multis grandes tardan en terminar de cargar
            now = (len(self.list_ram_samples()), len(self.list_ram_programs()))
            stable = stable + 1 if now == last else 0
            last = now
            if stable >= 2 and (now != (s0, p0) or _ >= 4):
                break
            time.sleep(0.5)
        return last[0] - s0, last[1] - p0

    def delete_ram_by_name(self, name: str, is_program: bool = False):
        """0E 05 / 0A 05 (seleccionar por nombre) + 0E 08 / 0A 08 (borrar actual). Lanza excepcion si falla."""
        sec = 0x0A if is_program else 0x0E
        self._set_current_by_name(name, is_program)
        self.sysex_cmd(sec, 0x08, timeout_ms=5000)

    def delete_ram_item(self, index: int, is_program: bool = False, name: str = None):
        """Borra de RAM: seleccionar por nombre (x 05) y borrar el actual (x 08)."""
        if not name:
            return
        sec = 0x0A if is_program else 0x0E
        for attempt in (1, 2):
            try:
                self._set_current_by_name(name, is_program)
                self.sysex_cmd(sec, 0x08, timeout_ms=3000)
                return
            except Exception as ex:
                self.recover_bus()   # tras un corte el endpoint puede quedar bloqueado (Pipe error)
                if attempt == 2:
                    self._log(f"  Aviso: no se pudo borrar '{name}' de RAM: {ex}")
                else:
                    time.sleep(0.5)

    USB_KBPS = 290          # velocidad real de descarga por la IB-S56USB (USB 1.1)
    DISK_LOAD_MBPS = 0.9    # carga del disco del S5000 (SCSI2SD) a su RAM

    @_locked
    def download_from_disk_or_ram(self, filename: str, is_ram: bool = False, ram_index: int = 0,
                                  size: int = 0, confirm=None) -> bytes:
        """confirm(mb, t_carga, t_transfer) -> "go" | "keep" | "cancel": se pregunta tras cargar en RAM
        un archivo del disco cuando la transferencia al PC va a durar mas de 10 s."""
        is_prog = filename.lower().endswith(".akp")

        if is_ram:
            item = filename if filename.lower().endswith((".wav", ".akp")) else filename + (".AKP" if is_prog else ".WAV")
            return self.download_ram_item(ram_index, is_program=is_prog, name=item)

        # 1) Descarga directa del disco (lo que hace ak.Sys / aksy).
        #    En el S5000 no sirve para WAV/AKP: el sampler lee el archivo del disco antes de contestar,
        #    el PC deja de escuchar y el Akai se queda con «USB Write Timeout.» en pantalla, bloqueando
        #    la orden siguiente. Para WAV/AKP se usa siempre la RAM (fiable); la directa queda solo
        #    para otros tipos de archivo, que no se pueden cargar en RAM.
        direct = not filename.lower().endswith((".wav", ".akp"))
        if direct and self.disk_get_ok is not False:
            try:
                data = self.download_disk_file(filename)
                self.disk_get_ok = True
                return data
            except Exception as ex:
                # el Akai puede seguir intentando enviar: se le deja terminar antes de la orden siguiente
                time.sleep(3)
                self.drain_in(timeout=200)
                self.recover_bus()
                if self.disk_get_ok is None:
                    self.disk_get_ok = False
                    self._log(f"  Descarga directa de disco no disponible ({ex}); se usara la RAM en esta sesion.")
                else:
                    self._log(f"  Descarga directa de disco fallo: {ex}")

        # 2) Plan B: cargar a RAM, descargar de RAM y liberar la RAM
        idx, _ = self.find_in_ram(filename, is_prog)
        if idx is not None:
            self._log(f"  '{filename}' ya estaba en RAM")
            return self.download_ram_item(idx, is_program=is_prog, name=filename)
        self._log("  Cargando en RAM (10 2A)... (un sample muy grande puede tardar más de un minuto)")
        if size > 8 * 1024 * 1024:
            self._log(f"  Archivo grande ({size / 1048576:.0f} MB): el Akai tardará en cargarlo "
                      f"(hasta {self.load_timeout_ms(size) // 1000} s)…")
        t0 = time.time()
        idx = self.load_disk_file_to_ram(filename, is_program=is_prog, size=size)
        t_load = time.time() - t0
        self._log(f"  Cargado en la memoria del Akai en {t_load:.0f} s")
        keep = False
        try:
            if confirm is not None:
                mb = size / 1048576 if size else max(0.0, t_load - 0.4) * self.DISK_LOAD_MBPS
                t_xfer = mb * 1024 / self.USB_KBPS
                if t_xfer > 10:
                    choice = confirm(mb, t_load, t_xfer)
                    if choice == "keep":
                        keep = True
                        raise PreviewCancelled(kept=True)
                    if choice != "go":
                        raise PreviewCancelled(kept=False)
            return self.download_ram_item(idx, is_program=is_prog, name=filename)
        finally:
            if not keep:
                self.delete_ram_item(idx, is_program=is_prog, name=filename)


# =====================================================================
#  LECTURA DE WAV / AKP (inspector y dependencias)
# =====================================================================
import array as _array

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(n: int) -> str:
    """Nombre de nota con el criterio de Akai (nota MIDI 60 = C3, 24 = C0), como en la pantalla del S5000."""
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 2}"


def riff_chunks(data: bytes):
    """Lista (id, offset_payload, size) de los chunks de primer nivel de un RIFF."""
    out = []
    i = data.find(b"RIFF", 0, 64)
    if i < 0:
        return out
    pos = i + 12
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        out.append((cid, pos + 8, size))
        pos += 8 + size + (size & 1)
    return out


def akp_keygroups(data: bytes):
    """Keygroups de un .AKP: lista de (nota_baja, nota_alta, [nombres de sample])."""
    kgs = []
    for cid, off, size in riff_chunks(data):
        if cid != b"kgrp":
            continue
        body = data[off:off + size]
        p = 0
        low = high = None
        zones = []
        while p + 8 <= len(body):
            sc = body[p:p + 4]
            ss = struct.unpack("<I", body[p + 4:p + 8])[0]
            b = body[p + 8:p + 8 + ss]
            if sc == b"kloc" and len(b) >= 6:
                low, high = b[4], b[5]
            elif sc == b"zone" and len(b) >= 2:
                n = min(b[1], 20)
                if n:
                    zones.append(b[2:2 + n].decode("ascii", "replace").rstrip("\x00 ").rstrip() or
                                 b[2:2 + n].decode("ascii", "replace"))
            p += 8 + ss
        kgs.append((low, high, zones))
    return kgs


def akp_sample_refs(data: bytes):
    """Nombres de sample (sin extension) que usa un .AKP, sin repetir y en orden."""
    seen, out = set(), []
    for _l, _h, zones in akp_keygroups(data):
        for z in zones:
            k = AkaiS5000USB.norm_name(z)
            if k not in seen:
                seen.add(k)
                out.append(z)
    return out


def wav_info(data: bytes) -> dict:
    info = {"ok": False}
    for cid, off, size in riff_chunks(data):
        if cid == b"fmt " and size >= 16:
            tag, ch, rate, _br, align, bits = struct.unpack("<HHIIHH", data[off:off + 16])
            if tag == 0xFFFE and size >= 26:
                tag = struct.unpack("<H", data[off + 24:off + 26])[0]
            info.update(tag=tag, channels=ch, rate=rate, align=align, bits=bits)
        elif cid == b"data":
            info.update(data_off=off, data_size=min(size, len(data) - off))
        elif cid == b"smpl" and size >= 36:
            nloops = struct.unpack("<I", data[off + 28:off + 32])[0]
            loops = []
            for k in range(min(nloops, 4)):
                lo = off + 36 + 24 * k
                if lo + 24 <= len(data):
                    _id, typ, start, end, _f, _pc = struct.unpack("<IIIIII", data[lo:lo + 24])
                    loops.append((start, end))
            info["loops"] = loops
            info["root"] = struct.unpack("<I", data[off + 12:off + 16])[0]
    if "rate" in info and "data_off" in info and info.get("align"):
        info["frames"] = info["data_size"] // info["align"]
        info["seconds"] = info["frames"] / max(1, info["rate"])
        info["ok"] = True
    return info


def wav_peaks(data: bytes, info: dict, width: int):
    """Minimos/maximos por columna (-1..1) para cada canal (max. 2)."""
    ch, bits, tag = info["channels"], info["bits"], info["tag"]
    frames = info["frames"]
    off = info["data_off"]
    nb = bits // 8
    if frames <= 0 or nb == 0:
        return []
    raw = memoryview(data)[off:off + frames * info["align"]]
    total_samples = frames * ch
    if tag == 3 and bits == 32:
        arr = _array.array("f"); arr.frombytes(raw[:total_samples * 4]); scale = 1.0
    elif bits == 16:
        arr = _array.array("h"); arr.frombytes(raw[:total_samples * 2]); scale = 32768.0
    elif bits == 32:
        arr = _array.array("i"); arr.frombytes(raw[:total_samples * 4]); scale = 2147483648.0
    elif bits == 8:
        arr = None; scale = 128.0
    elif bits == 24:
        arr = None; scale = 8388608.0
    else:
        return []
    cols = max(1, width)
    per_col = max(1, frames // cols)
    step = max(1, per_col // 64)  # leer como mucho ~64 muestras por columna
    nch = min(ch, 2)
    out = [[] for _ in range(nch)]

    def sample(fr, c):
        if arr is not None:
            return arr[fr * ch + c] / scale
        p = fr * info["align"] + c * nb
        if bits == 8:
            return (raw[p] - 128) / scale
        return int.from_bytes(bytes(raw[p:p + 3]), "little", signed=True) / scale

    for col in range(cols):
        f0 = col * frames // cols
        f1 = max(f0 + 1, (col + 1) * frames // cols)
        for c in range(nch):
            lo, hi = 1.0, -1.0
            for fr in range(f0, f1, step):
                v = sample(fr, c)
                if v < lo: lo = v
                if v > hi: hi = v
            out[c].append((lo, hi))
    return out


def akai_ref_key(name: str) -> str:
    """Nombre con el que un sample queda en el Akai al enviarlo (mismo criterio que akai_safe_name).
    Sirve para emparejar referencias como 'tecklp@121' con el archivo 'tecklp@121.wav' o 'TECKLP_121.WAV'."""
    n = name.strip()
    if n.lower().endswith((".wav", ".akp", ".akm")):
        n = n[:-4]
    return akai_safe_name(n + ".WAV")[:-4]


def find_pc_wav_for_ref(folder: str, ref: str):
    """Busca en la carpeta del PC el WAV de un sample referenciado por un AKP."""
    target = AkaiS5000USB.norm_name(ref)
    loose = akai_ref_key(ref)
    found = None
    try:
        for e in os.scandir(folder):
            if e.is_file() and e.name.lower().endswith(".wav"):
                if AkaiS5000USB.norm_name(e.name) == target:
                    return e.path
                if found is None and akai_ref_key(e.name) == loose:
                    found = e.path
    except Exception:
        pass
    return found


def akp_safe_refs(data: bytes) -> bytes:
    """Al enviar un AKP: sus referencias a samples pasan a llamarse como se llamaran los WAV en el Akai
    (p. ej. 'tecklp@121' -> 'TECKLP_121'), para que el sampler los encuentre."""
    out = bytearray(data)
    for cid, off, size in riff_chunks(data):
        if cid != b"kgrp":
            continue
        p = off
        while p + 8 <= off + size:
            sc = data[p:p + 4]
            ss = struct.unpack("<I", data[p + 4:p + 8])[0]
            b = p + 8
            if sc == b"zone" and ss > 22 and data[b + 1]:
                n = min(20, data[b + 1])
                old = data[b + 2:b + 2 + n].decode("ascii", "replace")
                new = akai_ref_key(old).encode("ascii", "replace")[:20]
                if new != old.encode("ascii", "replace"):
                    out[b + 1] = len(new)
                    out[b + 2:b + 22] = new.ljust(20, b"\x00")
            p += 8 + ss
    return bytes(out)


def wav_loop_render(data: bytes, info: dict = None, start: int = 0, seconds: float = 20.0):
    """Simula el loop del sampler: [inicio..fin del loop] + el loop repetido hasta ~seconds.
    Devuelve (wav_bytes, (inicio, loop_ini, loop_fin_excl, frames_totales)) o None si no hay loop."""
    info = info or wav_info(data)
    loops = info.get("loops") or [] if info.get("ok") else []
    if not loops:
        return None
    frames, al, rate = info["frames"], info["align"], info["rate"]
    ls, le = loops[0]
    le_x = min(frames, le + 1)
    ls = max(0, min(ls, le_x - 1))
    if le_x - ls < 16 or start >= le_x:
        return None
    d0 = info["data_off"]
    head = data[d0 + start * al:d0 + le_x * al]
    loopb = data[d0 + ls * al:d0 + le_x * al]
    L = le_x - ls
    target = max(int(seconds * rate), le_x - start + L)
    reps = max(1, -(-(target - (le_x - start)) // L))
    reps = min(reps, max(1, (40 * 1048576) // max(1, len(loopb))))
    pcm = head + loopb * reps
    fmt = next((data[o:o + n] for cid, o, n in riff_chunks(data) if cid == b"fmt "), None)
    if fmt is None:
        return None
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + (b"\x00" if len(fmt) & 1 else b"")
    body += b"data" + struct.pack("<I", len(pcm)) + pcm + (b"\x00" if len(pcm) & 1 else b"")
    return b"RIFF" + struct.pack("<I", len(body)) + body, (start, ls, le_x, le_x - start + L * reps)


def run_playhead(app, cv, rate, f0, f1, frame_to_x, color="#ffffff", loop=None):
    """Dibuja en el canvas una linea que avanza mientras suena el audio [f0, f1) recien lanzado.
    Se detiene sola al terminar, al pulsar Stop o al empezar otro sonido (app._play_id cambia).
    loop=(inicio, loop_ini, loop_fin, total): la linea vuelve al inicio del loop como en el sampler."""
    pid, t0 = getattr(app, "_play_id", 0), getattr(app, "_play_t0", time.time())
    if loop:
        f0, ls, le_x, total = loop

    items = {}
    stats = {"n": 0, "t": time.time(), "done": False}

    def report():
        # una vez por reproduccion: cuantas veces por segundo se ha movido la linea y el reloj de Windows
        if stats["done"] or stats["n"] < 5:
            return
        stats["done"] = True
        fps = stats["n"] / max(0.001, time.time() - stats["t"])
        tm = windows_timer_ms()
        try:
            app.akai.trace_line("##", f"cabezal: {fps:.0f} act/s" + (f", reloj Windows {tm:.1f} ms" if tm else ""))
            if fps < 40:
                app.log(f"  Línea de reproducción: {fps:.0f} actualizaciones/s"
                        + (f" (reloj de Windows: {tm:.1f} ms)" if tm else ""))
        except Exception:
            pass

    def tick():
        try:
            if not cv.winfo_exists():
                return
            if stats["n"] and time.time() - stats["t"] > 2:
                report()
            if getattr(app, "_play_id", 0) != pid:
                report()
                cv.delete("playhead")
                return
            stats["n"] += 1
            e = max(0.0, (time.time() - t0) * rate)   # hasta que sale el sonido, quieta al principio
            if loop:
                if e >= total:
                    cv.delete("playhead")
                    return
                f = f0 + e
                if f >= le_x:
                    f = ls + (f - le_x) % (le_x - ls)
            else:
                f = f0 + e
                if f >= f1:
                    cv.delete("playhead")
                    return
            x = frame_to_x(f)
            h = cv.winfo_height()
            # se mueven la linea y el texto en vez de borrarlos y crearlos (mucho mas fluido);
            # si el canvas se ha redibujado entero, se vuelven a crear
            if not items or not cv.find_withtag("playhead"):
                cv.delete("playhead")
                items["l"] = cv.create_line(x, 0, x, h, fill=color, width=2, tags="playhead")
                items["t"] = cv.create_text(x + 4, h - 4, text="", anchor="sw", fill=color,
                                            font=("Segoe UI", 8, "bold"), tags="playhead")
            cv.coords(items["l"], x, 0, x, h)
            cv.coords(items["t"], x + 4, h - 4)
            cv.itemconfigure(items["t"], text=f"{f / rate:.2f} s")
            cv.tag_raise("playhead")
            cv.after(15, tick)
        except tk.TclError:
            pass
    tick()


class TreeSorter:
    """Ordenar una lista haciendo clic en la cabecera de una columna (otro clic invierte el orden).
    Las carpetas quedan siempre arriba. El orden elegido se recuerda y se aplica solo cada vez que
    la lista se vuelve a llenar."""
    _NOTE_IDX = None

    def __init__(self, tree, cols: dict, key: str = None, default=("#0", False)):
        self.tree, self.cols, self.key = tree, cols, key
        saved = (load_config().get("sort", {}) or {}).get(key) if key else None
        self.col, self.rev = (saved[0], bool(saved[1])) if saved and saved[0] in cols else default
        self._pending = False
        for c in cols:
            tree.heading(c, command=lambda c=c: self.toggle(c))
        self._headings()
        orig = tree.insert

        def insert(*a, **k):   # cada vez que se llena la lista, reordenar al terminar
            r = orig(*a, **k)
            if not self._pending:
                self._pending = True
                tree.after_idle(self.apply)
            return r
        tree.insert = insert

    def _headings(self):
        for c, (label, _kind) in self.cols.items():
            arrow = (" ▼" if self.rev else " ▲") if c == self.col else ""
            self.tree.heading(c, text=tr(label) + arrow)

    def toggle(self, col):
        self.rev = not self.rev if col == self.col else False
        self.col = col
        self._headings()
        self.apply()
        if self.key:
            cfg = load_config()
            cfg.setdefault("sort", {})[self.key] = [self.col, self.rev]
            save_config(cfg)

    @staticmethod
    def _natural(t):
        return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in _re.split(r"(\d+)", t.lower()) if x]

    @staticmethod
    def _size(t):
        m = _re.match(r"\s*([\d.,]+)\s*(B|KB|MB|GB)?", t or "")
        if not m:
            return -1.0
        v = float(m.group(1).replace(",", ""))
        return v * {"B": 1, "KB": 1024, "MB": 1048576, "GB": 1073741824}.get(m.group(2) or "B", 1)

    @classmethod
    def _note(cls, t):
        if cls._NOTE_IDX is None:
            cls._NOTE_IDX = {note_name(n): n for n in range(128)}
        return cls._NOTE_IDX.get((t or "").split(" ")[0].strip(), -1)

    def _value(self, iid):
        kind = self.cols[self.col][1]
        if self.col == "#0":
            raw = self.tree.item(iid, "text")
            raw = _re.sub(r"^[^\w(]+", "", raw)   # sin el icono inicial
        else:
            vals = self.tree.item(iid, "values")
            idx = list(self.tree["columns"]).index(self.col)
            raw = str(vals[idx]) if idx < len(vals) else ""
        if kind == "size":
            return (self._size(raw),)
        if kind == "num":
            try:
                return (float(raw),)
            except ValueError:
                return (float("inf"),)
        if kind == "note":
            return (self._note(raw),)
        return (self._natural(raw),)

    def apply(self):
        self._pending = False
        try:
            items = list(self.tree.get_children(""))
        except tk.TclError:
            return
        if len(items) < 2:
            return

        def is_dir(i):
            tags = self.tree.item(i, "tags")
            return bool(tags) and tags[0] in ("dir", "ak_dir")
        dirs = [i for i in items if is_dir(i)]
        others = [i for i in items if not is_dir(i)]
        order = []
        for group in (dirs, others):
            try:
                order += sorted(group, key=self._value, reverse=self.rev)
            except TypeError:
                order += group
        for pos, iid in enumerate(order):
            self.tree.move(iid, "", pos)


class FileInspector(tk.Toplevel):
    """Ventana de inspeccion: forma de onda y datos de un WAV, o keygroups y samples de un AKP."""

    def __init__(self, app, name: str, data: bytes, lookup=None, on_play=None, chop_dir=None, edit_path=None):
        super().__init__(app)
        apply_app_icon(self)
        self.app = app
        self.name = name
        self.data = data
        self.lookup = lookup
        self.on_play = on_play
        self.configure(bg="#181c24")
        self.title(f"Inspector — {name}")
        self.geometry("900x520")
        self.minsize(560, 360)
        top = tk.Frame(self, bg="#11151c")
        top.pack(fill=tk.X)
        tk.Label(top, text=name, fg="#58a6ff", bg="#11151c", font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT, padx=12, pady=8)
        if on_play:
            tk.Button(top, text="⏹ Stop", command=app.stop_audio, bg="#da3633", fg="white", relief=tk.FLAT,
                      padx=10, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(4, 12), pady=6)
            tk.Button(top, text="▶ Play", command=self.play_from_start, bg="#2ea043", fg="white",
                      relief=tk.FLAT, padx=10, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, pady=6)
        if (name.lower().endswith(".akp") or data[8:12] == b"APRG") and edit_path:
            tk.Button(top, text="🎹 Editar programa",
                      command=lambda: ProgramBuilder(app, os.path.dirname(edit_path), akp_path=edit_path),
                      bg="#1f6feb", fg="white", relief=tk.FLAT, padx=10,
                      font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(0, 8), pady=6)
        if not (name.lower().endswith(".akp") or data[8:12] == b"APRG"):
            tk.Button(top, text="✂ CHOP", command=lambda: ChopWindow(app, name, data, chop_dir or app.pc_dir),
                      bg="#a371f7", fg="white", relief=tk.FLAT, padx=10,
                      font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(0, 8), pady=6)
            tk.Button(top, text="✎ Editar", command=lambda: AudioEditor(app, name, data, edit_path),
                      bg="#1f6feb", fg="white", relief=tk.FLAT, padx=10,
                      font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(0, 8), pady=6)
        self.lbl_info = tk.Label(self, text="", fg="#e6edf3", bg="#181c24", anchor="w", justify=tk.LEFT,
                                 font=("Segoe UI", 10))
        self.lbl_info.pack(fill=tk.X, padx=12, pady=(8, 4))
        lname = name.lower()
        if lname.endswith(".akp") or data[8:12] == b"APRG":
            self._show_akp()
        else:
            self._show_wav()

    # --------------------------------------------------------------- WAV
    def _show_wav(self):
        info = wav_info(self.data)
        if not info.get("ok"):
            self.lbl_info.config(text="No se puede leer este WAV (formato no compatible).")
            return
        chs = {1: "Mono", 2: "Estereo"}.get(info["channels"], f"{info['channels']} canales")
        fmt = "float" if info["tag"] == 3 else "PCM"
        txt = (f"{info['rate']} Hz  ·  {info['bits']} bits {fmt}  ·  {chs}  ·  "
               f"{info['seconds']:.2f} s  ·  {info['frames']:,} frames  ·  {len(self.data) / 1048576:.2f} MB")
        loops = info.get("loops") or []
        if loops:
            txt += "\n" + "  ".join(f"Loop: {s:,} – {e:,}" for s, e in loops)
        if info.get("root"):
            txt += f"\nNota raiz: {info['root']} ({note_name(info['root'])})"
        self.lbl_info.config(text=txt)
        self.info = info
        self.piano = PianoCanvas(self, height=46, bar=False, on_note=self._note_on,
                                 on_note_off=self.app.note_player.off)
        self.piano.marks = {info.get("root") or 60: "#d29922"}
        self.piano.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=(0, 8))
        midi_attach(self, self._midi)
        self.cv = tk.Canvas(self, bg="#0d1117", highlightthickness=0)
        self.cv.pack(fill=tk.BOTH, expand=True, padx=12, pady=(4, 4))
        self.cv.bind("<Configure>", lambda e: self._draw_wave())
        self.wsel = None    # seleccion (inicio, fin) en frames
        if self.on_play:
            self.cv.bind("<ButtonPress-1>", self._sel_press)
            self.cv.bind("<B1-Motion>", self._sel_drag)
            self.cv.bind("<ButtonRelease-1>", self._sel_release)
            self.bind("<Escape>", lambda e: self._sel_clear())
            self.bind("<space>", lambda e: self.play_sel(self.v_sel_loop.get()) if self.wsel else self.play_from_start())
            self.cv.configure(cursor="hand2")
            foot = tk.Frame(self, bg="#181c24")
            foot.pack(fill=tk.X, padx=14, pady=(0, 8))
            tk.Label(foot, text="Clic: reproducir desde ese punto  ·  Arrastrar: seleccionar un trozo",
                     fg="#8b949e", bg="#181c24", font=("Segoe UI", 8)).pack(side=tk.LEFT)
            sf = tk.Frame(self, bg="#181c24")   # fila propia: no tapa la casilla del loop
            sf.pack(fill=tk.X, padx=14, pady=(0, 6), after=foot)
            self.lbl_sel = tk.Label(sf, text="", fg="#d29922", bg="#181c24", font=("Segoe UI", 9, "bold"))
            self.lbl_sel.pack(side=tk.LEFT, padx=(0, 6))
            self.btn_sel_once = tk.Button(sf, text="▶ Una vez", command=lambda: self.play_sel(False),
                                          bg="#2b3242", fg="white", relief=tk.FLAT, padx=8, state=tk.DISABLED,
                                          font=("Segoe UI", 9))
            self.btn_sel_once.pack(side=tk.LEFT, padx=(0, 4))
            self.btn_sel_loop = tk.Button(sf, text="🔁 En bucle", command=lambda: self.play_sel(True),
                                          bg="#2b3242", fg="white", relief=tk.FLAT, padx=8, state=tk.DISABLED,
                                          font=("Segoe UI", 9))
            self.btn_sel_loop.pack(side=tk.LEFT)
            self.v_sel_loop = tk.BooleanVar(value=False)
            Tooltip(self.btn_sel_once, "Reproduce la selección una vez (Espacio)")
            Tooltip(self.btn_sel_loop, "Repite la selección hasta pulsar Stop (Esc quita la selección)")
            if loops:
                self.v_loop = tk.BooleanVar(value=self.app.loop_play)
                tk.Checkbutton(foot, text="🔁 Reproducir con loop (como el sampler)", variable=self.v_loop,
                               command=lambda: self.app.set_loop_play(self.v_loop.get()), bg="#181c24",
                               fg="#e6edf3", selectcolor="#0d1117", activebackground="#181c24",
                               activeforeground="#e6edf3", font=("Segoe UI", 9)).pack(side=tk.RIGHT)

    def _fx(self, frame):
        return frame * max(50, self.cv.winfo_width()) / max(1, self.info["frames"])

    # --- seleccion en la forma de onda
    def _x_to_frame(self, x):
        return int(max(0, min(1, x / max(1, self.cv.winfo_width()))) * self.info["frames"])

    def _sel_press(self, e):
        self._press_x = e.x
        self._dragging = False

    def _sel_drag(self, e):
        if abs(e.x - getattr(self, "_press_x", e.x)) < 5 and not self._dragging:
            return
        self._dragging = True
        a, b = sorted((self._x_to_frame(self._press_x), self._x_to_frame(e.x)))
        self.wsel = (a, b) if b - a > 16 else None
        self._draw_sel()

    def _sel_release(self, e):
        if getattr(self, "_dragging", False):
            self._dragging = False
            self._draw_sel()
            return
        self._sel_clear()
        self._on_wave_click(e)

    def _sel_clear(self):
        self.wsel = None
        self._draw_sel()

    def _draw_sel(self):
        if not hasattr(self, "cv"):
            return
        self.cv.delete("wsel")
        has = bool(self.wsel)
        if hasattr(self, "btn_sel_once"):
            st = tk.NORMAL if has else tk.DISABLED
            self.btn_sel_once.config(state=st)
            self.btn_sel_loop.config(state=st)
            if has:
                r = self.info["rate"]
                a, b = self.wsel
                self.lbl_sel.config(text=f"Selección {a / r:.2f}–{b / r:.2f} s ({(b - a) / r:.2f} s)")
            else:
                self.lbl_sel.config(text="")
        if not has:
            return
        x0, x1 = self._fx(self.wsel[0]), self._fx(self.wsel[1])
        h = self.cv.winfo_height()
        self.cv.create_rectangle(x0, 0, x1, h, fill="#d29922", stipple="gray25", outline="#d29922", tags="wsel")
        self.cv.tag_raise("playhead")

    def play_sel(self, loop=False):
        """Reproduce la seleccion una vez o en bucle (hasta 3 min o Stop), con su cabezal."""
        if not self.wsel:
            return
        info = self.info
        a, b = self.wsel
        before = getattr(self.app, "_play_id", 0)
        label = f"{self.name} [{a / info['rate']:.2f}–{b / info['rate']:.2f} s]"
        loop_info = None
        if loop:
            r = wav_loop_render(self.data, dict(info, loops=[(a, b - 1)]), start=a, seconds=180)
            if r:
                self.app._play_preview_bytes(label + " 🔁", r[0], src="", loop=False)
                loop_info = r[1]
        if loop_info is None:
            self.app._play_preview_bytes(label, chop_build_wav(self.data, info, a, b, 0), src="", loop=False)
        if getattr(self.app, "_play_id", 0) != before:
            run_playhead(self.app, self.cv, info["rate"], a, b, self._fx, loop=loop_info)

    def _note_on(self, n, vel=127):
        """Toca el WAV en la nota pulsada, transportado desde su nota raiz (como el sampler).
        Si hay un trozo seleccionado, suena solo ese trozo (en bucle mientras se mantiene la tecla
        si «Reproducir con loop» esta marcado); el Play de arriba sigue tocando el sample entero."""
        root = self.info.get("root") or 60
        sel = getattr(self, "wsel", None)
        if sel:
            a, b = sel
            if not hasattr(self, "_sel_chans") or self._sel_chans[0] != self.data:
                self._sel_chans = (self.data, _wav_to_channels(self.data, self.info))
            chans = [c[a:b] for c in self._sel_chans[1]]
            lp = (0, b - a) if getattr(self.app, "loop_play", False) else None
            wav = self.app.note_player.wav_at(("insp-sel", id(self), a, b, lp), chans, self.info["rate"],
                                              root, n, vel, loop=lp)
            head = (self.cv, self._fx, a, root) if hasattr(self, "cv") else None
            self.app.note_player.play(self.name, wav, n, head=head)
            return
        wav = self.app.note_player.wav_at(("insp", id(self)), self.data, self.info["rate"], root, n, vel)
        head = (self.cv, self._fx, 0, root) if hasattr(self, "cv") else None
        self.app.note_player.play(self.name, wav, n, head=head)

    def _midi(self, on, n, vel, ch):
        self.piano.set_pressed(n, on)
        if on:
            self._note_on(n, vel)
        else:
            self.app.note_player.off(n)

    def _start_playhead(self, f0):
        if hasattr(self, "cv") and getattr(self, "info", None):
            run_playhead(self.app, self.cv, self.info["rate"], f0, self.info["frames"], self._fx,
                         loop=getattr(self.app, "_play_loop_info", None))

    def play_from_start(self):
        before = getattr(self.app, "_play_id", 0)
        self.on_play(self.name, self.data)
        if getattr(self.app, "_play_id", 0) != before:
            self._start_playhead(0)

    def _on_wave_click(self, e):
        info = self.info
        f = int(max(0, min(1, e.x / max(1, self.cv.winfo_width()))) * info["frames"])
        if f < info["rate"] * 0.05:  # practicamente al principio: el archivo tal cual
            return self.play_from_start()
        before = getattr(self.app, "_play_id", 0)
        r = wav_loop_render(self.data, info, start=f) if self.app.loop_play else None
        label = f"{self.name} @ {f / info['rate']:.2f} s"
        if r:
            self.app._play_preview_bytes(label + " 🔁", r[0], src="", loop=False)
            self.app._play_loop_info = r[1]
        else:
            self.app._play_preview_bytes(label, chop_build_wav(self.data, info, f, info["frames"], 0), src="",
                                         loop=False)
        if getattr(self.app, "_play_id", 0) != before:
            self._start_playhead(f)

    def _draw_wave(self):
        cv, info = self.cv, self.info
        w, h = max(50, cv.winfo_width()), max(50, cv.winfo_height())
        cv.delete("all")
        peaks = wav_peaks(self.data, info, w)
        if not peaks:
            return
        lanes = len(peaks)
        lane_h = h / lanes
        for s, e in info.get("loops") or []:
            x0 = s * w / max(1, info["frames"]); x1 = e * w / max(1, info["frames"])
            cv.create_rectangle(x0, 0, x1, h, fill="#1c2d1f", outline="")
            cv.create_line(x0, 0, x0, h, fill="#3fb950", dash=(4, 3))
            cv.create_line(x1, 0, x1, h, fill="#3fb950", dash=(4, 3))
            cv.create_text(x0 + 4, 4, text="LOOP", anchor="nw", fill="#3fb950", font=("Segoe UI", 8, "bold"))
        for li, lane in enumerate(peaks):
            mid = lane_h * li + lane_h / 2
            amp = lane_h / 2 - 4
            cv.create_line(0, mid, w, mid, fill="#30363d")
            for x, (lo, hi) in enumerate(lane):
                cv.create_line(x, mid - hi * amp, x, mid - lo * amp + 1, fill="#58a6ff")
            if lanes > 1:
                cv.create_text(6, lane_h * li + 4, text="L" if li == 0 else "R", anchor="nw", fill="#8b949e",
                               font=("Segoe UI", 8, "bold"))
        if getattr(self, "wsel", None):
            self._draw_sel()

    # --------------------------------------------------------------- AKP
    def _show_akp(self):
        kgs = akp_keygroups(self.data)
        refs = akp_sample_refs(self.data)
        missing = [r for r in refs if self.lookup and not self.lookup(r)]
        txt = f"Program con {len(kgs)} keygroup(s)  ·  {len(refs)} sample(s) distintos"
        if self.lookup:
            txt += ("  ·  todos los samples estan en la carpeta" if not missing else
                    f"  ·  faltan {len(missing)} sample(s) en la carpeta")
        self.lbl_info.config(text=txt)
        frm = tk.Frame(self, bg="#181c24")
        frm.pack(fill=tk.BOTH, expand=True, padx=12, pady=(4, 12))
        tv = ttk.Treeview(frm, columns=("range", "samples", "state"), show="headings")
        tv.heading("range", text="Keygroup (notas)")
        tv.heading("samples", text="Samples")
        tv.heading("state", text="En la carpeta")
        tv.column("range", width=170, anchor="w")
        tv.column("samples", width=480, anchor="w")
        tv.column("state", width=110, anchor="center")
        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.tag_configure("missing", foreground="#f85149")
        for i, (lo, hi, zones) in enumerate(kgs, 1):
            rng = f"{i:>2}:  {lo} ({note_name(lo)}) – {hi} ({note_name(hi)})" if lo is not None else f"{i}"
            state = ""
            tags = ()
            if self.lookup and zones:
                miss = [z for z in zones if not self.lookup(z)]
                state = "✓" if not miss else "✗ " + ", ".join(miss)
                if miss:
                    tags = ("missing",)
            tv.insert("", tk.END, values=(rng, "  |  ".join(zones) or "(vacio)", state), tags=tags)


# =====================================================================
#  CHOP: separar un WAV con varios sonidos (separados por silencios) en archivos numerados
# =====================================================================
def _pcm_to_array(raw: bytes, bits: int, tag: int):
    """Convierte PCM entrelazado a un array de numeros y devuelve (array, escala)."""
    if tag == 3 and bits == 32:
        a = _array.array("f"); a.frombytes(raw[:len(raw) // 4 * 4]); return a, 1.0
    if bits == 16:
        a = _array.array("h"); a.frombytes(raw[:len(raw) // 2 * 2]); return a, 32768.0
    if bits == 32:
        a = _array.array("i"); a.frombytes(raw[:len(raw) // 4 * 4]); return a, 2147483648.0
    if bits == 24:
        n = len(raw) // 3
        b = bytearray(n * 4)  # 24 -> 32 bits (valor << 8, el signo se conserva)
        b[1::4] = raw[0:n * 3:3]; b[2::4] = raw[1:n * 3:3]; b[3::4] = raw[2:n * 3:3]
        a = _array.array("i"); a.frombytes(bytes(b)); return a, 2147483648.0
    if bits == 8:
        a = _array.array("h", (v - 128 for v in raw)); return a, 128.0
    raise ValueError(f"Formato de {bits} bits no compatible")


def _array_to_pcm(a, bits: int, tag: int) -> bytes:
    if bits == 24:
        b = a.tobytes()
        out = bytearray(len(a) * 3)
        out[0::3] = b[1::4]; out[1::3] = b[2::4]; out[2::3] = b[3::4]
        return bytes(out)
    if bits == 8:
        return bytes(max(0, min(255, int(v) + 128)) for v in a)
    return a.tobytes()


def chop_detect(data: bytes, info: dict, thr_db=-40.0, min_gap_ms=150, min_len_ms=40,
                pre_ms=5, post_ms=30, win_ms=5):
    """Detecta sonidos separados por silencios. Devuelve lista de (frame_inicio, frame_fin)."""
    ch, rate, frames = info["channels"], info["rate"], info["frames"]
    raw = data[info["data_off"]:info["data_off"] + frames * info["align"]]
    arr, scale = _pcm_to_array(raw, info["bits"], info["tag"])
    thr = scale * (10 ** (thr_db / 20.0))
    win = max(1, int(rate * win_ms / 1000))
    nwin = (frames + win - 1) // win
    loud = []
    for w in range(nwin):
        a, b = w * win * ch, min(frames, (w + 1) * win) * ch
        if a >= b:
            loud.append(False)
            continue
        seg = arr[a:b]
        loud.append(max(seg) > thr or -min(seg) > thr)
    gap_w = max(1, int(min_gap_ms / win_ms))
    segs, start, quiet = [], None, 0
    for w, l in enumerate(loud):
        if l:
            if start is None:
                start = w
            quiet = 0
        elif start is not None:
            quiet += 1
            if quiet >= gap_w:
                segs.append((start, w - quiet + 1))
                start, quiet = None, 0
    if start is not None:
        segs.append((start, nwin - quiet))
    out = []
    min_len = int(rate * min_len_ms / 1000)
    pre, post = int(rate * pre_ms / 1000), int(rate * post_ms / 1000)
    for s, e in segs:
        fs, fe = s * win, min(frames, e * win)
        if fe - fs < min_len:
            continue
        fs, fe = max(0, fs - pre), min(frames, fe + post)
        if out and fs < out[-1][1]:  # los margenes no deben solaparse
            mid = (out[-1][1] + fs) // 2
            out[-1] = (out[-1][0], mid)
            fs = mid
        out.append((fs, fe))
    return out


def chop_build_wav(data: bytes, info: dict, fs: int, fe: int, fade_ms=3) -> bytes:
    """WAV de un trozo [fs, fe) con el mismo formato (chunk fmt copiado tal cual) y fundidos anti-clic."""
    al = info["align"]
    raw = data[info["data_off"] + fs * al:info["data_off"] + fe * al]
    if fade_ms > 0:
        arr, _scale = _pcm_to_array(raw, info["bits"], info["tag"])
        ch = info["channels"]
        n = min(int(info["rate"] * fade_ms / 1000), (fe - fs) // 2)
        is_float = arr.typecode == "f"
        for i in range(n):
            g = i / n
            for c in range(ch):
                k1 = i * ch + c
                k2 = (fe - fs - 1 - i) * ch + c
                if is_float:
                    arr[k1] *= g; arr[k2] *= g
                else:
                    arr[k1] = int(arr[k1] * g); arr[k2] = int(arr[k2] * g)
        raw = _array_to_pcm(arr, info["bits"], info["tag"])
    fmt = None
    for cid, off, size in riff_chunks(data):
        if cid == b"fmt ":
            fmt = data[off:off + size]
            break
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + (b"\x00" if len(fmt) & 1 else b"")
    body += b"data" + struct.pack("<I", len(raw)) + raw + (b"\x00" if len(raw) & 1 else b"")
    return b"RIFF" + struct.pack("<I", len(body)) + body


class ChopWindow(tk.Toplevel):
    """Vista previa y guardado de los trozos (CHOP) de un WAV."""
    COLORS = ("#1f6feb", "#2ea043", "#d29922", "#a371f7", "#db6d28", "#3fb9c9")

    def __init__(self, app, name: str, data: bytes, out_dir: str):
        super().__init__(app)
        apply_app_icon(self)
        self.app, self.name, self.data, self.out_dir = app, name, data, out_dir
        self.info = wav_info(data)
        self.title(f"CHOP — {name}")
        self.configure(bg="#181c24")
        self.geometry("1180x680")
        self.minsize(980, 560)
        if not self.info.get("ok"):
            tk.Label(self, text="No se puede leer este WAV (formato no compatible).", fg="#f85149",
                     bg="#181c24", font=("Segoe UI", 11)).pack(padx=20, pady=20)
            return
        self.segs = []          # lista de [inicio, fin, incluido]
        self.sel = None
        self._peaks = None
        self._after = None
        self._build()
        self.detect()
        self._midi_note = None
        midi_attach(self, self._midi)

    CHOP_BASE_NOTE = 60   # C3 (nomenclatura Akai): el trozo 1; despues D3, E3, F3... (solo teclas blancas)
    _WHITE = (0, 2, 4, 5, 7, 9, 11)

    @classmethod
    def slice_note(cls, i):
        """Tecla del trozo i (0 = C3, 1 = D3, 2 = E3...)."""
        return cls.CHOP_BASE_NOTE + 12 * (i // 7) + cls._WHITE[i % 7]

    @classmethod
    def note_slice(cls, n):
        """Trozo que toca la tecla n (None si es negra o esta por debajo de C3)."""
        d = n - cls.CHOP_BASE_NOTE
        if d < 0 or d % 12 not in cls._WHITE:
            return None
        return 7 * (d // 12) + cls._WHITE.index(d % 12)

    def _midi(self, on, n, vel, ch):
        """Teclado MIDI: las teclas blancas desde C3 tocan los trozos, con su linea recorriendo la onda."""
        i = self.note_slice(n)
        if i is None:
            i = -1
        if on:
            if 0 <= i < len(self.segs):
                self.sel = i
                self._draw()
                try:
                    self.tv.selection_set(str(i))
                    self.tv.see(str(i))
                except Exception:
                    pass
                if getattr(self.app, "_from_midi", False) and not getattr(self.app, "midi_pc_sound", True):
                    return
                self.play_sel()
                self._midi_note = n
        elif n == self._midi_note:
            self._midi_note = None
            self.app.stop_audio()

    # ---------------------------------------------------------------- UI
    def _build(self):
        BG, BAR = "#181c24", "#11151c"
        top = tk.Frame(self, bg=BAR)
        top.pack(fill=tk.X)
        tk.Label(top, text=f"✂ CHOP  ·  {self.name}", fg="#58a6ff", bg=BAR,
                 font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT, padx=12, pady=8)
        inf = self.info
        chs = {1: "Mono", 2: "Estereo"}.get(inf["channels"], f"{inf['channels']} canales")
        tk.Label(top, text=f"{inf['rate']} Hz · {inf['bits']} bits · {chs} · {inf['seconds']:.2f} s",
                 fg="#8b949e", bg=BAR, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=8)

        self.cv = tk.Canvas(self, bg="#0d1117", highlightthickness=0, height=220)
        self.cv.pack(fill=tk.X, padx=12, pady=(10, 4))
        self.cv.bind("<Configure>", lambda e: self._draw(recalc=True))
        self.cv.bind("<Button-1>", self._on_click)
        self.cv.bind("<Button-3>", self._on_right_click)
        tk.Label(self, text="Clic en un trozo: escucharlo  ·  Botón derecho: cortar en ese punto  ·  "
                            "Teclado MIDI (teclas blancas): C3 = trozo 1, D3 = trozo 2, E3 = trozo 3…",
                 fg="#8b949e", bg=BG, font=("Segoe UI", 8)).pack(anchor="w", padx=14)

        prm = tk.Frame(self, bg=BG)
        prm.pack(fill=tk.X, padx=12, pady=6)
        self.v_thr = tk.DoubleVar(value=-40.0)
        self.v_gap = tk.IntVar(value=150)
        self.v_min = tk.IntVar(value=40)
        self.v_pre = tk.IntVar(value=5)
        self.v_post = tk.IntVar(value=30)

        def lbl(t):
            tk.Label(prm, text=t, fg="#e6edf3", bg=BG, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(10, 3))

        lbl("Umbral de silencio (dB):")
        tk.Scale(prm, from_=-70, to=-10, resolution=1, orient=tk.HORIZONTAL, variable=self.v_thr, length=130,
                 bg=BG, fg="#e6edf3", highlightthickness=0, troughcolor="#2b3242",
                 command=lambda v: self._schedule()).pack(side=tk.LEFT)
        for text, var, lo, hi in (("Pausa mínima (ms):", self.v_gap, 10, 5000),
                                  ("Sonido mínimo (ms):", self.v_min, 1, 5000),
                                  ("Margen antes (ms):", self.v_pre, 0, 1000),
                                  ("después (ms):", self.v_post, 0, 2000)):
            lbl(text)
            sp = tk.Spinbox(prm, from_=lo, to=hi, increment=5, textvariable=var, width=5,
                            command=self._schedule, bg="#0d1117", fg="#e6edf3", buttonbackground="#2b3242",
                            insertbackground="#e6edf3", relief=tk.FLAT)
            sp.pack(side=tk.LEFT)
            sp.bind("<KeyRelease>", lambda e: self._schedule())

        mid = tk.Frame(self, bg=BG)
        mid.pack(fill=tk.BOTH, expand=True, padx=12, pady=4)
        self.tv = ttk.Treeview(mid, columns=("n", "key", "start", "end", "dur", "inc"), show="headings", height=8)
        for col, txt, w, anc in (("n", "#", 50, "center"), ("key", "Tecla", 60, "center"), ("start", "Inicio (s)", 110, "e"),
                                 ("end", "Fin (s)", 110, "e"), ("dur", "Duración (s)", 110, "e"),
                                 ("inc", "Guardar", 90, "center")):
            self.tv.heading(col, text=txt)
            self.tv.column(col, width=w, anchor=anc)
        self.tv.tag_configure("off", foreground="#6e7681")
        sb = ttk.Scrollbar(mid, orient=tk.VERTICAL, command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.LEFT, fill=tk.Y)
        self.tv.bind("<<TreeviewSelect>>", self._on_list_select)
        self.tv.bind("<Double-1>", lambda e: self.play_sel())
        side = tk.Frame(mid, bg=BG)
        side.pack(side=tk.LEFT, fill=tk.Y, padx=(10, 0))
        for text, cmd, color in (("▶ Escuchar trozo", self.play_sel, "#2ea043"),
                                 ("⏹ Stop", self.app.stop_audio, "#da3633"),
                                 ("✖ Incluir / excluir", self.toggle_sel, "#2b3242"),
                                 ("⤵ Unir con el siguiente", self.merge_next, "#2b3242"),
                                 ("↺ Volver a detectar", self.detect, "#2b3242")):
            tk.Button(side, text=text, command=cmd, bg=color, fg="white", relief=tk.FLAT, width=22, pady=4,
                      font=("Segoe UI", 9, "bold")).pack(pady=3)

        bot = tk.Frame(self, bg=BAR)
        bot.pack(fill=tk.X, side=tk.BOTTOM)
        stem = os.path.splitext(self.name)[0]
        self.v_base = tk.StringVar(value=stem)
        self.v_fade = tk.BooleanVar(value=True)
        tk.Label(bot, text="Nombre base:", fg="#e6edf3", bg=BAR, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(12, 4), pady=10)
        tk.Entry(bot, textvariable=self.v_base, width=26, bg="#0d1117", fg="#e6edf3", insertbackground="#e6edf3",
                 relief=tk.FLAT).pack(side=tk.LEFT, ipady=3)
        tk.Checkbutton(bot, text="Fundidos anti-clic (3 ms)", variable=self.v_fade, bg=BAR, fg="#e6edf3",
                       selectcolor="#0d1117", activebackground=BAR, activeforeground="#e6edf3").pack(side=tk.LEFT, padx=12)
        self.btn_save = tk.Button(bot, text="💾 Guardar", command=self.save, bg="#238636", fg="white", relief=tk.FLAT,
                                  padx=14, pady=5, font=("Segoe UI", 10, "bold"))
        self.btn_save.pack(side=tk.RIGHT, padx=12, pady=6)
        self.lbl_dest = tk.Label(bot, text="", fg="#8b949e", bg=BAR, font=("Segoe UI", 8), anchor="e")
        self.lbl_dest.pack(side=tk.RIGHT, padx=6)
        self.v_base.trace_add("write", lambda *a: self._update_dest())

    # ---------------------------------------------------------------- deteccion
    def _schedule(self):
        if self._after:
            self.after_cancel(self._after)
        self._after = self.after(300, self.detect)

    def detect(self):
        self._after = None
        try:
            segs = chop_detect(self.data, self.info, float(self.v_thr.get()), int(self.v_gap.get()),
                               int(self.v_min.get()), int(self.v_pre.get()), int(self.v_post.get()))
        except (tk.TclError, ValueError):
            return
        self.segs = [[s, e, True] for s, e in segs]
        self.sel = None
        self._refresh()

    def _refresh(self):
        self.tv.delete(*self.tv.get_children())
        rate = self.info["rate"]
        n = 0
        for i, (s, e, inc) in enumerate(self.segs):
            if inc:
                n += 1
            self.tv.insert("", tk.END, iid=str(i), values=(f"{n:02d}" if inc else "—", note_name(self.slice_note(i)),
                                                           f"{s / rate:.3f}",
                                                           f"{e / rate:.3f}", f"{(e - s) / rate:.3f}",
                                                           "✓" if inc else "✗"),
                           tags=() if inc else ("off",))
        if self.sel is not None and self.sel < len(self.segs):
            self.tv.selection_set(str(self.sel))
        self._draw()
        self._update_dest()

    def _included(self):
        return [(s, e) for s, e, inc in self.segs if inc]

    def _dest_dir(self):
        base = self.v_base.get().strip() or "CHOP"
        return os.path.join(self.out_dir, f"{base}_CHOP")

    def _update_dest(self):
        k = len(self._included())
        self.lbl_dest.config(text=f"→ {self._dest_dir()}   ({k} archivo(s))")
        self.btn_save.config(text=f"💾 Guardar {k} trozo(s)", state=tk.NORMAL if k else tk.DISABLED)

    # ---------------------------------------------------------------- dibujo
    def _x(self, frame):
        return frame * self.cv.winfo_width() / max(1, self.info["frames"])

    def _frame_at(self, x):
        return int(max(0, min(1, x / max(1, self.cv.winfo_width()))) * self.info["frames"])

    def _draw(self, recalc=False):
        cv = self.cv
        w, h = max(50, cv.winfo_width()), max(50, cv.winfo_height())
        if recalc or self._peaks is None or len(self._peaks[0]) != w:
            self._peaks = wav_peaks(self.data, self.info, w)
        cv.delete("all")
        k = 0
        for i, (s, e, inc) in enumerate(self.segs):
            x0, x1 = self._x(s), self._x(e)
            color = self.COLORS[i % len(self.COLORS)] if inc else "#30363d"
            cv.create_rectangle(x0, 0, x1, h, fill=color, stipple="gray25", outline="")
            if i == self.sel:
                cv.create_rectangle(x0, 1, x1, h - 1, outline="#ffffff", width=2)
            if inc:
                k += 1
                cv.create_text((x0 + x1) / 2, 10, text=f"{k:02d}", fill="#ffffff", font=("Segoe UI", 9, "bold"))
        mono = [(min(p[0] for p in col), max(p[1] for p in col)) for col in zip(*self._peaks)] if self._peaks else []
        mid, amp = h / 2, h / 2 - 16
        cv.create_line(0, mid, w, mid, fill="#30363d")
        for x, (lo, hi) in enumerate(mono):
            cv.create_line(x, mid - hi * amp, x, mid - lo * amp + 1, fill="#c9d1d9")
        thr = 10 ** (float(self.v_thr.get()) / 20.0) * amp
        for y in (mid - thr, mid + thr):
            cv.create_line(0, y, w, y, fill="#f85149", dash=(3, 4))

    # ---------------------------------------------------------------- acciones
    def _seg_at(self, x):
        f = self._frame_at(x)
        for i, (s, e, _inc) in enumerate(self.segs):
            if s <= f < e:
                return i
        return None

    def _on_click(self, e):
        i = self._seg_at(e.x)
        if i is not None:
            self.sel = i
            self.tv.selection_set(str(i))
            self.tv.see(str(i))
            self._draw()
            self.play_sel()

    def _on_right_click(self, e):
        i = self._seg_at(e.x)
        if i is None:
            return
        f = self._frame_at(e.x)
        s, en, inc = self.segs[i]
        if f - s < 64 or en - f < 64:
            return
        self.segs[i:i + 1] = [[s, f, inc], [f, en, inc]]
        self.sel = i
        self._refresh()

    def _on_list_select(self, _e):
        sel = self.tv.selection()
        if sel:
            self.sel = int(sel[0])
            self._draw()

    def play_sel(self):
        if self.sel is None or self.sel >= len(self.segs):
            return
        s, e, _inc = self.segs[self.sel]
        wav = chop_build_wav(self.data, self.info, s, e, 3 if self.v_fade.get() else 0)
        before = getattr(self.app, "_play_id", 0)
        self.app._play_preview_bytes(f"{self.name} [{self.sel + 1}]", wav, src="CHOP")
        if getattr(self.app, "_play_id", 0) != before:
            run_playhead(self.app, self.cv, self.info["rate"], s, e, self._x)

    def toggle_sel(self):
        if self.sel is not None and self.sel < len(self.segs):
            self.segs[self.sel][2] = not self.segs[self.sel][2]
            self._refresh()

    def merge_next(self):
        i = self.sel
        if i is None or i + 1 >= len(self.segs):
            return
        self.segs[i:i + 2] = [[self.segs[i][0], self.segs[i + 1][1], self.segs[i][2] or self.segs[i + 1][2]]]
        self._refresh()

    def save(self):
        segs = self._included()
        if not segs:
            return
        base = "".join(c for c in self.v_base.get().strip() if c not in '\\/:*?"<>|') or "CHOP"
        self.v_base.set(base)
        dest = self._dest_dir()
        existing = []
        if os.path.isdir(dest):
            existing = [f for f in os.listdir(dest) if f.lower().endswith(".wav")]
            if existing and not messagebox.askyesno(
                    "CHOP", f"La carpeta ya existe y contiene {len(existing)} WAV:\n{dest}\n\n"
                            "¿Reemplazar su contenido?", parent=self):
                return
            for f in existing:
                try:
                    os.remove(os.path.join(dest, f))
                except OSError:
                    pass
        os.makedirs(dest, exist_ok=True)
        digits = max(2, len(str(len(segs))))
        fade = 3 if self.v_fade.get() else 0
        for n, (s, e) in enumerate(segs, 1):
            with open(os.path.join(dest, f"{base}_{n:0{digits}d}.wav"), "wb") as f:
                f.write(chop_build_wav(self.data, self.info, s, e, fade))
        self.app.log(f"CHOP: {len(segs)} trozo(s) de '{self.name}' guardados en {dest}")
        if messagebox.askyesno("CHOP", f"Guardados {len(segs)} archivo(s) en:\n{dest}\n\n"
                                       "¿Mostrar esa carpeta en el panel del PC?", parent=self):
            self.app.pc_dir = dest
            self.app.refresh_pc_list()
            self.destroy()


# =====================================================================
#  IMAGENES DE CD AKAI S1000 / S3000 (.iso / .img)
#  Formato: particiones de bloques de 8 KB -> volumenes -> programas y samples (FAT por particion).
#  Basado en la documentacion publica de libgig (akai), akaitools (H. Ohsaki) y adisk (P. Kellett).
# =====================================================================
AKAI_BLOCK = 0x2000
_AKAI_CHARSET = "0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ#+-."


def akai_decode_name(b: bytes) -> str:
    return "".join(_AKAI_CHARSET[c] if c < len(_AKAI_CHARSET) else " " for c in b).rstrip()


class AkaiImageError(Exception):
    pass


class AkaiImage:
    """Lector de solo lectura de una imagen de disco/CD Akai S1000/S3000."""
    FT_PROGRAM = (0x70, 0xF0)
    FT_SAMPLE = (0x73, 0xF3)

    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "rb")
        self.f.seek(0, 2)
        self.size = self.f.tell()
        self.partitions = self._scan_partitions()
        if not self.partitions:
            self.f.close()
            raise AkaiImageError("No parece una imagen de disco Akai S1000/S3000.")

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass

    def _read(self, off: int, n: int) -> bytes:
        self.f.seek(off)
        return self.f.read(n)

    def _u16(self, off: int) -> int:
        b = self._read(off, 2)
        return b[0] | (b[1] << 8) if len(b) == 2 else 0

    # ------------------------------------------------------------ estructura
    def _scan_partitions(self):
        parts, off = [], 0
        while off + 0x2000 <= self.size and len(parts) < 26:
            nblk = self._u16(off)
            if nblk in (0, 0x0FFF, 0x8000, 0xFFFF) or nblk >= 30720:
                break
            vols = self._read_volumes(off, nblk)
            parts.append({"letter": chr(ord("A") + len(parts)), "off": off, "blocks": nblk, "volumes": vols})
            off += nblk * AKAI_BLOCK
        return [p for p in parts if p["volumes"]]

    def _read_volumes(self, poff: int, nblk: int):
        raw = self._read(poff + 0xCA, 100 * 16)
        vols = []
        for i in range(len(raw) // 16):
            e = raw[i * 16:(i + 1) * 16]
            vtype = e[12] | (e[13] << 8)
            start = e[14] | (e[15] << 8)
            if vtype in (1, 3) and 0 < start < nblk:
                vols.append({"index": i + 1, "name": akai_decode_name(e[:12]), "type": vtype, "start": start,
                             "poff": poff, "pblocks": nblk})
        return vols

    def fat(self, part_off: int, block: int) -> int:
        return self._u16(part_off + 0x70A + block * 2)

    def list_files(self, vol: dict):
        """Entradas de programa y sample de un volumen."""
        poff, nblk = vol["poff"], vol["pblocks"]
        raw = self._read(poff + vol["start"] * AKAI_BLOCK, 341 * 24)
        nxt = self.fat(poff, vol["start"])
        if 0 < nxt < nblk and not nxt & 0xC000:   # los volumenes S3000 continuan en un segundo bloque
            raw += self._read(poff + nxt * AKAI_BLOCK, (512 - 341) * 24)
        files = []
        for i in range(len(raw) // 24):
            e = raw[i * 24:(i + 1) * 24]
            ftype = e[16]
            if ftype not in self.FT_PROGRAM + self.FT_SAMPLE:
                continue
            size = e[17] | (e[18] << 8) | (e[19] << 16)
            start = e[20] | (e[21] << 8)
            if size <= 0 or not (0 < start < nblk):
                continue
            files.append({"name": akai_decode_name(e[:12]), "ftype": ftype, "size": size, "start": start,
                          "kind": "program" if ftype in self.FT_PROGRAM else "sample", "vol": vol})
        return files

    def read_file(self, fe: dict) -> bytes:
        """Lee un archivo siguiendo la cadena de la FAT (o bloques contiguos si la cadena no es valida)."""
        vol = fe["vol"]
        poff, nblk = vol["poff"], vol["pblocks"]
        need = (fe["size"] + AKAI_BLOCK - 1) // AKAI_BLOCK
        blocks, b = [], fe["start"]
        while len(blocks) < need:
            blocks.append(b)
            if len(blocks) == need:
                break
            n = self.fat(poff, b)
            b = n if (0 < n < nblk and not n & 0xC000 and n not in blocks) else b + 1
        out = bytearray()
        i = 0
        while i < len(blocks):   # agrupa bloques consecutivos para leer de una vez
            j = i
            while j + 1 < len(blocks) and blocks[j + 1] == blocks[j] + 1:
                j += 1
            out += self._read(poff + blocks[i] * AKAI_BLOCK, (j - i + 1) * AKAI_BLOCK)
            i = j + 1
        return bytes(out[:fe["size"]])


# ---------------------------------------------------------------- samples
def akai_parse_sample(data: bytes, ftype: int = 0x73) -> dict:
    if len(data) < 150 or data[0] != 3:
        raise AkaiImageError("Cabecera de sample Akai no valida")
    u32 = lambda o: struct.unpack_from("<I", data, o)[0]
    n = u32(26)
    hdr = len(data) - n * 2
    if not (140 <= hdr <= 512):
        hdr = 150 if ftype == 0x73 else 192
        n = max(0, (len(data) - hdr) // 2)
    loops = []
    for k in range(8):
        o = 38 + 12 * k
        at, coarse, tm = u32(o), u32(o + 6), struct.unpack_from("<H", data, o + 10)[0]
        if tm and 0 < coarse <= at <= n:
            loops.append((at - coarse, at, tm))
    return {
        "name": akai_decode_name(data[3:15]), "root": data[2], "loop_mode": data[19],
        "cents": struct.unpack_from("<b", data, 20)[0], "semis": struct.unpack_from("<b", data, 21)[0],
        "frames": n, "start": u32(30), "end": u32(34), "loops": loops,
        "rate": struct.unpack_from("<H", data, 138)[0] or 44100, "hdr": hdr,
    }


def akai_sample_to_wav(data: bytes, ftype: int = 0x73) -> bytes:
    """Sample S1000/S3000 -> WAV 16 bits mono con chunk smpl (nota raiz, afinacion y loop)."""
    s = akai_parse_sample(data, ftype)
    pcm = data[s["hdr"]:s["hdr"] + s["frames"] * 2]
    fmt = struct.pack("<HHIIHH", 1, 1, s["rate"], s["rate"] * 2, 2, 16)
    root = max(0, min(127, s["root"] - s["semis"]))
    frac = 0
    if s["cents"]:   # afinacion fina: smpl usa fraccion de semitono por encima de la nota
        c = -s["cents"]
        if c < 0:
            root, c = root - 1, c + 100
        frac = int(c / 100 * 0x100000000) & 0xFFFFFFFF
    loops = s["loops"][:1] if s["loop_mode"] in (0, 1) else []
    smpl = struct.pack("<IIIIIIIII", 0, 0, int(1e9 / s["rate"]), root, frac, 0, 0, len(loops), 0)
    for i, (ls, le, _t) in enumerate(loops):
        smpl += struct.pack("<IIIIII", i, 0, ls, max(ls, le - 1), 0, 0)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
    body += b"data" + struct.pack("<I", len(pcm)) + pcm + (b"\x00" if len(pcm) & 1 else b"")
    body += b"smpl" + struct.pack("<I", len(smpl)) + smpl
    return b"RIFF" + struct.pack("<I", len(body)) + body


# ---------------------------------------------------------------- programas
def akai_parse_program(data: bytes, ftype: int = 0x70) -> dict:
    if len(data) < 150 or data[0] != 1:
        raise AkaiImageError("Cabecera de programa Akai no valida")
    nkg = data[42]
    size = 150 if ftype == 0x70 else 192
    for cand in (150, 192):
        if len(data) == cand * (nkg + 1):
            size = cand
    kgs = []
    for i in range(nkg):
        o = size * (i + 1)
        k = data[o:o + size]
        if len(k) < 140 or k[0] != 2:
            break
        zones = []
        for z in range(4):
            zo = 34 + 24 * z
            name = akai_decode_name(k[zo:zo + 12])
            if not name:
                continue
            zones.append({"sample": name, "vlo": k[zo + 12], "vhi": k[zo + 13],
                          "cents": struct.unpack_from("<b", k, zo + 14)[0],
                          "semis": struct.unpack_from("<b", k, zo + 15)[0],
                          "loud": struct.unpack_from("<b", k, zo + 16)[0],
                          "pan": struct.unpack_from("<b", k, zo + 18)[0], "loop": k[zo + 19],
                          "track": not (len(k) > 132 + z and k[132 + z] == 1),
                          "level": max(-100, min(100, struct.unpack_from("<b", k, zo + 16)[0])),
                          # S1000: 0 como el sample, 1 loop en release, 2 loop hasta release, 3 sin loop, 4 hasta el final
                          "play": {0: 4, 1: 2, 2: 3, 3: 0, 4: 1}.get(k[zo + 19], 4)})
        kgs.append({"lo": k[3], "hi": k[4], "cents": struct.unpack_from("<b", k, 5)[0],
                    "semis": struct.unpack_from("<b", k, 6)[0], "filter": k[7],
                    "env1": tuple(k[12:16]), "zones": zones})
    return {"name": akai_decode_name(data[3:15]), "keygroups": kgs, "volume": data[26],
            "lo": data[20], "hi": data[21]}


# Plantilla AKP (cabecera de programa + un keygroup con 4 zonas), con los mismos valores que usa
# ConvertWithMoss al convertir programas S1000/S3000 para el S5000/S6000.
_AKP_HEAD_B64 = ("cHJnIAYAAAACABkAAgBvdXQgCAAAAAFVAAAAAAAydHVuZRgAAAACAAAAAAAAAAAAAAAAAAACAgAAAAEAAABsZm8gDgAAAAIBKwAAAAEAAAAAAAAAbGZvIA4AAAACAAAAAAEAAAAAAAAABW1vZHMmAAAAAQARAAIGAgMBCAEGAQEEBgUGAwYHAAgABgAABwALAgUJBQkICQo=")
_AKP_KGRP_B64 = ("a2dycFgBAABrbG9jEAAAAAIDAQQkJAAAAABkAAAAAABlbnYgEgAAAAEAAAAeAABcAAAAAAAAAAAAAGVudiASAAAAAQAAMg8AAGQAAAAAAAAAAAAAZW52IBIAAAABADIyD2RkZAAAAAAAAAAAAABmaWx0CgAAAAIAZAAAAAAAAAV6b25lMAAAAAMMVk9YIEhNLTAwMS1MAAAAAAAAAAAAAAAAAAAAAAAAAAAAfwAAAM4AAJwAAAAAAHpvbmUwAAAAAwxWT1ggSE0tMDAxLVIAAAAAAAAAAAAAAAAAAAAAAAAAAAB/AAAAMgAAnAAAAAAAem9uZTAAAAADAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAH8AAAAABgAAAQAAAAB6b25lMAAAAAMAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAfwAAAAAGAAABAAAAAA==")


def akai_program_to_akp(prog: dict) -> bytes:
    """Programa S1000/S3000 ya analizado -> AKP del S5000/S6000 (keygroups, zonas, velocidades, afinacion, pan)."""
    head = bytearray(base64.b64decode(_AKP_HEAD_B64))
    tpl = base64.b64decode(_AKP_KGRP_B64)
    kgs = [k for k in prog["keygroups"] if k["zones"]][:99]
    head[10] = max(1, len(kgs))
    # posiciones dentro de la plantilla de keygroup
    kloc = tpl.index(b"kloc") + 8
    zpos = [i + 8 for i in range(len(tpl)) if tpl[i:i + 4] == b"zone"]
    empty_zone = bytearray(tpl[zpos[2]:zpos[2] + 48])
    empty_zone[40] = 4
    out = bytearray(head)
    for k in kgs:
        kg = bytearray(tpl)
        lo = max(21, min(127, k["lo"]))   # el S5000 admite notas 21..127
        kg[kloc + 4], kg[kloc + 5] = lo, max(lo, min(127, k["hi"]))
        for zi in range(4):
            zp = zpos[zi]
            if zi < len(k["zones"]):
                z = k["zones"][zi]
                zb = bytearray(tpl[zpos[0]:zpos[0] + 48])
                nm = z["sample"].encode("ascii", "replace")[:20]
                zb[1] = len(nm)
                zb[2:22] = nm.ljust(20, b"\x00")
                zb[34], zb[35] = z["vlo"] & 0x7F, max(z["vlo"], z["vhi"]) & 0x7F
                cents = max(-50, min(50, z["cents"] + k["cents"]))
                semis = max(-36, min(36, z["semis"] + k["semis"]))
                zb[36], zb[37] = cents & 0xFF, semis & 0xFF
                zb[39] = max(-50, min(50, z["pan"])) & 0xFF
                zb[40] = z.get("play", 4) if 0 <= z.get("play", 4) <= 4 else 4   # 4 = como el sample (su loop)
                zb[41] = 0                                                       # salida: multi
                zb[42] = max(-100, min(100, int(z.get("level", 0)))) & 0xFF      # nivel de zona (0 = normal)
                zb[43] = 1 if z.get("track", True) else 0   # seguir el teclado / tono fijo
                kg[zp:zp + 48] = zb
            else:
                kg[zp:zp + 48] = empty_zone
        out += kg
    body = b"APRG" + bytes(out)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _pc_safe(name: str) -> str:
    s = "".join(c for c in name if c not in '\\/:*?"<>|').strip().rstrip(".")
    return s or "SIN NOMBRE"


class IsoWindow(tk.Toplevel):
    """Biblioteca de una imagen de CD Akai S1000/S3000: ver, escuchar, exportar y enviar al S5000."""

    def __init__(self, app, path: str):
        super().__init__(app)
        apply_app_icon(self)
        self.app, self.path = app, path
        self.title(f"Imagen Akai — {os.path.basename(path)}")
        self.configure(bg="#181c24")
        self.geometry("980x640")
        self.minsize(760, 480)
        try:
            self.img = AkaiImage(path)
        except Exception as ex:
            self.destroy()
            messagebox.showerror("Imagen Akai", f"No se pudo abrir la imagen:\n{ex}", parent=app)
            raise
        self.files = []
        for p in self.img.partitions:
            for v in p["volumes"]:
                v["label"] = f"{p['letter']} / {v['name']}"
                for fe in self.img.list_files(v):
                    self.files.append(fe)
        stem = os.path.splitext(os.path.basename(path))[0]
        self.dest = os.path.join(os.path.dirname(path), f"{_pc_safe(stem)}_S5000")
        self._rows = {}
        self._build()
        self.refresh()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _close(self):
        self.img.close()
        self.destroy()

    # ---------------------------------------------------------------- UI
    def _build(self):
        BG, BAR = "#181c24", "#11151c"
        top = tk.Frame(self, bg=BAR)
        top.pack(fill=tk.X)
        tk.Label(top, text=f"💿 {os.path.basename(self.path)}", fg="#58a6ff", bg=BAR,
                 font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT, padx=12, pady=(8, 0), anchor="w")
        nvol = sum(len(p["volumes"]) for p in self.img.partitions)
        tk.Label(self, text=f"Akai S1000 / S3000  ·  {len(self.img.partitions)} partición(es)  ·  {nvol} volumen(es)"
                            f"  ·  {len(self.files)} archivo(s)  ·  solo lectura",
                 fg="#8b949e", bg=BAR, font=("Segoe UI", 9), anchor="w", padx=12).pack(fill=tk.X, ipady=4)

        flt = tk.Frame(self, bg=BG)
        flt.pack(fill=tk.X, padx=12, pady=8)
        tk.Label(flt, text="Volumen:", fg="#e6edf3", bg=BG).pack(side=tk.LEFT)
        self.vols = [v for p in self.img.partitions for v in p["volumes"]]
        self.cmb_vol = ttk.Combobox(flt, state="readonly", width=30,
                                    values=[tr("Todos los volúmenes")] + [v["label"] for v in self.vols])
        self.cmb_vol.current(0)
        self.cmb_vol.pack(side=tk.LEFT, padx=(4, 14))
        tk.Label(flt, text="Mostrar:", fg="#e6edf3", bg=BG).pack(side=tk.LEFT)
        self.cmb_show = ttk.Combobox(flt, state="readonly", width=12,
                                     values=[tr("Programas"), tr("Samples"), tr("Todo")])
        self.cmb_show.current(0)
        self.cmb_show.pack(side=tk.LEFT, padx=(4, 14))
        tk.Label(flt, text="🔍", fg="#8b949e", bg=BG).pack(side=tk.LEFT)
        self.v_search = tk.StringVar()
        tk.Entry(flt, textvariable=self.v_search, width=22, bg="#0d1117", fg="#e6edf3",
                 insertbackground="#e6edf3", relief=tk.FLAT).pack(side=tk.LEFT, padx=4, ipady=3)
        for w in (self.cmb_vol, self.cmb_show):
            w.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.v_search.trace_add("write", lambda *a: self.refresh())

        mid = tk.Frame(self, bg=BG)
        mid.pack(fill=tk.BOTH, expand=True, padx=12)
        self.tv = ttk.Treeview(mid, columns=("type", "vol", "size"), show="tree headings", selectmode="extended")
        self.sort_tv = TreeSorter(self.tv, {"#0": ("Nombre", "name"), "type": ("Tipo", "text"),
                                            "vol": ("Volumen", "name"), "size": ("Tamaño", "size")}, "iso",
                                  default=("vol", False))
        self.tv.column("#0", width=260)
        self.tv.column("type", width=110, anchor="center")
        self.tv.column("vol", width=260)
        self.tv.column("size", width=90, anchor="e")
        sb = ttk.Scrollbar(mid, orient=tk.VERTICAL, command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.LEFT, fill=tk.Y)
        self.tv.bind("<<TreeviewSelect>>", lambda e: self._update_status())
        self.tv.bind("<Double-1>", lambda e: self.inspect())
        self.tv.bind("<Return>", lambda e: self.play())

        self.lbl_status = tk.Label(self, text="", fg="#8b949e", bg=BG, anchor="w", font=("Segoe UI", 9))
        self.lbl_status.pack(fill=tk.X, padx=14, pady=(6, 0))
        tk.Label(self, text="Ctrl / Mayús para seleccionar varios. Los programas se envían con sus samples. "
                            "La imagen original no se modifica.",
                 fg="#6e7681", bg=BG, anchor="w", font=("Segoe UI", 8)).pack(fill=tk.X, padx=14)

        dst = tk.Frame(self, bg=BG)
        dst.pack(fill=tk.X, padx=12, pady=(6, 0))
        tk.Label(dst, text="Carpeta de destino en el PC:", fg="#e6edf3", bg=BG, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self.lbl_dest = tk.Label(dst, text=self.dest, fg="#8b949e", bg=BG, font=("Segoe UI", 9), anchor="w")
        self.lbl_dest.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        tk.Button(dst, text="📂 Cambiar…", command=self.choose_dest, bg="#2b3242", fg="white",
                  relief=tk.FLAT, padx=8).pack(side=tk.RIGHT)

        bot = tk.Frame(self, bg=BAR)
        bot.pack(fill=tk.X, side=tk.BOTTOM, pady=(8, 0))
        for text, cmd, color, side in (("▶ Escuchar", self.play, "#2ea043", tk.LEFT),
                                       ("⏹", self.app.stop_audio, "#da3633", tk.LEFT),
                                       ("🔍 Inspeccionar", self.inspect, "#2b3242", tk.LEFT),
                                       ("Cerrar", self._close, "#2b3242", tk.RIGHT),
                                       ("Enviar y guardar en disco →", lambda: self.send(True), "#1f6feb", tk.RIGHT),
                                       ("Enviar a RAM →", lambda: self.send(False), "#2ea043", tk.RIGHT),
                                       ("⬇ Exportar al PC", self.export, "#8957e5", tk.RIGHT)):
            tk.Button(bot, text=text, command=cmd, bg=color, fg="white", relief=tk.FLAT, padx=10, pady=5,
                      font=("Segoe UI", 9, "bold")).pack(side=side, padx=(10, 0) if side == tk.LEFT else (0, 10), pady=8)

    # ---------------------------------------------------------------- lista
    def refresh(self):
        vi = self.cmb_vol.current()
        vol = self.vols[vi - 1] if vi > 0 else None
        show = self.cmb_show.current()
        q = self.v_search.get().strip().lower()
        self.tv.delete(*self.tv.get_children())
        self._rows = {}
        n = 0
        for i, fe in enumerate(self.files):
            if vol is not None and fe["vol"] is not vol:
                continue
            if (show == 0 and fe["kind"] != "program") or (show == 1 and fe["kind"] != "sample"):
                continue
            if q and q not in fe["name"].lower() and q not in fe["vol"]["label"].lower():
                continue
            sz = fe["size"]
            sz_s = f"{sz / 1024:.1f} KB" if sz < 1048576 else f"{sz / 1048576:.2f} MB"
            icon = "🎹" if fe["kind"] == "program" else "🎵"
            self.tv.insert("", tk.END, iid=str(i), text=f"{icon} {fe['name']}",
                           values=(tr("Programa") if fe["kind"] == "program" else "Sample", fe["vol"]["label"], sz_s))
            n += 1
        self._shown = n
        self._update_status()

    def _update_status(self):
        k = len(self.tv.selection())
        self.lbl_status.config(text=f"{k} seleccionado(s)  /  {self._shown} mostrado(s)  /  {len(self.files)} en total")

    def _selected(self):
        return [self.files[int(i)] for i in self.tv.selection()]

    def choose_dest(self):
        d = filedialog.askdirectory(parent=self, initialdir=os.path.dirname(self.dest) or self.app.pc_dir,
                                    title="Carpeta de destino")
        if d:
            self.dest = d
            self.lbl_dest.config(text=d)

    # ---------------------------------------------------------------- lectura
    def _find_sample(self, name: str, vol: dict):
        """Busca un sample por nombre: primero en el mismo volumen, despues en el resto de la imagen."""
        key = name.strip().upper()
        same = [f for f in self.files if f["kind"] == "sample" and f["vol"] is vol and f["name"].upper() == key]
        if same:
            return same[0]
        other = [f for f in self.files if f["kind"] == "sample" and f["name"].upper() == key]
        return other[0] if other else None

    def _sample_wav(self, fe) -> bytes:
        return akai_sample_to_wav(self.img.read_file(fe), fe["ftype"])

    def _program(self, fe) -> dict:
        return akai_parse_program(self.img.read_file(fe), fe["ftype"])

    def play(self):
        sel = self._selected()
        if not sel:
            return
        fe = sel[0]
        try:
            if fe["kind"] == "program":
                prog = self._program(fe)
                zs = [z for k in prog["keygroups"] for z in k["zones"]]
                fe = self._find_sample(zs[0]["sample"], fe["vol"]) if zs else None
                if fe is None:
                    self.app.log("Este programa no tiene samples en la imagen.")
                    return
            self.app._play_preview_bytes(fe["name"], self._sample_wav(fe), src="ISO")
        except Exception as ex:
            messagebox.showerror("Imagen Akai", f"No se pudo leer '{fe['name']}':\n{ex}", parent=self)

    def inspect(self):
        sel = self._selected()
        if not sel:
            return
        fe = sel[0]
        try:
            if fe["kind"] == "sample":
                FileInspector(self.app, f"{fe['name']}.WAV", self._sample_wav(fe),
                              on_play=lambda n, d: self.app._play_preview_bytes(n, d, src="ISO"),
                              chop_dir=self.dest)
            else:
                akp = akai_program_to_akp(self._program(fe))
                FileInspector(self.app, f"{fe['name']}.AKP", akp,
                              lookup=lambda ref, v=fe["vol"]: self._find_sample(ref, v) is not None)
        except Exception as ex:
            messagebox.showerror("Imagen Akai", f"No se pudo leer '{fe['name']}':\n{ex}", parent=self)

    # ---------------------------------------------------------------- exportar
    def _export(self, items):
        """Escribe los elementos (y los samples de los programas) en <destino>/<volumen>/.
        Devuelve {carpeta: [rutas principales]} para poder enviarlas despues."""
        plan, seen = [], set()
        for fe in items:
            if id(fe) not in seen:
                seen.add(id(fe))
                plan.append(fe)
        used = {}   # nombres repetidos dentro de un volumen (p. ej. dos programas iguales): "NOMBRE (2)"
        result = {}
        app = self.app
        app.job_start(len(plan))
        try:
            for fe in plan:
                if not app.job_next(1):
                    break
                folder = os.path.join(self.dest, _pc_safe(f"{fe['vol']['label'].replace(' / ', ' ')}"))
                os.makedirs(folder, exist_ok=True)
                ext = ".WAV" if fe["kind"] == "sample" else ".AKP"
                base = _pc_safe(fe["name"])
                k = used.get((folder, base.upper(), ext), 0) + 1
                used[(folder, base.upper(), ext)] = k
                fname = base + (f" ({k})" if k > 1 else "") + ext
                if fe["kind"] == "sample":
                    path = os.path.join(folder, fname)
                    with open(path, "wb") as f:
                        f.write(self._sample_wav(fe))
                else:
                    prog = self._program(fe)
                    path = os.path.join(folder, fname)
                    with open(path, "wb") as f:
                        f.write(akai_program_to_akp(prog))
                    missing = []
                    for nm in sorted({z["sample"] for k in prog["keygroups"] for z in k["zones"]}):
                        sp = self._find_sample(nm, fe["vol"])
                        if sp is None:
                            missing.append(nm)
                            continue
                        wpath = os.path.join(folder, _pc_safe(nm) + ".WAV")
                        if not os.path.exists(wpath):
                            with open(wpath, "wb") as f:
                                f.write(self._sample_wav(sp))
                        app.update()
                    if missing:
                        app.log(f"  '{fe['name']}': faltan {len(missing)} sample(s) en la imagen: {', '.join(missing[:6])}")
                result.setdefault(folder, []).append(path)
                app.log(f"Extraído de la imagen: {os.path.basename(path)}")
                app.job_file_done()
        finally:
            app.job_end()
        return result

    def export(self):
        items = self._selected()
        if not items:
            messagebox.showinfo("Imagen Akai", "Selecciona uno o varios programas o samples.", parent=self)
            return
        if self.app._job is not None or self.app._bg_busy:
            self.app.log("Espera: hay una operacion en curso.")
            return
        res = self._export(items)
        n = sum(len(v) for v in res.values())
        if n and messagebox.askyesno("Imagen Akai", f"Exportados {n} elemento(s) a:\n{self.dest}\n\n"
                                                    "¿Mostrar esa carpeta en el panel del PC?", parent=self):
            self.app.pc_dir = next(iter(res)) if len(res) == 1 else self.dest
            self.app.pc_filter.set("")
            self.app.refresh_pc_list()

    def send(self, to_disk: bool):
        app = self.app
        items = self._selected()
        if not items:
            messagebox.showinfo("Imagen Akai", "Selecciona uno o varios programas o samples.", parent=self)
            return
        if not app.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.", parent=self)
            return
        if to_disk and app.cmb_disk.current() >= len(app.disks):
            messagebox.showinfo("Aviso", "Selecciona uno de tus discos (AKAI HD1-HD4) en el desplegable superior.",
                                parent=self)
            return
        if app._job is not None or app._bg_busy:
            app.log("Espera: hay una operacion en curso.")
            return
        res = self._export(items)
        for folder, paths in res.items():   # se envian con el mismo proceso que desde el panel del PC
            app.pc_dir = folder
            app.pc_filter.set("")
            app.refresh_pc_list()
            want = {os.path.normcase(p) for p in paths}
            sel = [iid for iid in app.tree_pc.get_children()
                   if os.path.normcase(app.tree_pc.item(iid, "tags")[1]) in want]
            app.tree_pc.selection_set(sel)
            app.update()
            if to_disk:
                app.upload_and_save_disk()
            else:
                app.upload_to_ram()


# =====================================================================
#  EDITOR DE AUDIO (seleccionar, cortar, copiar, pegar, efectos) — Python puro, sin dependencias
# =====================================================================
import math as _m


def _wav_to_channels(data: bytes, info: dict):
    """WAV -> lista de canales (array 'f' con valores -1..1)."""
    raw = data[info["data_off"]:info["data_off"] + info["frames"] * info["align"]]
    arr, scale = _pcm_to_array(raw, info["bits"], info["tag"])
    ch = info["channels"]
    inv = 1.0 / scale
    out = []
    for c in range(ch):
        part = arr[c::ch]
        out.append(_array.array("f", part) if arr.typecode == "f" else _array.array("f", [v * inv for v in part]))
    return out


def _channels_to_wav(chans, rate: int, bits: int, tag: int, root=None, loop=None) -> bytes:
    ch = len(chans)
    n = min(len(c) for c in chans) if chans else 0
    inter = [0.0] * (n * ch)
    for c in range(ch):
        inter[c::ch] = chans[c][:n]
    if tag == 3 and bits == 32:
        a = _array.array("f", inter)
    elif bits == 16:
        # int(x + 32768.5) - 32768 redondea igual que round() pero mucho mas rapido (importa en WAV largos)
        a = _array.array("h", [32767 if v >= 0.99997 else -32768 if v <= -1 else int(v * 32768 + 32768.5) - 32768
                               for v in inter])
    elif bits in (24, 32):
        top = 2147483392 if bits == 24 else 2147483647
        a = _array.array("i", [top if v >= 0.9999999 else -2147483648 if v <= -1 else int(round(v * 2147483648))
                               for v in inter])
        if bits == 24:
            a = _array.array("i", [min(top, (v + 128) >> 8 << 8) for v in a])
    else:   # 8 bits
        a = _array.array("h", [127 if v >= 0.995 else -128 if v <= -1 else int(round(v * 128)) for v in inter])
    pcm = _array_to_pcm(a, bits, tag)
    align = ch * bits // 8
    fmt = struct.pack("<HHIIHH", tag, ch, rate, rate * align, align, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
    body += b"data" + struct.pack("<I", len(pcm)) + pcm + (b"\x00" if len(pcm) & 1 else b"")
    if root is not None or loop:
        smpl = struct.pack("<IIIIIIIII", 0, 0, int(1e9 / rate), int(60 if root is None else root), 0, 0, 0,
                           1 if loop else 0, 0)
        if loop:   # smpl guarda el fin del loop incluido
            smpl += struct.pack("<IIIIII", 0, 0, int(loop[0]), max(int(loop[0]), int(loop[1]) - 1), 0, 0)
        body += b"smpl" + struct.pack("<I", len(smpl)) + smpl
    return b"RIFF" + struct.pack("<I", len(body)) + body


# ---------------------------------------------------------------- efectos (lista de floats -> lista)
def fx_gain(x, g):
    return [v * g for v in x]


def fx_fade(x, fade_in: bool):
    n = len(x)
    if n < 2:
        return list(x)
    k = 1.0 / (n - 1)
    return [v * (i * k) for i, v in enumerate(x)] if fade_in else [v * (1 - i * k) for i, v in enumerate(x)]


def _feedback_delay(x, d: int, fb: float):
    """y[n] = x[n] + fb*y[n-d], calculado por bloques de d muestras (rapido en Python puro)."""
    y = list(x)
    n = len(y)
    if d <= 0:
        return y
    for s in range(d, n, d):
        prev = y[s - d:s]
        blk = y[s:s + d]
        y[s:s + len(blk)] = [a + fb * b for a, b in zip(blk, prev)]
    return y


def _allpass(x, d: int, g: float):
    """y[n] = -g*x[n] + x[n-d] + g*y[n-d] por bloques."""
    n = len(x)
    y = [-g * v for v in x[:d]]
    for s in range(d, n, d):
        xs = x[s:s + d]
        xd = x[s - d:s - d + len(xs)]
        yd = y[s - d:s - d + len(xs)]
        y.extend(-g * a + b + g * c for a, b, c in zip(xs, xd, yd))
    return y[:n]


def fx_echo(x, rate, ms, feedback, mix):
    d = max(1, int(rate * ms / 1000))
    wet = _feedback_delay([0.0] * d + list(x[:-d]) if len(x) > d else [0.0] * len(x), d, feedback)
    return [a + mix * b for a, b in zip(x, wet)]


def fx_reverb(x, rate, size, mix):
    k = rate / 44100.0
    fb = 0.70 + 0.28 * size
    combs = [int(t * k * (0.6 + 0.6 * size)) for t in (1557, 1617, 1491, 1422)]
    acc = [0.0] * len(x)
    for d in combs:
        y = _feedback_delay(x, d, fb)
        acc = [a + b for a, b in zip(acc, y)]
    w = [v * 0.25 * (1 - fb) for v in acc]
    for d in (int(225 * k), int(556 * k)):
        w = _allpass(w, max(1, d), 0.5)
    return [a * (1 - mix * 0.5) + mix * b for a, b in zip(x, w)]


def fx_biquad(x, rate, freq, kind):
    """Filtro RBJ de 2 polos (Q=0.707)."""
    w0 = 2 * _m.pi * max(10.0, min(freq, rate * 0.45)) / rate
    al = _m.sin(w0) / (2 * 0.7071)
    c = _m.cos(w0)
    if kind == "lp":
        b0, b1, b2 = (1 - c) / 2, 1 - c, (1 - c) / 2
    else:
        b0, b1, b2 = (1 + c) / 2, -(1 + c), (1 + c) / 2
    a0, a1, a2 = 1 + al, -2 * c, 1 - al
    b0, b1, b2, a1, a2 = b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0
    y = []
    ap = y.append
    x1 = x2 = y1 = y2 = 0.0
    for v in x:
        o = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, v, y1, o
        ap(o)
    return y


def fx_resample(x, ratio):
    """Cambia velocidad y tono a la vez (ratio > 1 = mas agudo y mas corto)."""
    n = len(x)
    if n < 2:
        return list(x)
    m = max(1, int(n / ratio))
    out = []
    ap = out.append
    for i in range(m):
        p = i * ratio
        j = int(p)
        f = p - j
        a = x[j]
        ap(a + (x[j + 1] - a) * f if j + 1 < n else a)
    return out


def fx_distort(x, drive):
    t = _m.tanh(drive)
    th = _m.tanh
    return [th(drive * v) / t for v in x]


def fx_dc(x):
    if not x:
        return []
    mean = sum(x) / len(x)
    return [v - mean for v in x]


EDITOR_EFFECTS = [
    # (menu, nombre, parametros [(etiqueta, min, max, defecto, paso)], funcion(x, rate, *p))
    ("Amplitud", "Amplificar…", [("Ganancia (dB)", -30, 30, 3, 0.5)],
     lambda x, r, db: fx_gain(x, 10 ** (db / 20))),
    ("Amplitud", "Normalizar…", [("Nivel (%)", 10, 100, 98, 1)], None),   # especial: afecta a todos los canales
    ("Amplitud", "Fundido de entrada", [], lambda x, r: fx_fade(x, True)),
    ("Amplitud", "Fundido de salida", [], lambda x, r: fx_fade(x, False)),
    ("Amplitud", "Invertir polaridad", [], lambda x, r: [-v for v in x]),
    ("Amplitud", "Silencio", [], lambda x, r: [0.0] * len(x)),
    ("Retardo", "Eco…", [("Retardo (ms)", 20, 2000, 250, 10), ("Realimentación (%)", 0, 90, 40, 1),
                         ("Mezcla (%)", 0, 100, 50, 1)],
     lambda x, r, ms, fb, mx: fx_echo(x, r, ms, fb / 100, mx / 100)),
    ("Retardo", "Reverb…", [("Tamaño (%)", 0, 100, 60, 1), ("Mezcla (%)", 0, 100, 30, 1)],
     lambda x, r, sz, mx: fx_reverb(x, r, sz / 100, mx / 100)),
    ("Filtros", "Paso bajo…", [("Frecuencia (Hz)", 50, 20000, 4000, 50)],
     lambda x, r, f: fx_biquad(x, r, f, "lp")),
    ("Filtros", "Paso alto…", [("Frecuencia (Hz)", 10, 10000, 120, 10)],
     lambda x, r, f: fx_biquad(x, r, f, "hp")),
    ("Filtros", "Quitar DC", [], lambda x, r: fx_dc(x)),
    ("Tiempo/Tono", "Cambiar tono y velocidad…", [("Semitonos", -24, 24, 0, 0.5)],
     lambda x, r, st: fx_resample(x, 2 ** (st / 12))),
    ("Tiempo/Tono", "Invertir (al revés)", [], lambda x, r: list(x)[::-1]),
    ("Especial", "Distorsión…", [("Saturación", 1, 20, 4, 0.5)], lambda x, r, d: fx_distort(x, d)),
]


class EffectDialog(tk.Toplevel):
    def __init__(self, editor, title, params, preview=True):
        super().__init__(editor)
        apply_app_icon(self)
        self.editor, self.result = editor, None
        self.title(title)
        self.configure(bg="#181c24")
        self.transient(editor)
        self.resizable(False, False)
        self.vars = []
        frm = tk.Frame(self, bg="#181c24")
        frm.pack(padx=16, pady=12)
        for i, (lab, lo, hi, dv, step) in enumerate(params):
            tk.Label(frm, text=lab, fg="#e6edf3", bg="#181c24", font=("Segoe UI", 9)).grid(row=i, column=0, sticky="w", pady=4)
            v = tk.DoubleVar(value=dv)
            tk.Scale(frm, from_=lo, to=hi, resolution=step, orient=tk.HORIZONTAL, variable=v, length=260,
                     bg="#181c24", fg="#e6edf3", highlightthickness=0, troughcolor="#2b3242").grid(row=i, column=1, padx=8)
            self.vars.append(v)
        bot = tk.Frame(self, bg="#11151c")
        bot.pack(fill=tk.X)
        if preview:
            tk.Button(bot, text="▶ Previsualizar", command=self.preview, bg="#2b3242", fg="white", relief=tk.FLAT,
                      padx=10, pady=4).pack(side=tk.LEFT, padx=10, pady=8)
            tk.Button(bot, text="⏹", command=editor.app.stop_audio, bg="#da3633", fg="white", relief=tk.FLAT,
                      padx=8, pady=4).pack(side=tk.LEFT)
        tk.Button(bot, text="Cancelar", command=self.destroy, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=10, pady=4).pack(side=tk.RIGHT, padx=10, pady=8)
        tk.Button(bot, text="Aplicar", command=self.ok, bg="#2ea043", fg="white", relief=tk.FLAT,
                  padx=14, pady=4, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT)
        self.bind("<Return>", lambda e: self.ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        self.geometry(f"+{editor.winfo_rootx() + 120}+{editor.winfo_rooty() + 120}")
        self.grab_set()

    def values(self):
        return [v.get() for v in self.vars]

    def preview(self):
        self.editor.preview_effect(self.values())

    def ok(self):
        self.result = self.values()
        self.destroy()


class AudioEditor(tk.Toplevel):
    """Editor de forma de onda al estilo Cool Edit: seleccion, cortar/copiar/pegar, deshacer y efectos."""
    MAX_UNDO = 12

    def __init__(self, app, name: str, data: bytes, path: str = None):
        super().__init__(app)
        apply_app_icon(self)
        self.app, self.name, self.path = app, name, path
        info = wav_info(data)
        if not info.get("ok"):
            self.destroy()
            messagebox.showerror("Editor", "No se puede leer este WAV (formato no compatible).", parent=app)
            return
        self.rate, self.bits, self.tag = info["rate"], info["bits"], info["tag"]
        self.root_note = info.get("root")
        lp = (info.get("loops") or [None])[0]
        self.loop = (lp[0], min(info["frames"], lp[1] + 1)) if lp else None   # (inicio, fin excluido)
        self._drag_loop = None
        self.chans = _wav_to_channels(data, info)
        self.undo, self.redo = [], []
        self.dirty = False
        self.sel = None          # (inicio, fin) en frames
        self.cursor = 0
        self.v0, self.v1 = 0, max(1, self.frames)
        self._drag = None
        self._busy = False
        self._fx = None
        self._play_from = None
        self.configure(bg="#181c24")
        self.geometry("1180x640")
        self.minsize(900, 480)
        self._build()
        self._update_title()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(50, self.redraw)

    @property
    def frames(self):
        return len(self.chans[0]) if self.chans else 0

    # ---------------------------------------------------------------- UI
    def _build(self):
        BG, BAR = "#181c24", "#11151c"
        menubar = tk.Menu(self, tearoff=0)
        m_file = tk.Menu(menubar, tearoff=0)
        m_file.add_command(label="Guardar", command=self.save, accelerator="Ctrl+S")
        m_file.add_command(label="Guardar como…", command=self.save_as)
        m_file.add_separator()
        m_file.add_command(label="Abrir en CHOP", command=self.to_chop)
        m_file.add_separator()
        m_file.add_command(label="Cerrar", command=self.close)
        menubar.add_cascade(label="Archivo", menu=m_file)
        m_edit = tk.Menu(menubar, tearoff=0)
        self._edit_items(m_edit)
        menubar.add_cascade(label="Edición", menu=m_edit)
        m_fx = tk.Menu(menubar, tearoff=0)
        subs = {}
        for i, (grp, nm, prm, fn) in enumerate(EDITOR_EFFECTS):
            if grp not in subs:
                subs[grp] = tk.Menu(m_fx, tearoff=0)
                m_fx.add_cascade(label=grp, menu=subs[grp])
            subs[grp].add_command(label=nm, command=lambda i=i: self.effect(i))
        menubar.add_cascade(label="Efectos", menu=m_fx)
        m_loop = tk.Menu(menubar, tearoff=0)
        m_loop.add_command(label="Selección → Loop", command=self.loop_from_sel, accelerator="Ctrl+L")
        m_loop.add_command(label="Quitar loop", command=self.loop_clear)
        m_loop.add_separator()
        m_loop.add_command(label="Ajustar el loop a cruces por cero", command=self.loop_zero_cross)
        m_loop.add_command(label="Fundido cruzado del loop…", command=self.loop_crossfade)
        m_loop.add_separator()
        m_loop.add_command(label="Seleccionar el loop", command=self.loop_select)
        m_loop.add_command(label="Recortar después del loop", command=self.loop_trim_tail)
        menubar.add_cascade(label="Loop", menu=m_loop)
        self.config(menu=menubar)

        tb = tk.Frame(self, bg=BAR)
        tb.pack(fill=tk.X)
        def btn(text, cmd, color="#2b3242", tip=None):
            b = tk.Button(tb, text=text, command=cmd, bg=color, fg="white", relief=tk.FLAT, padx=8, pady=3)
            b.pack(side=tk.LEFT, padx=(6, 0), pady=6)
            if tip:
                Tooltip(b, tip)
            return b
        btn("▶", self.play, "#2ea043", "Reproducir la selección, o desde el cursor (Espacio)")
        btn("⏹", self.stop, "#da3633", "Parar (Espacio)")
        tk.Frame(tb, bg=BAR, width=12).pack(side=tk.LEFT)
        btn("↶", self.do_undo, tip="Deshacer (Ctrl+Z)")
        btn("↷", self.do_redo, tip="Rehacer (Ctrl+Y)")
        tk.Frame(tb, bg=BAR, width=12).pack(side=tk.LEFT)
        btn("✂ Cortar", self.cut, tip="Ctrl+X")
        btn("⧉ Copiar", self.copy, tip="Ctrl+C")
        btn("📋 Pegar", self.paste, tip="Ctrl+V: en el cursor, o sustituye la selección")
        btn("🗑 Eliminar", self.delete, tip="Supr")
        btn("⇥ Recortar", self.trim, tip="Dejar solo la selección (Ctrl+T)")
        tk.Frame(tb, bg=BAR, width=12).pack(side=tk.LEFT)
        btn("🔍+", lambda: self.zoom(0.5), tip="Acercar (+ / Ctrl+rueda)")
        btn("🔍−", lambda: self.zoom(2.0), tip="Alejar (−)")
        btn("⤢ Sel.", self.zoom_sel, tip="Ajustar a la selección")
        btn("⤢ Todo", self.zoom_all, tip="Ver todo")
        tk.Frame(tb, bg=BAR, width=12).pack(side=tk.LEFT)
        btn("⟲ Sel.→Loop", self.loop_from_sel, tip="Convertir la selección en el loop del sample (Ctrl+L)")
        self.v_loop_play = tk.BooleanVar(value=self.app.loop_play)
        cb_lp = tk.Checkbutton(tb, text="🔁 Reproducir loop", variable=self.v_loop_play, bg=BAR, fg="#e6edf3",
                               selectcolor="#0d1117", activebackground=BAR, activeforeground="#e6edf3",
                               font=("Segoe UI", 9))
        cb_lp.pack(side=tk.LEFT, padx=8)
        Tooltip(cb_lp, "Sin selección: el loop del sample se repite como en el sampler. "
                       "Con una selección: la selección se repite en bucle hasta pulsar Stop.")
        tk.Button(tb, text="💾 Guardar", command=self.save, bg="#238636", fg="white", relief=tk.FLAT, padx=12,
                  pady=3, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=8, pady=6)
        tk.Button(tb, text="✂ CHOP", command=self.to_chop, bg="#a371f7", fg="white", relief=tk.FLAT, padx=8,
                  pady=3).pack(side=tk.RIGHT, pady=6)

        self.cv = tk.Canvas(self, bg="#0d1117", highlightthickness=0, cursor="xterm")
        self.cv.pack(fill=tk.BOTH, expand=True, padx=8, pady=(6, 0))
        self.hs = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self._on_scroll)
        self.hs.pack(fill=tk.X, padx=8)
        self.piano = PianoCanvas(self, height=44, bar=False, on_note=self._note_on,
                                 on_note_off=self.app.note_player.off)
        self.piano.pack(fill=tk.X, padx=8, pady=(4, 0))
        self.piano.marks = {self.root_note if self.root_note is not None else 60: "#d29922"}
        midi_attach(self, self._midi)
        self.cv.bind("<Configure>", lambda e: self.redraw())
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Button-3>", self._context)
        self.cv.bind("<MouseWheel>", self._wheel)
        self.cv.bind("<Button-4>", lambda e: self._wheel(e, 120))
        self.cv.bind("<Button-5>", lambda e: self._wheel(e, -120))

        bot = tk.Frame(self, bg=BAR)
        bot.pack(fill=tk.X, pady=(6, 0))
        self.lbl_time = tk.Label(bot, text="0:00.000", fg="#e6edf3", bg=BAR, font=("Segoe UI", 20))
        self.lbl_time.pack(side=tk.LEFT, padx=16, pady=4)
        self.lbl_sel = tk.Label(bot, text="", fg="#8b949e", bg=BAR, font=("Consolas", 10), justify=tk.LEFT)
        self.lbl_sel.pack(side=tk.LEFT, padx=12)
        self.lbl_busy = tk.Label(bot, text="", fg="#d29922", bg=BAR, font=("Segoe UI", 10, "bold"))
        self.lbl_busy.pack(side=tk.LEFT, padx=12)
        self.lbl_loop = tk.Label(bot, text="", fg="#3fb950", bg=BAR, font=("Consolas", 10), justify=tk.LEFT)
        self.lbl_loop.pack(side=tk.LEFT, padx=12)
        rf = tk.Frame(bot, bg=BAR)
        rf.pack(side=tk.RIGHT, padx=(0, 10))
        tk.Label(rf, text="Nota raíz:", fg="#e6edf3", bg=BAR, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self._notes = [f"{note_name(n)} ({n})" for n in range(128)]
        self.cmb_root = ttk.Combobox(rf, state="readonly", width=9, values=self._notes, height=20)
        self.cmb_root.current(self.root_note if self.root_note is not None and 0 <= self.root_note < 128 else 60)
        self.cmb_root.pack(side=tk.LEFT, padx=4)
        self.cmb_root.bind("<<ComboboxSelected>>", self._root_changed)
        chs = {1: "Mono", 2: tr("Estereo")}.get(len(self.chans), f"{len(self.chans)} ch")
        tk.Label(bot, text=f"{self.rate} Hz · {self.bits} bits · {chs}", fg="#8b949e", bg=BAR,
                 font=("Segoe UI", 9)).pack(side=tk.RIGHT, padx=14)

        self._ctx = tk.Menu(self, tearoff=0)
        self._edit_items(self._ctx)
        self._ctx.add_separator()
        sub = tk.Menu(self._ctx, tearoff=0)
        for i, (grp, nm, prm, fn) in enumerate(EDITOR_EFFECTS):
            sub.add_command(label=f"{grp} › {nm}", command=lambda i=i: self.effect(i))
        self._ctx.add_cascade(label="Efectos", menu=sub)

        for seq, fn in (("<space>", lambda e: self.toggle_play()), ("<Control-z>", lambda e: self.do_undo()),
                        ("<Control-y>", lambda e: self.do_redo()), ("<Control-x>", lambda e: self.cut()),
                        ("<Control-c>", lambda e: self.copy()), ("<Control-v>", lambda e: self.paste()),
                        ("<Delete>", lambda e: self.delete()), ("<Control-t>", lambda e: self.trim()),
                        ("<Control-a>", lambda e: self.select_all()), ("<Control-s>", lambda e: self.save()),
                        ("<plus>", lambda e: self.zoom(0.5)), ("<minus>", lambda e: self.zoom(2.0)),
                        ("<KP_Add>", lambda e: self.zoom(0.5)), ("<KP_Subtract>", lambda e: self.zoom(2.0)),
                        ("<Home>", lambda e: self._goto(0)), ("<End>", lambda e: self._goto(self.frames)),
                        ("<Escape>", lambda e: self._clear_sel()), ("<Control-l>", lambda e: self.loop_from_sel())):
            self.bind(seq, fn)
        self.focus_set()

    def _edit_items(self, m):
        m.add_command(label="Deshacer", command=self.do_undo, accelerator="Ctrl+Z")
        m.add_command(label="Rehacer", command=self.do_redo, accelerator="Ctrl+Y")
        m.add_separator()
        m.add_command(label="Cortar", command=self.cut, accelerator="Ctrl+X")
        m.add_command(label="Copiar", command=self.copy, accelerator="Ctrl+C")
        m.add_command(label="Pegar", command=self.paste, accelerator="Ctrl+V")
        m.add_command(label="Eliminar", command=self.delete, accelerator="Supr")
        m.add_command(label="Recortar a la selección", command=self.trim, accelerator="Ctrl+T")
        m.add_separator()
        m.add_command(label="Seleccionar todo", command=self.select_all, accelerator="Ctrl+A")

    def _update_title(self):
        self.title(f"Editor de audio — {self.name}{' *' if self.dirty else ''}")

    # ---------------------------------------------------------------- vista
    def _fx_(self, frame):
        w = max(1, self.cv.winfo_width())
        return (frame - self.v0) * w / max(1, self.v1 - self.v0)

    def _frame(self, x):
        w = max(1, self.cv.winfo_width())
        f = self.v0 + x * (self.v1 - self.v0) / w
        return int(max(0, min(self.frames, f)))

    def _set_view(self, v0, v1):
        n = max(1, self.frames)
        span = max(32, min(n, int(v1 - v0)))
        v0 = int(max(0, min(n - span, v0)))
        self.v0, self.v1 = v0, v0 + span
        self.hs.set(self.v0 / n, self.v1 / n)
        self.redraw()

    def _on_scroll(self, *a):
        n = max(1, self.frames)
        span = self.v1 - self.v0
        if a[0] == "moveto":
            self._set_view(float(a[1]) * n, float(a[1]) * n + span)
        elif a[0] == "scroll":
            step = span * (0.9 if a[2] == "pages" else 0.1) * int(a[1])
            self._set_view(self.v0 + step, self.v1 + step)

    def zoom(self, factor, center=None):
        if center is None:
            center = self.cursor if self.v0 <= self.cursor <= self.v1 else (self.v0 + self.v1) // 2
        span = (self.v1 - self.v0) * factor
        r = (center - self.v0) / max(1, self.v1 - self.v0)
        self._set_view(center - span * r, center - span * r + span)

    def zoom_sel(self):
        if self.sel:
            pad = (self.sel[1] - self.sel[0]) * 0.05
            self._set_view(self.sel[0] - pad, self.sel[1] + pad)

    def zoom_all(self):
        self._set_view(0, self.frames)

    def redraw(self):
        cv = self.cv
        w, h = max(50, cv.winfo_width()), max(80, cv.winfo_height())
        cv.delete("wave")
        RUL = 18
        n = self.frames
        span = max(1, self.v1 - self.v0)
        # regla de tiempo
        cv.create_rectangle(0, 0, w, RUL, fill="#11151c", outline="", tags="wave")
        sec_span = span / self.rate
        step = next((s for s in (0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 30, 60)
                     if sec_span / s <= max(4, w // 90)), 120)
        t = _m.ceil(self.v0 / self.rate / step) * step
        while t * self.rate <= self.v1:
            x = self._fx_(t * self.rate)
            cv.create_line(x, RUL - 6, x, h, fill="#1f2430", tags="wave")
            cv.create_text(x + 3, 2, text=self._fmt(t * self.rate, short=True), anchor="nw", fill="#8b949e",
                           font=("Segoe UI", 7), tags="wave")
            t += step
        # loop (zona verde y marcadores arrastrables)
        if self.loop:
            lx0, lx1 = self._fx_(self.loop[0]), self._fx_(self.loop[1])
            cv.create_rectangle(lx0, RUL, lx1, h, fill="#1c2d1f", outline="", tags="wave")
            for xx, tx, anc in ((lx0, "◀ LOOP", "nw"), (lx1, "LOOP ▶", "ne")):
                cv.create_line(xx, 0, xx, h, fill="#3fb950", width=2, tags="wave")
                cv.create_rectangle(xx - 5, 0, xx + 5, RUL, fill="#3fb950", outline="", tags="wave")
            cv.create_text(lx0 + 8, RUL + 2, text="LOOP", anchor="nw", fill="#3fb950",
                           font=("Segoe UI", 8, "bold"), tags="wave")
        # seleccion
        if self.sel:
            x0, x1 = self._fx_(self.sel[0]), self._fx_(self.sel[1])
            cv.create_rectangle(x0, RUL, max(x0 + 1, x1), h, fill="#24414a", outline="", tags="wave")
        lanes = len(self.chans)
        lh = (h - RUL) / lanes
        spp = span / w   # muestras por pixel
        for li, ch in enumerate(self.chans):
            mid = RUL + lh * li + lh / 2
            amp = lh / 2 - 3
            cv.create_line(0, mid, w, mid, fill="#30363d", tags="wave")
            if li:
                cv.create_line(0, RUL + lh * li, w, RUL + lh * li, fill="#30363d", tags="wave")
            if spp <= 1.5:   # muy de cerca: linea que une las muestras
                pts = []
                for f in range(self.v0, min(n, self.v1 + 1)):
                    pts += [self._fx_(f), mid - ch[f] * amp]
                if len(pts) >= 4:
                    cv.create_line(*pts, fill="#3fb950", tags="wave")
            else:
                for x in range(w):
                    a = self.v0 + int(x * spp)
                    b = min(n, self.v0 + int((x + 1) * spp) + 1)
                    if a >= b:
                        break
                    seg = ch[a:b]
                    cv.create_line(x, mid - max(seg) * amp, x, mid - min(seg) * amp + 1, fill="#3fb950", tags="wave")
        # cursor
        xc = self._fx_(self.cursor)
        if 0 <= xc <= w:
            cv.create_line(xc, RUL, xc, h, fill="#d29922", dash=(3, 2), tags="wave")
        self.hs.set(self.v0 / max(1, n), self.v1 / max(1, n))
        self._update_labels()

    def _fmt(self, frame, short=False):
        s = frame / self.rate
        mnt = int(s // 60)
        return f"{mnt}:{s - mnt * 60:06.3f}" if not short else (f"{mnt}:{s - mnt * 60:05.2f}" if mnt else f"{s:.3f}")

    def _update_labels(self):
        self.lbl_time.config(text=self._fmt(self.sel[0] if self.sel else self.cursor))
        if self.loop:
            ls, le = self.loop
            self.lbl_loop.config(text=f"Loop {ls:,} → {le - 1:,}\n({self._fmt(le - ls)})")
        else:
            self.lbl_loop.config(text="")
        if self.sel:
            a, b = self.sel
            self.lbl_sel.config(text=f"Sel   {self._fmt(a)}  →  {self._fmt(b)}   ({self._fmt(b - a)})\n"
                                     f"Total {self._fmt(self.frames)}")
        else:
            self.lbl_sel.config(text=f"Cursor {self._fmt(self.cursor)}\nTotal  {self._fmt(self.frames)}")

    # ---------------------------------------------------------------- raton
    def _press(self, e):
        self.focus_set()
        if self.loop:
            for i, fr in enumerate(self.loop):
                if abs(self._fx_(fr) - e.x) <= 5:
                    self._snapshot()
                    self._drag_loop = i
                    return
        f = self._frame(e.x)
        if e.state & 0x0001 and (self.sel or self.cursor is not None):   # Mayus: ampliar seleccion
            a = self.sel[0] if self.sel else self.cursor
            self._drag = a
            self._motion(e)
            return
        self._drag = f
        self.cursor = f
        self.sel = None
        self.redraw()

    def _motion(self, e):
        if self._drag_loop is not None:
            f = self._frame(e.x)
            ls, le = self.loop
            if self._drag_loop == 0:
                ls = max(0, min(f, le - 16))
            else:
                le = min(self.frames, max(f, ls + 16))
            self.loop = (ls, le)
            self.redraw()
            return
        if self._drag is None:
            return
        f = self._frame(e.x)
        a, b = sorted((self._drag, f))
        self.sel = (a, b) if b - a > 0 else None
        if e.x > self.cv.winfo_width() - 5 or e.x < 5:   # desplazar al arrastrar fuera del borde
            d = (self.v1 - self.v0) * 0.05 * (1 if e.x > 5 else -1)
            self._set_view(self.v0 + d, self.v1 + d)
        else:
            self.redraw()

    def _release(self, e):
        if self._drag_loop is not None:
            self._drag_loop = None
            self.dirty = True
            self._update_title()
            return
        if self.sel and self._fx_(self.sel[1]) - self._fx_(self.sel[0]) < 3:
            self.sel = None
        if self.sel:
            self.cursor = self.sel[0]
        self._drag = None
        self.redraw()

    def _wheel(self, e, delta=None):
        d = delta if delta is not None else e.delta
        if e.state & 0x0004:   # Ctrl: zoom alrededor del raton
            self.zoom(0.8 if d > 0 else 1.25, center=self._frame(e.x))
        else:
            step = (self.v1 - self.v0) * 0.1 * (-1 if d > 0 else 1)
            self._set_view(self.v0 + step, self.v1 + step)

    def _context(self, e):
        try:
            self._ctx.tk_popup(e.x_root, e.y_root)
        finally:
            self._ctx.grab_release()

    def _goto(self, f):
        self.cursor = f
        self.sel = None
        if not (self.v0 <= f <= self.v1):
            span = self.v1 - self.v0
            self._set_view(f - span // 2, f + span // 2)
        else:
            self.redraw()

    def _clear_sel(self):
        self.sel = None
        self.redraw()

    def select_all(self):
        self.sel = (0, self.frames)
        self.redraw()

    # ---------------------------------------------------------------- edicion
    def _snapshot(self):
        self.undo.append(([_array.array("f", c) for c in self.chans], self.sel, self.cursor, self.loop,
                          self.root_note))
        if len(self.undo) > self.MAX_UNDO:
            self.undo.pop(0)
        self.redo.clear()

    def _changed(self):
        self.dirty = True
        self._update_title()
        if self.v1 > self.frames or self.v1 - self.v0 < 32:
            self._set_view(self.v0, min(self.v1, self.frames) if self.frames > 32 else self.frames)
        else:
            self.redraw()

    def _restore(self, src, dst):
        if not src:
            return
        dst.append(([_array.array("f", c) for c in self.chans], self.sel, self.cursor, self.loop, self.root_note))
        self.chans, self.sel, self.cursor, self.loop, self.root_note = src.pop()
        if self.root_note is not None and 0 <= self.root_note < 128:
            self.cmb_root.current(self.root_note)
        self._changed()

    def do_undo(self):
        self._restore(self.undo, self.redo)

    def do_redo(self):
        self._restore(self.redo, self.undo)

    def _need_sel(self):
        if not self.sel:
            self.app.log("Selecciona primero una parte de la onda (arrastrando con el ratón).")
            return False
        return True

    def copy(self):
        if self._need_sel():
            a, b = self.sel
            self.app._audio_clip = ([_array.array("f", c[a:b]) for c in self.chans], self.rate)

    def cut(self):
        if self._need_sel():
            self.copy()
            self.delete()

    def delete(self):
        if not self._need_sel():
            return
        a, b = self.sel
        if b - a >= self.frames:
            self.app.log("No se puede eliminar todo el audio.")
            return
        self._snapshot()
        for c in self.chans:
            del c[a:b]
        self._loop_edit(a, b, 0)
        self.sel, self.cursor = None, a
        self._changed()

    def trim(self):
        if not self._need_sel():
            return
        a, b = self.sel
        self._snapshot()
        self.chans = [c[a:b] for c in self.chans]
        if self.loop and a <= self.loop[0] and self.loop[1] <= b:
            self.loop = (self.loop[0] - a, self.loop[1] - a)
        elif self.loop:
            self.loop = None
            self.app.log("El loop quedaba fuera del recorte y se ha quitado.")
        self.sel, self.cursor = None, 0
        self.v0, self.v1 = 0, max(32, self.frames)
        self._changed()

    def paste(self):
        clip = getattr(self.app, "_audio_clip", None)
        if not clip:
            self.app.log("No hay audio copiado.")
            return
        src, rate = clip
        if rate != self.rate:
            src = [_array.array("f", fx_resample(c, rate / self.rate)) for c in src]
        if len(src) != len(self.chans):   # mono <-> estereo
            src = [src[min(i, len(src) - 1)] for i in range(len(self.chans))]
        self._snapshot()
        a, b = self.sel if self.sel else (self.cursor, self.cursor)
        for c, s in zip(self.chans, src):
            c[a:b] = s
        n = len(src[0])
        self._loop_edit(a, b, n)
        self.sel, self.cursor = (a, a + n), a
        self._changed()

    # ---------------------------------------------------------------- loop y nota raiz
    def _loop_edit(self, a, b, n_new):
        """Mantiene el loop coherente cuando [a, b) se sustituye por n_new frames."""
        if not self.loop:
            return
        ls, le = self.loop
        d = n_new - (b - a)
        if b <= ls:
            self.loop = (ls + d, le + d)
        elif a >= le:
            pass
        else:
            self.loop = None
            self.app.log("La edición afectaba al loop y se ha quitado. Vuelve a marcarlo con Selección → Loop.")
        if self.loop and (self.loop[1] > self.frames or self.loop[1] - self.loop[0] < 16):
            self.loop = None

    def loop_from_sel(self):
        if not self._need_sel():
            return
        if self.sel[1] - self.sel[0] < 16:
            return
        self._snapshot()
        self.loop = tuple(self.sel)
        self._changed()

    def loop_clear(self):
        if self.loop:
            self._snapshot()
            self.loop = None
            self._changed()

    def loop_select(self):
        if self.loop:
            self.sel = tuple(self.loop)
            self.cursor = self.loop[0]
            self.redraw()

    def loop_trim_tail(self):
        """Quita lo que hay detras del loop (el sampler nunca lo reproduce en modo loop)."""
        if self.loop and self.loop[1] < self.frames:
            self._snapshot()
            for c in self.chans:
                del c[self.loop[1]:]
            self._changed()

    def _zero_near(self, f, radius=3000):
        x = self.chans[0]
        n = len(x)
        best, bd = f, radius + 1
        for i in range(max(1, f - radius), min(n - 1, f + radius)):
            if x[i - 1] <= 0 < x[i] and abs(i - f) < bd:   # cruce ascendente
                best, bd = i, abs(i - f)
        return best

    def loop_zero_cross(self):
        if not self.loop:
            self.app.log("No hay loop: marca una selección y usa Selección → Loop.")
            return
        self._snapshot()
        ls, le = self.loop
        ls2, le2 = self._zero_near(ls), self._zero_near(le)
        if le2 - ls2 >= 16:
            self.loop = (ls2, le2)
        self._changed()
        self.app.log(f"Loop ajustado a cruces por cero: {self.loop[0]:,} → {self.loop[1] - 1:,}")

    def loop_crossfade(self):
        if not self.loop:
            self.app.log("No hay loop: marca una selección y usa Selección → Loop.")
            return
        ls, le = self.loop
        max_ms = int(min(ls, le - ls) * 1000 / self.rate)
        if max_ms < 2:
            messagebox.showinfo("Loop", "Hace falta audio antes del inicio del loop para el fundido cruzado.",
                                parent=self)
            return
        dlg = EffectDialog(self, "Fundido cruzado del loop", [("Duración (ms)", 1, min(2000, max_ms),
                                                                min(50, max_ms), 1)], preview=False)
        self.wait_window(dlg)
        if dlg.result is None:
            return
        n = int(dlg.result[0] * self.rate / 1000)
        self._snapshot()
        # el final del loop se funde con lo que suena justo antes del inicio: la vuelta queda sin salto
        for c in self.chans:
            for i in range(n):
                g = i / n
                c[le - n + i] = c[le - n + i] * (1 - g) + c[ls - n + i] * g
        self._changed()
        self.app.log(f"Fundido cruzado del loop: {dlg.result[0]:.0f} ms")

    def _note_on(self, n, vel=127):
        """Toca el audio actual en la nota pulsada (desde la nota raiz elegida)."""
        a, b = self.sel if self.sel else (0, self.frames)
        root = self.root_note if self.root_note is not None else 60
        if self.v_loop_play.get():
            lp = (0, b - a) if self.sel else self.loop
        else:
            lp = None
        key = ("ed", id(self), self._edit_stamp(), a, b, root, lp)
        wav = self.app.note_player.wav_at(key, [c[a:b] for c in self.chans], self.rate, root, n, vel, loop=lp)
        self.app.note_player.play(self.name, wav, n, head=(self.cv, self._fx_, a, root))

    def _edit_stamp(self):
        return len(self.undo), self.frames

    def _midi(self, on, n, vel, ch):
        self.piano.set_pressed(n, on)
        if on:
            self._note_on(n, vel)
        else:
            self.app.note_player.off(n)

    def _root_changed(self, _e=None):
        n = self.cmb_root.current()
        if n != self.root_note:
            self._snapshot()
            self.root_note = n
            self.piano.marks = {n: "#d29922"}
            self.piano.draw()
            self.dirty = True
            self._update_title()

    # ---------------------------------------------------------------- efectos
    def _range(self):
        return self.sel if self.sel else (0, self.frames)

    def effect(self, idx):
        if self._busy:
            return
        grp, nm, prm, fn = EDITOR_EFFECTS[idx]
        self._fx = idx
        vals = []
        if prm:
            dlg = EffectDialog(self, nm.rstrip("…"), prm)
            self.wait_window(dlg)
            if dlg.result is None:
                return
            vals = dlg.result
        self._run_effect(idx, vals, commit=True)

    def _compute(self, idx, vals, a, b):
        grp, nm, prm, fn = EDITOR_EFFECTS[idx]
        segs = [list(c[a:b]) for c in self.chans]
        if fn is None:   # normalizar: misma ganancia para todos los canales
            peak = max((max(abs(min(s)), abs(max(s))) for s in segs if s), default=0)
            g = (vals[0] / 100) / peak if peak > 0 else 1.0
            return [fx_gain(s, g) for s in segs]
        return [fn(s, self.rate, *vals) for s in segs]

    def _run_effect(self, idx, vals, commit=True, preview_len=None):
        a, b = self._range()
        if preview_len:
            b = min(b, a + preview_len)
        if b - a < 2:
            return
        self._busy = True
        self.lbl_busy.config(text=tr("Procesando…"))
        self.config(cursor="watch")
        res = {}

        def work():
            try:
                res["out"] = self._compute(idx, vals, a, b)
            except Exception as ex:
                res["err"] = ex

        th = threading.Thread(target=work, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                self.after(60, poll)
                return
            self._busy = False
            self.lbl_busy.config(text="")
            self.config(cursor="")
            if "err" in res:
                messagebox.showerror("Editor", f"Error aplicando el efecto:\n{res['err']}", parent=self)
                return
            out = res["out"]
            if not commit:
                self.app._play_preview_bytes(f"{self.name} ({tr('previo')})",
                                             _channels_to_wav(out, self.rate, 16, 1), src="")
                return
            self._snapshot()
            for c, o in zip(self.chans, out):
                c[a:b] = _array.array("f", o)
            if len(out[0]) != b - a:
                self._loop_edit(a, b, len(out[0]))
            if self.sel:
                self.sel = (a, a + len(out[0]))
            self._changed()
            self.app.log(f"Efecto aplicado: {EDITOR_EFFECTS[idx][1].rstrip('…')}")
        poll()

    def preview_effect(self, vals):
        if self._busy or self._fx is None:
            return
        self._run_effect(self._fx, vals, commit=False, preview_len=self.rate * 8)

    # ---------------------------------------------------------------- reproduccion
    def _wav_bytes(self, a=0, b=None):
        b = self.frames if b is None else b
        lp = self.loop if (a == 0 and b == self.frames) else None
        return _channels_to_wav([c[a:b] for c in self.chans], self.rate, self.bits, self.tag, self.root_note, lp)

    def play(self):
        a, b = self.sel if self.sel else (self.cursor if self.cursor < self.frames - 10 else 0, self.frames)
        before = getattr(self.app, "_play_id", 0)
        loop_info = None
        if self.sel and self.v_loop_play.get() and b - a >= 16:
            # seleccion en bucle: se repite la seleccion (hasta 3 min o pulsar Stop)
            full = _channels_to_wav(self.chans, self.rate, 16, 1, loop=(a, b - 1))
            r = wav_loop_render(full, start=a, seconds=180)
            if r:
                self.app._play_preview_bytes(f"{self.name} 🔁 sel.", r[0], src="", loop=False)
                loop_info = r[1]
        elif not self.sel and self.loop and self.v_loop_play.get() and a < self.loop[1]:
            full = _channels_to_wav(self.chans, self.rate, 16, 1, loop=self.loop)
            r = wav_loop_render(full, start=a)
            if r:
                self.app._play_preview_bytes(f"{self.name} 🔁", r[0], src="", loop=False)
                loop_info = r[1]
        if loop_info is None:
            self.app._play_preview_bytes(self.name, _channels_to_wav([c[a:b] for c in self.chans], self.rate, 16, 1),
                                         src="", loop=False)
        if getattr(self.app, "_play_id", 0) != before:
            run_playhead(self.app, self.cv, self.rate, a, b, self._fx_, loop=loop_info)
            self._playing = self.app._play_id

    def stop(self):
        self.app.stop_audio()

    def toggle_play(self):
        if getattr(self, "_playing", None) == getattr(self.app, "_play_id", -1) and self.cv.find_withtag("playhead"):
            self.stop()
        else:
            self.play()

    # ---------------------------------------------------------------- guardar
    def save(self):
        if not self.path:
            return self.save_as()
        if not messagebox.askyesno("Editor", f"¿Sobrescribir el archivo original?\n{self.path}", parent=self):
            return
        self._write(self.path)

    def save_as(self):
        init_dir = os.path.dirname(self.path) if self.path else self.app.pc_dir
        stem = os.path.splitext(self.name)[0]
        p = filedialog.asksaveasfilename(parent=self, initialdir=init_dir, initialfile=f"{stem}_edit.wav",
                                         defaultextension=".wav", filetypes=[("WAV", "*.wav")],
                                         title="Guardar como")
        if p:
            self._write(p)
            self.path, self.name = p, os.path.basename(p)
            self._update_title()

    def _write(self, path):
        try:
            with open(path, "wb") as f:
                f.write(self._wav_bytes())
        except Exception as ex:
            messagebox.showerror("Editor", f"No se pudo guardar:\n{ex}", parent=self)
            return
        self.dirty = False
        self._update_title()
        self.app.log(f"Guardado: {path}")
        if os.path.normcase(os.path.dirname(path)) == os.path.normcase(self.app.pc_dir):
            self.app.refresh_pc_list()

    def to_chop(self):
        out_dir = os.path.dirname(self.path) if self.path else self.app.pc_dir
        ChopWindow(self.app, self.name, self._wav_bytes(), out_dir)

    def close(self):
        if self.dirty and not messagebox.askyesno("Editor", "Hay cambios sin guardar. ¿Cerrar de todos modos?",
                                                  parent=self):
            return
        self.app.stop_audio()
        self.destroy()


# =====================================================================
#  TECLADO MIDI (entrada) Y TECLADO EN PANTALLA
#  Windows: winmm por ctypes, sin instalar nada. Los eventos llegan en otro hilo y se reparten
#  en el hilo de la interfaz a las ventanas que escuchan (programas, multis, inspector, editor).
# =====================================================================
_BLACK = (1, 3, 6, 8, 10)


class MidiInput:
    MIM_DATA = 0x3C3
    CALLBACK_FUNCTION = 0x30000

    def __init__(self):
        self.q = queue.Queue()
        self.handle = None
        self.port_name = None
        self._cb = None
        self.winmm = None
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes
                self._ct, self._wt = ctypes, wintypes
                self.winmm = ctypes.WinDLL("winmm")

                class MIDIINCAPSW(ctypes.Structure):
                    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
                                ("szPname", wintypes.WCHAR * 32), ("dwSupport", wintypes.DWORD)]
                self._caps = MIDIINCAPSW
                self._proto = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.UINT, ctypes.c_size_t,
                                                 ctypes.c_size_t, ctypes.c_size_t)
                self.winmm.midiInOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.c_void_p,
                                                  ctypes.c_size_t, wintypes.DWORD]
                for fn in ("midiInStart", "midiInStop", "midiInReset", "midiInClose"):
                    getattr(self.winmm, fn).argtypes = [wintypes.HANDLE]
            except Exception:
                self.winmm = None

    @property
    def available(self):
        return self.winmm is not None

    def ports(self):
        if not self.available:
            return []
        out = []
        for i in range(self.winmm.midiInGetNumDevs()):
            caps = self._caps()
            if self.winmm.midiInGetDevCapsW(i, self._ct.byref(caps), self._ct.sizeof(caps)) == 0:
                out.append(caps.szPname)
        return out

    def open(self, name: str):
        self.close()
        if not self.available or not name:
            return False
        ports = self.ports()
        if name not in ports:
            raise RuntimeError(f"No se encuentra el puerto MIDI '{name}'. ¿Está conectado el teclado?")
        idx = ports.index(name)
        q = self.q

        def cb(h, msg, inst, p1, p2):
            if msg == self.MIM_DATA:
                q.put((p1 & 0xFF, (p1 >> 8) & 0x7F, (p1 >> 16) & 0x7F))
        self._cb = self._proto(cb)
        h = self._wt.HANDLE()
        r = self.winmm.midiInOpen(self._ct.byref(h), idx, self._ct.cast(self._cb, self._ct.c_void_p), 0,
                                  self.CALLBACK_FUNCTION)
        if r != 0:
            self._cb = None
            if r == 4:
                raise RuntimeError(f"El puerto '{name}' está en uso por otro programa "
                                   "(p. ej. Reason u otro DAW). Ciérralo o libera el teclado en él.")
            raise RuntimeError(f"No se pudo abrir el puerto MIDI '{name}' (error {r}).")
        self.winmm.midiInStart(h)
        self.handle, self.port_name = h, name
        return True

    def close(self):
        if self.handle is not None and self.available:
            try:
                self.winmm.midiInStop(self.handle)
                self.winmm.midiInReset(self.handle)
                self.winmm.midiInClose(self.handle)
            except Exception:
                pass
        self.handle, self.port_name = None, None


class PianoCanvas(tk.Canvas):
    """Teclado de piano dibujado: franjas de rangos arriba, teclas pulsadas iluminadas, clic para tocar."""
    PRESSED = "#3ccfd8"

    def __init__(self, master, height=74, on_note=None, on_note_off=None, bar=True, **kw):
        super().__init__(master, height=height, bg="#0d1117", highlightthickness=0, **kw)
        self.on_note, self.on_note_off = on_note, on_note_off
        self.bar = 20 if bar else 0
        self.ranges = []        # (lo, hi, color, seleccionado)
        self.pressed = set()
        self.marks = {}         # nota -> color (p. ej. nota raiz)
        self._click = None
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)

    def _geom(self):
        w, h = max(200, self.winfo_width()), max(40, self.winfo_height())
        whites = [n for n in range(128) if n % 12 not in _BLACK]
        ww = (w - 2) / len(whites)
        return w, h, ww, {n: i for i, n in enumerate(whites)}

    def key_rect(self, n, geom=None):
        w, h, ww, widx = geom or self._geom()
        top = self.bar + 2
        if n % 12 not in _BLACK:
            x0 = 1 + widx[n] * ww
            return x0, top, x0 + ww, h - 1
        xc = 1 + (widx[n - 1] + 1) * ww
        return xc - ww * 0.32, top, xc + ww * 0.32, top + (h - top) * 0.6

    def draw(self):
        g = self._geom()
        w, h, ww, widx = g
        self.delete("all")
        for lo, hi, col, sel in self.ranges:
            x0, x1 = self.key_rect(lo, g)[0], self.key_rect(hi, g)[2]
            self.create_rectangle(x0, 2, x1, self.bar - 2 if self.bar else 2, fill=col,
                                  outline="#ffffff" if sel else "", width=2)
        for n in widx:
            x0, y0, x1, y1 = self.key_rect(n, g)
            fill = self.PRESSED if n in self.pressed else self.marks.get(n, "#e8edf2")
            self.create_rectangle(x0, y0, x1, y1, fill=fill, outline="#5a6573")
            if n % 12 == 0 and ww >= 9:
                self.create_text((x0 + x1) / 2, y1 - 2, text=note_name(n), anchor="s", fill="#20262e",
                                 font=("Segoe UI", 6))
        for n in range(128):
            if n % 12 in _BLACK:
                x0, y0, x1, y1 = self.key_rect(n, g)
                fill = self.PRESSED if n in self.pressed else self.marks.get(n, "#15191f")
                self.create_rectangle(x0, y0, x1, y1, fill=fill, outline="#000000")

    def note_at(self, x, y):
        g = self._geom()
        for n in range(128):
            if n % 12 in _BLACK:
                x0, y0, x1, y1 = self.key_rect(n, g)
                if x0 <= x <= x1 and y0 <= y <= y1:
                    return n
        for n in g[3]:
            x0, y0, x1, y1 = self.key_rect(n, g)
            if x0 <= x <= x1:
                return n
        return None

    def set_pressed(self, n, on):
        (self.pressed.add if on else self.pressed.discard)(n)
        self.draw()

    def _press(self, e):
        n = self.note_at(e.x, e.y)
        if n is None or e.y < self.bar:
            return
        self._click = n
        self.set_pressed(n, True)
        if self.on_note:
            self.on_note(n, 100)

    def _release(self, _e):
        if self._click is not None:
            n, self._click = self._click, None
            self.set_pressed(n, False)
            if self.on_note_off:
                self.on_note_off(n)


class MidiSettings(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        apply_app_icon(self)
        self.app = app
        self.title(tr("Configuración MIDI"))
        self.configure(bg="#181c24")
        self.resizable(False, False)
        self.transient(app)
        frm = tk.Frame(self, bg="#181c24")
        frm.pack(padx=18, pady=14)
        tk.Label(frm, text="🎹 Entrada MIDI (teclado)", fg="#58a6ff", bg="#181c24",
                 font=("Segoe UI", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        if not app.midi.available:
            tk.Label(frm, text="La entrada MIDI solo está disponible en Windows.", fg="#f85149",
                     bg="#181c24").grid(row=1, column=0, columnspan=2, sticky="w", pady=8)
            return
        tk.Label(frm, text="Puerto de entrada:", fg="#e6edf3", bg="#181c24").grid(row=1, column=0, sticky="w", pady=8)
        none = tr("(ninguno)")
        self.ports = app.midi.ports()
        self.cmb = ttk.Combobox(frm, state="readonly", width=34, values=[none] + self.ports)
        cur = app.midi.port_name or load_config().get("midi_in", "")
        self.cmb.set(cur if cur in self.ports else none)
        self.cmb.grid(row=1, column=1, padx=8)
        tk.Label(frm, text="Al tocar se ilumina la tecla en el teclado de la ventana activa (programa, multi,\n"
                           "inspector o editor) y suena el sample que corresponde a esa nota y velocidad.\n"
                           "Si el puerto está en uso por otro programa (Reason, un DAW…), libéralo primero.",
                 fg="#8b949e", bg="#181c24", font=("Segoe UI", 8), justify=tk.LEFT).grid(row=2, column=0, columnspan=2, sticky="w")
        self.v_pc = tk.BooleanVar(value=app.midi_pc_sound)
        tk.Checkbutton(frm, text="Sonar también en el PC al tocar el teclado MIDI", variable=self.v_pc,
                       command=self._pc_sound, bg="#181c24", fg="#e6edf3", selectcolor="#0d1117",
                       activebackground="#181c24", activeforeground="#e6edf3").grid(row=3, column=0, columnspan=2,
                                                                                      sticky="w", pady=(8, 0))
        tk.Label(frm, text="Desmárcalo si tu teclado también está conectado al MIDI IN del S5000: así no oirás "
                           "el sonido dos veces (el del PC y el del sampler). Las teclas se siguen iluminando.",
                 fg="#8b949e", bg="#181c24", font=("Segoe UI", 8), wraplength=440, justify=tk.LEFT
                 ).grid(row=4, column=0, columnspan=2, sticky="w")
        self.lbl = tk.Label(frm, text="", fg="#3fb950", bg="#181c24", font=("Segoe UI", 9))
        self.lbl.grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))
        bot = tk.Frame(self, bg="#11151c")
        bot.pack(fill=tk.X)
        tk.Button(bot, text="↻", command=self._refresh, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=8).pack(side=tk.LEFT, padx=10, pady=8)
        tk.Button(bot, text="Cerrar", command=self.destroy, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=10).pack(side=tk.RIGHT, padx=10, pady=8)
        tk.Button(bot, text="Aplicar", command=self.apply, bg="#2ea043", fg="white", relief=tk.FLAT,
                  padx=12, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT)
        app.midi_monitors.append(self._on_event)
        self.bind("<Destroy>", lambda e: e.widget is self and self._unlisten())

    def _unlisten(self):
        if self._on_event in self.app.midi_monitors:
            self.app.midi_monitors.remove(self._on_event)

    def _pc_sound(self):
        self.app.midi_pc_sound = bool(self.v_pc.get())
        cfg = load_config()
        cfg["midi_pc_sound"] = self.app.midi_pc_sound
        save_config(cfg)

    def _refresh(self):
        self.ports = self.app.midi.ports()
        self.cmb.config(values=[tr("(ninguno)")] + self.ports)

    def _on_event(self, st, d1, d2):
        if st & 0xF0 == 0x90 and d2:
            self.lbl.config(text=f"✓ {tr('Recibido')}: {note_name(d1)}  vel {d2}  ({tr('canal')} {(st & 0x0F) + 1})")

    def apply(self):
        name = self.cmb.get()
        if name == tr("(ninguno)"):
            name = ""
        self.app.set_midi_port(name)
        self.lbl.config(text=(f"✓ {tr('Escuchando')}: {name}" if self.app.midi.port_name else tr("MIDI desactivado")),
                        fg="#3fb950" if self.app.midi.port_name else "#8b949e")


# =====================================================================
#  SALIDA DE AUDIO DE BAJA LATENCIA (ASIO / WASAPI / DirectSound / MME)
# =====================================================================
_SD_MODULE = None
_SD_ERROR = None


def _load_sounddevice():
    """Carga sounddevice (PortAudio) con la DLL que incluye ASIO. None si no esta instalado."""
    global _SD_MODULE, _SD_ERROR
    if _SD_MODULE is not None or _SD_ERROR is not None:
        return _SD_MODULE
    try:
        os.environ.setdefault("SD_ENABLE_ASIO", "1")
        import sounddevice as _sd
        _SD_MODULE = _sd
    except Exception as ex:     # no instalado, o PortAudio no encontrado
        _SD_ERROR = str(ex)
    return _SD_MODULE


AUDIO_WINDOWS = "Windows (sencillo)"
AUDIO_BLOCKS = (64, 128, 256, 512, 1024, 2048)


class AudioEngine:
    """Reproductor con un flujo de audio siempre abierto en el dispositivo elegido: al pulsar una
    tecla el sonido sale en lo que dura un bufer (unos ms con ASIO) en vez de los 100-300 ms que
    tarda Windows en abrir un archivo. Sin sounddevice o con «Windows (sencillo)» se usa winsound."""

    def __init__(self, app):
        self.app = app
        cfg = load_config().get("audio") or {}
        self.api = cfg.get("api", AUDIO_WINDOWS)
        self.device = cfg.get("device", "")
        self.block = int(cfg.get("block", 256))
        self.stream = None
        self.rate = None
        self._st = None          # [bytes de audio estereo int16, posicion en bytes]
        self.last_error = ""

    # ------------------------------------------------------------ dispositivos
    @staticmethod
    def available():
        return _load_sounddevice() is not None

    @staticmethod
    def missing_reason():
        _load_sounddevice()
        return _SD_ERROR or ""

    @staticmethod
    def host_apis():
        sd = _load_sounddevice()
        if not sd:
            return []
        out = []
        for i, h in enumerate(sd.query_hostapis()):
            if any(sd.query_devices(d)["max_output_channels"] > 0 for d in h["devices"]):
                out.append(h["name"])
        # ASIO primero: es el de menor latencia
        return sorted(out, key=lambda n: (0 if "ASIO" in n else 1 if "WASAPI" in n else 2, n))

    @staticmethod
    def devices(api):
        sd = _load_sounddevice()
        if not sd:
            return []
        for h in sd.query_hostapis():
            if h["name"] == api:
                return [sd.query_devices(d)["name"] for d in h["devices"]
                        if sd.query_devices(d)["max_output_channels"] > 0]
        return []

    def active(self):
        return self.api != AUDIO_WINDOWS and self.available()

    def configure(self, api, device, block):
        self.close()
        self.api, self.device, self.block = api, device, int(block)
        cfg = load_config()
        cfg["audio"] = {"api": api, "device": device, "block": self.block}
        save_config(cfg)

    def _device_index(self):
        sd = _load_sounddevice()
        for h in sd.query_hostapis():
            if h["name"] == self.api:
                outs = [d for d in h["devices"] if sd.query_devices(d)["max_output_channels"] > 0]
                for d in outs:
                    if sd.query_devices(d)["name"] == self.device:
                        return d
                if h["default_output_device"] >= 0:
                    return h["default_output_device"]
                if outs:
                    return outs[0]
        raise RuntimeError(f"No se encuentra el dispositivo de audio «{self.device}» ({self.api}).")

    # ------------------------------------------------------------ flujo
    def _callback(self, outdata, frames, time_info, status):
        n = frames * 4
        st = self._st
        if st is None:
            outdata[:] = b"\x00" * n
            return
        buf, pos = st
        chunk = buf[pos:pos + n]
        st[1] = pos + len(chunk)
        if len(chunk) < n:
            chunk = bytes(chunk) + b"\x00" * (n - len(chunk))
            if self._st is st:
                self._st = None
        outdata[:] = chunk

    def _open(self, rate):
        sd = _load_sounddevice()
        dev = self._device_index()
        extra = None
        if "WASAPI" in self.api and hasattr(sd, "WasapiSettings"):
            try:
                extra = sd.WasapiSettings(auto_convert=True)   # admite la frecuencia del sample
            except TypeError:
                extra = None
        s = sd.RawOutputStream(samplerate=rate, blocksize=self.block, device=dev, channels=2, dtype="int16",
                               latency="low", callback=self._callback, extra_settings=extra)
        s.start()
        self.stream, self.rate = s, rate

    def close(self):
        self._st = None
        s, self.stream = self.stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                pass

    def latency_s(self):
        try:
            return float(self.stream.latency) if self.stream else 0.0
        except Exception:
            return 0.0

    def stop(self):
        self._st = None

    @staticmethod
    def _stereo16(data):
        """(bytes estereo int16, frecuencia) a partir de un WAV."""
        info = wav_info(data)
        if not info.get("ok"):
            raise InvalidAudioData("WAV no valido")
        rate, ch = info["rate"], info["channels"]
        if info.get("bits") == 16 and info.get("tag") in (1, 0xFFFE) and ch in (1, 2):
            raw = data[info["data_off"]:info["data_off"] + info["frames"] * info["align"]]
            a = _array.array("h")
            a.frombytes(raw[:len(raw) // 2 * 2])
        else:
            chans = _wav_to_channels(data, info)[:2]
            w = _channels_to_wav(chans, rate, 16, 1)
            wi = wav_info(w)
            a = _array.array("h")
            a.frombytes(w[wi["data_off"]:wi["data_off"] + wi["frames"] * wi["align"]])
            ch = len(chans)
        if sys.byteorder == "big":
            a.byteswap()
        if ch == 1:
            st = _array.array("h", bytes(len(a) * 4))
            st[0::2] = a
            st[1::2] = a
            a = st
        if sys.byteorder == "big":
            a.byteswap()
        return a.tobytes(), rate

    @staticmethod
    def _resample_stereo(pcm, src, dst):
        a = _array.array("h")
        a.frombytes(pcm)
        L = _array.array("f", [v / 32768 for v in a[0::2]])
        R = _array.array("f", [v / 32768 for v in a[1::2]])
        r = dst / src
        w = _channels_to_wav([fx_resample(L, 1 / r), fx_resample(R, 1 / r)], dst, 16, 1)
        wi = wav_info(w)
        return w[wi["data_off"]:wi["data_off"] + wi["frames"] * wi["align"]]

    def play(self, data):
        """Reproduce un WAV. Devuelve el retardo de salida en segundos (para la linea de reproduccion)."""
        pcm, rate = self._stereo16(data)
        if self.stream is None or self.rate != rate:
            self.close()
            try:
                self._open(rate)
            except Exception as ex:
                # el dispositivo no admite esa frecuencia: se abre a la suya y se convierte el sonido
                self.last_error = str(ex)
                if self.stream is None:
                    sd = _load_sounddevice()
                    dev_rate = int(sd.query_devices(self._device_index())["default_samplerate"])
                    self._open(dev_rate)
        if self.rate != rate:
            pcm = self._resample_stereo(pcm, rate, self.rate)
        self._st = [memoryview(pcm), 0]
        return self.latency_s()

    def test_tone(self):
        rate = 44100
        n = int(rate * 0.35)
        tone = _array.array("f", [0.3 * math.sin(2 * math.pi * 880 * i / rate) * min(1, (n - i) / 2000, i / 200)
                                  for i in range(n)])
        return self.play(_channels_to_wav([tone], rate, 16, 1))


class AudioSettings(tk.Toplevel):
    """Elegir por donde suena el PC: sistema de audio (ASIO, WASAPI...), dispositivo y bufer."""

    def __init__(self, app):
        super().__init__(app)
        apply_app_icon(self)
        self.app = app
        self.eng = app.audio
        self.title(tr("Configuración de audio"))
        self.configure(bg="#181c24")
        self.resizable(False, False)
        self.transient(app)
        frm = tk.Frame(self, bg="#181c24")
        frm.pack(padx=18, pady=14)
        tk.Label(frm, text="🔊 Salida de audio del PC", fg="#58a6ff", bg="#181c24",
                 font=("Segoe UI", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        if not self.eng.available():
            tk.Label(frm, text="Para elegir la tarjeta de sonido y usar ASIO hace falta el módulo «sounddevice».\n"
                               "Ahora se usa el reproductor sencillo de Windows (más latencia).",
                     fg="#d29922", bg="#181c24", justify=tk.LEFT).grid(row=1, column=0, columnspan=2, sticky="w", pady=8)
            self.btn_inst = tk.Button(frm, text="⬇ Instalar soporte de audio", command=self._install,
                                      bg="#1f6feb", fg="white", relief=tk.FLAT, padx=10)
            self.btn_inst.grid(row=2, column=0, sticky="w")
            self.lbl = tk.Label(frm, text="", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9), wraplength=440,
                                justify=tk.LEFT)
            self.lbl.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))
            tk.Button(self, text="Cerrar", command=self.destroy, bg="#2b3242", fg="white", relief=tk.FLAT,
                      padx=10).pack(side=tk.RIGHT, padx=10, pady=8)
            return
        apis = [AUDIO_WINDOWS] + self.eng.host_apis()
        tk.Label(frm, text="Sistema (driver):", fg="#e6edf3", bg="#181c24").grid(row=1, column=0, sticky="w", pady=6)
        self.cmb_api = ttk.Combobox(frm, state="readonly", width=38, values=[tr(a) for a in apis])
        self._apis = apis
        self.cmb_api.current(apis.index(self.eng.api) if self.eng.api in apis else 0)
        self.cmb_api.grid(row=1, column=1, padx=8, sticky="w")
        self.cmb_api.bind("<<ComboboxSelected>>", lambda e: self._fill_devices())
        tk.Label(frm, text="Dispositivo:", fg="#e6edf3", bg="#181c24").grid(row=2, column=0, sticky="w", pady=6)
        self.cmb_dev = ttk.Combobox(frm, state="readonly", width=38)
        self.cmb_dev.grid(row=2, column=1, padx=8, sticky="w")
        tk.Label(frm, text="Búfer (muestras):", fg="#e6edf3", bg="#181c24").grid(row=3, column=0, sticky="w", pady=6)
        self.cmb_blk = ttk.Combobox(frm, state="readonly", width=8, values=[str(b) for b in AUDIO_BLOCKS])
        self.cmb_blk.set(str(self.eng.block))
        self.cmb_blk.grid(row=3, column=1, padx=8, sticky="w")
        tk.Label(frm, text="ASIO da la menor latencia (elige el driver de tu tarjeta, p. ej. «Focusrite USB ASIO»).\n"
                           "Con ASIO otros programas no pueden usar la tarjeta a la vez: si la usa Reason o un DAW, "
                           "elige WASAPI.\nBúfer más pequeño = menos retardo; si se oyen chasquidos, súbelo.",
                 fg="#8b949e", bg="#181c24", font=("Segoe UI", 8), justify=tk.LEFT).grid(row=4, column=0,
                                                                                       columnspan=2, sticky="w")
        self.lbl = tk.Label(frm, text="", fg="#3fb950", bg="#181c24", font=("Segoe UI", 9), wraplength=460,
                            justify=tk.LEFT)
        self.lbl.grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self._fill_devices()
        bot = tk.Frame(self, bg="#11151c")
        bot.pack(fill=tk.X)
        tk.Button(bot, text="▶ Probar", command=self.test, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=10).pack(side=tk.LEFT, padx=10, pady=8)
        tk.Button(bot, text="Cerrar", command=self.destroy, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=10).pack(side=tk.RIGHT, padx=10, pady=8)
        tk.Button(bot, text="Aplicar", command=self.apply, bg="#2ea043", fg="white", relief=tk.FLAT,
                  padx=12, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT)

    def _api(self):
        i = self.cmb_api.current()
        return self._apis[i] if i >= 0 else AUDIO_WINDOWS

    def _fill_devices(self):
        api = self._api()
        if api == AUDIO_WINDOWS:
            self.cmb_dev.config(values=[tr("(dispositivo predeterminado)")], state=tk.DISABLED)
            self.cmb_dev.current(0)
            self.cmb_blk.config(state=tk.DISABLED)
            return
        devs = self.eng.devices(api)
        self.cmb_dev.config(values=devs, state="readonly")
        self.cmb_blk.config(state="readonly")
        if self.eng.device in devs and api == self.eng.api:
            self.cmb_dev.set(self.eng.device)
        elif devs:
            self.cmb_dev.current(0)

    def apply(self):
        api = self._api()
        dev = self.cmb_dev.get() if api != AUDIO_WINDOWS else ""
        self.app.stop_audio()
        self.eng.configure(api, dev, int(self.cmb_blk.get() or 256))
        self.app._update_audio_button()
        self.lbl.config(text=tr("Guardado.") if api == AUDIO_WINDOWS else tr("Guardado. Pulsa «Probar» para oírlo."),
                        fg="#3fb950")

    def test(self):
        self.apply()
        if not self.eng.active():
            self.app._play_preview_bytes("Prueba", _channels_to_wav(
                [_array.array("f", [0.3 * math.sin(2 * math.pi * 880 * i / 44100) for i in range(15000)])],
                44100, 16, 1), src="", loop=False)
            return
        try:
            lat = self.eng.test_tone()
            self.lbl.config(text=f"✓ {self.eng.api} · {self.eng.rate} Hz · "
                                 f"{tr('retardo de salida')} {lat * 1000:.1f} ms", fg="#3fb950")
        except Exception as ex:
            self.lbl.config(text=f"✗ {ex}", fg="#f85149")

    def _install(self):
        self.btn_inst.config(state=tk.DISABLED)
        self.lbl.config(text=tr("Instalando sounddevice… (necesita Internet, tarda unos segundos)"), fg="#8b949e")
        py = sys.executable
        if py.lower().endswith("pythonw.exe"):
            py = py[:-len("pythonw.exe")] + "python.exe"

        def work():
            flags = 0x08000000 if sys.platform == "win32" else 0   # sin ventana negra
            r = subprocess.run([py, "-m", "pip", "install", "--disable-pip-version-check", "sounddevice"],
                               capture_output=True, text=True, creationflags=flags)
            return r.returncode, (r.stdout + r.stderr)[-400:]

        def done(res):
            code, out = res
            if code == 0:
                self.lbl.config(text=tr("Instalado. Cierra y vuelve a abrir S5000 Manager para elegir la tarjeta."),
                                fg="#3fb950")
            else:
                self.lbl.config(text=f"✗ {out}", fg="#f85149")
                self.btn_inst.config(state=tk.NORMAL)

        def run():
            try:
                res = work()
            except Exception as ex:
                res = (1, str(ex))
            self.after(0, lambda: done(res) if self.winfo_exists() else None)
        threading.Thread(target=run, daemon=True).start()


class NotePlayer:
    """Toca un WAV transportado a una nota (como el sampler), con cache para responder rapido."""

    def __init__(self, app):
        self.app = app
        self.cache = {}
        self.current = None

    def wav_at(self, key, data_or_chans, rate, root, note, vel=127, loop=None, max_s=None):
        ck = (key, note, vel // 16)
        if ck in self.cache:
            return self.cache[ck]
        if isinstance(data_or_chans, (bytes, bytearray)):
            info = wav_info(data_or_chans)
            if not info.get("ok"):
                return None
            chans = _wav_to_channels(data_or_chans, info)
            rate = info["rate"]
            if loop is None and info.get("loops"):
                ls, le = info["loops"][0]
                loop = (ls, le + 1)
        else:
            chans = data_or_chans
        semis = max(-36, min(36, note - (root if root is not None else 60)))
        ratio = 2 ** (semis / 12)
        g = 0.25 + 0.75 * (vel / 127)
        if max_s is None:   # a su tono suena entero; transportado se limita para responder rapido
            max_s = ZoneRenderer.MAX_S_FIXED if ratio == 1 else ZoneRenderer.MAX_S_SHIFT
        lim = int(rate * max_s * ratio)
        if ratio == 1 and g == 1:
            out = [c[:lim] for c in chans]
        else:
            out = [_array.array("f", [v * g for v in fx_resample(c[:lim], ratio)]) for c in chans]
        lp = (int(loop[0] / ratio), int(loop[1] / ratio)) if loop and loop[1] / ratio <= len(out[0]) else None
        wav = _channels_to_wav(out, rate, 16, 1, root=60, loop=lp)
        if len(self.cache) > 48:
            self.cache.pop(next(iter(self.cache)))
        self.cache[ck] = wav
        return wav

    def play(self, label, wav, note, head=None):
        """head=(canvas, frame_a_x, inicio_en_origen, root): dibuja la linea que recorre la onda,
        avanzando a la velocidad de la nota tocada (mas rapida en notas agudas, como en el sampler)."""
        if getattr(self.app, "_from_midi", False) and not getattr(self.app, "midi_pc_sound", True):
            return   # el teclado ya hace sonar el sampler: en el PC solo se ilumina la tecla
        if wav:
            before = getattr(self.app, "_play_id", 0)
            self.app._play_preview_bytes(f"{label} ♪{note_name(note)}", wav, src="")
            self.current = note
            if head and getattr(self.app, "_play_id", 0) != before:
                cv, fx, off, root = head
                try:
                    wi = wav_info(wav)
                    ratio = 2 ** (max(-36, min(36, note - (root if root is not None else 60))) / 12)
                    run_playhead(self.app, cv, wi["rate"], 0, wi["frames"], lambda f: fx(off + f * ratio),
                                 loop=getattr(self.app, "_play_loop_info", None))
                except Exception:
                    pass

    def off(self, note):
        if self.current == note:   # al soltar la tecla deja de sonar, como en el sampler
            self.app.stop_audio()
            self.current = None


def program_zone_for(kgs, note, vel):
    """Zona que suena en un programa para una nota y velocidad: (keygroup, zona) o (None, None)."""
    for k in kgs:
        if k["lo"] <= note <= k["hi"] and k["zones"]:
            z = next((z for z in k["zones"] if z["vlo"] <= vel <= z["vhi"]), None)
            if z:
                return k, z
    return None, None


class ZoneRenderer:
    """Mezcla las zonas que suenan en una nota (p. ej. un par -L/-R, o varias partes de un multi) en un WAV."""

    def __init__(self):
        self.chans = {}
        self.raw = {}
        self.cache = {}

    def _load(self, path):
        if path not in self.chans:
            with open(path, "rb") as f:
                data = f.read()
            info = wav_info(data)
            if not info.get("ok"):
                raise ValueError("WAV no valido")
            loop = None
            if info.get("loops"):
                ls, le = info["loops"][0]
                loop = (ls, le + 1)
            pcm16 = None   # PCM de 16 bits tal cual: permite tocarlo a su tono sin recalcular nada
            if info.get("bits") == 16 and info.get("tag") in (1, 0xFFFE) and info.get("channels") in (1, 2):
                pcm16 = (data[info["data_off"]:info["data_off"] + info["frames"] * info["align"]], info["channels"])
            self.chans[path] = (_wav_to_channels(data, info), info["rate"], loop)
            self.raw[path] = pcm16
            if len(self.chans) > 24:
                old = next(iter(self.chans))
                self.chans.pop(old)
                self.raw.pop(old, None)
        return self.chans[path]

    def _fast(self, item, note, g_vel):
        """Una sola zona a su tono original: se copia el audio del WAV aplicando solo el volumen
        (frases o loops de minutos suenan al instante, sin recalcular el sonido)."""
        path, root, semis, cents, pan, gain = item
        if note - root + semis + cents / 100 != 0:
            return None
        _chans, rate, loop = self._load(path)
        raw = self.raw.get(path)
        if not raw:
            return None
        pcm, ch = raw
        if ch == 1 and pan != 0:
            return None
        g = g_vel * gain
        a = _array.array("h")
        a.frombytes(pcm[:len(pcm) // 2 * 2])
        if sys.byteorder == "big":
            a.byteswap()
        if abs(g - 1) > 1e-6:
            a = _array.array("h", [32767 if v > 32767 else -32768 if v < -32768 else v
                                   for v in (int(x * g) for x in a)] if g > 1 else [int(x * g) for x in a])
        if sys.byteorder == "big":
            a.byteswap()
        out = a.tobytes()
        align = ch * 2
        fmt = struct.pack("<HHIIHH", 1, ch, rate, rate * align, align, 16)
        body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(out)) + out
        if len(out) & 1:
            body += b"\x00"
        smpl = struct.pack("<IIIIIIIII", 0, 0, int(1e9 / rate), 60, 0, 0, 0, 1 if loop else 0, 0)
        if loop:
            smpl += struct.pack("<IIIIII", 0, 0, int(loop[0]), max(int(loop[0]), int(loop[1]) - 1), 0, 0)
        body += b"smpl" + struct.pack("<I", len(smpl)) + smpl
        return b"RIFF" + struct.pack("<I", len(body)) + body

    MAX_S_FIXED = 600.0   # a su tono original no hay que recalcular: suena entero (frases, loops largos)
    MAX_S_SHIFT = 15.0    # transportado hay que recalcularlo: se limita para que la tecla responda rapido

    def render(self, items, note, vel, max_s=None):
        """items: [(ruta, nota_raiz, semitonos, cents, pan, ganancia)]"""
        ck = (tuple(items), note, vel // 16)
        if ck in self.cache:
            return self.cache[ck]
        L, R = [], []
        rate, loops = None, set()
        g_vel = 0.25 + 0.75 * (vel / 127)
        if len(items) == 1 and max_s is None:
            wav = self._fast(items[0], note, g_vel)
            if wav:
                if len(self.cache) > 48:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[ck] = wav
                return wav
        for path, root, semis, cents, pan, gain in items:
            chans, r, loop = self._load(path)
            rate = rate or r
            shift = max(-36, min(36, note - root + semis + cents / 100))
            ratio = 2 ** (shift / 12) * (r / rate)
            secs = max_s if max_s is not None else (self.MAX_S_FIXED if ratio == 1 else self.MAX_S_SHIFT)
            lim = int(r * secs * ratio)
            outs = [fx_resample(c[:lim], ratio) if ratio != 1 else c[:lim] for c in chans]
            loops.add((int(loop[0] / ratio), int(loop[1] / ratio)) if loop else None)
            g = g_vel * gain
            if len(outs) == 1:
                gl, gr = g * min(1.0, (50 - pan) / 50), g * min(1.0, (50 + pan) / 50)
                srcl = srcr = outs[0]
            else:
                gl = gr = g
                srcl, srcr = outs[0], outs[1]
            for dst, src, gg in ((L, srcl, gl), (R, srcr, gr)):
                if not dst:
                    dst.extend([v * gg for v in src])
                    continue
                if len(dst) < len(src):
                    dst.extend([0.0] * (len(src) - len(dst)))
                dst[:len(src)] = [a + b * gg for a, b in zip(dst, src)]
        if not L:
            return None
        peak = max(max(L), -min(L), max(R), -min(R), 1e-9)
        if peak > 0.99:
            k = 0.99 / peak
            L = [v * k for v in L]
            R = [v * k for v in R]
        lp = next(iter(loops)) if len(loops) == 1 else None
        if lp and lp[1] > len(L):
            lp = None
        wav = _channels_to_wav([_array.array("f", L), _array.array("f", R)], rate or 44100, 16, 1, root=60, loop=lp)
        if len(self.cache) > 48:
            self.cache.pop(next(iter(self.cache)))
        self.cache[ck] = wav
        return wav


def midi_attach(win, callback):
    """Hace que una ventana reciba el teclado MIDI cuando es la ventana activa."""
    app = win.app
    entry = (win, callback)
    app.midi_listeners.append(entry)
    app._midi_focus = win

    def focus(_e=None):
        app._midi_focus = win
    win.bind("<FocusIn>", focus, add="+")

    def gone(e):
        if e.widget is win and entry in app.midi_listeners:
            app.midi_listeners.remove(entry)
            if getattr(app, "_midi_focus", None) is win:
                app._midi_focus = None
    win.bind("<Destroy>", gone, add="+")


# =====================================================================
#  GUIA PARA PRINCIPIANTES: PROGRAMAS Y MULTIS DEL AKAI
#  (el mismo texto se muestra en las ventanas y en el apendice del manual)
#  Formato: ("h", titulo) · ("p", parrafo) · ("li", punto) · ("tip", consejo)
# =====================================================================
GUIDE_TEXT = {
    "es": {
        "concepts": [
            ("h", "1. Las piezas del puzle"),
            ("p", "El S5000 organiza el sonido en cuatro niveles, de lo más pequeño a lo más grande:"),
            ("li", "SAMPLE: una grabación (un WAV). Por ejemplo, una nota de piano o un golpe de caja. Además del audio, "
                   "guarda su NOTA RAÍZ (la nota en la que suena tal cual) y, si quiere, un LOOP."),
            ("li", "KEYGROUP: una zona del teclado (de una nota baja a una nota alta). Dentro tiene hasta 4 ZONAS, "
                   "y cada zona dice qué sample suena y con qué velocidades."),
            ("li", "PROGRAMA (.AKP): el instrumento completo, es decir, la lista de keygroups. Es lo que tocas "
                   "desde un teclado MIDI. Un programa no contiene el audio: solo nombra los samples que usa."),
            ("li", "MULTI (.AKM): varios programas a la vez (hasta 32 «partes»), cada uno en su canal MIDI o en "
                   "una parte del teclado. Sirve para capas (pad + cuerdas), splits (bajo a la izquierda, piano a la "
                   "derecha) o para que un secuenciador toque varios instrumentos a la vez."),
            ("tip", "Piensa en ello como en cajas: los samples van dentro de los keygroups, los keygroups dentro de un "
                    "programa y los programas dentro de un multi."),
            ("h", "2. Conceptos que conviene entender"),
            ("li", "NOTA RAÍZ: si un sample de piano se grabó en C3, su nota raíz es C3. Al tocar D3 el sampler lo "
                   "sube 2 semitonos. Si la nota raíz está mal, el instrumento sonará desafinado en todas las teclas. "
                   "En este programa las notas se nombran como en el Akai: la nota MIDI 60 es C3."),
            ("li", "TRANSPOSICIÓN: cuanto más lejos de su nota raíz suena un sample, menos natural es (se acelera o se "
                   "ralentiza). Por eso los buenos instrumentos usan un sample cada pocas notas."),
            ("li", "SEGUIR EL TECLADO (columna «Tecl.»): marcado, el tono cambia con la tecla (piano, bajo, pads). Sin "
                   "marcar, la zona suena SIEMPRE a su tono original en cualquier tecla: es lo normal en loops, frases y "
                   "golpes de batería repartidos uno por tecla. En la tabla, ⊙ indica una zona de tono fijo."),
            ("li", "VELOCIDAD: la fuerza con la que pulsas la tecla (0–127). Con las zonas puedes usar un sample suave "
                   "para golpes flojos (vel. 0–63) y otro fuerte para golpes fuertes (vel. 64–127)."),
            ("li", "LOOP: un trozo del sample que se repite mientras mantienes la tecla, para que un sonido corto "
                   "(cuerdas, pad, órgano) dure lo que quieras. Para la batería no se usa."),
            ("li", "PANORAMA (PAN): −50 = todo a la izquierda, 0 = centro, +50 = todo a la derecha. Los samples estéreo "
                   "antiguos de S1000/S3000 son dos samples mono (-L y -R) que se colocan en dos zonas con pan −50 y +50."),
            ("li", "CANAL MIDI: cada parte de un multi escucha un canal. El S5000 tiene 32: A1–A16 y B1–B16. Si dos partes "
                   "usan el mismo canal, suenan juntas (capa)."),
        ],
        "program": [
            ("h", "Cómo crear un PROGRAMA paso a paso"),
            ("li", "1) Prepara los WAV. Ábrelos en el Editor de audio (✎ Editar): recorta el silencio del principio, "
                   "pon la nota raíz correcta abajo a la derecha y, si es un sonido sostenido, marca el loop "
                   "(selecciona una zona estable → Selección → Loop → Ajustar a cruces por cero). Guarda."),
            ("li", "2) En el panel del PC selecciona los WAV (Ctrl o Mayús para varios) y pulsa 🎹 Programa."),
            ("li", "3) Escribe el nombre del programa arriba (máximo 20 caracteres; es el nombre que verás en el S5000)."),
            ("li", "4) Usa ⚡ Mapeo automático según lo que estés haciendo (ver «Recetas» abajo). Después ajusta a mano."),
            ("li", "5) Revisa en el teclado de colores que cada nota tenga su keygroup. Haz clic en las teclas para "
                   "escuchar cómo suena cada nota."),
            ("li", "6) 💾 Guardar AKP, o Guardar y enviar a RAM / a disco. Los WAV viajan con el programa."),
            ("h", "Qué hace cada parte de la ventana de programas"),
            ("li", "Lista SAMPLES (izquierda): los WAV de la carpeta. ● = ya se usa en el programa. Raíz = su nota raíz. "
                   "▶ escucha el sample. + Añadir WAV… trae WAV de otra carpeta. + Keygroup crea un keygroup con los "
                   "samples seleccionados (si eliges dos, quedan como dos zonas del mismo keygroup)."),
            ("li", "Unir pares estéreo -L / -R: junta automáticamente «NOMBRE-L» y «NOMBRE-R» en el mismo keygroup, "
                   "con pan −50 y +50."),
            ("li", "Tabla KEYGROUPS (centro): un keygroup por fila, con su rango de notas y sus zonas. Haz clic en una "
                   "fila para editarla."),
            ("li", "Editor KEYGROUP (derecha): Nota baja / Nota alta = qué teclas cubre. En cada una de las 4 zonas: "
                   "Sample, Vel.↓ / Vel.↑ (rango de velocidad en el que suena), Semit. y Cents (afinación; 100 cents = "
                   "1 semitono), Pan y Tecl. (seguir el teclado). Deja el sample vacío para no usar esa zona."),
            ("li", "+ Nuevo, ⧉ Duplicar (crea uno igual justo encima, ideal para ir subiendo por el teclado) y 🗑 Eliminar."),
            ("li", "Teclado de colores (arriba): cada franja de color es un keygroup; la franja con borde blanco es la "
                   "seleccionada."),
            ("h", "Recetas de programas"),
            ("li", "KIT DE BATERÍA: selecciona los golpes (bombo, caja, charles…) → ⚡ Mapeo automático → Kit de batería. "
                   "Cada golpe queda en una tecla a partir de C1. Ordénalos con nombres tipo «01 KICK», «02 SNARE» para "
                   "controlar el orden. Los golpes quedan con «Tecl.» sin marcar, para que suenen a su tono en cada "
                   "tecla. Los samples de batería no llevan loop."),
            ("li", "INSTRUMENTO CROMÁTICO (piano, bajo, cuerdas): un sample cada pocas notas, cada uno con su nota raíz "
                   "correcta (o con la nota en el nombre, como «PIANO C3») → Mapeo automático → Cromático. Cada sample "
                   "cubre las teclas más cercanas a su nota raíz."),
            ("li", "UN SOLO SAMPLE EN TODO EL TECLADO (un pad, un synth): + Keygroup con ese sample y pon Nota baja C-2 "
                   "y Nota alta G8. Sonará afinado en todas las teclas gracias a su nota raíz."),
            ("li", "CAPAS DE VELOCIDAD: selecciona de 2 a 4 versiones del mismo sonido (de suave a fuerte) → Mapeo "
                   "automático → Capas de velocidad. Revisa los rangos Vel.↓ / Vel.↑ en el editor."),
            ("li", "DOS SONIDOS A LA VEZ EN LA MISMA TECLA: pon dos samples en dos zonas del mismo keygroup, ambos con "
                   "velocidad 0–127."),
            ("tip", "Si una tecla no suena, comprueba en el teclado de colores que haya un keygroup en esa nota. Si suena "
                    "desafinado, revisa la nota raíz del WAV en el Editor."),
            ("tip", "El programa solo guarda nombres de samples: el WAV debe tener el mismo nombre (máx. 20 caracteres). "
                    "Al guardar, este programa copia junto al AKP los WAV de otras carpetas o con nombres no válidos."),
        ],
        "multi": [
            ("h", "Cómo crear un MULTI paso a paso"),
            ("li", "1) Primero crea (o ten) los programas .AKP que vas a usar, en la MISMA carpeta, con sus WAV."),
            ("li", "2) En el panel del PC selecciona los .AKP y pulsa 🎛 Multi. Cada programa será una parte."),
            ("li", "3) Escribe el nombre del multi (máximo 20 caracteres)."),
            ("li", "4) Elige cómo se van a tocar con ⚡ Reparto rápido (ver «Recetas») y ajusta cada parte."),
            ("li", "5) Guardar y enviar a disco: sube samples, programas y multi juntos a la carpeta abierta del disco "
                   "del Akai. En el S5000, carga el multi y cargará también sus programas."),
            ("h", "Qué hace cada parte de la ventana de multis"),
            ("li", "Lista PROGRAMAS (izquierda): los .AKP de la carpeta. + Parte añade los seleccionados como partes. "
                   "🎹 Abrir abre ese programa en el creador de programas."),
            ("li", "Tabla PARTES (centro): parte, programa, canal MIDI, zona del teclado y nivel. Un multi admite hasta "
                   "32 partes."),
            ("li", "Editor PARTE (derecha): Programa = qué instrumento toca; Canal MIDI = qué canal escucha (A1–A16, "
                   "B1–B16); Nota baja / Nota alta = parte del teclado en la que suena; Nivel = volumen (0–100). "
                   "🗑 Quitar parte la elimina."),
            ("h", "Recetas de multis"),
            ("li", "CAPA (dos sonidos a la vez, p. ej. pad + cuerdas): ⚡ Reparto rápido → Capas. Todas las partes en A1 "
                   "y en todo el teclado. Baja el nivel de la que quieras más suave."),
            ("li", "SPLIT (bajo a la izquierda, piano a la derecha): ⚡ Reparto rápido → Split. Después ajusta en el editor "
                   "la nota donde cambia (p. ej. bajo hasta B2 y piano desde C3)."),
            ("li", "VARIOS INSTRUMENTOS PARA UN SECUENCIADOR (batería, bajo, teclado…): ⚡ Reparto rápido → Canales. "
                   "Cada parte en su canal (A1, A2, A3…). En el secuenciador, envía cada pista a su canal."),
            ("tip", "Si una parte no suena, comprueba que su programa está en la carpeta (la barra inferior avisa de los "
                    "que faltan) y que tu teclado o secuenciador envía por ese canal MIDI."),
            ("tip", "Los multis se guardan en el disco del Akai (no se pueden enviar a la RAM por USB). Los efectos del "
                    "multi se guardan con los valores por defecto del S5000; puedes cambiarlos luego en el propio sampler."),
        ],
    },
    "en": {
        "concepts": [
            ("h", "1. The pieces of the puzzle"),
            ("p", "The S5000 organises sound in four levels, from smallest to largest:"),
            ("li", "SAMPLE: a recording (a WAV). For example, one piano note or a snare hit. Besides the audio, it stores "
                   "its ROOT NOTE (the note at which it plays unchanged) and, optionally, a LOOP."),
            ("li", "KEYGROUP: a range of the keyboard (from a low note to a high note). It holds up to 4 ZONES, and each "
                   "zone says which sample plays and at which velocities."),
            ("li", "PROGRAM (.AKP): the whole instrument, i.e. the list of keygroups. It is what you play from a MIDI "
                   "keyboard. A program does not contain audio: it only names the samples it uses."),
            ("li", "MULTI (.AKM): several programs at once (up to 32 \"parts\"), each on its own MIDI channel or part of "
                   "the keyboard. Used for layers (pad + strings), splits (bass on the left, piano on the right) or so a "
                   "sequencer can play several instruments at the same time."),
            ("tip", "Think of boxes: samples go inside keygroups, keygroups inside a program, and programs inside a multi."),
            ("h", "2. Concepts worth understanding"),
            ("li", "ROOT NOTE: if a piano sample was recorded at C3, its root note is C3. Playing D3 raises it 2 semitones. "
                   "If the root note is wrong, the instrument will be out of tune on every key. This program names notes "
                   "like the Akai: MIDI note 60 is C3."),
            ("li", "TRANSPOSITION: the further from its root note a sample plays, the less natural it sounds (it speeds up "
                   "or slows down). That is why good instruments use a sample every few notes."),
            ("li", "KEYBOARD TRACKING (\"Track\" column): ticked, the pitch follows the key (piano, bass, pads). Unticked, "
                   "the zone ALWAYS plays at its original pitch on any key: the usual setting for loops, phrases and drum "
                   "hits laid out one per key. In the table, ⊙ marks a fixed-pitch zone."),
            ("li", "VELOCITY: how hard you press the key (0–127). With zones you can use a soft sample for gentle hits "
                   "(vel. 0–63) and a hard one for strong hits (vel. 64–127)."),
            ("li", "LOOP: a part of the sample that repeats while you hold the key, so a short sound (strings, pad, organ) "
                   "lasts as long as you want. Not used for drums."),
            ("li", "PAN: −50 = fully left, 0 = centre, +50 = fully right. Old S1000/S3000 stereo samples are two mono "
                   "samples (-L and -R) placed in two zones panned −50 and +50."),
            ("li", "MIDI CHANNEL: each part of a multi listens to one channel. The S5000 has 32: A1–A16 and B1–B16. If two "
                   "parts use the same channel, they play together (a layer)."),
        ],
        "program": [
            ("h", "Creating a PROGRAM step by step"),
            ("li", "1) Prepare the WAVs. Open them in the Audio editor (✎ Edit): trim the silence at the start, set the "
                   "correct root note at the bottom right and, for a sustained sound, mark the loop (select a steady "
                   "region → Selection → Loop → Snap loop to zero crossings). Save."),
            ("li", "2) In the PC panel select the WAVs (Ctrl or Shift for several) and press 🎹 Program."),
            ("li", "3) Type the program name at the top (20 characters max; it is the name you will see on the S5000)."),
            ("li", "4) Use ⚡ Auto-map for what you are building (see \"Recipes\" below). Then fine-tune by hand."),
            ("li", "5) Check on the coloured keyboard that every note has its keygroup. Click keys to hear each note."),
            ("li", "6) 💾 Save AKP, or Save and send to RAM / to disk. The WAVs travel with the program."),
            ("h", "What each part of the program window does"),
            ("li", "SAMPLES list (left): the WAVs in the folder. ● = already used in the program. Root = its root note. "
                   "▶ plays the sample. + Add WAV… brings WAVs from another folder. + Keygroup creates a keygroup with the "
                   "selected samples (two samples become two zones of the same keygroup)."),
            ("li", "Join -L / -R stereo pairs: automatically puts \"NAME-L\" and \"NAME-R\" in the same keygroup, panned "
                   "−50 and +50."),
            ("li", "KEYGROUPS table (centre): one keygroup per row, with its note range and zones. Click a row to edit it."),
            ("li", "KEYGROUP editor (right): Low note / High note = which keys it covers. In each of the 4 zones: Sample, "
                   "Vel.↓ / Vel.↑ (velocity range where it plays), Semit. and Cents (tuning; 100 cents = 1 semitone) and "
                   "Pan and Track (keyboard tracking). Leave the sample empty to not use that zone."),
            ("li", "+ New, ⧉ Duplicate (creates an identical one just above, handy for working up the keyboard) and 🗑 Delete."),
            ("li", "Coloured keyboard (top): each coloured band is a keygroup; the one with a white border is selected."),
            ("h", "Program recipes"),
            ("li", "DRUM KIT: select the hits (kick, snare, hi-hat…) → ⚡ Auto-map → Drum kit. Each hit lands on one key "
                   "from C1 upwards. Name them like \"01 KICK\", \"02 SNARE\" to control the order. The hits get \"Track\" "
                   "unticked so each plays at its own pitch. Drum samples have no loop."),
            ("li", "CHROMATIC INSTRUMENT (piano, bass, strings): one sample every few notes, each with its correct root note "
                   "(or the note in its name, like \"PIANO C3\") → Auto-map → Chromatic. Each sample covers the keys "
                   "closest to its root note."),
            ("li", "ONE SAMPLE ACROSS THE WHOLE KEYBOARD (a pad, a synth): + Keygroup with that sample and set Low note C-2 "
                   "and High note G8. It plays in tune on every key thanks to its root note."),
            ("li", "VELOCITY LAYERS: select 2 to 4 versions of the same sound (soft to hard) → Auto-map → Velocity layers. "
                   "Check the Vel.↓ / Vel.↑ ranges in the editor."),
            ("li", "TWO SOUNDS ON THE SAME KEY: put two samples in two zones of the same keygroup, both with velocity 0–127."),
            ("tip", "If a key is silent, check on the coloured keyboard that there is a keygroup on that note. If it sounds "
                    "out of tune, check the WAV's root note in the Editor."),
            ("tip", "A program only stores sample names: the WAV must have the same name (20 characters max). When saving, "
                    "this program copies WAVs from other folders, or with invalid names, next to the AKP."),
        ],
        "multi": [
            ("h", "Creating a MULTI step by step"),
            ("li", "1) First create (or have) the .AKP programs you will use, in the SAME folder, with their WAVs."),
            ("li", "2) In the PC panel select the .AKP files and press 🎛 Multi. Each program becomes a part."),
            ("li", "3) Type the multi name (20 characters max)."),
            ("li", "4) Choose how they will be played with ⚡ Quick setup (see \"Recipes\") and adjust each part."),
            ("li", "5) Save and send to disk: uploads samples, programs and the multi together to the open folder of the "
                   "Akai disk. On the S5000, load the multi and it loads its programs too."),
            ("h", "What each part of the multi window does"),
            ("li", "PROGRAMS list (left): the .AKP files in the folder. + Part adds the selected ones as parts. 🎹 Open opens "
                   "that program in the program creator."),
            ("li", "PARTS table (centre): part, program, MIDI channel, keyboard range and level. A multi holds up to 32 parts."),
            ("li", "PART editor (right): Program = which instrument plays; MIDI channel = which channel it listens to "
                   "(A1–A16, B1–B16); Low note / High note = the part of the keyboard where it plays; Level = volume "
                   "(0–100). 🗑 Remove part deletes it."),
            ("h", "Multi recipes"),
            ("li", "LAYER (two sounds at once, e.g. pad + strings): ⚡ Quick setup → Layers. All parts on A1 across the whole "
                   "keyboard. Lower the level of the one you want softer."),
            ("li", "SPLIT (bass on the left, piano on the right): ⚡ Quick setup → Split. Then set the change point in the "
                   "editor (e.g. bass up to B2 and piano from C3)."),
            ("li", "SEVERAL INSTRUMENTS FOR A SEQUENCER (drums, bass, keys…): ⚡ Quick setup → Channels. Each part on its own "
                   "channel (A1, A2, A3…). In the sequencer, send each track to its channel."),
            ("tip", "If a part is silent, check that its program is in the folder (the bottom bar lists missing ones) and that "
                    "your keyboard or sequencer sends on that MIDI channel."),
            ("tip", "Multis are saved to the Akai disk (they cannot be sent to RAM over USB). The multi's effects are saved with "
                    "the S5000 defaults; you can change them later on the sampler itself."),
        ],
    },
    "fr": {
        "concepts": [
            ("h", "1. Les pièces du puzzle"),
            ("p", "Le S5000 organise le son en quatre niveaux, du plus petit au plus grand :"),
            ("li", "SAMPLE : un enregistrement (un WAV). Par exemple, une note de piano ou un coup de caisse claire. En plus "
                   "de l'audio, il garde sa NOTE RACINE (la note à laquelle il sonne sans changement) et, en option, un LOOP."),
            ("li", "KEYGROUP : une plage du clavier (d'une note basse à une note haute). Il contient jusqu'à 4 ZONES, et "
                   "chaque zone indique quel sample sonne et à quelles vélocités."),
            ("li", "PROGRAMME (.AKP) : l'instrument complet, c'est-à-dire la liste des keygroups. C'est ce que vous jouez "
                   "depuis un clavier MIDI. Un programme ne contient pas d'audio : il nomme seulement les samples qu'il utilise."),
            ("li", "MULTI (.AKM) : plusieurs programmes à la fois (jusqu'à 32 « parties »), chacun sur son canal MIDI ou sa "
                   "partie du clavier. Sert aux superpositions (pad + cordes), aux splits (basse à gauche, piano à droite) "
                   "ou à faire jouer plusieurs instruments en même temps par un séquenceur."),
            ("tip", "Pensez à des boîtes : les samples vont dans les keygroups, les keygroups dans un programme et les "
                    "programmes dans un multi."),
            ("h", "2. Notions utiles à comprendre"),
            ("li", "NOTE RACINE : si un sample de piano a été enregistré en C3, sa note racine est C3. Jouer D3 le monte de "
                   "2 demi-tons. Si la note racine est fausse, l'instrument sera faux sur toutes les touches. Ce programme "
                   "nomme les notes comme l'Akai : la note MIDI 60 est C3."),
            ("li", "TRANSPOSITION : plus un sample joue loin de sa note racine, moins il sonne naturel (il accélère ou "
                   "ralentit). C'est pourquoi les bons instruments utilisent un sample toutes les quelques notes."),
            ("li", "SUIVI DU CLAVIER (colonne « Suivi ») : coché, la hauteur suit la touche (piano, basse, pads). Décoché, la "
                   "zone joue TOUJOURS à sa hauteur d'origine sur n'importe quelle touche : le réglage habituel pour les "
                   "boucles, les phrases et les coups de batterie répartis un par touche. Dans le tableau, ⊙ marque une zone "
                   "à hauteur fixe."),
            ("li", "VÉLOCITÉ : la force avec laquelle vous appuyez sur la touche (0–127). Avec les zones, vous pouvez utiliser "
                   "un sample doux pour les frappes légères (vél. 0–63) et un sample fort pour les frappes appuyées (vél. 64–127)."),
            ("li", "LOOP : une partie du sample qui se répète tant que vous tenez la touche, pour qu'un son court (cordes, pad, "
                   "orgue) dure autant que vous voulez. Pas utilisé pour la batterie."),
            ("li", "PAN : −50 = tout à gauche, 0 = centre, +50 = tout à droite. Les samples stéréo des anciens S1000/S3000 "
                   "sont deux samples mono (-L et -R) placés dans deux zones panoramiquées à −50 et +50."),
            ("li", "CANAL MIDI : chaque partie d'un multi écoute un canal. Le S5000 en a 32 : A1–A16 et B1–B16. Si deux "
                   "parties utilisent le même canal, elles jouent ensemble (une superposition)."),
        ],
        "program": [
            ("h", "Créer un PROGRAMME pas à pas"),
            ("li", "1) Préparez les WAV. Ouvrez-les dans l'Éditeur audio (✎ Éditer) : coupez le silence du début, réglez la "
                   "bonne note racine en bas à droite et, pour un son tenu, marquez le loop (sélectionnez une zone stable "
                   "→ Sélection → Loop → Caler le loop sur les passages à zéro). Enregistrez."),
            ("li", "2) Dans le panneau PC, sélectionnez les WAV (Ctrl ou Maj pour plusieurs) et appuyez sur 🎹 Programme."),
            ("li", "3) Tapez le nom du programme en haut (20 caractères max. ; c'est le nom que vous verrez sur le S5000)."),
            ("li", "4) Utilisez ⚡ Mappage auto selon ce que vous construisez (voir « Recettes » plus bas). Ajustez ensuite à la main."),
            ("li", "5) Vérifiez sur le clavier coloré que chaque note a son keygroup. Cliquez les touches pour écouter chaque note."),
            ("li", "6) 💾 Enregistrer l'AKP, ou Enregistrer et envoyer en RAM / sur disque. Les WAV voyagent avec le programme."),
            ("h", "À quoi sert chaque partie de la fenêtre du programme"),
            ("li", "Liste SAMPLES (à gauche) : les WAV du dossier. ● = déjà utilisé dans le programme. Racine = sa note racine. "
                   "▶ joue le sample. + Ajouter des WAV… apporte des WAV d'un autre dossier. + Keygroup crée un keygroup avec "
                   "les samples sélectionnés (deux samples deviennent deux zones du même keygroup)."),
            ("li", "Réunir les paires stéréo -L / -R : place automatiquement « NOM-L » et « NOM-R » dans le même keygroup, "
                   "panoramiqués à −50 et +50."),
            ("li", "Tableau KEYGROUPS (au centre) : un keygroup par ligne, avec sa plage de notes et ses zones. Cliquez une "
                   "ligne pour le modifier."),
            ("li", "Éditeur de KEYGROUP (à droite) : Note basse / Note haute = les touches qu'il couvre. Dans chacune des "
                   "4 zones : Sample, Vél.↓ / Vél.↑ (plage de vélocité où il joue), Demi-t. et Cents (accord ; 100 cents = "
                   "1 demi-ton), Pan et Suivi (suivi du clavier). Laissez le sample vide pour ne pas utiliser cette zone."),
            ("li", "+ Nouveau, ⧉ Dupliquer (en crée un identique juste au-dessus, pratique pour remonter le clavier) et 🗑 Supprimer."),
            ("li", "Clavier coloré (en haut) : chaque bande colorée est un keygroup ; celui au bord blanc est sélectionné."),
            ("h", "Recettes de programmes"),
            ("li", "KIT DE BATTERIE : sélectionnez les coups (grosse caisse, caisse claire, charleston…) → ⚡ Mappage auto → "
                   "Kit de batterie. Chaque coup tombe sur une touche à partir de C1. Nommez-les comme « 01 KICK », "
                   "« 02 SNARE » pour contrôler l'ordre. Les coups ont « Suivi » décoché pour que chacun joue à sa hauteur. "
                   "Les samples de batterie n'ont pas de loop."),
            ("li", "INSTRUMENT CHROMATIQUE (piano, basse, cordes) : un sample toutes les quelques notes, chacun avec sa bonne "
                   "note racine (ou la note dans son nom, comme « PIANO C3 ») → Mappage auto → Chromatique. Chaque sample "
                   "couvre les touches les plus proches de sa note racine."),
            ("li", "UN SEUL SAMPLE SUR TOUT LE CLAVIER (un pad, un synthé) : + Keygroup avec ce sample, puis Note basse C-2 "
                   "et Note haute G8. Il joue juste sur toutes les touches grâce à sa note racine."),
            ("li", "COUCHES DE VÉLOCITÉ : sélectionnez 2 à 4 versions du même son (du plus doux au plus fort) → Mappage auto → "
                   "Couches de vélocité. Vérifiez les plages Vél.↓ / Vél.↑ dans l'éditeur."),
            ("li", "DEUX SONS SUR LA MÊME TOUCHE : mettez deux samples dans deux zones du même keygroup, tous deux avec la "
                   "vélocité 0–127."),
            ("tip", "Si une touche est muette, vérifiez sur le clavier coloré qu'il y a un keygroup sur cette note. Si elle "
                    "sonne faux, vérifiez la note racine du WAV dans l'Éditeur."),
            ("tip", "Un programme ne garde que les noms des samples : le WAV doit avoir le même nom (20 caractères max.). À "
                    "l'enregistrement, ce programme copie à côté de l'AKP les WAV venant d'autres dossiers ou aux noms non valides."),
        ],
        "multi": [
            ("h", "Créer un MULTI pas à pas"),
            ("li", "1) Créez d'abord (ou ayez) les programmes .AKP que vous utiliserez, dans le MÊME dossier, avec leurs WAV."),
            ("li", "2) Dans le panneau PC, sélectionnez les fichiers .AKP et appuyez sur 🎛 Multi. Chaque programme devient une partie."),
            ("li", "3) Tapez le nom du multi (20 caractères max.)."),
            ("li", "4) Choisissez comment ils seront joués avec ⚡ Réglage rapide (voir « Recettes ») et ajustez chaque partie."),
            ("li", "5) Enregistrer et envoyer sur disque : transfère ensemble samples, programmes et multi dans le dossier ouvert "
                   "du disque de l'Akai. Sur le S5000, chargez le multi et il charge aussi ses programmes."),
            ("h", "À quoi sert chaque partie de la fenêtre du multi"),
            ("li", "Liste PROGRAMMES (à gauche) : les fichiers .AKP du dossier. + Partie ajoute ceux sélectionnés comme parties. "
                   "🎹 Ouvrir ouvre ce programme dans le créateur de programmes."),
            ("li", "Tableau PARTIES (au centre) : partie, programme, canal MIDI, plage du clavier et niveau. Un multi contient "
                   "jusqu'à 32 parties."),
            ("li", "Éditeur de PARTIE (à droite) : Programme = quel instrument joue ; Canal MIDI = le canal qu'il écoute "
                   "(A1–A16, B1–B16) ; Note basse / Note haute = la partie du clavier où il joue ; Niveau = volume (0–100). "
                   "🗑 Retirer la partie la supprime."),
            ("h", "Recettes de multis"),
            ("li", "SUPERPOSITION (deux sons à la fois, p. ex. pad + cordes) : ⚡ Réglage rapide → Couches. Toutes les parties "
                   "sur A1 sur tout le clavier. Baissez le niveau de celle que vous voulez plus douce."),
            ("li", "SPLIT (basse à gauche, piano à droite) : ⚡ Réglage rapide → Split. Réglez ensuite le point de partage dans "
                   "l'éditeur (p. ex. basse jusqu'à B2 et piano à partir de C3)."),
            ("li", "PLUSIEURS INSTRUMENTS POUR UN SÉQUENCEUR (batterie, basse, claviers…) : ⚡ Réglage rapide → Canaux. Chaque "
                   "partie sur son canal (A1, A2, A3…). Dans le séquenceur, envoyez chaque piste sur son canal."),
            ("tip", "Si une partie est muette, vérifiez que son programme est dans le dossier (la barre du bas liste les "
                    "manquants) et que votre clavier ou séquenceur émet sur ce canal MIDI."),
            ("tip", "Les multis s'enregistrent sur le disque de l'Akai (ils ne peuvent pas être envoyés en RAM par USB). Les "
                    "effets du multi sont enregistrés avec les valeurs par défaut du S5000 ; vous pourrez les changer ensuite "
                    "sur le sampler."),
        ],
    },
}


def _guide_term(t: str):
    """Separa el termino inicial en mayusculas ('NOTA RAIZ:', 'KIT DE BATERIA:') para resaltarlo."""
    i = t.find(": ")
    head = t[:i]
    if 0 < i <= 60 and head.upper() == head and any(c.isalpha() for c in head):
        return head + ":", t[i + 1:]
    return "", t


def show_guide(parent, which: str):
    """Ventana de ayuda para principiantes (which = 'program' o 'multi')."""
    lang = LANG if LANG in GUIDE_TEXT else "en"
    blocks = GUIDE_TEXT[lang]["concepts"] + GUIDE_TEXT[lang][which]
    w = tk.Toplevel(parent)
    apply_app_icon(w)
    w.title(tr("Guía rápida — Programas") if which == "program" else tr("Guía rápida — Multis"))
    w.configure(bg="#181c24")
    w.geometry("760x640")
    top = tk.Frame(w, bg="#11151c")
    top.pack(fill=tk.X)
    tk.Label(top, text=("📘 " + tr("Guía para principiantes")), fg="#58a6ff", bg="#11151c",
             font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT, padx=12, pady=8)
    tk.Button(top, text="📖 Abrir el apéndice del manual", command=lambda: open_manual(w, anchor="apendice"),
              bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.RIGHT, padx=10)
    frm = tk.Frame(w, bg="#181c24")
    frm.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
    txt = tk.Text(frm, wrap=tk.WORD, bg="#0d1117", fg="#e6edf3", relief=tk.FLAT, padx=14, pady=10,
                  font=("Segoe UI", 10), spacing1=2, spacing3=4)
    sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=txt.yview)
    txt.configure(yscrollcommand=sb.set)
    sb.pack(side=tk.RIGHT, fill=tk.Y)
    txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    txt.tag_configure("h", font=("Segoe UI", 12, "bold"), foreground="#58a6ff", spacing1=12, spacing3=6)
    txt.tag_configure("li", lmargin1=14, lmargin2=28)
    txt.tag_configure("tip", lmargin1=14, lmargin2=14, foreground="#d29922")
    txt.tag_configure("term", font=("Segoe UI", 10, "bold"), foreground="#79c0ff")
    for kind, t in blocks:
        if kind == "h":
            txt.insert(tk.END, t + "\n", "h")
        elif kind == "li":
            term, rest = _guide_term(t)
            txt.insert(tk.END, "•  ", "li")
            if term:
                txt.insert(tk.END, term, ("li", "term"))
            txt.insert(tk.END, rest + "\n", "li")
        elif kind == "tip":
            txt.insert(tk.END, "💡 " + t + "\n", "tip")
        else:
            txt.insert(tk.END, t + "\n")
    txt.configure(state=tk.DISABLED)
    tk.Button(w, text="Cerrar", command=w.destroy, bg="#2b3242", fg="white", relief=tk.FLAT, padx=12,
              pady=4).pack(side=tk.RIGHT, padx=10, pady=(0, 10))
    return w


def guide_html(lang: str) -> str:
    """Apendice del manual generado a partir del mismo texto de la guia."""
    import html as _h
    g = GUIDE_TEXT[lang]
    out = []
    for part in ("concepts", "program", "multi"):
        items = []
        for kind, t in g[part]:
            if kind != "li" and items:
                out.append("<ul>" + "".join(items) + "</ul>")
                items = []
            if kind == "h":
                out.append(f"<h3>{_h.escape(t)}</h3>")
            elif kind == "p":
                out.append(f"<p>{_h.escape(t)}</p>")
            elif kind == "tip":
                out.append(f'<p class="tip">{_h.escape(t)}</p>')
            else:
                term, rest = _guide_term(t)
                items.append(f"<li><strong>{_h.escape(term)}</strong>{_h.escape(rest)}</li>" if term
                             else f"<li>{_h.escape(t)}</li>")
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
    return "\n".join(out)


# =====================================================================
#  CREADOR DE PROGRAMAS (.AKP) OFFLINE
# =====================================================================
def akp_parse_full(data: bytes) -> dict:
    """AKP -> {'keygroups': [{'lo','hi','cents','semis','zones': [{'sample','vlo','vhi','cents','semis','pan'}]}]}"""
    kgs = []
    for cid, off, size in riff_chunks(data):
        if cid != b"kgrp":
            continue
        body = data[off:off + size]
        p, lo, hi, zones = 0, 0, 127, []
        while p + 8 <= len(body):
            sc = body[p:p + 4]
            ss = struct.unpack("<I", body[p + 4:p + 8])[0]
            b = body[p + 8:p + 8 + ss]
            if sc == b"kloc" and len(b) >= 6:
                lo, hi = b[4], b[5]
            elif sc == b"zone" and len(b) >= 40 and b[1]:
                zones.append({"sample": b[2:2 + min(20, b[1])].decode("ascii", "replace").strip(),
                              "vlo": b[34], "vhi": b[35],
                              "cents": struct.unpack_from("<b", b, 36)[0], "semis": struct.unpack_from("<b", b, 37)[0],
                              "pan": struct.unpack_from("<b", b, 39)[0],
                              "track": (b[43] != 0) if len(b) > 43 else True,
                              "play": b[40] if b[40] <= 4 else 4,
                              "level": struct.unpack_from("<b", b, 42)[0]})
            p += 8 + ss
        kgs.append({"lo": lo, "hi": hi, "cents": 0, "semis": 0, "zones": zones})
    return {"keygroups": kgs}


def akp_fix_levels(data: bytes):
    """Pone a 0 las zonas con nivel -100 (AKP convertidos con ConvertWithMoss, que en el S5000 no suenan).
    Devuelve (datos_nuevos, zonas_cambiadas)."""
    out = bytearray(data)
    n = 0
    for cid, off, size in riff_chunks(data):
        if cid != b"kgrp":
            continue
        p = off
        while p + 8 <= off + size:
            sc = data[p:p + 4]
            ss = struct.unpack("<I", data[p + 4:p + 8])[0]
            b = p + 8
            if sc == b"zone" and ss > 43 and data[b + 1] and struct.unpack_from("<b", data, b + 42)[0] <= -90:
                out[b + 42] = 0
                if data[b + 40] == 0:   # "sin loop" puesto por el conversor: mejor "como el sample" (respeta su loop)
                    out[b + 40] = 4
                n += 1
            p += 8 + ss
    return bytes(out), n


def _note_from_name(stem: str):
    """Nota MIDI escrita en el nombre (p. ej. 'PIANO C3', 'BASS-F#2'), con el criterio de Akai (C3 = 60)."""
    m = _re.search(r"(?<![A-Z])([A-G])(#|B)?(-?\d)(?!\d)", stem.upper())
    if not m:
        return None
    n = "C D EF G A B".index(m.group(1)) + (1 if m.group(2) == "#" else -1 if m.group(2) == "B" else 0)
    v = (int(m.group(3)) + 2) * 12 + n
    return v if 0 <= v <= 127 else None


class ProgramBuilder(tk.Toplevel):
    """Crea o edita un programa AKP del S5000/S6000 a partir de WAV del PC."""
    COLORS = ("#1f6feb", "#2ea043", "#d29922", "#a371f7", "#db6d28", "#3fb9c9")

    def __init__(self, app, folder: str, wavs=(), akp_path: str = None):
        super().__init__(app)
        apply_app_icon(self)
        self.app, self.folder, self.akp_path = app, folder, akp_path
        self.configure(bg="#181c24")
        self.geometry("1180x700")
        self.minsize(980, 600)
        self.samples = {}        # nombre en el Akai -> {'path', 'root', 'info'}
        self._initial = []
        self.kgs = []
        self.cur = None
        self.dirty = False
        name = os.path.splitext(os.path.basename(akp_path))[0] if akp_path else "NUEVO PROGRAMA"
        self.v_name = tk.StringVar(value=name[:AKAI_NAME_MAX])
        self._scan_folder()
        for w in wavs:
            self._initial.append(self._add_sample(w))
        if akp_path:
            try:
                with open(akp_path, "rb") as f:
                    self.kgs = akp_parse_full(f.read())["keygroups"]
            except Exception as ex:
                messagebox.showerror("Programa", f"No se pudo leer el AKP:\n{ex}", parent=self)
            renamed = 0
            for k in self.kgs:   # 'tecklp@121' -> el WAV 'TECKLP_121' (nombre con el que se enviara)
                for z in k["zones"]:
                    if z["sample"] not in self.samples:
                        key = akai_ref_key(z["sample"])
                        if key in self.samples:
                            z["sample"] = key
                            renamed += 1
                        else:
                            wav = find_pc_wav_for_ref(self.folder, z["sample"])
                            if wav:
                                z["sample"] = self._add_sample(wav)
                                renamed += 1
            if renamed:
                self.dirty = True
                app.log(f"Programa: {renamed} referencia(s) de sample adaptadas al nombre de sus WAV "
                        "(se guardan así para que el S5000 las encuentre)")
            quiet = sum(1 for k in self.kgs for z in k["zones"] if z.get("level", 0) <= -90)
            if quiet and messagebox.askyesno(
                    "Programa", f"{quiet} zona(s) de este programa tienen el nivel al mínimo (−100): en el S5000 "
                                "no se oyen. Es un fallo típico de los AKP convertidos con ConvertWithMoss.\n\n"
                                "¿Ponerlas a nivel 0 (normal)? Después pulsa Guardar.", parent=app):
                for k in self.kgs:
                    for z in k["zones"]:
                        if z.get("level", 0) <= -90:
                            z["level"] = 0
                            if z.get("play", 4) == 0:
                                z["play"] = 4
                self.dirty = True
        self._build()
        self._update_title()
        if wavs and not self.kgs:
            self.automap("kit")
        self.refresh()
        self.protocol("WM_DELETE_WINDOW", self.close)

    # ---------------------------------------------------------------- samples
    @staticmethod
    def ref_name(path: str) -> str:
        return akai_safe_name(os.path.basename(path))[:-4]

    def _add_sample(self, path):
        ref = self.ref_name(path)
        if ref in self.samples:
            return ref
        root = None
        try:
            with open(path, "rb") as f:
                head = f.read()
            info = wav_info(head)
            root = info.get("root") if info.get("ok") else None
        except Exception:
            info = {}
        if root in (None, 0):
            root = _note_from_name(os.path.splitext(os.path.basename(path))[0]) or 60
        self.samples[ref] = {"path": path, "root": root, "loop": bool(info.get("loops"))}
        return ref

    def _scan_folder(self):
        try:
            for e in sorted(os.scandir(self.folder), key=lambda e: e.name.lower()):
                if e.is_file() and e.name.lower().endswith(".wav"):
                    self._add_sample(e.path)
        except OSError:
            pass

    # ---------------------------------------------------------------- UI
    def _build(self):
        BG, BAR = "#181c24", "#11151c"
        top = tk.Frame(self, bg=BAR)
        top.pack(fill=tk.X)
        tk.Label(top, text="🎹 Programa AKP", fg="#58a6ff", bg=BAR, font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT, padx=12, pady=8)
        tk.Label(top, text="Nombre:", fg="#e6edf3", bg=BAR).pack(side=tk.LEFT, padx=(16, 4))
        ent = tk.Entry(top, textvariable=self.v_name, width=24, bg="#0d1117", fg="#e6edf3", insertbackground="#e6edf3",
                       relief=tk.FLAT)
        ent.pack(side=tk.LEFT, ipady=3)
        self.v_name.trace_add("write", lambda *a: self._touch())
        tk.Label(top, text=f"📁 {self.folder}", fg="#8b949e", bg=BAR, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=12)
        tk.Button(top, text="❓ Guía", command=lambda: show_guide(self, "program"), bg="#58a6ff", fg="black",
                  relief=tk.FLAT, padx=10, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=10)
        tk.Label(top, text="¿Primera vez? →", fg="#8b949e", bg=BAR, font=("Segoe UI", 8)).pack(side=tk.RIGHT)

        self.kb = PianoCanvas(self, height=84, on_note=self._note_on, on_note_off=self.app.note_player.off)
        self.kb.pack(fill=tk.X, padx=10, pady=(8, 0))
        midi_attach(self, self._midi)
        hint = tk.Frame(self, bg=BG)
        hint.pack(fill=tk.X, padx=12)
        tk.Label(hint, text="Clic en una tecla (o toca tu teclado MIDI): escuchar lo que suena en esa nota", fg="#8b949e",
                 bg=BG, font=("Segoe UI", 8)).pack(side=tk.LEFT)
        tk.Button(hint, text="⏹ Stop", command=self.app.stop_audio, bg="#da3633", fg="white", relief=tk.FLAT,
                  padx=10, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, pady=(2, 0))
        self.bind("<Escape>", lambda e: self.app.stop_audio())

        body = tk.Frame(self, bg=BG)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
        # samples disponibles
        left = tk.Frame(body, bg=BG)
        left.pack(side=tk.LEFT, fill=tk.Y)
        tk.Label(left, text="SAMPLES (WAV)", fg="#8b949e", bg=BG, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.lst = ttk.Treeview(left, columns=("root",), show="tree headings", height=14, selectmode="extended")
        self.sort_lst = TreeSorter(self.lst, {"#0": ("Nombre", "name"), "root": ("Raíz", "note")}, "prog_samples")
        self.lst.column("#0", width=190)
        self.lst.column("root", width=60, anchor="center")
        self.lst.pack(fill=tk.Y, expand=True)
        self.lst.bind("<Double-1>", lambda e: self.play_sample())
        lb = tk.Frame(left, bg=BG)
        lb.pack(fill=tk.X, pady=4)
        tk.Button(lb, text="▶", command=self.play_sample, bg="#2ea043", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT)
        tk.Button(lb, text="+ Añadir WAV…", command=self.add_files, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=8).pack(side=tk.LEFT, padx=4)
        tk.Button(lb, text="+ Keygroup", command=self.add_kg_from_sel, bg="#1f6feb", fg="white", relief=tk.FLAT,
                  padx=8).pack(side=tk.LEFT)

        # keygroups
        mid = tk.Frame(body, bg=BG)
        mid.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=10)
        hdr = tk.Frame(mid, bg=BG)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="KEYGROUPS", fg="#8b949e", bg=BG, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        mb = tk.Menubutton(hdr, text="⚡ Mapeo automático ▾", bg="#2b3242", fg="white", relief=tk.FLAT, padx=8,
                           activebackground="#3b4458", activeforeground="white")
        m = tk.Menu(mb, tearoff=0)
        m.add_command(label="Kit de batería: una nota por sample (desde C1)", command=lambda: self.automap("kit"))
        m.add_command(label="Frases / loops: una nota por sample a su tono original (desde C3)",
                      command=lambda: self.automap("phrases"))
        m.add_command(label="Cromático: cada sample en su nota raíz", command=lambda: self.automap("chromatic"))
        m.add_command(label="Capas de velocidad: todos en todo el teclado", command=lambda: self.automap("velocity"))
        m.add_separator()
        m.add_command(label="Usar los samples seleccionados (o todos si no hay)", state=tk.DISABLED)
        mb.config(menu=m)
        mb.pack(side=tk.RIGHT)
        self.v_pairs = tk.BooleanVar(value=True)
        tk.Checkbutton(left, text="Unir pares estéreo -L / -R", variable=self.v_pairs, bg=BG, fg="#e6edf3",
                       selectcolor="#0d1117", activebackground=BG, activeforeground="#e6edf3").pack(anchor="w")
        self.tv = ttk.Treeview(mid, columns=("keys", "z1", "z2", "z3", "z4"), show="headings", selectmode="browse")
        for c, t, w in (("keys", "Notas", 90), ("z1", "Zona 1", 110), ("z2", "Zona 2", 110), ("z3", "Zona 3", 80),
                        ("z4", "Zona 4", 80)):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(mid, orient=tk.VERTICAL, command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        self.tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.LEFT, fill=tk.Y)
        self.tv.bind("<<TreeviewSelect>>", self._on_kg_select)
        # la rueda del raton sobre una lista desplegable cambiaba la nota o el sample sin querer
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_class("TCombobox", seq, lambda e: "break")

        # editor del keygroup
        right = tk.Frame(body, bg="#11151c", padx=10, pady=8)
        mid.pack_forget()   # el editor del keygroup se coloca primero a la derecha; la tabla ocupa el resto
        right.pack(side=tk.RIGHT, fill=tk.Y)
        mid.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=10)
        tk.Label(right, text="KEYGROUP", fg="#8b949e", bg="#11151c", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=6, sticky="w")
        notes = [f"{note_name(n)}" for n in range(128)]
        self._notes = notes
        tk.Label(right, text="Nota baja", fg="#e6edf3", bg="#11151c").grid(row=1, column=0, sticky="w")
        self.cmb_lo = ttk.Combobox(right, state="readonly", values=notes, width=6, height=24)
        self.cmb_lo.grid(row=1, column=1, sticky="w", pady=2)
        tk.Label(right, text="Nota alta", fg="#e6edf3", bg="#11151c").grid(row=1, column=2, sticky="w", padx=(8, 0))
        self.cmb_hi = ttk.Combobox(right, state="readonly", values=notes, width=6, height=24)
        self.cmb_hi.grid(row=1, column=3, sticky="w", pady=2)
        for w in (self.cmb_lo, self.cmb_hi):
            w.bind("<<ComboboxSelected>>", lambda e: self._apply())
        heads = ("Sample", "Vel.↓", "Vel.↑", "Semit.", "Cents", "Pan", "Tecl.", "Nivel")
        for i, h in enumerate(heads):
            tk.Label(right, text=h, fg="#8b949e", bg="#11151c", font=("Segoe UI", 8)).grid(row=2, column=i, sticky="w", pady=(10, 0))
        self.zw = []
        for z in range(4):
            r = 3 + z
            cmb = ttk.Combobox(right, state="readonly", width=16, height=20)
            cmb.grid(row=r, column=0, sticky="w", pady=2)
            cmb.bind("<<ComboboxSelected>>", lambda e: self._apply())
            vs = []
            for col, (lo, hi) in enumerate(((0, 127), (0, 127), (-36, 36), (-50, 50), (-50, 50)), start=1):
                v = tk.IntVar()
                sp = tk.Spinbox(right, from_=lo, to=hi, textvariable=v, width=4, command=self._apply,
                                bg="#0d1117", fg="#e6edf3", buttonbackground="#2b3242", relief=tk.FLAT,
                                insertbackground="#e6edf3")
                sp.grid(row=r, column=col, padx=2)
                sp.bind("<FocusOut>", lambda e: self._apply())
                sp.bind("<Return>", lambda e: self._apply())
                vs.append(v)
            vt = tk.BooleanVar(value=True)
            cb = tk.Checkbutton(right, variable=vt, command=self._apply, bg="#11151c", activebackground="#11151c",
                                selectcolor="#0d1117", fg="#39c5cf", activeforeground="#39c5cf")
            cb.grid(row=r, column=6, padx=2)
            Tooltip(cb, "Seguir el teclado: marcado = el tono cambia con la nota (instrumentos); "
                        "sin marcar = suena siempre igual (loops, golpes, frases)")
            vs.append(vt)
            vl = tk.IntVar(value=0)
            spl = tk.Spinbox(right, from_=-100, to=100, textvariable=vl, width=4, command=self._apply,
                             bg="#0d1117", fg="#e6edf3", buttonbackground="#2b3242", relief=tk.FLAT,
                             insertbackground="#e6edf3")
            spl.grid(row=r, column=7, padx=2)
            spl.bind("<FocusOut>", lambda e: self._apply())
            spl.bind("<Return>", lambda e: self._apply())
            Tooltip(spl, "Nivel de la zona (−100 … +100; 0 = normal). Con −100 la zona casi no se oye en el S5000.")
            vs.append(vl)
            self.zw.append((cmb, vs))
        kb = tk.Frame(right, bg="#11151c")
        kb.grid(row=8, column=0, columnspan=6, sticky="w", pady=(12, 0))
        for text, cmd in (("+ Nuevo", self.new_kg), ("⧉ Duplicar", self.dup_kg), ("🗑 Eliminar", self.del_kg)):
            tk.Button(kb, text=text, command=cmd, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT, padx=(0, 4))
        bt = tk.Button(kb, text="⊙ Tono original", command=self.fix_pitch, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8)
        bt.pack(side=tk.LEFT, padx=(8, 4))
        Tooltip(bt, "Quita «Seguir el teclado» en todas las zonas de este keygroup (o de todos, con Mayús): "
                    "cada sample suena a su tono original en la tecla donde lo pongas.")
        bt.bind("<Shift-Button-1>", lambda e: (self.fix_pitch(all_kgs=True), "break")[1])
        tk.Label(right, text="Pan: −50 izquierda · +50 derecha. La nota raíz y el loop los toma el sampler "
                            "de cada WAV (prepáralos en el Editor).",
                 fg="#6e7681", bg="#11151c", font=("Segoe UI", 8), justify=tk.LEFT,
                 wraplength=330).grid(row=9, column=0, columnspan=6, sticky="w", pady=(12, 0))

        bot = tk.Frame(self, bg=BAR)
        bot.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_status = tk.Label(bot, text="", fg="#8b949e", bg=BAR, font=("Segoe UI", 9))
        self.lbl_status.pack(side=tk.LEFT, padx=12)
        for text, cmd, color in (("Cerrar", self.close, "#2b3242"),
                                 ("Guardar y enviar a disco →", lambda: self.save_send(True), "#1f6feb"),
                                 ("Guardar y enviar a RAM →", lambda: self.save_send(False), "#2ea043"),
                                 ("💾 Guardar AKP", self.save, "#238636")):
            tk.Button(bot, text=text, command=cmd, bg=color, fg="white", relief=tk.FLAT, padx=12, pady=5,
                      font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(0, 10), pady=8)

    def _update_title(self):
        self.title(f"Programa — {self.v_name.get().strip() or '?'}{' *' if self.dirty else ''}")

    def _touch(self):
        self.dirty = True
        self._update_title()

    # ---------------------------------------------------------------- refrescar
    def refresh(self, sort=True):
        self.lst.delete(*self.lst.get_children())
        used = {z["sample"].upper() for k in self.kgs for z in k["zones"]}
        for ref, sm in sorted(self.samples.items()):
            self.lst.insert("", tk.END, iid=ref, text=("● " if ref.upper() in used else "   ") + ref,
                            values=(note_name(sm["root"]),))
        names = [""] + sorted(self.samples)
        for cmb, _vs in self.zw:
            cmb.config(values=names)
        self.tv.delete(*self.tv.get_children())
        if sort:   # al editar un keygroup no se reordena: la fila no salta de sitio mientras se trabaja
            cur_obj = self.kgs[self.cur] if self.cur is not None and self.cur < len(self.kgs) else None
            self.kgs.sort(key=lambda k: (k["lo"], k["hi"]))
            if cur_obj is not None:   # seguir apuntando al mismo keygroup tras reordenar
                self.cur = next(i for i, k in enumerate(self.kgs) if k is cur_obj)
        for i, k in enumerate(self.kgs):
            zs = [f"{z['sample']}" + (f" [{z['vlo']}-{z['vhi']}]" if (z["vlo"], z["vhi"]) != (0, 127) else "")
                  + ("" if z.get("track", True) else " ⊙") + (" 🔇" if z.get("level", 0) <= -90 else "")
                  for z in k["zones"]] + [""] * 4
            self.tv.insert("", tk.END, iid=str(i), values=(f"{note_name(k['lo'])} – {note_name(k['hi'])}", *zs[:4]))
        if self.cur is not None and self.cur < len(self.kgs):
            self.tv.selection_set(str(self.cur))
        else:
            self.cur = None
            self._load_editor(None)
        missing = sorted({z["sample"] for k in self.kgs for z in k["zones"] if z["sample"] not in self.samples})
        txt = f"{len(self.kgs)} keygroup(s)  ·  {len(used)} sample(s) en uso"
        if missing:
            txt += f"  ·  ⚠ faltan: {', '.join(missing[:5])}"
        over = sorted({n for i, a in enumerate(self.kgs) for b in self.kgs[i + 1:]
                       for n in range(max(a["lo"], b["lo"]), min(a["hi"], b["hi"]) + 1)})
        if over:
            txt += "  ·  " + tr("⚠ keygroups solapados en {0}").format(
                ", ".join(note_name(n) for n in over[:6]) + ("…" if len(over) > 6 else ""))
        self.lbl_status.config(text=txt, fg="#f85149" if missing else "#d29922" if over else "#8b949e")
        self.draw_keyboard()

    def _on_kg_select(self, _e=None):
        sel = self.tv.selection()
        self.cur = int(sel[0]) if sel else None
        self._load_editor(self.kgs[self.cur] if self.cur is not None else None)
        self.draw_keyboard()

    def _load_editor(self, k):
        self._loading = True
        if k is None:
            self.cmb_lo.set("")
            self.cmb_hi.set("")
            for cmb, vs in self.zw:
                cmb.set("")
                for v in vs[:5]:
                    v.set(0)
                vs[5].set(True)
                vs[6].set(0)
        else:
            self.cmb_lo.current(k["lo"])
            self.cmb_hi.current(k["hi"])
            for zi, (cmb, vs) in enumerate(self.zw):
                z = k["zones"][zi] if zi < len(k["zones"]) else None
                cmb.set(z["sample"] if z else "")
                for v, val in zip(vs, (z["vlo"], z["vhi"], z["semis"], z["cents"], z["pan"], z.get("track", True),
                                       z.get("level", 0)) if z else (0, 127, 0, 0, 0, True, 0)):
                    v.set(val)
        self._loading = False

    def _apply(self):
        if getattr(self, "_loading", False) or self.cur is None:
            return
        k = self.kgs[self.cur]
        lo, hi = self.cmb_lo.current(), self.cmb_hi.current()
        if lo >= 0 and hi >= 0:
            width = k["hi"] - k["lo"]
            if lo > hi:
                if lo != k["lo"]:     # se ha subido la nota baja por encima de la alta: se mueve el keygroup
                    hi = min(127, lo + width)
                else:                 # se ha bajado la nota alta por debajo de la baja: tambien se mueve
                    lo = max(0, hi - width)
            k["lo"], k["hi"] = min(lo, hi), max(lo, hi)
        zones = []
        for cmb, vs in self.zw:
            if not cmb.get():
                continue
            try:
                vlo, vhi, semi, cents, pan = (int(v.get()) for v in vs[:5])
            except (tk.TclError, ValueError):
                return
            try:
                level = int(vs[6].get())
            except (tk.TclError, ValueError):
                level = 0
            old = next((oz for oz in k["zones"] if oz["sample"] == cmb.get()), {})
            zones.append({"sample": cmb.get(), "vlo": max(0, min(127, vlo)), "vhi": max(0, min(127, vhi)),
                          "semis": max(-36, min(36, semi)), "cents": max(-50, min(50, cents)),
                          "pan": max(-50, min(50, pan)), "track": bool(vs[5].get()),
                          "level": max(-100, min(100, level)), "play": old.get("play", 4)})
        k["zones"] = zones
        self._touch()
        cur_key = (k["lo"], k["hi"], id(k))
        self.refresh(sort=False)
        for i, kk in enumerate(self.kgs):   # el orden puede cambiar: seguir seleccionando el mismo
            if id(kk) == cur_key[2]:
                self.cur = i
                self.tv.selection_set(str(i))
                self.tv.see(str(i))

    # ---------------------------------------------------------------- teclado
    def draw_keyboard(self):
        self.kb.ranges = [(k["lo"], k["hi"], self.COLORS[i % len(self.COLORS)], i == self.cur)
                          for i, k in enumerate(self.kgs)]
        self.kb.draw()

    def _note_on(self, n, vel=127):
        kgs = [k for k in self.kgs if k["lo"] <= n <= k["hi"] and k["zones"]]
        if not kgs:
            return
        k = kgs[0]
        zones = [z for z in k["zones"] if z["vlo"] <= vel <= z["vhi"]]
        items = []
        for z in zones:
            sm = self.samples.get(z["sample"])
            if sm:   # sin seguir el teclado suena a su tono original en cualquier tecla (como el sampler)
                items.append((sm["path"], sm["root"] if z.get("track", True) else n, z["semis"], z["cents"],
                              z["pan"], 10 ** (z.get("level", 0) / 40)))
        i = self.kgs.index(k)
        if self.cur != i:
            self.cur = i
            self.tv.selection_set(str(i))
            self.tv.see(str(i))
        if items:
            try:
                wav = self.app.zone_renderer.render(tuple(items), n, vel)
            except Exception as ex:
                self.app.log(f"No se pudo tocar la nota: {ex}")
                return
            self.app.note_player.play(" + ".join(z["sample"] for z in zones), wav, n)

    def _midi(self, on, n, vel, ch):
        self.kb.set_pressed(n, on)
        if on:
            self._note_on(n, vel)
        else:
            self.app.note_player.off(n)

    def _play_ref(self, ref, semis=0):
        sm = self.samples.get(ref)
        if not sm:
            return
        try:
            with open(sm["path"], "rb") as f:
                data = f.read()
        except OSError:
            return
        if semis:
            info = wav_info(data)
            if info.get("ok"):
                chans = _wav_to_channels(data, info)
                ratio = 2 ** (semis / 12)
                lim = int(info["rate"] * 6 * ratio)
                chans = [_array.array("f", fx_resample(c[:lim], ratio)) for c in chans]
                data = _channels_to_wav(chans, info["rate"], 16, 1)
        self.app._play_preview_bytes(f"{ref} ({'+' if semis >= 0 else ''}{semis})", data, src="")

    def play_sample(self):
        sel = self.lst.selection()
        if sel:
            self._play_ref(sel[0])

    # ---------------------------------------------------------------- edicion de keygroups
    def _selected_refs(self):
        sel = list(self.lst.selection())
        if not sel and self._initial:   # al crear desde el panel del PC: los WAV que estaban seleccionados
            sel, self._initial = list(self._initial), []
        return sel or sorted(self.samples)

    def _sounds(self, refs):
        """Agrupa pares -L / -R en un solo 'sonido' (dos zonas con panorama)."""
        if not self.v_pairs.get():
            return [[r] for r in refs]
        out, used = [], set()
        for r in refs:
            if r in used:
                continue
            m = _re.match(r"^(.*?)[ _-]?L$", r)
            if m:
                base = m.group(1)
                partner = next((x for x in refs if x != r and _re.match(rf"^{_re.escape(base)}[ _-]?R$", x)), None)
                if partner:
                    out.append([r, partner])
                    used.update((r, partner))
                    continue
            out.append([r])
            used.add(r)
        return out

    @staticmethod
    def _zones_for(sound, vlo=0, vhi=127, track=True):
        if len(sound) == 2:
            return [{"sample": sound[0], "vlo": vlo, "vhi": vhi, "semis": 0, "cents": 0, "pan": -50, "track": track},
                    {"sample": sound[1], "vlo": vlo, "vhi": vhi, "semis": 0, "cents": 0, "pan": 50, "track": track}]
        return [{"sample": sound[0], "vlo": vlo, "vhi": vhi, "semis": 0, "cents": 0, "pan": 0, "track": track}]

    def automap(self, mode):
        refs = self._selected_refs()
        if not refs:
            messagebox.showinfo("Programa", "No hay WAV en la carpeta. Añádelos con + Añadir WAV…", parent=self)
            return
        if self.kgs and not messagebox.askyesno("Programa", "¿Sustituir los keygroups actuales por el mapeo automático?",
                                                parent=self):
            return
        sounds = self._sounds(refs)
        kgs = []
        if mode in ("kit", "phrases"):
            first = 36 if mode == "kit" else 60
            for i, snd in enumerate(sounds[:128 - first]):
                n = first + i
                kgs.append({"lo": n, "hi": n, "cents": 0, "semis": 0,
                            "zones": self._zones_for(snd, track=False)})   # kit: cada golpe suena a su tono
        elif mode == "chromatic":
            sounds.sort(key=lambda s: self.samples[s[0]]["root"])
            roots = [self.samples[s[0]]["root"] for s in sounds]
            for i, snd in enumerate(sounds[:99]):
                lo = 0 if i == 0 else (roots[i - 1] + roots[i]) // 2 + 1
                hi = 127 if i == len(sounds) - 1 else (roots[i] + roots[i + 1]) // 2
                if hi >= lo:
                    kgs.append({"lo": lo, "hi": hi, "cents": 0, "semis": 0, "zones": self._zones_for(snd)})
        else:   # capas de velocidad (hasta 4 zonas)
            layers = [s for s in sounds if len(s) == 1][:4] or [sounds[0][:1]]
            n = len(layers)
            zones = []
            for i, snd in enumerate(layers):
                zones += self._zones_for(snd, i * 128 // n, (i + 1) * 128 // n - 1)
            kgs.append({"lo": 0, "hi": 127, "cents": 0, "semis": 0, "zones": zones[:4]})
        self.kgs = kgs
        self.cur = 0 if kgs else None
        self._touch()
        self.refresh()

    def add_kg_from_sel(self):
        refs = list(self.lst.selection())
        if not refs:
            messagebox.showinfo("Programa", "Selecciona uno o varios samples de la lista (Ctrl para varios).", parent=self)
            return
        zones = []
        for snd in self._sounds(refs):
            zones += self._zones_for(snd)
        root = self.samples[refs[0]]["root"]
        self.kgs.append({"lo": root, "hi": root, "cents": 0, "semis": 0, "zones": zones[:4]})
        self.cur = None
        self._touch()
        self.refresh()
        for i, k in enumerate(self.kgs):
            if k["zones"] and k["zones"][0]["sample"] == refs[0] and k["lo"] == root:
                self.cur = i
        if self.cur is not None:
            self.tv.selection_set(str(self.cur))

    def fix_pitch(self, all_kgs=False):
        """Tono fijo: las zonas suenan a su tono original en cualquier tecla (frases, loops, golpes)."""
        kgs = self.kgs if all_kgs else ([self.kgs[self.cur]] if self.cur is not None else [])
        if not kgs:
            messagebox.showinfo("Programa", "Selecciona un keygroup (o pulsa con Mayús para todos).", parent=self)
            return
        for k in kgs:
            for z in k["zones"]:
                z["track"] = False
                z["semis"] = 0
        self._touch()
        cur = self.cur
        self.refresh()
        if cur is not None and cur < len(self.kgs):
            self.cur = cur
            self.tv.selection_set(str(cur))
            self._load_editor(self.kgs[cur])

    def new_kg(self):
        self.kgs.append({"lo": 60, "hi": 60, "cents": 0, "semis": 0, "zones": []})
        self._touch()
        self.refresh()
        for i, k in enumerate(self.kgs):
            if not k["zones"] and k["lo"] == 60:
                self.cur = i
                self.tv.selection_set(str(i))

    def dup_kg(self):
        if self.cur is None:
            return
        k = self.kgs[self.cur]
        nk = {"lo": min(127, k["hi"] + 1), "hi": min(127, k["hi"] + 1 + k["hi"] - k["lo"]), "cents": 0, "semis": 0,
              "zones": [dict(z) for z in k["zones"]]}
        self.kgs.append(nk)
        self._touch()
        self.refresh()

    def del_kg(self):
        if self.cur is None:
            return
        del self.kgs[self.cur]
        self.cur = None
        self._touch()
        self.refresh()

    def add_files(self):
        paths = filedialog.askopenfilenames(parent=self, initialdir=self.folder, title="Añadir WAV",
                                            filetypes=[("WAV", "*.wav")])
        for p in paths:
            self._add_sample(p)
        if paths:
            self.refresh()

    # ---------------------------------------------------------------- guardar
    def _write(self):
        name = self.v_name.get().strip()
        if not name:
            messagebox.showwarning("Programa", "Escribe un nombre para el programa.", parent=self)
            return None
        kgs = [k for k in self.kgs if k["zones"]]
        if not kgs:
            messagebox.showwarning("Programa", "El programa no tiene ningún keygroup con samples.", parent=self)
            return None
        missing = sorted({z["sample"] for k in kgs for z in k["zones"] if z["sample"] not in self.samples})
        if missing and not messagebox.askyesno("Programa", "Estos samples no están disponibles:\n" +
                                               "\n".join(missing[:10]) + "\n\n¿Guardar de todos modos?", parent=self):
            return None
        safe = akai_safe_name(name + ".AKP")
        path = os.path.join(self.folder, safe)
        if os.path.exists(path) and os.path.normcase(path) != os.path.normcase(self.akp_path or "") and \
                not messagebox.askyesno("Programa", f"Ya existe {safe}. ¿Reemplazarlo?", parent=self):
            return None
        # los WAV deben estar junto al AKP y con el nombre que usa el programa
        copied = 0
        for ref in sorted({z["sample"] for k in kgs for z in k["zones"]}):
            sm = self.samples.get(ref)
            if not sm:
                continue
            target = os.path.join(self.folder, ref + ".WAV")
            if find_pc_wav_for_ref(self.folder, ref) is None:
                import shutil
                shutil.copyfile(sm["path"], target)
                sm["path"] = target
                copied += 1
        with open(path, "wb") as f:
            f.write(akai_program_to_akp({"keygroups": kgs}))
        self.akp_path = path
        self.dirty = False
        self._update_title()
        self.app.log(f"Programa guardado: {path} ({len(kgs)} keygroup(s)" +
                     (f", {copied} WAV copiados a la carpeta)" if copied else ")"))
        if os.path.normcase(self.folder) == os.path.normcase(self.app.pc_dir):
            self.app.refresh_pc_list()
        return path

    def save(self):
        if self._write():
            self.lbl_status.config(text=tr("Guardado ✓") + f"  {os.path.basename(self.akp_path)}", fg="#3fb950")

    def save_send(self, to_disk: bool):
        app = self.app
        if not app.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.", parent=self)
            return
        path = self._write()
        if not path:
            return
        if not app.deps_on:
            app.toggle_deps()   # el programa debe viajar con sus samples
        app.pc_dir = self.folder
        app.pc_filter.set("")
        app.refresh_pc_list()
        sel = [iid for iid in app.tree_pc.get_children()
               if os.path.normcase(app.tree_pc.item(iid, "tags")[1]) == os.path.normcase(path)]
        app.tree_pc.selection_set(sel)
        app.update()
        if to_disk:
            app.upload_and_save_disk()
        else:
            app.upload_to_ram()

    def close(self):
        if self.dirty and not messagebox.askyesno("Programa", "Hay cambios sin guardar. ¿Cerrar de todos modos?",
                                                  parent=self):
            return
        self.destroy()


# =====================================================================
#  MULTIS (.AKM) DEL S5000/S6000
# =====================================================================
# Plantilla: un multi guardado por el propio S5000 (efectos y valores por defecto de cada parte).
_AKM_TEMPLATE_Z = "eNrt1U1qAjEABeCX0ak/1caOfx3rzyy7sZTcYAYVREURe4BC6k4oIuKuV+zea3gAE9tFrQ7Cw2VfmDAk+eZlN9N+rweTcPQ6nG+CwHMAR+JXhPhKARoCPmpb9bRVz3DNMDuA1HBDlJR5NSuuxu5gcoc5+f2ByB40s3k0tK9wLhIDL2pO1OlufL9Zkv5V+hP//bH9Nh9vy9WLPZeNxrPZsBtMwg5iUv7U9mrtIwdccOLH/em76BzSJUiXJJ1LuhvSpUiXJl2GdFnS3ZIuR7o86e5IJ0lXIN096TzSFUlXIl2ZdBXSVUn3QDqfdDXSPZKuTroG6Zqkax25xfp9af+mIkhjD4AX2dM="
AKM_PARTS = 32
AKM_CHANNELS = [f"A{i}" for i in range(1, 17)] + [f"B{i}" for i in range(1, 17)]


def _akm_template():
    import zlib
    return zlib.decompress(base64.b64decode(_AKM_TEMPLATE_Z))


def akm_parse(data: bytes) -> dict:
    """AKM -> {'parts': [{'program', 'channel', 'lo', 'hi', 'level'}]} (solo las partes con programa)."""
    parts = []
    for cid, off, size in riff_chunks(data):
        if cid != b"part" or size < 40:
            continue
        b = data[off:off + size]
        n = min(20, b[1])
        name = b[2:2 + n].split(b"\x00")[0].decode("ascii", "replace").strip() if n else ""
        if name:
            parts.append({"program": name, "channel": b[34] % 32, "lo": b[36], "hi": b[37], "level": b[38]})
    return {"parts": parts}


def akm_build(parts) -> bytes:
    """Partes [{'program','channel','lo','hi','level'}] -> AKM, con el resto de valores como los guarda el S5000."""
    tpl = _akm_template()
    chunks = riff_chunks(tpl)
    fx = next(tpl[o - 8:o + n + (n & 1)] for c, o, n in chunks if c == b"fx  ")
    mver = next(tpl[o - 8:o + n + (n & 1)] for c, o, n in chunks if c == b"mver")
    tparts = [tpl[o:o + n] for c, o, n in chunks if c == b"part"]
    active_tpl, empty_tpl = tparts[0], tparts[1]
    body = bytearray(b"AMUL") + fx
    for i in range(AKM_PARTS):
        if i < len(parts):
            p = parts[i]
            b = bytearray(active_tpl)
            nm = p["program"].encode("ascii", "replace")[:20]
            b[1] = len(nm)
            b[2:22] = nm.ljust(20, b"\x00")
            b[34] = p["channel"] % 32
            b[36], b[37] = max(0, min(127, p["lo"])), max(0, min(127, p["hi"]))
            b[38] = max(0, min(100, p["level"]))
        else:
            b = bytearray(empty_tpl)
            b[1] = 0
            b[2:22] = bytes(20)
            b[34] = i
        body += b"part" + struct.pack("<I", len(b)) + bytes(b)
    body += mver
    return b"RIFF" + struct.pack("<I", 0) + bytes(body)   # el S5000 guarda tamano 0, igual que en sus AKM


class MultiBuilder(tk.Toplevel):
    """Crea o edita un multi (.AKM): hasta 32 partes, cada una con un programa, canal MIDI, rango y nivel."""

    def __init__(self, app, folder: str, akm_path: str = None, programs=()):
        super().__init__(app)
        apply_app_icon(self)
        self.app, self.folder, self.akm_path = app, folder, akm_path
        self.configure(bg="#181c24")
        self.geometry("1000x620")
        self.minsize(860, 520)
        self.parts = []
        self.cur = None
        self.dirty = False
        name = os.path.splitext(os.path.basename(akm_path))[0] if akm_path else "NUEVO MULTI"
        self.v_name = tk.StringVar(value=name[:AKAI_NAME_MAX])
        if akm_path:
            try:
                with open(akm_path, "rb") as f:
                    self.parts = akm_parse(f.read())["parts"]
            except Exception as ex:
                messagebox.showerror("Multi", f"No se pudo leer el AKM:\n{ex}", parent=self)
        self._build()
        for i, pth in enumerate(programs):
            self.parts.append({"program": os.path.splitext(os.path.basename(pth))[0][:20].upper(),
                               "channel": 0, "lo": 21, "hi": 127, "level": 100})
        if programs:
            self.dirty = True
        self.refresh()
        self._update_title()
        self.protocol("WM_DELETE_WINDOW", self.close)

    def _programs(self):
        try:
            return sorted(os.path.splitext(e.name)[0].upper() for e in os.scandir(self.folder)
                          if e.is_file() and e.name.lower().endswith(".akp"))
        except OSError:
            return []

    def _build(self):
        BG, BAR = "#181c24", "#11151c"
        top = tk.Frame(self, bg=BAR)
        top.pack(fill=tk.X)
        tk.Label(top, text="🎛 Multi AKM", fg="#58a6ff", bg=BAR, font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT, padx=12, pady=8)
        tk.Label(top, text="Nombre:", fg="#e6edf3", bg=BAR).pack(side=tk.LEFT, padx=(16, 4))
        tk.Entry(top, textvariable=self.v_name, width=24, bg="#0d1117", fg="#e6edf3", insertbackground="#e6edf3",
                 relief=tk.FLAT).pack(side=tk.LEFT, ipady=3)
        self.v_name.trace_add("write", lambda *a: self._touch())
        tk.Label(top, text=f"📁 {self.folder}", fg="#8b949e", bg=BAR, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=12)
        tk.Button(top, text="❓ Guía", command=lambda: show_guide(self, "multi"), bg="#58a6ff", fg="black",
                  relief=tk.FLAT, padx=10, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=10)
        tk.Label(top, text="¿Primera vez? →", fg="#8b949e", bg=BAR, font=("Segoe UI", 8)).pack(side=tk.RIGHT)

        self.kb = PianoCanvas(self, height=80, on_note=lambda n, v: self._note_on(n, v, None),
                              on_note_off=self.app.note_player.off)
        self.kb.pack(fill=tk.X, padx=10, pady=(8, 0))
        midi_attach(self, self._midi)
        self.lbl_midi = tk.Label(self, text="Clic en una tecla (o toca tu teclado MIDI): suenan las partes de ese canal "
                                            "y esa zona del teclado", fg="#8b949e", bg=BG, font=("Segoe UI", 8))
        self.lbl_midi.pack(anchor="w", padx=12)
        tk.Button(self, text="⏹ Stop", command=self.app.stop_audio, bg="#da3633", fg="white", relief=tk.FLAT,
                  padx=10, font=("Segoe UI", 9, "bold")).place(relx=1.0, x=-14, y=124, anchor="ne")
        self.bind("<Escape>", lambda e: self.app.stop_audio())

        body = tk.Frame(self, bg=BG)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
        left = tk.Frame(body, bg=BG)
        left.pack(side=tk.LEFT, fill=tk.Y)
        tk.Label(left, text="PROGRAMAS (AKP)", fg="#8b949e", bg=BG, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.lst = ttk.Treeview(left, show="tree", selectmode="extended", height=16)
        self.lst.column("#0", width=210)
        self.lst.pack(fill=tk.Y, expand=True)
        lb = tk.Frame(left, bg=BG)
        lb.pack(fill=tk.X, pady=4)
        tk.Button(lb, text="+ Parte", command=self.add_parts, bg="#1f6feb", fg="white", relief=tk.FLAT,
                  padx=8).pack(side=tk.LEFT)
        tk.Button(lb, text="🎹 Abrir", command=self.open_program, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=8).pack(side=tk.LEFT, padx=4)

        right = tk.Frame(body, bg="#11151c", padx=10, pady=8)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        mid = tk.Frame(body, bg=BG)
        mid.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=10)
        hdr = tk.Frame(mid, bg=BG)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="PARTES", fg="#8b949e", bg=BG, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        mb = tk.Menubutton(hdr, text="⚡ Reparto rápido ▾", bg="#2b3242", fg="white", relief=tk.FLAT, padx=8,
                           activebackground="#3b4458", activeforeground="white")
        m = tk.Menu(mb, tearoff=0)
        m.add_command(label="Capas: todas las partes en el canal A1", command=lambda: self.quick("layer"))
        m.add_command(label="Canales: A1, A2, A3… (una parte por canal)", command=lambda: self.quick("channels"))
        m.add_command(label="Split: repartir el teclado entre las partes", command=lambda: self.quick("split"))
        mb.config(menu=m)
        mb.pack(side=tk.RIGHT)
        self.tv = ttk.Treeview(mid, columns=("n", "prog", "ch", "keys", "lvl"), show="headings", selectmode="browse")
        for c, t, w, a in (("n", "Parte", 45, "center"), ("prog", "Programa", 150, "w"), ("ch", "Canal MIDI", 80, "center"),
                           ("keys", "Teclado", 100, "center"), ("lvl", "Nivel", 50, "center")):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=w, anchor=a)
        self.tv.pack(fill=tk.BOTH, expand=True)
        self.tv.bind("<<TreeviewSelect>>", self._on_select)

        tk.Label(right, text="PARTE", fg="#8b949e", bg="#11151c", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        notes = [note_name(n) for n in range(128)]
        rows = (("Programa", "prog"), ("Canal MIDI", "ch"), ("Nota baja", "lo"), ("Nota alta", "hi"))
        self.w = {}
        for r, (lab, key) in enumerate(rows, start=1):
            tk.Label(right, text=lab, fg="#e6edf3", bg="#11151c").grid(row=r, column=0, sticky="w", pady=3)
            vals = {"prog": [], "ch": AKM_CHANNELS, "lo": notes, "hi": notes}[key]
            cmb = ttk.Combobox(right, state="readonly", values=vals, width=20 if key == "prog" else 8, height=20)
            cmb.grid(row=r, column=1, sticky="w", padx=6)
            cmb.bind("<<ComboboxSelected>>", lambda e: self._apply())
            self.w[key] = cmb
        tk.Label(right, text="Nivel", fg="#e6edf3", bg="#11151c").grid(row=5, column=0, sticky="w", pady=3)
        self.v_lvl = tk.IntVar(value=100)
        tk.Scale(right, from_=0, to=100, orient=tk.HORIZONTAL, variable=self.v_lvl, length=170, bg="#11151c",
                 fg="#e6edf3", highlightthickness=0, troughcolor="#2b3242",
                 command=lambda v: self._apply()).grid(row=5, column=1, sticky="w", padx=6)
        bb = tk.Frame(right, bg="#11151c")
        bb.grid(row=6, column=0, columnspan=2, sticky="w", pady=(12, 0))
        tk.Button(bb, text="🗑 Quitar parte", command=self.del_part, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=8).pack(side=tk.LEFT)
        tk.Label(right, text="Los programas deben estar en la misma carpeta que el multi (con sus WAV). "
                            "Al enviar al disco se suben todos juntos; en el sampler, carga el multi y "
                            "cargará sus programas.", fg="#6e7681", bg="#11151c", font=("Segoe UI", 8),
                 wraplength=280, justify=tk.LEFT).grid(row=7, column=0, columnspan=2, sticky="w", pady=(14, 0))

        bot = tk.Frame(self, bg=BAR)
        bot.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_status = tk.Label(bot, text="", fg="#8b949e", bg=BAR, font=("Segoe UI", 9))
        self.lbl_status.pack(side=tk.LEFT, padx=12)
        for text, cmd, color in (("Cerrar", self.close, "#2b3242"),
                                 ("Guardar y enviar a disco →", self.save_send, "#1f6feb"),
                                 ("💾 Guardar AKM", self.save, "#238636")):
            tk.Button(bot, text=text, command=cmd, bg=color, fg="white", relief=tk.FLAT, padx=12, pady=5,
                      font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(0, 10), pady=8)

    def _update_title(self):
        self.title(f"Multi — {self.v_name.get().strip() or '?'}{' *' if self.dirty else ''}")

    def _touch(self):
        self.dirty = True
        self._update_title()

    def refresh(self):
        progs = self._programs()
        self.lst.delete(*self.lst.get_children())
        for p in progs:
            self.lst.insert("", tk.END, iid=p, text=f"🎹 {p}")
        self.w["prog"].config(values=progs)
        self.tv.delete(*self.tv.get_children())
        for i, p in enumerate(self.parts):
            self.tv.insert("", tk.END, iid=str(i), values=(i + 1, p["program"], AKM_CHANNELS[p["channel"] % 32],
                                                          f"{note_name(p['lo'])} – {note_name(p['hi'])}", p["level"]))
        if self.cur is not None and self.cur < len(self.parts):
            self.tv.selection_set(str(self.cur))
        self.kb.ranges = [(p["lo"], p["hi"], ProgramBuilder.COLORS[i % 6], i == self.cur)
                          for i, p in enumerate(self.parts)]
        self.kb.draw()
        missing = sorted({p["program"] for p in self.parts if p["program"].upper() not in progs})
        txt = f"{len(self.parts)} / {AKM_PARTS} parte(s)"
        if missing:
            txt += f"  ·  ⚠ faltan: {', '.join(missing[:4])}"
        self.lbl_status.config(text=txt, fg="#f85149" if missing else "#8b949e")

    def _on_select(self, _e=None):
        sel = self.tv.selection()
        self.cur = int(sel[0]) if sel else None
        if self.cur is None:
            return
        p = self.parts[self.cur]
        self._loading = True
        self.w["prog"].set(p["program"])
        self.w["ch"].current(p["channel"] % 32)
        self.w["lo"].current(p["lo"])
        self.w["hi"].current(p["hi"])
        self.v_lvl.set(p["level"])
        self._loading = False

    def _apply(self):
        if getattr(self, "_loading", False) or self.cur is None:
            return
        p = self.parts[self.cur]
        if self.w["prog"].get():
            p["program"] = self.w["prog"].get()
        p["channel"] = max(0, self.w["ch"].current())
        lo, hi = self.w["lo"].current(), self.w["hi"].current()
        p["lo"], p["hi"] = min(lo, hi), max(lo, hi)
        p["level"] = int(self.v_lvl.get())
        self._touch()
        self.refresh()

    def _program_data(self, name):
        cache = self.__dict__.setdefault("_prog_cache", {})
        if name not in cache:
            path = next((e.path for e in os.scandir(self.folder) if e.is_file() and e.name.lower().endswith(".akp")
                         and AkaiS5000USB.norm_name(e.name) == AkaiS5000USB.norm_name(name)), None)
            kgs = []
            if path:
                try:
                    with open(path, "rb") as f:
                        kgs = akp_parse_full(f.read())["keygroups"]
                except Exception:
                    kgs = []
            cache[name] = kgs
        return cache[name]

    def _note_on(self, n, vel=127, ch=None):
        """Suena como el sampler: las partes del canal recibido (o todas si se toca con el raton) cuyo
        rango incluye la nota, mezcladas con su nivel."""
        hits = [i for i, p in enumerate(self.parts)
                if p["lo"] <= n <= p["hi"] and (ch is None or p["channel"] % 16 == ch)]
        self.tv.selection_set([str(i) for i in hits])
        if not hits:
            self.lbl_midi.config(text=f"{note_name(n)}: " + (tr("ninguna parte en el canal") + f" A{ch + 1}"
                                                              if ch is not None else tr("ninguna parte")))
            return
        items, names = [], []
        for i in hits:
            p = self.parts[i]
            k, _z = program_zone_for(self._program_data(p["program"]), n, vel)
            if not k:
                continue
            for z in k["zones"]:
                if not (z["vlo"] <= vel <= z["vhi"]):
                    continue
                wav = find_pc_wav_for_ref(self.folder, z["sample"])
                if not wav:
                    continue
                root = 60
                try:
                    with open(wav, "rb") as f:
                        root = wav_info(f.read()).get("root") or 60
                except OSError:
                    pass
                items.append((wav, root if z.get("track", True) else n, z["semis"], z["cents"], z["pan"],
                              p["level"] / 100))
            names.append(p["program"])
        self.lbl_midi.config(text=f"{note_name(n)}  vel {vel}: " + (", ".join(names) or tr("sin samples")))
        if items:
            try:
                wav = self.app.zone_renderer.render(tuple(items), n, vel)
            except Exception as ex:
                self.app.log(f"No se pudo tocar la nota: {ex}")
                return
            self.app.note_player.play(" + ".join(names), wav, n)

    def _midi(self, on, n, vel, ch):
        self.kb.set_pressed(n, on)
        if on:
            self._note_on(n, vel, ch)
        else:
            self.app.note_player.off(n)

    def add_parts(self):
        sel = list(self.lst.selection())
        if not sel:
            messagebox.showinfo("Multi", "Selecciona uno o varios programas de la lista.", parent=self)
            return
        for p in sel:
            if len(self.parts) >= AKM_PARTS:
                break
            self.parts.append({"program": p, "channel": 0, "lo": 21, "hi": 127, "level": 100})
        self.cur = len(self.parts) - 1
        self._touch()
        self.refresh()

    def del_part(self):
        if self.cur is not None:
            del self.parts[self.cur]
            self.cur = None
            self._touch()
            self.refresh()

    def open_program(self):
        sel = self.lst.selection()
        if sel:
            path = os.path.join(self.folder, sel[0] + ".AKP")
            real = next((e.path for e in os.scandir(self.folder) if e.name.upper() == sel[0] + ".AKP"), path)
            ProgramBuilder(self.app, self.folder, akp_path=real)

    def quick(self, mode):
        n = len(self.parts)
        if not n:
            return
        for i, p in enumerate(self.parts):
            if mode == "layer":
                p["channel"], p["lo"], p["hi"] = 0, 21, 127
            elif mode == "channels":
                p["channel"] = i % 32
            else:
                p["channel"] = 0
                p["lo"] = 21 + i * (107 // n)
                p["hi"] = 127 if i == n - 1 else 21 + (i + 1) * (107 // n) - 1
        self._touch()
        self.refresh()

    def _write(self):
        name = self.v_name.get().strip()
        if not name:
            messagebox.showwarning("Multi", "Escribe un nombre para el multi.", parent=self)
            return None
        if not self.parts:
            messagebox.showwarning("Multi", "El multi no tiene ninguna parte.", parent=self)
            return None
        path = os.path.join(self.folder, akai_safe_name(name + ".AKM"))
        if os.path.exists(path) and os.path.normcase(path) != os.path.normcase(self.akm_path or "") and \
                not messagebox.askyesno("Multi", f"Ya existe {os.path.basename(path)}. ¿Reemplazarlo?", parent=self):
            return None
        with open(path, "wb") as f:
            f.write(akm_build(self.parts))
        self.akm_path = path
        self.dirty = False
        self._update_title()
        self.app.log(f"Multi guardado: {path} ({len(self.parts)} parte(s))")
        if os.path.normcase(self.folder) == os.path.normcase(self.app.pc_dir):
            self.app.refresh_pc_list()
        return path

    def save(self):
        if self._write():
            self.lbl_status.config(text=tr("Guardado ✓") + f"  {os.path.basename(self.akm_path)}", fg="#3fb950")

    def save_send(self):
        app = self.app
        if not app.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.", parent=self)
            return
        path = self._write()
        if not path:
            return
        if not app.deps_on:
            app.toggle_deps()
        app.pc_dir = self.folder
        app.pc_filter.set("")
        app.refresh_pc_list()
        sel = [iid for iid in app.tree_pc.get_children()
               if os.path.normcase(app.tree_pc.item(iid, "tags")[1]) == os.path.normcase(path)]
        app.tree_pc.selection_set(sel)
        app.update()
        app.upload_and_save_disk()

    def close(self):
        if self.dirty and not messagebox.askyesno("Multi", "Hay cambios sin guardar. ¿Cerrar de todos modos?",
                                                  parent=self):
            return
        self.destroy()


# =====================================================================
#  PANTALLA REMOTA DEL SAMPLER (como el panel remoto de ak.Sys / S56K Editor)
#  - Pantalla: orden USB 01 00 (la misma que usa aksy, proyecto libre): el sampler responde con el
#    mapa de bits del LCD (1 bit por pixel, MSB primero) y un bloque corto de estado del panel.
#  - Teclas: SysEx seccion &20 "Front Panel Control" (documentada por Akai): 01 pulsar, 02 soltar,
#    03 rueda de datos, 04 texto ASCII.
# =====================================================================
PANEL_KEYS = {
    "MULTI": 68, "FX": 64, "SAMPLE": 66, "PROGRAM": 67, "RECORD": 65, "UTILITIES": 69, "SAVE": 70, "LOAD": 71,
    **{f"F{i}": 71 + i for i in range(1, 17)},
    **{str(d): 88 + d for d in range(10)},
    "WINDOW": 103, "MARK": 104, "JUMP": 105, "EXIT": 106, "ENTER": 107, "LEFT": 100, "RIGHT": 101,
    "PLUS": 99, "MINUS": 98,
}
_LCD_GEOMETRIES = {9600: (320, 240), 1860: (248, 60), 19200: (320, 480), 4800: (320, 120)}


def lcd_geometry(n: int):
    if n in _LCD_GEOMETRIES:
        return _LCD_GEOMETRIES[n]
    for w in (320, 256, 248, 240, 160):
        if (n * 8) % w == 0 and 16 <= n * 8 // w <= 480:
            return w, n * 8 // w
    return None


def _akai_get_lcd(self, timeout_ms: int = 1200):
    """Pide la pantalla al sampler. Devuelve (bytes_de_pixeles, bytes_de_estado) o None.
    Se lee en paquetes de 64 bytes para no perder datos si el ultimo trozo no llega como paquete corto."""
    if self.dev is None:
        return None
    with self.lock:
        try:
            self.dev.write(EP_OUT, b"\x01\x00", timeout=1000)
        except Exception as ex:
            self.trace_line("!!", f"LCD: error al pedir la pantalla: {ex}")
            raise
        pix = bytearray()
        ctrl = b""
        t_end = time.time() + timeout_ms / 1000
        first = True
        while time.time() < t_end:
            try:
                pkt = bytes(self.dev.read(EP_IN, 64, timeout=400 if first else 120))
            except usb.core.USBTimeoutError:
                if pix:
                    break       # fin de la imagen sin bloque de estado
                continue
            if pkt == BUSY_BYTES:
                continue
            if not pix and pkt[:3] == b"\xf0\x47\x5e":
                # respuesta SysEx atrasada de otra orden: no es la pantalla, se ignora
                self.trace_line("<-", f"LCD: se ignora una respuesta atrasada {pkt[:12].hex(' ')}")
                continue
            first = False
            if len(pkt) == 64:
                pix += pkt
            else:
                if not pix:     # respuesta corta sin imagen: el sampler no la ha aceptado
                    self.trace_line("<-", f"LCD: respuesta inesperada {pkt[:16].hex(' ')}")
                    return None
                ctrl = pkt
                break
        if not pix:
            self.trace_line("!!", "LCD: el sampler no envio la pantalla")
            return None
        return bytes(pix), ctrl


AkaiS5000USB.get_lcd = _akai_get_lcd


def lcd_to_ppm(pix: bytes, w: int, h: int, on=(225, 240, 245), off=(13, 22, 30), lsb_first=None) -> bytes:
    # El S5000 (320x240) envia el pixel de la izquierda en el bit 0 de cada byte; el Z48 (248x60) en el bit 7.
    if lsb_first is None:
        lsb_first = (w, h) != (248, 60)
    on_b, off_b = bytes(on), bytes(off)
    order = range(8) if lsb_first else range(7, -1, -1)
    lut = [b"".join(on_b if (v >> i) & 1 else off_b for i in order) for v in range(256)]
    need = w * h // 8
    body = b"".join(lut[b] for b in pix[:need].ljust(need, b"\x00"))
    return f"P6 {w} {h} 255\n".encode() + body


_LCD_BITS = {lsb: [bytes(((v >> i) & 1) for i in (range(8) if lsb else range(7, -1, -1))) for v in range(256)]
             for lsb in (False, True)}


class RemotePanel(tk.Frame):
    """Pantalla del S5000 en el PC y control remoto de su panel frontal (pestaña SAMPLER de la ventana principal)."""
    POLL_MS = 350

    def __init__(self, parent, app):
        super().__init__(parent, bg="#181c24")
        self.app = app
        self._active = False       # solo se pide la pantalla con la pestaña visible
        self._placeholder = None
        self.geom = None
        self.photo = None
        self.zoom = 2
        self._q = queue.Queue()
        self._stop = threading.Event()
        self._kick = threading.Event()
        self._fail = 0
        self._dumped = False
        self._build()
        self._cmdq = queue.Queue()
        self._held = set()
        self._click_key = None
        self._redraw_key = None    # tecla de modo a pulsar al volver a la pestaña (memoria cambiada por USB)
        threading.Thread(target=self._cmd_loop, daemon=True).start()
        self._thr = threading.Thread(target=self._poll_loop, daemon=True)
        self._thr.start()
        self.after(60, self._consume)

    # ---------------------------------------------------------------- UI
    def _build(self):
        BG, BAR = "#181c24", "#11151c"
        mid = tk.Frame(self, bg=BG)
        mid.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        right = tk.Frame(mid, bg=BG)
        right.pack(side=tk.RIGHT, fill=tk.Y, padx=(10, 4))
        tk.Frame(mid, bg="#30363d", width=1).pack(side=tk.RIGHT, fill=tk.Y)   # separador, como en S56K
        self.lbl_state = tk.Label(right, text=tr("Sin conectar"), fg="#8b949e", bg=BG, font=("Segoe UI", 9),
                                  anchor="w")
        self.lbl_state.pack(fill=tk.X, pady=(2, 0))
        self.v_live = tk.BooleanVar(value=True)
        self._live = True   # copia para el hilo de sondeo (no puede leer variables de Tk)

        def live_changed():
            self._live = bool(self.v_live.get())
            self._kick.set()
        opt = tk.Frame(right, bg=BG)
        opt.pack(fill=tk.X)
        tk.Checkbutton(opt, text="Actualizar en directo", variable=self.v_live, bg=BG, fg="#e6edf3",
                       selectcolor="#0d1117", activebackground=BG, activeforeground="#e6edf3",
                       command=live_changed).pack(side=tk.LEFT)
        tk.Button(opt, text="📷", command=self.save_image, bg="#2b3242", fg="white", relief=tk.FLAT,
                  padx=6).pack(side=tk.RIGHT)
        centre = tk.Frame(mid, bg=BG)
        centre.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        row = tk.Frame(centre, bg=BG)
        row.pack(expand=True)
        lf = tk.Frame(row, bg=BG)
        lf.pack(side=tk.LEFT, fill=tk.Y)
        self.cv = tk.Canvas(row, bg="#0d161e", width=640, height=480, highlightthickness=2,
                            highlightbackground="#30363d")
        self.cv.pack(side=tk.LEFT, padx=8)
        rf = tk.Frame(row, bg=BG)
        rf.pack(side=tk.LEFT, fill=tk.Y)
        self._fbtns = []
        for i in range(8):
            for frame, n in ((lf, i + 1), (rf, i + 9)):
                b = self._key_button(frame, f"F{n}", f"F{n}", width=4)
                b.pack(expand=True, pady=4)
                self._fbtns.append(b)
        self._fbtn = {f"F{i + 1}": b for i, b in enumerate(sorted(self._fbtns, key=lambda b: int(b.cget("text")[1:])))}
        self.cv.bind("<MouseWheel>", self._wheel)
        self.cv.bind("<Button-4>", lambda e: self.wheel(1))
        self.cv.bind("<Button-5>", lambda e: self.wheel(-1))
        self.cv.create_text(320, 240, text=tr("Esperando la pantalla del sampler…"), fill="#8b949e",
                            font=("Segoe UI", 12), tags="msg")

        modes = tk.Frame(centre, bg=BG)
        modes.pack(fill=tk.X, pady=(8, 0))
        self._mode_btns = {}
        for label, key in (("Multi", "MULTI"), ("Program", "PROGRAM"), ("FX", "FX"), ("Sampler", "SAMPLE"),
                           ("Record", "RECORD"), ("Utilities", "UTILITIES"), ("Save", "SAVE"), ("Load", "LOAD")):
            b = self._key_button(modes, label, key, width=10)
            b.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
            self._mode_btns[key] = b
        self.lbl_hint = tk.Label(centre, text="", fg="#8b949e", bg=BG, font=("Segoe UI", 9), anchor="w")
        self.lbl_hint.pack(fill=tk.X, pady=(6, 0))
        self._bits = None          # pantalla actual como 0/1 por pixel
        self._hover = None
        self._wheel_sign = int(load_config().get("remote_wheel_sign", 1) or 1)   # se autocorrige
        self._pending_sel = None   # (fila_destino, x0, x1, clics, intentos)
        self.cv.bind("<Motion>", self._on_motion)
        self.cv.bind("<Leave>", lambda e: self._set_hover(None))
        self.cv.bind("<Button-1>", self._remote_click)
        self.cv.bind("<ButtonRelease-1>", self._remote_release)

        # columna derecha: texto, rueda, cursor, teclado numerico
        def head(t):
            tk.Label(right, text=t, fg="#58a6ff", bg=BG, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(8, 2))
        head("TEXTO")
        self.v_text = tk.StringVar()
        self.v_type = tk.BooleanVar(value=True)
        tk.Checkbutton(right, text="Escribir con el teclado del PC", variable=self.v_type, bg=BG, fg="#e6edf3",
                       selectcolor="#0d1117", activebackground=BG, activeforeground="#e6edf3").pack(anchor="w")
        tk.Label(right, text="Cuando el sampler pida un nombre, escribe directamente:\nletras y números van al sampler, "
                            "Retroceso borra\ny Intro confirma. Esta caja sirve para pegar texto.",
                 fg="#6e7681", bg=BG, font=("Segoe UI", 8), justify=tk.LEFT).pack(anchor="w", pady=(0, 4))
        ent = tk.Entry(right, textvariable=self.v_text, width=24, bg="#0d1117", fg="#e6edf3",
                       insertbackground="#e6edf3", relief=tk.FLAT)
        ent.pack(fill=tk.X, ipady=3)
        ent.bind("<Return>", lambda e: (self.send_text(), self.cv.focus_set(), "break")[2])
        self._ent = ent
        tk.Button(right, text="Enviar nombre + Enter", command=self.send_text, bg="#2b3242", fg="white",
                  relief=tk.FLAT).pack(fill=tk.X, pady=3)
        head("RUEDA DE DATOS")
        wf = tk.Frame(right, bg=BG)
        wf.pack(fill=tk.X)
        for txt, d in (("−−", -8), ("−", -1), ("+", 1), ("++", 8)):
            tk.Button(wf, text=txt, command=lambda d=d: self.wheel(d), bg="#2b3242", fg="white", relief=tk.FLAT,
                      width=4).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=1)
        tk.Label(right, text="Rueda del ratón sobre la pantalla (Ctrl = rápido)", fg="#6e7681", bg=BG,
                 font=("Segoe UI", 8)).pack(anchor="w")
        head("CURSOR")
        cf = tk.Frame(right, bg=BG)
        cf.pack(fill=tk.X)
        self._key_button(cf, "◀", "LEFT", width=8).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=1)
        self._key_button(cf, "▶", "RIGHT", width=8).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=1)
        head("TECLADO")
        kp = tk.Frame(right, bg=BG)
        kp.pack()
        grid = (("7", "8", "9", "WINDOW"), ("4", "5", "6", "EXIT"), ("1", "2", "3", "ENTER"),
                ("MINUS", "0", "PLUS", "MARK"), (None, None, None, "JUMP"))
        names = {"WINDOW": "Window", "EXIT": "Exit", "ENTER": "Enter/Play", "MINUS": "−", "PLUS": "+",
                 "MARK": "Mark", "JUMP": "Jump"}
        for r, rowk in enumerate(grid):
            for c, k in enumerate(rowk):
                if k:
                    self._key_button(kp, names.get(k, k), k, width=9 if c == 3 else 4).grid(row=r, column=c, padx=2, pady=2)
        tk.Label(right, text="Enter/Play: mantenlo pulsado para escuchar.\n"
                            "Teclas del PC: flechas = cursor, Intro = Enter,\nEsc = Exit, RePág/AvPág = rueda.",
                 fg="#6e7681", bg=BG, font=("Segoe UI", 8), justify=tk.LEFT).pack(anchor="w", pady=(10, 0))
        for seq, key in (("<Left>", "LEFT"), ("<Right>", "RIGHT"), ("<Escape>", "EXIT")):
            self.cv.bind(seq, lambda e, k=key: self.tap(k))
        def ret_down(e):
            if self.focus_get() is ent or "ENTER" in self._held:
                return
            self.key("ENTER", True)

        def ret_up(e):
            if "ENTER" in self._held:
                self.key("ENTER", False)
        self.cv.bind("<KeyPress-Return>", ret_down)
        self.cv.bind("<KeyRelease-Return>", ret_up)
        self.cv.bind("<KeyPress>", self._on_key, add="+")
        self.cv.bind("<Prior>", lambda e: self.wheel(1))
        self.cv.bind("<Next>", lambda e: self.wheel(-1))

    def _key_button(self, parent, label, key, width=6):
        b = tk.Button(parent, text=label, bg="#2b3242", fg="white", relief=tk.FLAT, width=width, pady=3)
        b.bind("<ButtonPress-1>", lambda e, k=key: self.key(k, True))
        b.bind("<ButtonRelease-1>", lambda e, k=key: self.key(k, False))
        return b

    # ---------------------------------------------------------------- envio de teclas
    def _send(self, item, data):
        """Las ordenes del panel van a una cola y se envian en orden (importante al escribir rapido)."""
        self._cmdq.put((item, bytes(data)))

    def _cmd_loop(self):
        while not self._stop.is_set():
            try:
                item, data = self._cmdq.get(timeout=0.3)
            except queue.Empty:
                continue
            try:
                self.app.akai.sysex_cmd(0x20, item, data, timeout_ms=1500)
            except Exception as ex:
                self._q.put(("err", str(ex)))
            if self._cmdq.empty():
                self._kick.set()   # refrescar la pantalla en cuanto se procese

    def _remote_click(self, e):
        self.cv.focus_set()
        p = self._xy(e)
        sk = self._softkey_at(*p) if p else None
        if sk:   # tecla de la pantalla: se mantiene pulsada mientras se mantenga el boton del raton
            self._click_key = sk[0]
            self.key(sk[0], True)
            return
        self._on_click(e)

    def _remote_release(self, e):
        if self._click_key:
            self.key(self._click_key, False)
            self._click_key = None

    def key(self, name, down):
        # Mientras haya una tecla mantenida (p. ej. ENTER/PLAY para escuchar) no se pide la pantalla:
        # la peticion de pantalla corta la tecla mantenida en el sampler.
        if down:
            self._held.add(name)
        else:
            self._held.discard(name)
        self._send(0x01 if down else 0x02, [PANEL_KEYS[name]])
        if down and name in getattr(self, "_mode_btns", {}):
            self._mark_mode(name)

    def _mark_mode(self, name):
        for k, b in self._mode_btns.items():
            b.config(bg="#1f6feb" if k == name else "#2b3242")

    # ---------------------------------------------------------------- raton sobre la pantalla
    def _xy(self, e):
        if not self._bits or not self.geom:
            return None
        x, y = int(self.cv.canvasx(e.x)) // self.zoom, int(self.cv.canvasy(e.y)) // self.zoom
        w, h = self.geom
        return (x, y) if 0 <= x < w and 0 <= y < h else None

    def _px(self, x, y):
        return self._bits[y * self.geom[0] + x]

    def _vrun(self, x, y, y_lo, y_hi):
        """Longitud del trazo vertical que pasa por (x,y) dentro de [y_lo,y_hi]: (arriba, abajo)."""
        if not self._px(x, y):
            return None
        t = y
        while t > y_lo and self._px(x, t - 1):
            t -= 1
        bt = y
        while bt < y_hi and self._px(x, bt + 1):
            bt += 1
        return t, bt

    def _softkey_at(self, x, y):
        """Si (x,y) cae dentro de una caja de tecla de funcion (pegada al borde izquierdo o derecho
        de la pantalla) devuelve (nombre_F, caja)."""
        w, h = self.geom
        band = h // 8
        y_lo, y_hi = max(0, y - band), min(h - 1, y + band)
        win = self._side_window(x, y)
        if win:   # ventana lateral del sampler (p. ej. CLOSE WINDOW / Loop Lock / Play Mode): una opcion por fila
            return win
        box = self._filled_box(x, y)
        if box:   # tecla activa (dibujada en video inverso, p. ej. PLAY LOOP sonando)
            x0, y0, x1, y1 = box
        else:
            box = self._outlined_box(x, y, y_lo, y_hi)
            if not box:
                return None
            x0, y0, x1, y1 = box
        wide_ok = w * (0.7 if (x0 <= w * 0.05 or x1 >= w * 0.95) else 0.36)   # p. ej. el nombre (F1)
        if x1 - x0 < 14 or x1 - x0 > wide_ok or y1 - y0 > band:
            return None
        # botones de ventanas emergentes (OK, CANCEL...) que no tocan el borde: la tecla F es la de su fila
        # en el lado mas cercano
        col = 0 if (x0 + x1) // 2 < w // 2 else 8
        r = min(7, ((y0 + y1) // 2) // band)
        return f"F{r + 1 + col}", (x0, y0, x1, y1)

    def _side_window(self, x, y):
        """Ventana enmarcada pegada a un lado de la pantalla, mas alta que una fila de teclas. Dentro, cada
        fila corresponde a su tecla F aunque la opcion no tenga caja. Devuelve (nombre_F, caja_del_texto) o None."""
        w, h = self.geom
        band = h // 8
        need = int(band * 1.5)

        def frame(step):
            xx = x + step
            while 0 <= xx < w:
                r = self._vrun(xx, y, 0, h - 1)
                if r and r[1] - r[0] >= need:
                    return xx, r
                xx += step
            return None
        L, R = frame(-1), frame(1)
        if not L or not R:
            return None
        x0, x1 = L[0], R[0]
        if x1 - x0 < 30 or x1 - x0 > w * 0.40:
            return None
        if x0 <= w * 0.08:
            col = 0
        elif x1 >= w * 0.92:
            col = 8
        else:
            return None
        r = min(7, y // band)
        ys, xs = [], []
        for yy in range(max(L[1][0], R[1][0]) + 2, min(L[1][1], R[1][1]) - 1):
            if yy // band != r:
                continue
            for xx in range(x0 + 2, x1 - 1):
                if self._px(xx, yy):
                    ys.append(yy)
                    xs.append(xx)
        if len(xs) < 6:
            return None
        return f"F{r + 1 + col}", (min(xs), min(ys), max(xs), max(ys))

    def _filled_box(self, x, y):
        """Caja rellena (texto en negativo) que contiene (x,y): (x0,y0,x1,y1) o None.
        Filas de la barra = filas muy encendidas alrededor del raton (las letras en negativo dejan huecos,
        pero el texto normal enciende mucho menos)."""
        w, h = self.geom
        xa, xb = max(0, x - 20), min(w, x + 21)

        def fill(yy):
            return sum(self._px(xx, yy) for xx in range(xa, xb)) / max(1, xb - xa)
        if fill(y) < 0.5:
            return None
        y0 = y
        while y0 > 0 and fill(y0 - 1) >= 0.5 and y - y0 < 30:
            y0 -= 1
        y1 = y
        while y1 < h - 1 and fill(y1 + 1) >= 0.5 and y1 - y < 30:
            y1 += 1
        if y1 - y0 < 6 or max(fill(y0), fill(y1)) < 0.75:
            return None
        x0, x1 = x, x
        for yy in range(y0, y1 + 1):     # la fila mas larga de la barra marca su anchura
            l = x
            while l > 0 and self._px(l - 1, yy):
                l -= 1
            r = x
            while r < w - 1 and self._px(r + 1, yy):
                r += 1
            x0, x1 = min(x0, l), max(x1, r)
        return x0, y0, x1, y1

    def _outlined_box(self, x, y, y_lo, y_hi):
        w, h = self.geom

        def border(step):
            xx = x
            while 0 <= xx < w:
                r = self._vrun(xx, y, y_lo, y_hi)
                if r and r[1] - r[0] >= 10:
                    return xx, r
                xx += step
            return None
        L, R = border(-1), border(1)
        if not L or not R:
            return None
        x0, x1 = L[0], R[0]
        y0, y1 = max(L[1][0], R[1][0]), min(L[1][1], R[1][1])
        # una caja de verdad tiene lineas arriba y abajo (los trazos de letras grandes, no)
        span = range(x0 + 2, x1 - 1)

        def line(yy):
            return 0 <= yy < h and sum(self._px(xx, yy) for xx in span) >= 0.8 * len(span)
        if x1 - x0 < 8 or not any(line(y0 + d) for d in (-1, 0, 1)) or not any(line(y1 + d) for d in (-1, 0, 1)):
            return None
        # incluir el borde doble/sombra de la caja
        while x0 > 0 and self._px(x0 - 1, (y0 + y1) // 2):
            x0 -= 1
        while x1 < w - 1 and self._px(x1 + 1, (y0 + y1) // 2):
            x1 += 1
        return x0, y0, x1, y1

    def _find_bar(self, x):
        """Barra resaltada (linea invertida de una lista) en la columna x: (y0, y1, x0, x1) o None."""
        w, h = self.geom
        xa, xb = max(0, x - 60), min(w, x + 60)
        rows = [yy for yy in range(h) if sum(self._px(xx, yy) for xx in range(xa, xb)) >= 0.6 * (xb - xa)]
        if not rows:
            return None
        groups, cur = [], [rows[0]]
        for yy in rows[1:]:
            if yy == cur[-1] + 1:
                cur.append(yy)
            else:
                groups.append(cur)
                cur = [yy]
        groups.append(cur)
        bars = [g for g in groups if 6 <= len(g) <= 14]
        if len(bars) != 1:
            return None
        b0, b1 = bars[0][0], bars[0][-1]
        x0 = x1 = x
        while x0 > 0 and self._px(x0 - 1, b0):
            x0 -= 1
        while x1 < w - 1 and self._px(x1 + 1, b0):
            x1 += 1
        if x1 - x0 < 40 or not self._px(x, b0):
            return None
        return b0, b1, x0, x1

    def _set_hover(self, hv):
        self.cv.delete("hover")
        for b in self._fbtn.values():
            b.config(bg="#2b3242", fg="white")
        self._hover = hv
        if hv is None:
            self.lbl_hint.config(text="")
            return
        z = self.zoom
        if hv[0] == "key":
            x0, y0, x1, y1 = hv[2]
            self.cv.create_rectangle(x0 * z - 4, y0 * z - 4, x1 * z + 5, y1 * z + 5, outline="#39c5cf", width=3,
                                     tags="hover")
            self._fbtn[hv[1]].config(bg="#39c5cf", fg="black")
            self.lbl_hint.config(text=f"{hv[1]}  ·  " + tr("Clic para seleccionar  ·  Rueda para cambiar el valor"))
        else:
            self.lbl_hint.config(text=tr("Clic para elegir esta línea  ·  Rueda para cambiar el valor"))

    def _on_motion(self, e):
        p = self._xy(e)
        if not p:
            return self._set_hover(None)
        sk = self._softkey_at(*p)
        if sk:
            if not (self._hover and self._hover[0] == "key" and self._hover[1] == sk[0]):
                self._set_hover(("key", sk[0], sk[1]))
        elif self._list_info(*p):
            self._set_hover(("list",))
        else:
            self._set_hover(None)

    def _list_info(self, x, y):
        """Lista con una linea resaltada bajo el raton: (centro_barra, paso, indice_clic, x0, x1) o None."""
        w, h = self.geom
        bar = self._find_bar(x)
        if not bar:
            return None
        b0, b1, x0, x1 = bar
        if not (x0 <= x <= x1):
            return None
        # lineas de texto en la misma columna para medir el paso entre lineas
        starts, inside = [], False
        for yy in range(h):
            if b0 - 1 <= yy <= b1 + 1:
                inside = False
                continue
            ink = any(self._px(xx, yy) for xx in range(x0 + 3, x1 - 2, 1))
            if ink and not inside:
                starts.append(yy)
            inside = ink
        diffs = sorted(d for d in (b - a for a, b in zip(starts, starts[1:])) if b1 - b0 + 1 <= d <= 24)
        pitch = diffs[len(diffs) // 2] if diffs else b1 - b0 + 3
        mid = (b0 + b1) / 2
        idx = round((y - mid) / pitch)
        # la linea pulsada debe pertenecer a una serie regular de lineas pegada a la barra
        step = 1 if idx > 0 else -1
        for k in range(step, idx + step, step) if idx else ():
            if not any(abs(s0 - (b0 + k * pitch)) <= 2 for s0 in starts):
                return None
        if idx == 0 and not any(abs(s0 - (b0 + pitch)) <= 2 or abs(s0 - (b0 - pitch)) <= 2 for s0 in starts):
            return None
        return mid, pitch, idx, x0, x1

    def _on_click(self, e):
        p = self._xy(e)
        if not p:
            return
        sk = self._softkey_at(*p)
        if sk:
            self.tap(sk[0])
            return
        li = self._list_info(*p)
        if li and li[2]:
            mid, pitch, idx, x0, x1 = li
            self._pending_sel = (mid, pitch, (x0 + x1) // 2, idx, 0, 0)
            self._wheel_n(idx * self._wheel_sign)

    def _wheel_n(self, n):
        """Gira la rueda n clics (puede ser mas de 8)."""
        left = abs(n)
        d = 0 if n > 0 else 1
        while left > 0:
            k = min(8, left)
            self._send(0x03, [d, k])
            left -= k

    def _check_selection(self):
        """Tras elegir una linea con el raton: si la barra se movio al reves, se invierte el sentido
        de la rueda (se guarda) y se corrige el movimiento."""
        ps, self._pending_sel = self._pending_sel, None
        if not ps:
            return
        mid, pitch, xm, idx, fixed, frames = ps
        bar = self._find_bar(xm)
        if not bar:
            return
        moved = round(((bar[0] + bar[1]) / 2 - mid) / pitch)
        if moved == 0:
            if frames < 3:   # la pantalla aun no refleja el giro
                self._pending_sel = (mid, pitch, xm, idx, fixed, frames + 1)
            return
        if not fixed and (moved > 0) != (idx > 0):
            self._wheel_sign = -self._wheel_sign
            try:
                cfg = load_config()
                cfg["remote_wheel_sign"] = self._wheel_sign
                save_config(cfg)
            except Exception:
                pass
            self._wheel_n((idx - moved) * self._wheel_sign)

    def tap(self, name):
        self._send(0x01, [PANEL_KEYS[name]])
        self._send(0x02, [PANEL_KEYS[name]])

    def wheel(self, clicks):
        d = 0 if clicks > 0 else 1
        n = max(1, min(8, abs(clicks)))
        self._send(0x03, [d, n])

    def _wheel(self, e):
        step = 8 if e.state & 0x0004 else 1
        self.wheel(step if e.delta > 0 else -step)

    def send_text(self):
        txt = self.v_text.get()
        if not txt:
            return
        for ch in txt:
            if 32 <= ord(ch) < 127:
                self._send(0x04, [ord(ch)])
        self._send(0x04, [13])
        self.v_text.set("")

    def _on_key(self, e):
        """Teclado del PC -> teclado ASCII del sampler (como un teclado conectado al S5000)."""
        if not self.v_type.get() or self.focus_get() is self._ent:
            return None
        if e.state & 0x0004 or e.state & 0x20000:   # Ctrl / Alt: atajos, no texto
            return None
        if e.keysym == "BackSpace":
            self._send(0x04, [8])
            return "break"
        if e.keysym == "Delete":
            self._send(0x04, [127])
            return "break"
        ch = e.char
        if ch and len(ch) == 1 and 32 <= ord(ch) < 127:
            self._send(0x04, [ord(ch)])
            return "break"
        return None

    # ---------------------------------------------------------------- pantalla
    def _poll_loop(self):
        while not self._stop.is_set():
            self._kick.wait(self.POLL_MS / 1000)
            self._kick.clear()
            if self._stop.is_set():
                break
            app = self.app
            if self._held or not self._cmdq.empty():
                continue
            if not self._active or not self._live or not app.connected or app._job is not None or app._bg_busy:
                continue
            try:
                r = app.akai.get_lcd()
            except Exception as ex:
                self._q.put(("err", str(ex)))
                try:
                    app.akai.recover_bus()
                except Exception:
                    pass
                time.sleep(1.0)
                continue
            self._q.put(("frame", r))

    def _consume(self):
        try:
            while True:
                kind, val = self._q.get_nowait()
                if kind == "err":
                    self.lbl_state.config(text=f"⚠ {val}", fg="#f85149")
                    self._fail += 1
                elif val is None:
                    self._fail += 1
                    self.lbl_state.config(text=tr("El sampler no ha enviado la pantalla (reintentando…)"), fg="#d29922")
                    if self._fail == 5:
                        self.app.log("Pantalla remota: el sampler no responde a la petición de pantalla. "
                                     "Las teclas siguen funcionando; revisa la traza USB.")
                else:
                    self._fail = 0
                    self._show(*val)
        except queue.Empty:
            pass
        want = None if (self.app.connected and self.geom) else ("off" if not self.app.connected else "wait")
        if want != self._placeholder:
            self._draw_placeholder(want)
        if self.winfo_exists():
            self.after(60, self._consume)

    def _draw_placeholder(self, kind):
        """Pantalla de bienvenida (sin conexion) o de espera, al estilo de S56K Editor."""
        self._placeholder = kind
        if kind is None:
            return
        self.geom = None
        self._bits = None
        self.photo = None
        self.cv.delete("all")
        self.cv.config(width=640, height=480)
        self.cv.create_text(320, 200, text="S5000", fill="#f2f6f9", font=("Segoe UI", 30))
        self.cv.create_text(320, 240, text=tr("PANEL REMOTO DEL SAMPLER"), fill="#39c5cf", font=("Segoe UI", 9))
        if kind == "off":
            msg = tr("Conecta el Akai S5000 por USB (arriba a la derecha)\npara ver y manejar su pantalla en directo.")
            self.lbl_state.config(text=tr("Sin conectar"), fg="#8b949e")
        else:
            msg = tr("Esperando la pantalla del sampler…")
        self.cv.create_text(320, 290, text=msg, fill="#8b949e", font=("Segoe UI", 11), justify=tk.CENTER)

    def set_active(self, on: bool):
        self._active = bool(on)
        if on:
            self.cv.focus_set()
            if self._redraw_key and getattr(self.app, "connected", False):
                self.tap(self._redraw_key)
            self._redraw_key = None
            self._kick.set()

    def request_redraw(self, key="SAMPLE"):
        """El sampler no redibuja su pantalla cuando su memoria cambia por USB (sigue mostrando
        el sample anterior o un nombre vacio). Pulsar la tecla de modo le obliga a refrescarla."""
        if self._active and getattr(self.app, "connected", False):
            self.tap(key)
            self._redraw_key = None
        else:
            self._redraw_key = key

    def _show(self, pix, ctrl):
        g = lcd_geometry(len(pix))
        if not self._dumped:   # primera trama: se guarda para poder revisar el formato si se ve mal
            self._dumped = True
            try:
                tdir = os.path.join(APP_DIR, "trazas")
                os.makedirs(tdir, exist_ok=True)
                with open(os.path.join(tdir, "s5000_pantalla_primera.bin"), "wb") as f:
                    f.write(pix + b"\n--estado--\n" + ctrl)
            except Exception:
                pass
            self.app.log(f"Pantalla remota: {len(pix)} bytes de imagen ({g[0]}×{g[1]} px)" if g else
                         f"Pantalla remota: {len(pix)} bytes con formato desconocido")
        if not g:
            self.lbl_state.config(text=f"Formato de pantalla desconocido ({len(pix)} bytes)", fg="#d29922")
            return
        w, h = g
        if self.geom != g:
            self.geom = g
            self.zoom = max(1, min(3, 640 // w, 480 // h))
            self.cv.config(width=w * self.zoom, height=h * self.zoom)
        img = tk.PhotoImage(data=lcd_to_ppm(pix, w, h))
        if self.zoom > 1:
            img = img.zoom(self.zoom)
        self.photo = img
        self.cv.delete("all")
        self.cv.create_image(0, 0, image=img, anchor="nw")
        self.lbl_state.config(text=f"● {tr('En directo')}  ·  {w}×{h}", fg="#3fb950")
        lsb = (w, h) != (248, 60)
        need = w * h // 8
        self._bits = b"".join(_LCD_BITS[lsb][b] for b in pix[:need].ljust(need, b"\x00"))
        if self._hover and self._hover[0] == "key":
            self._set_hover(self._hover)
        if self._pending_sel:
            self._check_selection()

    def save_image(self):
        if not self.photo:
            return
        p = filedialog.asksaveasfilename(parent=self, defaultextension=".png", initialfile="pantalla_s5000.png",
                                         filetypes=[("PNG", "*.png"), ("PPM", "*.ppm")])
        if p:
            try:
                self.photo.write(p, format="png" if p.lower().endswith(".png") else "ppm")
                self.app.log(f"Imagen de la pantalla guardada: {p}")
            except Exception as ex:
                messagebox.showerror("Error", str(ex), parent=self)

    def close(self):
        for k in list(self._held):
            try:
                self.app.akai.sysex_cmd(0x20, 0x02, bytes([PANEL_KEYS[k]]), timeout_ms=1500)
            except Exception:
                pass
        self._held.clear()
        self._stop.set()
        self._kick.set()


class AkaiExplorer(tk.Toplevel):
    """
    Explorador tipo Windows para los discos del Akai:
      - Arbol de discos/carpetas a la izquierda, contenido a la derecha
      - Cortar / Copiar / Pegar (Ctrl+X / Ctrl+C / Ctrl+V), Eliminar (Supr), Renombrar (F2),
        Nueva carpeta (Ctrl+Mayus+N), Actualizar (F5), Subir (Retroceso), Atras (Alt+Izq)
      - Arrastrar y soltar sobre carpetas (mover; con Ctrl pulsado = copiar)
      - Importar desde el PC / Exportar al PC, escuchar WAV (Intro o doble clic)
    Copiar/mover entre carpetas = descargar del origen + escribir en destino (0x40) + verificar.
    """

    BG = "#181c24"
    BAR = "#11151c"
    BTN = "#2b3242"

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.akai = app.akai
        self.title("Explorador Akai S5000")
        apply_app_icon(self)
        self.geometry("1080x660")
        self.configure(bg=self.BG)
        self.minsize(760, 420)

        self.loc = None            # (indice_disco, (carpetas...))
        self.history = []
        self.clipboard = None      # {"mode": "cut"/"copy", "items": [(disk_idx, parts, kind, name), ...]}
        self.node_info = {}        # iid arbol -> (disk_idx, parts)
        self._drag = None
        self._lasso = None

        self._build()
        self._bind_keys()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._load_tree_roots()
        if self.app.disks:
            start_idx = self.app.cmb_disk.current()
            if start_idx < 0 or start_idx >= len(self.app.disks):
                start_idx = 0
            start_parts = ()
            if self.akai.cur_loc and self.akai.cur_loc[1] is not None and \
                    self.akai.cur_loc[0] == self.app.disks[start_idx]["handle"]:
                start_parts = self.akai.cur_loc[1]
            self.go((start_idx, start_parts))

    # ------------------------------------------------------------------ UI
    def _btn(self, parent, text, cmd, bg=None, fg="white", bold=False):
        b = tk.Button(parent, text=text, command=cmd, bg=bg or self.BTN, fg=fg, relief=tk.FLAT, padx=8, pady=3,
                      font=("Segoe UI", 9, "bold" if bold else "normal"), activebackground="#3b4458")
        b.pack(side=tk.LEFT, padx=2)
        return b

    def _build(self):
        bar1 = tk.Frame(self, bg=self.BAR)
        bar1.pack(fill=tk.X)
        self._btn(bar1, "←", self.back)
        self._btn(bar1, "↑", self.up)
        self._btn(bar1, "⟳", self.refresh)
        self.lbl_addr = tk.Label(bar1, text="", bg="#0d1117", fg="#79c0ff", anchor="w",
                                 font=("Segoe UI", 10, "bold"), padx=8, pady=4)
        self.lbl_addr.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6, pady=6)
        self.search_var = tk.StringVar()
        self._search_suspend = False
        tk.Label(bar1, text="🔍", fg="#8b949e", bg=self.BAR).pack(side=tk.LEFT)
        self.ent_search = tk.Entry(bar1, textvariable=self.search_var, width=22, bg="#0d1117", fg="#e6edf3",
                                   insertbackground="#e6edf3", relief=tk.FLAT)
        self.ent_search.pack(side=tk.LEFT, padx=(2, 8), ipady=4)
        self.search_var.trace_add("write", lambda *a: (not self._search_suspend) and self._fill_list())

        bar2 = tk.Frame(self, bg=self.BAR)
        bar2.pack(fill=tk.X)
        self._btn(bar2, "✂ Cortar", self.cut)
        self._btn(bar2, "📋 Copiar", self.copy)
        self.btn_paste = self._btn(bar2, "📥 Pegar", self.paste, bg="#238636", bold=True)
        tk.Frame(bar2, width=10, bg=self.BAR).pack(side=tk.LEFT)
        self._btn(bar2, "✎ Renombrar", self.rename)
        self._btn(bar2, "📁 Nueva carpeta", self.new_folder)
        self._btn(bar2, "🗑 Eliminar", self.delete, bg="#da3633")
        self._btn(bar2, "☑ Todo", self.select_all)
        tk.Frame(bar2, width=10, bg=self.BAR).pack(side=tk.LEFT)
        self._btn(bar2, "▶ Escuchar", self.play, bg="#2ea043")
        self._btn(bar2, "⏹", self.app.stop_audio, bg="#da3633")
        self._btn(bar2, "⬆ Importar del PC", self.import_from_pc, bg="#1f6feb")
        self._btn(bar2, "⬇ Exportar al PC", self.export_to_pc, bg="#8957e5")

        paned = tk.PanedWindow(self, orient=tk.HORIZONTAL, bg=self.BG, sashwidth=5, bd=0)
        paned.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        left = tk.Frame(paned, bg=self.BG)
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        sb1 = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb1.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb1.pack(side=tk.RIGHT, fill=tk.Y)
        paned.add(left, minsize=200, width=290)

        right = tk.Frame(paned, bg=self.BG)
        self.lst = ttk.Treeview(right, columns=("type",), show="tree headings", selectmode="extended")
        self.sort_lst = TreeSorter(self.lst, {"#0": ("Nombre", "name"), "type": ("Tipo", "text")}, "explorer")
        self.lst.column("#0", width=480)
        self.lst.column("type", width=110, anchor="center")
        self.lst.tag_configure("drop", background="#1f6feb")
        self.lst.tag_configure("cutitem", foreground="#8b949e")
        sb2 = ttk.Scrollbar(right, orient=tk.VERTICAL, command=self.lst.yview)
        self.lst.configure(yscrollcommand=sb2.set)
        self.lst.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb2.pack(side=tk.RIGHT, fill=tk.Y)
        paned.add(right, minsize=300)

        status = tk.Frame(self, bg=self.BAR)
        status.pack(fill=tk.X)
        self.lbl_status = tk.Label(status, text="", bg=self.BAR, fg="#8b949e", anchor="w", font=("Segoe UI", 9))
        self.lbl_status.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8, pady=4)
        self.lbl_pct = tk.Label(status, text="", bg=self.BAR, fg="#d29922", font=("Segoe UI", 9, "bold"))
        self.lbl_pct.pack(side=tk.RIGHT, padx=8)
        self.pb = ttk.Progressbar(status, orient=tk.HORIZONTAL, length=280, mode="determinate",
                                  maximum=100, style="Akai.Horizontal.TProgressbar")
        self.pb.pack(side=tk.RIGHT, padx=4, pady=4)
        self.btn_stop = tk.Button(status, text="⏹ Detener", command=self.app.job_request_stop, bg="#da3633",
                                  fg="white", relief=tk.FLAT, padx=8, font=("Segoe UI", 9, "bold"))
        self.btn_pause = tk.Button(status, text="⏸ Pausar", command=self.app.job_toggle_pause, bg="#d29922",
                                   fg="black", relief=tk.FLAT, padx=8, font=("Segoe UI", 9, "bold"))
        self._ctl_visible = False

        self.menu = tk.Menu(self, tearoff=0, bg="#1f2430", fg="#e6edf3", activebackground="#1f6feb")

        self.tree.bind("<<TreeviewOpen>>", self._on_tree_open)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<ButtonRelease-1>", self._on_drag_release, add="+")
        self.lst.bind("<Double-1>", self._on_list_double)
        self.lst.bind("<Return>", self._on_list_double)
        self.lst.bind("<Button-3>", self._on_context_menu)
        self.lst.bind("<ButtonPress-1>", self._on_drag_press)
        self.lst.bind("<B1-Motion>", self._on_drag_motion)
        self.lst.bind("<ButtonRelease-1>", self._on_drag_release)
        self.lst.bind("<<TreeviewSelect>>", lambda e: self._update_status())

    def _bind_keys(self):
        for seq, fn in (("<Control-x>", self.cut), ("<Control-X>", self.cut),
                        ("<Control-c>", self.copy), ("<Control-C>", self.copy),
                        ("<Control-v>", self.paste), ("<Control-V>", self.paste),
                        ("<Delete>", self.delete), ("<F2>", self.rename), ("<F5>", self.refresh),
                        ("<BackSpace>", self.up), ("<Alt-Left>", self.back),
                        ("<Control-a>", self.select_all), ("<Control-A>", self.select_all),
                        ("<Control-Shift-N>", self.new_folder), ("<Control-Shift-n>", self.new_folder)):
            self.bind(seq, lambda e, f=fn: (f(), "break")[1])

    # ------------------------------------------------------------- helpers
    def busy(self) -> bool:
        if self.app._bg_busy or self.app._job is not None:
            self.lbl_status.config(text="Espera: hay una transferencia en curso…")
            return True
        return False

    def handle(self, disk_idx: int) -> int:
        return self.app.disks[disk_idx]["handle"]

    def disk_name(self, disk_idx: int) -> str:
        return self.app.disks[disk_idx]["name"]

    def addr_text(self, loc) -> str:
        di, parts = loc
        return f"{self.disk_name(di)} :\\ " + " \\ ".join(parts)

    def nav(self, loc):
        self.akai.nav_to(self.handle(loc[0]), loc[1])

    def selected(self):
        out = []
        for iid in self.lst.selection():
            tags = self.lst.item(iid, "tags")
            if tags and tags[0] in ("dir", "file"):
                out.append((tags[0], tags[1]))
        return out

    def _set_status(self, text):
        self.lbl_status.config(text=text)

    def _update_status(self):
        if self.app._bg_busy:
            return
        n = len(self.lst.get_children())
        sel = len(self.selected())
        clip = ""
        if self.clipboard:
            clip = f"   |   Portapapeles: {len(self.clipboard['items'])} elemento(s) para " + \
                   ("mover" if self.clipboard["mode"] == "cut" else "copiar")
        hint = "" if sel else "   |   Varios: Ctrl+clic, Mayus+clic o arrastra desde zona vacia / columna Tipo"
        self._set_status(f"{n} elemento(s)" + (f", {sel} seleccionado(s)" if sel else "") + clip + hint)

    def show_progress(self, pct, text=""):
        if not self.winfo_exists():
            return
        if pct is None and not text:
            self.pb.stop()
            self.pb.config(mode="determinate")
            self.pb["value"] = 0
            self.lbl_pct.config(text="")
            return
        if pct is None:
            if str(self.pb.cget("mode")) != "indeterminate":
                self.pb.config(mode="indeterminate")
                self.pb.start(12)
        else:
            if str(self.pb.cget("mode")) != "determinate":
                self.pb.stop()
                self.pb.config(mode="determinate")
            self.pb["value"] = pct
        self.lbl_pct.config(text=text)

    def on_bg_end(self):
        self.show_progress(None)
        self.show_job_controls(False)

    def show_job_controls(self, visible: bool):
        if not self.winfo_exists():
            return
        if visible and not self._ctl_visible:
            self.btn_stop.pack(side=tk.RIGHT, padx=(4, 8), pady=3, before=self.lbl_pct)
            self.btn_pause.pack(side=tk.RIGHT, padx=4, pady=3, after=self.btn_stop)
            self._ctl_visible = True
        elif not visible and self._ctl_visible:
            self.btn_stop.pack_forget()
            self.btn_pause.pack_forget()
            self._ctl_visible = False
        j = self.app._job
        if visible and j:
            paused = j["pause"].is_set()
            stopping = j["stop"].is_set()
            self.btn_pause.config(text="▶ Reanudar" if paused else "⏸ Pausar",
                                  bg="#2ea043" if paused else "#d29922", fg="white" if paused else "black",
                                  state=tk.DISABLED if stopping else tk.NORMAL)
            self.btn_stop.config(state=tk.DISABLED if stopping else tk.NORMAL)

    def _status_from_worker(self, text):
        self.app._ui_queue.put(("call", lambda t=text: self.winfo_exists() and self._set_status(t)))

    # ------------------------------------------------------------- arbol
    def _load_tree_roots(self):
        self.tree.delete(*self.tree.get_children())
        self.node_info.clear()
        for di, d in enumerate(self.app.disks):
            iid = self.tree.insert("", tk.END, text=f"{disk_icon(d)} {d['name']}", open=False)
            self.node_info[iid] = (di, ())
            self.tree.insert(iid, tk.END, text="…", tags=("dummy",))

    def _find_node(self, loc):
        for iid, l in self.node_info.items():
            if l == loc:
                return iid
        return None

    def _fill_node(self, iid, folders):
        di, parts = self.node_info[iid]
        for ch in self.tree.get_children(iid):
            self.node_info.pop(ch, None)
            self.tree.delete(ch)
        for f in folders:
            cid = self.tree.insert(iid, tk.END, text=f"📁 {f}")
            self.node_info[cid] = (di, parts + (f,))
            self.tree.insert(cid, tk.END, text="…", tags=("dummy",))

    def _on_tree_open(self, _e):
        iid = self.tree.focus()
        ch = self.tree.get_children(iid)
        if len(ch) == 1 and "dummy" in self.tree.item(ch[0], "tags"):
            if self.busy():
                return
            loc = self.node_info.get(iid)
            try:
                self.config(cursor="watch")
                self.update_idletasks()
                self.nav(loc)
                self._fill_node(iid, self.akai.list_folders())
            except Exception as ex:
                self.akai.recover_bus()
                self._set_status(f"Error leyendo carpetas: {ex}")
            finally:
                self.config(cursor="")

    def _on_tree_select(self, _e):
        if getattr(self, "_syncing_tree", False):
            return
        # Esperar a que el usuario se detenga (p.ej. bajando con las flechas) antes de pedir nada al sampler
        if getattr(self, "_tree_after", None):
            self.after_cancel(self._tree_after)
        self._tree_after = self.after(250, self._tree_select_go)

    def _tree_select_go(self):
        self._tree_after = None
        sel = self.tree.selection()
        if not sel:
            return
        loc = self.node_info.get(sel[0])
        if loc and loc != self.loc:
            self.go(loc)

    # ------------------------------------------------------------- navegacion
    def go(self, loc, push=True):
        if self.busy():
            return
        try:
            self.config(cursor="watch")
            self.update_idletasks()
            self.nav(loc)
            folders = self.akai.list_folders()
            files = self.akai.list_files()
        except Exception as ex:
            self.akai.recover_bus()
            self._set_status(f"Error abriendo {self.addr_text(loc)}: {ex}")
            self.config(cursor="")
            return
        self.config(cursor="")
        if push and self.loc is not None and self.loc != loc:
            self.history.append(self.loc)
        changed = (loc != self.loc)
        self.loc = loc
        self.lbl_addr.config(text=self.addr_text(loc))
        self._listing = (folders, files)
        if changed and self.search_var.get():
            self._search_suspend = True
            self.search_var.set("")
            self._search_suspend = False
        self._fill_list()
        # Mantener el arbol al dia con lo que vemos
        node = self._find_node(loc)
        if node is not None:
            self._fill_node(node, folders)
            self._syncing_tree = True
            try:
                self.tree.item(node, open=True)
                self.tree.selection_set(node)
                self.tree.see(node)
            finally:
                self.after(50, lambda: setattr(self, "_syncing_tree", False))
        self._update_status()

    def _fill_list(self):
        """Rellena la lista con el ultimo listado leido, aplicando el filtro de busqueda."""
        if not self.loc or not hasattr(self, "_listing"):
            return
        folders, files = self._listing
        loc = self.loc
        flt = self.search_var.get().strip().lower()
        self.lst.delete(*self.lst.get_children())
        cut_names = set()
        if self.clipboard and self.clipboard["mode"] == "cut":
            cut_names = {(it[0], it[1], it[3]) for it in self.clipboard["items"]}
        for f in sorted(folders, key=str.upper):
            if flt and flt not in f.lower():
                continue
            tags = ["dir", f]
            if (loc[0], loc[1], f) in cut_names:
                tags.append("cutitem")
            self.lst.insert("", tk.END, text=f"📁  {f}", values=("Carpeta",), tags=tuple(tags))
        for f in sorted(files, key=str.upper):
            if flt and flt not in f.lower():
                continue
            ext = os.path.splitext(f)[1].upper()
            icon = "🎵" if ext == ".WAV" else ("🎹" if ext == ".AKP" else ("🎛" if ext == ".AKM" else "📄"))
            typ = {".WAV": "Sample WAV", ".AKP": "Program", ".AKM": "Multi"}.get(ext, ext[1:] or "Archivo")
            tags = ["file", f]
            if (loc[0], loc[1], f) in cut_names:
                tags.append("cutitem")
            self.lst.insert("", tk.END, text=f"{icon}  {f}", values=(typ,), tags=tuple(tags))
        self._update_status()

    def _folder_lookup(self):
        wavs = {AkaiS5000USB.norm_name(f) for f in getattr(self, "_listing", ((), ()))[1]
                if f.lower().endswith(".wav")}
        return lambda ref: AkaiS5000USB.norm_name(ref) in wavs

    def inspect(self):
        sel = [n for k, n in self.selected() if k == "file" and n.lower().endswith((".wav", ".akp"))]
        if not sel or self.busy():
            return
        name = sel[0]
        loc = self.loc
        key = ("EXP", self.handle(loc[0]), loc[1], name)
        lookup = self._folder_lookup()
        play = None if name.lower().endswith(".akp") else (lambda n, d: self.app._play_preview_bytes(n, d))
        if key in self.app._dl_cache:
            FileInspector(self.app, name, self.app._dl_cache[key], lookup=lookup, on_play=play)
            return
        self._set_status(f"Descargando '{name}' para inspeccionar…")

        def work():
            self.akai.nav_to(self.handle(loc[0]), loc[1])
            return self.akai.download_from_disk_or_ram(name)

        def done(data):
            self.app._cache_put(key, data)
            self._update_status()
            FileInspector(self.app, name, data, lookup=lookup, on_play=play)

        def fail(ex):
            self.akai.recover_bus()
            messagebox.showerror("Error", f"No se pudo leer '{name}':\n{ex}", parent=self)

        self.app.run_bg(work, done, fail)

    def refresh(self):
        if self.loc:
            self.app._cache_clear()
            self.go(self.loc, push=False)

    def back(self):
        if self.history and not self.app._bg_busy:
            self.go(self.history.pop(), push=False)

    def up(self):
        if self.loc and self.loc[1]:
            self.go((self.loc[0], self.loc[1][:-1]))

    def select_all(self):
        self.lst.selection_set(self.lst.get_children())

    def _on_list_double(self, _e=None):
        sel = self.selected()
        if not sel:
            return
        kind, name = sel[0]
        if kind == "dir":
            self.go((self.loc[0], self.loc[1] + (name,)))
        elif name.lower().endswith(".wav"):
            self.play()
        elif name.lower().endswith(".akp"):
            self.inspect()

    # ------------------------------------------------------------- portapapeles
    def _stage(self, mode):
        sel = self.selected()
        if not sel:
            return
        self.clipboard = {"mode": mode, "items": [(self.loc[0], self.loc[1], k, n) for k, n in sel]}
        # Marcar en gris lo cortado (como Windows)
        for iid in self.lst.get_children():
            tags = [t for t in self.lst.item(iid, "tags") if t != "cutitem"]
            if mode == "cut" and iid in self.lst.selection():
                tags.append("cutitem")
            self.lst.item(iid, tags=tuple(tags))
        self._update_status()

    def cut(self):
        self._stage("cut")

    def copy(self):
        self._stage("copy")

    def paste(self, target=None):
        if not self.clipboard:
            self._set_status("El portapapeles esta vacio.")
            return
        target = target or self.loc
        self._transfer(self.clipboard["items"], self.clipboard["mode"], target, from_clipboard=True)

    # ------------------------------------------------------------- copiar / mover (nucleo)
    def _transfer(self, items, mode, target, from_clipboard=False):
        if self.busy():
            return
        td, tp = target
        todo = []
        for (sd, sp, kind, name) in items:
            same_folder = (sd == td and sp == tp)
            if same_folder:
                continue  # pegar en la misma carpeta: nada que hacer
            if kind == "dir" and sd == td and tp[:len(sp) + 1] == sp + (name,):
                messagebox.showerror("No permitido", f"No se puede {'mover' if mode == 'cut' else 'copiar'} "
                                                     f"la carpeta '{name}' dentro de si misma.", parent=self)
                return
            todo.append((sd, sp, kind, name))
        if not todo:
            self._set_status("Origen y destino son la misma carpeta: nada que hacer.")
            return

        # Conflictos en destino
        try:
            self.nav(target)
            dst_files = {AkaiS5000USB.norm_name(f) + os.path.splitext(f)[1].upper() for f in self.akai.list_files()}
            dst_dirs = {d.upper() for d in self.akai.list_folders()}
        except Exception as ex:
            self.akai.recover_bus()
            messagebox.showerror("Error", f"No se pudo leer el destino:\n{ex}", parent=self)
            return
        clashes = [n for (_, _, k, n) in todo
                   if (k == "file" and AkaiS5000USB.norm_name(n) + os.path.splitext(n)[1].upper() in dst_files)]
        overwrite = False
        if clashes:
            ans = messagebox.askyesnocancel(
                "Archivos existentes",
                f"{len(clashes)} archivo(s) ya existen en el destino:\n\n" +
                "\n".join(f"  • {c}" for c in clashes[:10]) + ("\n  ..." if len(clashes) > 10 else "") +
                "\n\n¿Reemplazarlos?\n(Si = reemplazar, No = omitirlos, Cancelar = no hacer nada)", parent=self)
            if ans is None:
                return
            overwrite = ans
        verb = "Moviendo" if mode == "cut" else "Copiando"
        dest_txt = self.addr_text(target)
        self.app.log(f"{verb} {len(todo)} elemento(s) a {dest_txt}...")

        stats = {"files": 0, "skipped": 0}
        app = self.app

        def count_files(sd, sp, kind, name):
            if kind == "file":
                return 1
            inner = sp + (name,)
            self.akai.nav_to(self.handle(sd), inner)
            sub_dirs = self.akai.list_folders()
            n = len(self.akai.list_files())
            for d in sub_dirs:
                n += count_files(sd, inner, "dir", d)
            return n

        def copy_file(sd, sp, name, td_, tp_):
            app.job_file(phases=2)
            try:
                return _copy_file(sd, sp, name, td_, tp_)
            finally:
                app.job_file_done()

        def _copy_file(sd, sp, name, td_, tp_):
            if not name.lower().endswith((".wav", ".akp")) and self.akai.disk_get_ok is False:
                self.app._usb_log(f"  Omitido '{name}': en este disco solo se pueden copiar .WAV y .AKP.")
                stats["skipped"] += 1
                return False
            self._status_from_worker(f"{verb} {name}  →  {self.addr_text((td_, tp_))}")
            self.akai.nav_to(self.handle(td_), tp_)
            existing = [f for f in self.akai.list_files()
                        if AkaiS5000USB.norm_name(f) == AkaiS5000USB.norm_name(name)
                        and os.path.splitext(f)[1].upper() == os.path.splitext(name)[1].upper()]
            if existing and not overwrite:
                stats["skipped"] += 1
                return False
            self.akai.nav_to(self.handle(sd), sp)
            app.job_phase(0)
            data = self.akai.download_from_disk_or_ram(name)
            self.akai.nav_to(self.handle(td_), tp_)
            for ex_name in existing:
                self.akai.delete_file(ex_name)
            app.job_phase(1)
            self.akai.put_file_to_disk(data, name)
            if not self.akai.wait_file_on_disk(name):
                raise RuntimeError(f"'{name}' no aparece en el destino tras copiarlo.")
            stats["files"] += 1
            return True

        def copy_tree(sd, sp, name, td_, tp_):
            self.akai.nav_to(self.handle(td_), tp_)
            if name.upper() not in {d.upper() for d in self.akai.list_folders()}:
                self.akai.create_folder(name)
            src = sp + (name,)
            self.akai.nav_to(self.handle(sd), src)
            sub_dirs = self.akai.list_folders()
            sub_files = self.akai.list_files()
            ok = True
            for f in sub_files:
                ok = copy_file(sd, src, f, td_, tp_ + (name,)) and ok
            for d in sub_dirs:
                ok = copy_tree(sd, src, d, td_, tp_ + (name,)) and ok
            return ok

        def work():
            app.job_start(None)
            self._status_from_worker("Calculando el numero de archivos…")
            app.job_total(sum(count_files(*it) for it in todo) or 1)
            try:
                run_items()
            except OperationCancelled:
                stats["cancelled"] = True
            return stats

        def run_items():
            for (sd, sp, kind, name) in todo:
                if kind == "file":
                    copied = copy_file(sd, sp, name, td, tp)
                    if mode == "cut" and copied:
                        self._status_from_worker(f"Borrando original {name}")
                        self.akai.nav_to(self.handle(sd), sp)
                        self.akai.delete_file(name)
                else:
                    complete = copy_tree(sd, sp, name, td, tp)
                    if mode == "cut":
                        if complete:
                            self._status_from_worker(f"Borrando carpeta original {name}")
                            self._delete_tree(sd, sp, name)
                        else:
                            self.app._usb_log(f"  '{name}': no se borra el original (hubo archivos omitidos).")

        def done(st):
            msg = f"{'Movidos' if mode == 'cut' else 'Copiados'} {st['files']} archivo(s)"
            if st["skipped"]:
                msg += f", {st['skipped']} omitido(s)"
            if st.get("cancelled"):
                if mode == "cut":
                    msg = (f"⏹ Detenido por el usuario. {st['files']} archivo(s) ya estan en el destino. "
                           "Lo que no se llego a mover sigue en el origen (una carpeta a medio mover "
                           "se conserva completa en el origen)")
                else:
                    msg = "⏹ Detenido por el usuario. " + msg
            self.app.log(msg + ".")
            if from_clipboard and mode == "cut":
                self.clipboard = None
            self.app._cache_clear()
            self.go(self.loc, push=False)
            self._set_status(msg + ".")

        def fail(ex):
            self.akai.recover_bus()
            self.app.log(f"Error {verb.lower()}: {ex}")
            messagebox.showerror("Error", f"{verb} se interrumpio:\n{ex}\n\n"
                                          "Los originales que no se llegaron a copiar no se han borrado.", parent=self)
            self.go(self.loc, push=False)

        self.app.run_bg(work, done, fail)

    def _delete_tree(self, disk_idx, parts, name):
        """Borra una carpeta con todo su contenido (se ejecuta en el hilo de trabajo)."""
        inner = parts + (name,)
        self.akai.nav_to(self.handle(disk_idx), inner)
        for f in self.akai.list_files():
            self.akai.delete_file(f)
        for d in self.akai.list_folders():
            self._delete_tree(disk_idx, inner, d)
        self.akai.nav_to(self.handle(disk_idx), parts)
        self.akai.delete_folder(name)

    # ------------------------------------------------------------- otras acciones
    def delete(self):
        sel = self.selected()
        if not sel or self.busy():
            return
        n_dirs = sum(1 for k, _ in sel if k == "dir")
        msg = f"¿Eliminar {len(sel)} elemento(s) del disco del Akai?\n\n" + \
              "\n".join(f"  • {n}" for _, n in sel[:12]) + ("\n  ..." if len(sel) > 12 else "")
        if n_dirs:
            msg += "\n\nLas carpetas se borraran CON TODO SU CONTENIDO."
        msg += "\n\nEsta accion no se puede deshacer."
        if not messagebox.askyesno("Eliminar", msg, icon="warning", parent=self):
            return
        loc = self.loc

        def work():
            self.app.job_start(len(sel))
            n_done = 0
            for kind, name in sel:
                try:
                    self.app.job_file(1)
                except OperationCancelled:
                    self.app._usb_log("⏹ Borrado detenido por el usuario.")
                    return n_done
                self._status_from_worker(f"Eliminando {name}")
                if kind == "file":
                    self.akai.nav_to(self.handle(loc[0]), loc[1])
                    self.akai.delete_file(name)
                else:
                    self._delete_tree(loc[0], loc[1], name)
                self.app._usb_log(f"Eliminado: {name}")
                self.app.job_file_done()
                n_done += 1
            return n_done

        def done(n):
            self.app._cache_clear()
            self.go(self.loc, push=False)
            self._set_status(f"{n} elemento(s) eliminados.")

        def fail(ex):
            self.akai.recover_bus()
            messagebox.showerror("Error al eliminar", str(ex), parent=self)
            self.go(self.loc, push=False)

        self.app.run_bg(work, done, fail)

    def rename(self):
        sel = self.selected()
        if len(sel) != 1 or self.busy():
            return
        kind, old = sel[0]
        if kind == "file":
            stem, ext = os.path.splitext(old)
            new = simpledialog.askstring("Renombrar", f"Nuevo nombre para '{old}' (sin extension):",
                                         initialvalue=stem, parent=self)
            if not new:
                return
            safe = "".join(c if c.isalnum() or c in ("_", "-", " ") else "_" for c in new).strip()[:16].upper()
        else:
            new = simpledialog.askstring("Renombrar carpeta", f"Nuevo nombre para la carpeta '{old}':",
                                         initialvalue=old, parent=self)
            if not new:
                return
            safe = "".join(c if c.isalnum() or c in ("_", "-", " ", ".") else "_" for c in new).strip()[:16].upper()
        if not safe:
            return
        try:
            self.nav(self.loc)
            if kind == "file":
                self.akai.rename_file(old, safe)
            else:
                self.akai.rename_folder(old, safe)
            self.app.log(f"Renombrado '{old}' -> '{safe}'")
        except Exception as ex:
            self.akai.recover_bus()
            messagebox.showerror("Error al renombrar", str(ex), parent=self)
        self.app._cache_clear()
        self.go(self.loc, push=False)

    def new_folder(self):
        if not self.loc or self.busy():
            return
        name = simpledialog.askstring("Nueva carpeta", "Nombre de la carpeta (max. 16 caracteres):",
                                      initialvalue="NUEVA CARPETA", parent=self)
        if not name:
            return
        safe = "".join(c if c.isalnum() or c in ("_", "-", " ") else "_" for c in name).strip()[:16].upper()
        if not safe:
            return
        try:
            self.nav(self.loc)
            self.akai.create_folder(safe)
            self.app.log(f"Carpeta creada: {safe}")
        except Exception as ex:
            self.akai.recover_bus()
            messagebox.showerror("Error", str(ex), parent=self)
        self.go(self.loc, push=False)

    def play(self):
        sel = [n for k, n in self.selected() if k == "file" and n.lower().endswith(".wav")]
        if not sel or self.busy():
            return
        name = sel[0]
        loc = self.loc
        key = ("EXP", self.handle(loc[0]), loc[1], name)
        self.app.stop_audio()
        if key in self.app._dl_cache:
            self.app._play_preview_bytes(name, self.app._dl_cache[key])
            return
        self._set_status(f"Descargando {name} para escuchar…")

        def confirm(mb, t_load, t_xfer):   # sample grande: avisar antes de pasar minutos transfiriendo
            return self.app._ask_ui(lambda: self.app._ask_big_preview(name, mb, t_load, t_xfer))

        def work():
            self.akai.nav_to(self.handle(loc[0]), loc[1])
            return self.akai.download_from_disk_or_ram(name, confirm=confirm)

        def done(data):
            self.app._cache_put(key, data)
            self.app._play_preview_bytes(name, data)
            self._set_status(f"▶ {name}")

        def fail(ex):
            if isinstance(ex, PreviewCancelled):
                if ex.kept:
                    self._set_status(f"'{name}' se queda en la memoria del Akai: escúchalo en la pestaña SAMPLER.")
                    self.app._remote.request_redraw("SAMPLE")
                    self.app.show_tab("sampler")
                else:
                    self._set_status(f"Escucha de '{name}' cancelada.")
                return
            self.akai.recover_bus()
            messagebox.showerror("Error al escuchar", str(ex), parent=self)

        self.app.run_bg(work, done, fail)

    def import_from_pc(self):
        if not self.loc or self.busy():
            return
        paths = filedialog.askopenfilenames(
            parent=self, title="Importar al Akai",
            filetypes=[("Audio y programas Akai", "*.wav *.WAV *.akp *.AKP"), ("Todos", "*.*")])
        if not paths:
            return
        loc = self.loc
        try:
            self.nav(loc)
            existing = {f.upper(): f for f in self.akai.list_files()}
        except Exception as ex:
            self.akai.recover_bus()
            messagebox.showerror("Error", str(ex), parent=self)
            return
        names = self.app.expand_pc_deps(list(paths))
        clashes = [n for _, n in names if n.upper() in existing]
        overwrite = False
        if clashes:
            ans = messagebox.askyesnocancel("Archivos existentes",
                                            f"{len(clashes)} archivo(s) ya existen aqui. ¿Reemplazarlos?",
                                            parent=self)
            if ans is None:
                return
            overwrite = ans

        def work():
            n = 0
            to_do = [(p, a) for p, a in names if not (a.upper() in existing and not overwrite)]
            self.app.job_start(len(to_do) or 1)
            for p, ak_name in to_do:
                try:
                    self.app.job_file(1)
                except OperationCancelled:
                    self.app._usb_log("⏹ Importacion detenida por el usuario.")
                    break
                self._status_from_worker(f"Importando {ak_name}")
                raw = clean_wav_bytes(p) if p.lower().endswith(".wav") else open(p, "rb").read()
                self.akai.nav_to(self.handle(loc[0]), loc[1])
                if ak_name.upper() in existing:
                    self.akai.delete_file(existing[ak_name.upper()])
                self.akai.put_file_to_disk(raw, ak_name)
                if not self.akai.wait_file_on_disk(ak_name):
                    raise RuntimeError(f"'{ak_name}' no aparece en el disco tras importarlo.")
                self.app._ui_queue.put(("call", lambda k=("EXP", self.handle(loc[0]), loc[1], ak_name), d=raw:
                                        self.app._cache_put(k, d)))
                self.app.job_file_done()
                n += 1
            return n

        def done(n):
            self.app.log(f"Importados {n} archivo(s) en {self.addr_text(loc)}")
            self.go(self.loc, push=False)
            self._set_status(f"Importados {n} archivo(s).")

        def fail(ex):
            self.akai.recover_bus()
            messagebox.showerror("Error al importar", str(ex), parent=self)
            self.go(self.loc, push=False)

        self.app.run_bg(work, done, fail)

    def export_to_pc(self):
        sel = self.selected()
        if not sel or self.busy():
            return
        dest = filedialog.askdirectory(parent=self, title="Exportar al PC: elige carpeta",
                                       initialdir=self.app.pc_dir)
        if not dest:
            return
        loc = self.loc

        exported = set()

        def export_file(parts, name, pc_dir):
            self.app.job_file(1)
            key = (parts, AkaiS5000USB.norm_name(name) + os.path.splitext(name)[1].upper())
            if key in exported:  # ya exportado como dependencia de un program
                self.app.job_file_done()
                return
            exported.add(key)
            self._status_from_worker(f"Exportando {name}")
            self.akai.nav_to(self.handle(loc[0]), parts)
            data = self.akai.download_from_disk_or_ram(name)
            with open(os.path.join(pc_dir, name), "wb") as f:
                f.write(data)
            stats_exp["n"] += 1
            self.app.job_file_done()
            if self.app.deps_on and name.lower().endswith(".akp"):
                refs = akp_sample_refs(data)
                self.akai.nav_to(self.handle(loc[0]), parts)
                here = {AkaiS5000USB.norm_name(f): f for f in self.akai.list_files() if f.lower().endswith(".wav")}
                todo = []
                for ref in refs:
                    fname = here.get(AkaiS5000USB.norm_name(ref))
                    if fname and (parts, AkaiS5000USB.norm_name(fname) + ".WAV") not in exported:
                        todo.append(fname)
                missing = [r for r in refs if AkaiS5000USB.norm_name(r) not in here]
                self.app._usb_log(f"Dependencias de '{name}': {len(todo)} sample(s) mas a exportar" +
                                  (f" (no estan en la carpeta: {', '.join(missing)})" if missing else ""))
                self.app.job_add(len(todo))
                for fname in todo:
                    export_file(parts, fname, pc_dir)

        def count_tree(parts, name):
            inner = parts + (name,)
            self.akai.nav_to(self.handle(loc[0]), inner)
            sub_dirs = self.akai.list_folders()
            n = len(self.akai.list_files())
            for d in sub_dirs:
                n += count_tree(inner, d)
            return n

        def export_tree(parts, name, pc_dir):
            out = os.path.join(pc_dir, name)
            os.makedirs(out, exist_ok=True)
            inner = parts + (name,)
            self.akai.nav_to(self.handle(loc[0]), inner)
            sub_dirs = self.akai.list_folders()
            sub_files = self.akai.list_files()
            n = 0
            for f in sub_files:
                export_file(inner, f, out)
                n += 1
            for d in sub_dirs:
                n += export_tree(inner, d, out)
            return n

        def work():
            n = 0
            self.app.job_start(None)
            self._status_from_worker("Calculando el numero de archivos…")
            self.app.job_total(sum(1 if k == "file" else count_tree(loc[1], nm) for k, nm in sel) or 1)
            try:
                return run_export(n)
            except OperationCancelled:
                self.app._usb_log("⏹ Exportacion detenida por el usuario.")
                return stats_exp["n"]

        stats_exp = {"n": 0}

        def run_export(n):
            for kind, name in sel:
                if kind == "file":
                    export_file(loc[1], name, dest)
                    n += 1
                else:
                    n += export_tree(loc[1], name, dest)
            return stats_exp["n"]

        def done(n):
            self.app.log(f"Exportados {n} archivo(s) a {dest}")
            self._set_status(f"Exportados {n} archivo(s) a {dest}")
            if os.path.normcase(os.path.abspath(dest)) == os.path.normcase(os.path.abspath(self.app.pc_dir)):
                self.app.refresh_pc_list()

        def fail(ex):
            self.akai.recover_bus()
            messagebox.showerror("Error al exportar", str(ex), parent=self)

        self.app.run_bg(work, done, fail)

    # ------------------------------------------------------------- menu contextual
    def _on_context_menu(self, e):
        row = self.lst.identify_row(e.y)
        if row and row not in self.lst.selection():
            self.lst.selection_set(row)
        sel = self.selected()
        m = self.menu
        m.delete(0, tk.END)
        if sel:
            kind, name = sel[0]
            if len(sel) == 1 and kind == "dir":
                m.add_command(label="Abrir", command=self._on_list_double)
            if any(k == "file" and n.lower().endswith(".wav") for k, n in sel):
                m.add_command(label="▶ Escuchar", command=self.play)
            if len(sel) == 1 and kind == "file" and name.lower().endswith((".wav", ".akp")):
                m.add_command(label="🔍 Inspeccionar", command=self.inspect)
            m.add_separator()
            m.add_command(label="Cortar            Ctrl+X", command=self.cut)
            m.add_command(label="Copiar            Ctrl+C", command=self.copy)
            if self.clipboard and len(sel) == 1 and kind == "dir":
                m.add_command(label=f"Pegar dentro de '{name}'",
                              command=lambda n=name: self.paste((self.loc[0], self.loc[1] + (n,))))
            m.add_separator()
            m.add_command(label="Renombrar        F2", command=self.rename, state=tk.NORMAL if len(sel) == 1 else tk.DISABLED)
            m.add_command(label="Eliminar          Supr", command=self.delete)
            m.add_separator()
            m.add_command(label="⬇ Exportar al PC…", command=self.export_to_pc)
        else:
            m.add_command(label="Pegar              Ctrl+V", command=self.paste,
                          state=tk.NORMAL if self.clipboard else tk.DISABLED)
            m.add_command(label="Nueva carpeta", command=self.new_folder)
            m.add_command(label="⬆ Importar del PC…", command=self.import_from_pc)
            m.add_separator()
            m.add_command(label="Actualizar        F5", command=self.refresh)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    # ------------------------------------------------------------- arrastrar y soltar
    def _on_drag_press(self, e):
        self.lst.focus_set()
        row = self.lst.identify_row(e.y)
        col = self.lst.identify_column(e.x)
        region = self.lst.identify_region(e.x, e.y)
        if region in ("heading", "separator"):
            self._drag = None
            return
        # Seleccion por "lazo" como en Windows: pinchar en zona vacia o en la columna Tipo y arrastrar
        if not row or col == "#1":
            rows = self.lst.get_children()
            ctrl = bool(e.state & 0x0004)
            anchor = rows.index(row) if row else len(rows)
            self._lasso = {"anchor": anchor, "row": row, "moved": False,
                           "base": tuple(self.lst.selection()) if ctrl else (), "y": e.y}
            self._drag = None
            if not ctrl:
                self.lst.selection_set(())
            return "break"
        self._lasso = None
        self._drag = {"x": e.x_root, "y": e.y_root, "row": row, "active": False, "keep": False} if row else None
        # Como en Windows: pulsar sobre un elemento ya seleccionado (sin Ctrl/Mayus) no deshace
        # la seleccion multiple, para poder arrastrarla entera.
        if row and row in self.lst.selection() and len(self.lst.selection()) > 1 and not (e.state & 0x0005):
            self._drag["keep"] = True
            self.lst.focus(row)
            return "break"

    def _lasso_motion(self, e):
        la = self._lasso
        if not la["moved"] and abs(e.y - la["y"]) < 4:
            return
        la["moved"] = True
        rows = self.lst.get_children()
        if not rows:
            return
        h = self.lst.winfo_height()
        if e.y < 25:
            self.lst.yview_scroll(-1, "units")
        elif e.y > h - 5:
            self.lst.yview_scroll(1, "units")
        cur = self.lst.identify_row(max(1, min(e.y, h - 2)))
        if cur:
            idx = rows.index(cur)
        elif e.y < 25:
            idx = 0
        else:
            idx = len(rows) - 1
        a = min(la["anchor"], len(rows) - 1)
        lo, hi = min(a, idx), max(a, idx)
        self.lst.selection_set(tuple(la["base"]) + tuple(rows[lo:hi + 1]))
        self._set_status(f"{len(self.lst.selection())} seleccionado(s)")

    def _on_drag_motion(self, e):
        if self._lasso:
            self._lasso_motion(e)
            return "break"
        d = self._drag
        if not d:
            return
        if not d["active"]:
            if abs(e.x_root - d["x"]) + abs(e.y_root - d["y"]) < 10:
                return
            if d["row"] not in self.lst.selection():
                self.lst.selection_set(d["row"])
            d["items"] = [(self.loc[0], self.loc[1], k, n) for k, n in self.selected()]
            if not d["items"]:
                self._drag = None
                return
            d["active"] = True
            self.config(cursor="fleur")
        self._highlight_drop(e)

    def _clear_drop_highlight(self):
        for iid in self.lst.get_children():
            tags = self.lst.item(iid, "tags")
            if "drop" in tags:
                self.lst.item(iid, tags=tuple(t for t in tags if t != "drop"))

    def _drop_target(self, e):
        """Devuelve la ubicacion destino bajo el raton (carpeta de la lista o nodo del arbol)."""
        w = self.winfo_containing(e.x_root, e.y_root)
        if w is self.lst:
            row = self.lst.identify_row(e.y_root - self.lst.winfo_rooty())
            if row:
                tags = self.lst.item(row, "tags")
                if tags and tags[0] == "dir" and row not in self.lst.selection():
                    return (self.loc[0], self.loc[1] + (tags[1],)), row
        elif w is self.tree:
            row = self.tree.identify_row(e.y_root - self.tree.winfo_rooty())
            if row and row in self.node_info:
                return self.node_info[row], None
        return None, None

    def _highlight_drop(self, e):
        self._clear_drop_highlight()
        target, row = self._drop_target(e)
        if row:
            self.lst.item(row, tags=tuple(self.lst.item(row, "tags")) + ("drop",))
        copy_mode = bool(e.state & 0x0004)
        self._set_status(("Copiar" if copy_mode else "Mover") + " aqui" if target else
                         "Suelta sobre una carpeta (Ctrl = copiar)")

    def _on_drag_release(self, e):
        la = self._lasso
        if la:
            self._lasso = None
            if not la["moved"] and la["row"]:
                # Clic simple en la columna Tipo: seleccionar esa fila (o alternarla con Ctrl)
                if e.state & 0x0004:
                    self.lst.selection_toggle(la["row"])
                else:
                    self.lst.selection_set(la["row"])
                    self.lst.focus(la["row"])
            self._update_status()
            return "break"
        d = self._drag
        self._drag = None
        if d and not d.get("active"):
            if d.get("keep") and d.get("row"):
                self.lst.selection_set(d["row"])  # fue un clic normal, no un arrastre
            return
        if not d:
            return
        self.config(cursor="")
        target, _row = self._drop_target(e)
        self._clear_drop_highlight()
        if not target:
            self._update_status()
            return
        mode = "copy" if (e.state & 0x0004) else "cut"
        self._transfer(d["items"], mode, target)

    # ------------------------------------------------------------- cierre
    def close(self):
        if self.app._bg_busy:
            if not messagebox.askyesno("Transferencia en curso",
                                       "Hay una transferencia en curso. Se completara en segundo plano.\n"
                                       "¿Cerrar el explorador igualmente?", parent=self):
                return
        self.app._explorer = None
        self.destroy()
        self.app.on_explorer_closed()


class S5000ManagerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        apply_app_icon(self)
        self.title(f"S5000 Manager {APP_BUILD} — Explorador Independiente PC <-> Akai S5000 (USB)")
        # tamaño para que quepa la pantalla del sampler (pestaña SAMPLER) sin recortes
        # ventana normal (no maximizada): recuerda el tamaño y la posicion de la ultima vez
        sh, sw = self.winfo_screenheight(), self.winfo_screenwidth()
        geo = load_config().get("window_geometry")
        ok = False
        if geo:
            m = _re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", geo)
            if m and int(m.group(1)) >= 1100 and int(m.group(2)) >= 700:
                self.geometry(geo)
                ok = True
        if not ok:
            w, h = min(1500, sw - 40), min(900, max(760, sh - 80))
            self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        self.minsize(1100, 700)
        self.configure(bg="#181c24")

        self.akai = AkaiS5000USB(logger=self._usb_log)
        self.akai.progress_cb = self._on_progress
        self.akai.blackbox_dir = os.path.join(APP_DIR, "trazas")
        self.connected = False
        self.disks = []
        # Carpeta del PC al abrir: la fijada con el boton 📌 (si sigue existiendo) o la carpeta personal
        start_dir = load_config().get("pc_start_dir", "")
        self.pc_dir = start_dir if start_dir and os.path.isdir(start_dir) else os.path.expanduser("~")
        self.clipboard_akai = []
        self._dl_cache = {}
        self._ui_queue = queue.Queue()
        self._progress_state = None
        self._progress_last_ui = 0.0
        self._bg_busy = False
        self._explorer = None
        self._job = None  # progreso global de una operacion con varios archivos
        cfg = load_config()
        self.deps_on = bool(cfg.get("deps", True))
        self.s56k_path = cfg.get("s56k_path", r"E:\SOFT\S56K-Editor-0.12.9-win64\S56K-Editor.exe")
        self._s56k_proc = None
        self._preview_tmp_file = os.path.join(tempfile.gettempdir(), "s5000_preview_tmp.wav")
        self.loop_play = load_config().get("loop_play", True)
        self._play_loop_info = None
        self.midi = MidiInput()
        self.midi_pc_sound = load_config().get("midi_pc_sound", True)
        self.midi_listeners, self.midi_monitors = [], []
        self._midi_focus = None
        self.note_player = NotePlayer(self)
        self.audio = AudioEngine(self)
        self.zone_renderer = ZoneRenderer()

        self._build_ui()
        self.refresh_pc_list()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind_all("<F1>", lambda e: self.show_help())
        self.after(100, self._pump_ui)
        port = load_config().get("midi_in", "")
        if port and self.midi.available:
            try:
                self.midi.open(port)
                self.log(f"🎹 Teclado MIDI: {port}")
            except Exception as ex:
                self.log(f"MIDI: {ex}")
            self._update_midi_button()
        self.after(10, self._midi_poll)

    # --- Teclado MIDI ---
    def _midi_poll(self):
        try:
            while True:
                st, d1, d2 = self.midi.q.get_nowait()
                self.midi_event(st, d1, d2)
        except queue.Empty:
            pass
        self.after(8, self._midi_poll)

    def midi_event(self, st, d1, d2):
        kind = st & 0xF0
        if kind == 0x90 and d2 == 0:
            kind = 0x80
        if kind not in (0x80, 0x90):
            return
        for m in list(self.midi_monitors):
            try:
                m(st, d1, d2)
            except Exception:
                pass
        alive = [(w, cb) for w, cb in self.midi_listeners if w.winfo_exists()]
        target = next((cb for w, cb in alive if w is self._midi_focus), None) or (alive[-1][1] if alive else None)
        if target:
            self._from_midi = True
            try:
                target(kind == 0x90, d1, d2, st & 0x0F)
            except Exception as ex:
                self.log(f"MIDI: {ex}")
            finally:
                self._from_midi = False

    def set_midi_port(self, name: str):
        cfg = load_config()
        cfg["midi_in"] = name
        save_config(cfg)
        try:
            if name:
                self.midi.open(name)
                self.log(f"🎹 Teclado MIDI: {name}")
            else:
                self.midi.close()
                self.log("MIDI desactivado")
        except Exception as ex:
            self.midi.close()
            messagebox.showerror("MIDI", str(ex))
        self._update_midi_button()

    def _update_midi_button(self):
        b = getattr(self, "btn_midi", None)
        if b is not None and b.winfo_exists():
            b.config(text=f"🎹 MIDI: {self.midi.port_name[:18]}" if self.midi.port_name else "🎹 MIDI",
                     bg="#238636" if self.midi.port_name else "#2b3242")

    def _update_audio_button(self):
        b = getattr(self, "btn_audio", None)
        if b is None:
            return
        a = self.audio
        if a.active():
            short = a.api.replace("Windows ", "")
            b.config(text=f"🔊 {short}", bg="#1f6feb")
        else:
            b.config(text="🔊 Audio", bg="#2b3242")

    def _on_close(self):
        try:
            if self.state() == "normal":
                cfg = load_config()
                cfg["window_geometry"] = self.geometry()
                save_config(cfg)
        except Exception:
            pass
        rem = getattr(self, "_remote", None)
        if rem is not None:
            rem.close()
        self.midi.close()
        try:
            self.audio.close()
        except Exception:
            pass
        self.akai.stop_trace()
        exp = getattr(self, "_explorer", None)
        if exp is not None and exp.winfo_exists():
            exp.destroy()
        self.stop_audio()
        if self.connected:
            self.akai.disconnect()
        self.destroy()

    def _build_ui(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background="#1f2430", foreground="#e6edf3", fieldbackground="#1f2430", rowheight=24)
        style.configure("Treeview.Heading", background="#2b3242", foreground="#ffffff", font=("Segoe UI", 9, "bold"))
        self.configure(bg="#181c24")

        # Barra superior
        top = tk.Frame(self, bg="#11151c", height=54)
        top.pack(fill=tk.X)
        if THEME == "formal":
            tk.Frame(top, bg=FORMAL["accent"], width=3, height=26).pack(side=tk.LEFT, padx=(16, 10), pady=12)
            tk.Label(top, text="S5000", fg="#f2f6f9", bg="#11151c", font=("Segoe UI", 16)).pack(side=tk.LEFT)
            tk.Label(top, text=f"MANAGER  {APP_BUILD}", fg="#58a6ff", bg="#11151c", font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(10, 6), pady=(6, 0))
        else:
            tk.Label(top, text=f"S5000 MANAGER {APP_BUILD}", fg="#58a6ff", bg="#11151c", font=("Segoe UI", 14, "bold")).pack(side=tk.LEFT, padx=16, pady=10)
        self.lbl_status = tk.Label(top, text="● Desconectado (Cierra S56K Editor antes de conectar)", fg="#f85149", bg="#11151c", font=("Segoe UI", 10))
        self.lbl_status.pack(side=tk.LEFT, padx=12)
        style.configure("Akai.Horizontal.TProgressbar", troughcolor="#2b3242", background="#2ea043",
                        bordercolor="#11151c", lightcolor="#3fb950", darkcolor="#238636", thickness=14)
        if THEME == "formal":
            apply_formal_ttk(self)
        self.pb_main = ttk.Progressbar(top, orient=tk.HORIZONTAL, length=220, mode="determinate",
                                       maximum=100, style="Akai.Horizontal.TProgressbar")
        self.lbl_progress = tk.Label(top, text="", fg="#d29922", bg="#11151c", font=("Segoe UI", 10, "bold"),
                                     width=20, anchor="w")
        self.lbl_progress.pack(side=tk.LEFT, padx=(12, 6))
        self.btn_job_pause = tk.Button(top, text="⏸", command=self.job_toggle_pause, bg="#d29922", fg="black",
                                       font=("Segoe UI", 10, "bold"), relief=tk.FLAT, padx=8, width=2)
        self.btn_job_stop = tk.Button(top, text="⏹", command=self.job_request_stop, bg="#da3633", fg="white",
                                      font=("Segoe UI", 10, "bold"), relief=tk.FLAT, padx=8, width=2)
        self._job_ctl_visible = False
        self._pb_visible = False

        self.btn_conn = tk.Button(top, text="Conectar Akai S5000 (USB)", command=self.toggle_connect, bg="#238636", fg="white", font=("Segoe UI", 10, "bold"), relief=tk.FLAT, padx=14, pady=6)
        self.btn_conn.pack(side=tk.RIGHT, padx=16, pady=8)
        tk.Button(top, text="🗂 Explorador Akai", command=self.open_explorer, bg="#d29922", fg="black",
                  font=("Segoe UI", 10, "bold"), relief=tk.FLAT, padx=14, pady=6).pack(side=tk.RIGHT, pady=8)
        if THEME == "formal":   # linea fina bajo la cabecera, como en S56K Editor
            tk.Frame(self, bg=FORMAL["border"], height=1).pack(fill=tk.X)

        # Pestañas, como en S56K Editor: SAMPLER (pantalla remota) y ARCHIVOS (gestor PC <-> Akai)
        tabbar = tk.Frame(self, bg="#181c24")
        tabbar.pack(fill=tk.X, padx=12, pady=(10, 0))
        self._tab_btns = {}
        for key, label in (("sampler", "SAMPLER"), ("files", "ARCHIVOS")):
            b = tk.Button(tabbar, text=label, command=lambda k=key: self.show_tab(k), relief=tk.FLAT,
                          font=("Segoe UI", 10), width=14, pady=5, bd=1, highlightthickness=1)
            b.pack(side=tk.LEFT, padx=(0, 10))
            self._tab_btns[key] = b
        tk.Frame(self, bg="#30363d", height=1).pack(fill=tk.X, padx=12, pady=(8, 0))
        self.tab_host = tk.Frame(self, bg="#181c24")
        self.tab_host.pack(fill=tk.BOTH, expand=True)
        self._remote = RemotePanel(self.tab_host, self)

        # Cuerpo principal de 3 columnas (pestaña ARCHIVOS)
        body = tk.Frame(self.tab_host, bg="#181c24")
        self._files_page = body

        # Panel Izquierdo: PC
        left = tk.LabelFrame(body, text=" ORDENADOR (PC Windows) ", fg="#79c0ff", bg="#181c24", font=("Segoe UI", 10, "bold"))
        # rejilla: PC y Akai comparten el ancho por igual y nunca se empujan fuera de la ventana
        body.grid_columnconfigure(0, weight=1, minsize=360)
        body.grid_columnconfigure(1, weight=0)
        body.grid_columnconfigure(2, weight=1, minsize=360)
        body.grid_rowconfigure(0, weight=1)
        left.grid(row=0, column=0, sticky="nsew")

        pc_bar = tk.Frame(left, bg="#181c24")
        pc_bar.pack(fill=tk.X, padx=6, pady=6)
        tk.Button(pc_bar, text="↑ Subir", command=self.pc_up, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT)
        tk.Button(pc_bar, text="📂 Elegir carpeta...", command=self.pc_browse, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT, padx=6)
        self.btn_pc_pin = tk.Button(pc_bar, text="📌", command=self.pc_pin_start, bg="#2b3242", fg="white",
                                    relief=tk.FLAT, padx=6)
        self.btn_pc_pin.pack(side=tk.LEFT, padx=(0, 6))
        btn_iso = tk.Button(pc_bar, text="💿 ISO Akai", command=self.open_akai_image, bg="#2b3242", fg="white",
                            relief=tk.FLAT, padx=8)
        btn_iso.pack(side=tk.LEFT, padx=(0, 6))
        btn_pc_del = tk.Button(pc_bar, text="🗑", command=self.pc_delete, bg="#da3633", fg="white",
                               relief=tk.FLAT, padx=6)
        btn_pc_del.pack(side=tk.LEFT, padx=(0, 6))
        Tooltip(btn_pc_del, "Eliminar del PC los archivos o carpetas seleccionados (a la Papelera) · tecla Supr")
        Tooltip(btn_iso, "Abrir una imagen de CD Akai S1000/S3000 (.iso / .img) y extraer o enviar sus programas y samples")
        Tooltip(self.btn_pc_pin, "Abrir siempre el programa en esta carpeta (pulsa otra vez para quitarlo)")
        self.pc_filter = tk.StringVar()
        ent = tk.Entry(pc_bar, textvariable=self.pc_filter, width=14, bg="#0d1117", fg="#e6edf3",
                       insertbackground="#e6edf3", relief=tk.FLAT)
        ent.pack(side=tk.RIGHT, padx=(4, 0), ipady=3)
        tk.Label(pc_bar, text="🔍", fg="#8b949e", bg="#181c24").pack(side=tk.RIGHT)
        self.pc_filter.trace_add("write", lambda *a: self.refresh_pc_list())
        self.lbl_pc_path = tk.Label(pc_bar, text=self.pc_dir, fg="#8b949e", bg="#181c24", anchor="w")
        self.lbl_pc_path.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.tree_pc = ttk.Treeview(left, columns=("type", "size", "date"), show="tree headings", selectmode="extended")
        self.tree_pc.column("#0", width=230)
        self.tree_pc.column("type", width=54, anchor="center")
        self.tree_pc.column("size", width=76, anchor="e")
        self.tree_pc.column("date", width=108, anchor="center")
        self.sort_pc = TreeSorter(self.tree_pc, {"#0": ("Archivo / Carpeta", "name"), "type": ("Tipo", "text"),
                                                 "size": ("Tamaño", "size"), "date": ("Modificado", "text")}, "pc")
        self.tree_pc.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.tree_pc.bind("<Double-1>", self.on_pc_double_click)
        self.tree_pc.bind("<Delete>", lambda e: self.pc_delete())
        self.tree_pc.bind("<F2>", lambda e: self.pc_rename())
        self.tree_pc.bind("<Button-3>", self._pc_context)

        pc_foot = tk.Frame(left, bg="#181c24")
        pc_foot.pack(fill=tk.X, padx=6, pady=6)
        tk.Button(pc_foot, text="▶ Play", command=self.play_pc_wav, bg="#2ea043", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=10, pady=4).pack(side=tk.LEFT)
        tk.Button(pc_foot, text="⏹ Stop", command=self.stop_audio, bg="#da3633", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=10, pady=4).pack(side=tk.LEFT, padx=(4, 10))
        tk.Button(pc_foot, text="🧹 Limpiar WAV", command=self.clean_selected_wav, bg="#1f6feb", fg="white", relief=tk.FLAT, padx=8, pady=4).pack(side=tk.LEFT)
        tk.Button(pc_foot, text="📁 Limpiar carpeta", command=self.clean_folder_wavs, bg="#1f6feb", fg="white", relief=tk.FLAT, padx=8, pady=4).pack(side=tk.LEFT, padx=6)
        tk.Button(pc_foot, text="✂ CHOP", command=self.chop_selected_pc, bg="#a371f7", fg="white", relief=tk.FLAT,
                  padx=10, pady=4, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        tk.Button(pc_foot, text="✎ Editar", command=self.edit_selected_pc, bg="#1f6feb", fg="white", relief=tk.FLAT,
                  padx=10, pady=4, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=6)
        b_prog = tk.Button(pc_foot, text="🎹 Programa", command=self.program_from_pc, bg="#1f6feb", fg="white",
                           relief=tk.FLAT, padx=10, pady=4, font=("Segoe UI", 9, "bold"))
        b_prog.pack(side=tk.LEFT)
        Tooltip(b_prog, "Crear un programa AKP con los WAV seleccionados, o editar el AKP seleccionado")
        b_multi = tk.Button(pc_foot, text="🎛 Multi", command=self.multi_from_pc, bg="#1f6feb", fg="white",
                            relief=tk.FLAT, padx=10, pady=4, font=("Segoe UI", 9, "bold"))
        b_multi.pack(side=tk.LEFT, padx=6)
        Tooltip(b_multi, "Crear un multi AKM con los programas seleccionados, o editar el AKM seleccionado")

        make_flow(pc_foot)

        # Panel Central: Transferencia y Mover/Copiar
        mid = tk.Frame(body, bg="#181c24", width=190)
        mid.grid(row=0, column=1, sticky="ns", padx=10)

        tk.Label(mid, text="PC → AKAI", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9, "bold")).pack(pady=(14, 4))
        self.btn_deps = tk.Button(mid, text="", command=self.toggle_deps, relief=tk.FLAT, width=21, pady=3,
                                  font=("Segoe UI", 9, "bold"))
        self.btn_deps.pack(pady=(0, 4))
        self._update_deps_button()
        tk.Button(mid, text="Enviar a RAM →", command=self.upload_to_ram, bg="#2ea043", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=7).pack(pady=4)
        tk.Button(mid, text="Enviar y Guardar →\nen Disco Activo", command=self.upload_and_save_disk, bg="#1f6feb", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=7).pack(pady=4)

        tk.Label(mid, text="AKAI → PC", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9, "bold")).pack(pady=(18, 6))
        tk.Button(mid, text="⬅ Traer al PC\n(Guardar en carpeta PC)", command=self.download_selected_to_pc, bg="#8957e5", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=7).pack(pady=4)

        tk.Label(mid, text="EN EL AKAI", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9, "bold")).pack(pady=(14, 6))
        b_load = tk.Button(mid, text="▶ Cargar en memoria", command=self.load_selected_to_memory,
                           bg="#2ea043", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=7)
        b_load.pack(pady=4)
        Tooltip(b_load, "Carga los WAV, AKP o AKM elegidos del disco del Akai en su memoria, igual que LOAD en el "
                        "frontal. Un programa trae sus samples y un multi sus programas.")

        tk.Label(mid, text="MOVER / COPIAR EN AKAI", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9, "bold")).pack(pady=(18, 6))
        tk.Button(mid, text="✂ Mover seleccionados", command=lambda: self.stage_akai_clipboard("move"), bg="#d29922", fg="black", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=5).pack(pady=3)
        tk.Button(mid, text="📋 Copiar seleccionados", command=lambda: self.stage_akai_clipboard("copy"), bg="#30363d", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=5).pack(pady=3)
        self.btn_paste_ak = tk.Button(mid, text="📥 Pegar aquí (0)", command=self.paste_akai_clipboard, bg="#238636", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, width=21, pady=6, state=tk.DISABLED)
        self.btn_paste_ak.pack(pady=4)

        # Panel Derecho: Akai S5000
        right = tk.LabelFrame(body, text=" AKAI S5000 (Discos SCSI2SD y RAM) ", fg="#7ee787", bg="#181c24", font=("Segoe UI", 10, "bold"))
        right.grid(row=0, column=2, sticky="nsew")

        ak_bar = tk.Frame(right, bg="#181c24")
        ak_bar.pack(fill=tk.X, padx=6, pady=6)
        tk.Label(ak_bar, text="Unidad:", fg="white", bg="#181c24").pack(side=tk.LEFT)
        self.cmb_disk = ttk.Combobox(ak_bar, state="readonly", width=26)
        self.cmb_disk.pack(side=tk.LEFT, padx=6)
        self.cmb_disk.bind("<<ComboboxSelected>>", self.on_disk_selected)
        tk.Button(ak_bar, text="↻ Refresh", command=lambda: (self._cache_clear(), self.refresh_akai_view()), bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT)
        tk.Button(ak_bar, text="↑ Subir", command=self.akai_up, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT, padx=4)
        tk.Button(ak_bar, text="⌂ Raíz", command=self.akai_root, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8).pack(side=tk.LEFT)
        self.btn_ram = tk.Button(ak_bar, text="🧠 Ver RAM", command=self.toggle_ram_view, bg="#8957e5", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=10)
        self.btn_ram.pack(side=tk.LEFT, padx=(8, 0))
        make_flow(ak_bar)

        self.lbl_ak_path = tk.Label(right, text="Ruta activa: Sin conectar", fg="#79c0ff", bg="#181c24", anchor="w", font=("Segoe UI", 9, "bold"))
        self.lbl_ak_path.pack(fill=tk.X, padx=8)

        self.tree_ak = ttk.Treeview(right, columns=("type", "unit"), show="tree headings", selectmode="extended")
        self.sort_ak = TreeSorter(self.tree_ak, {"#0": ("Nombre en Akai (máx. 16 car.)", "name"),
                                                 "type": ("Tipo", "text"), "unit": ("Unidad", "text")}, "ak")
        self.tree_ak.column("#0", width=260)
        self.tree_ak.column("type", width=90, anchor="center")
        self.tree_ak.column("unit", width=110, anchor="center")
        self.tree_ak.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.tree_ak.bind("<Double-1>", self.on_ak_double_click)
        self.tree_ak.bind("<Button-3>", self._ak_context)

        ak_foot = tk.Frame(right, bg="#181c24")
        ak_foot.pack(fill=tk.X, padx=6, pady=6)
        tk.Button(ak_foot, text="▶ Play", command=self.play_akai_wav, bg="#2ea043", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=10, pady=4).pack(side=tk.LEFT)
        tk.Button(ak_foot, text="⏹ Stop", command=self.stop_audio, bg="#da3633", fg="white", font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=10, pady=4).pack(side=tk.LEFT, padx=(4, 10))
        tk.Button(ak_foot, text="📁 Nueva Carpeta", command=self.akai_mkdir, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8, pady=4).pack(side=tk.LEFT)
        tk.Button(ak_foot, text="✎ Renombrar", command=self.akai_rename, bg="#2b3242", fg="white", relief=tk.FLAT, padx=8, pady=4).pack(side=tk.LEFT, padx=6)
        self.btn_delete = tk.Button(ak_foot, text="🗑 Eliminar", command=self.akai_delete, bg="#da3633", fg="white", relief=tk.FLAT, padx=8, pady=4)
        self.btn_delete.pack(side=tk.LEFT, padx=(10, 0))
        make_flow(ak_foot)

        # Consola inferior
        footer = tk.Frame(self, bg="#181c24")
        footer.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=(0, 6))
        codes = [c for c, _ in LANGS]
        self.cmb_lang = ttk.Combobox(footer, state="readonly", width=10, values=[n for _, n in LANGS])
        self.cmb_lang.current(codes.index(LANG) if LANG in codes else 0)
        self.cmb_lang.pack(side=tk.RIGHT)
        self.cmb_lang.bind("<<ComboboxSelected>>", lambda e: self.set_language(codes[self.cmb_lang.current()]))
        tk.Label(footer, text="🌐 Idioma:", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9)).pack(side=tk.RIGHT, padx=6)
        self.cmb_theme = ttk.Combobox(footer, state="readonly", width=9, values=[tr("Formal"), tr("Clásica")])
        self.cmb_theme.current(0 if THEME == "formal" else 1)
        self.cmb_theme.pack(side=tk.RIGHT, padx=(0, 12))
        self.cmb_theme.bind("<<ComboboxSelected>>",
                            lambda e: self.set_theme("formal" if self.cmb_theme.current() == 0 else "classic"))
        tk.Label(footer, text="🎨 Apariencia:", fg="#8b949e", bg="#181c24", font=("Segoe UI", 9)).pack(side=tk.RIGHT, padx=6)
        self.btn_midi = tk.Button(footer, text="🎹 MIDI", command=lambda: MidiSettings(self), bg="#2b3242",
                                  fg="white", relief=tk.FLAT, padx=8, font=("Segoe UI", 9))
        self.btn_midi.pack(side=tk.RIGHT, padx=(0, 8))
        Tooltip(self.btn_midi, "Elegir el teclado MIDI de entrada")
        self.after(50, self._update_midi_button)
        self.btn_audio = tk.Button(footer, text="🔊 Audio", command=lambda: AudioSettings(self), bg="#2b3242",
                                   fg="white", relief=tk.FLAT, padx=8, font=("Segoe UI", 9))
        self.btn_audio.pack(side=tk.RIGHT, padx=(0, 8))
        Tooltip(self.btn_audio, "Elegir la tarjeta de sonido y el driver (ASIO, WASAPI…) para escuchar con menos retardo")
        self.after(60, self._update_audio_button)
        tk.Button(footer, text="❓ Ayuda", command=self.show_help, bg="#58a6ff", fg="black", relief=tk.FLAT,
                  padx=10, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT, padx=(0, 14))
        if sys.platform == "win32":
            tk.Button(footer, text="🖥 Crear acceso directo en el Escritorio", command=self.make_shortcut,
                      bg="#2b3242", fg="white", relief=tk.FLAT, padx=8, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self.btn_s56k = tk.Button(footer, text="🎛 Abrir S56K Editor", command=self.launch_s56k,
                                  bg="#1f6feb", fg="white", relief=tk.FLAT, padx=8, font=("Segoe UI", 9, "bold"))
        self.btn_s56k.pack(side=tk.LEFT, padx=8)
        self.btn_trace = tk.Button(footer, text="", command=self.toggle_trace, relief=tk.FLAT, padx=8,
                                   font=("Segoe UI", 9, "bold"))
        self.btn_trace.pack(side=tk.LEFT)
        self._update_trace_button()
        if sys.platform == "win32":
            tk.Button(footer, text="🔧 Reparar detección USB", command=self.repair_usb, bg="#d29922", fg="black",
                      relief=tk.FLAT, padx=8, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=8)

        self.txt_log = tk.Text(self, height=6, bg="#0d1117", fg="#8b949e", font=("Consolas", 9), relief=tk.FLAT)
        self.txt_log.pack(fill=tk.X, padx=12, pady=(0, 10))
        self.show_tab(getattr(self, "_tab", None) or "sampler")
        self.log("Listo. Asegurate de tener cerrado S56K Editor o ak.Sys antes de pulsar Conectar.")

    _BLINK_MARK = "puede tardar más de un minuto"

    def log(self, msg: str):
        self.akai.trace_line("##", str(msg).replace("\n", " | "))
        if str(msg).startswith("  Cargado en la memoria del Akai en"):
            self._blink_stop()
        if self._BLINK_MARK in str(msg):
            # aviso importante: la linea parpadea hasta que termine la carga
            self.txt_log.insert(tk.END, f"> {tr(msg)}", ("blink",))
            self.txt_log.insert(tk.END, "\n")
            self._blink_start()
        else:
            self.txt_log.insert(tk.END, f"> {tr(msg)}\n")
        self.txt_log.see(tk.END)

    def _blink_start(self):
        self._blink_until = time.time() + 600
        if getattr(self, "_blink_job", None) is None:
            self._blink_on = False
            self._blink_tick()

    def _blink_tick(self):
        if time.time() > getattr(self, "_blink_until", 0):
            self._blink_stop()
            return
        self._blink_on = not self._blink_on
        if self._blink_on:
            self.txt_log.tag_config("blink", background="#d29922", foreground="#000000",
                                    font=("Consolas", 9, "bold"))
        else:
            self.txt_log.tag_config("blink", background="#0d1117", foreground="#f0b429",
                                    font=("Consolas", 9, "bold"))
        self._blink_job = self.after(500, self._blink_tick)

    def _blink_stop(self):
        """Deja de parpadear; la linea queda resaltada en ambar para que se siga leyendo."""
        job = getattr(self, "_blink_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._blink_job = None
        self._blink_until = 0
        try:
            self.txt_log.tag_config("blink", background="#0d1117", foreground="#d29922",
                                    font=("Consolas", 9))
        except Exception:
            pass

    @staticmethod
    def _in_main_thread() -> bool:
        return threading.current_thread() is threading.main_thread()

    def _usb_log(self, msg: str):
        if self._in_main_thread():
            self.log(msg)
            self.update_idletasks()
        else:
            self._ui_queue.put(("log", msg))

    def _on_progress(self, done: int, total: int):
        self._progress_state = (done, total)
        if self._in_main_thread():
            now = time.time()
            if now - self._progress_last_ui > 0.1 or done >= total:
                self._progress_last_ui = now
                self._show_progress()
                self.update_idletasks()

    def _set_progressbar(self, visible: bool, pct=None):
        if visible and not self._pb_visible:
            self.pb_main.pack(side=tk.LEFT, padx=(0, 12), before=self.lbl_progress)
            self._pb_visible = True
        elif not visible and self._pb_visible:
            self.pb_main.pack_forget()
            self._pb_visible = False
        if visible:
            if pct is None:
                if str(self.pb_main.cget("mode")) != "indeterminate":
                    self.pb_main.config(mode="indeterminate")
                    self.pb_main.start(12)
            else:
                if str(self.pb_main.cget("mode")) != "determinate":
                    self.pb_main.stop()
                    self.pb_main.config(mode="determinate")
                self.pb_main["value"] = pct
        else:
            self.pb_main.stop()
            self.pb_main["value"] = 0

    # --- Progreso global de operaciones con varios archivos ---
    # Cada archivo cuenta 1 unidad, repartida entre sus fases (p.ej. copiar = descargar + escribir).
    # La barra avanza de forma continua con los bytes de la fase en curso.
    def job_start(self, total=None):
        self._job = {"total": total, "done": 0, "phases": 1, "phase": 0, "t0": time.time(),
                     "pause": threading.Event(), "stop": threading.Event(), "paused_at": None}
        self._progress_state = None
        if self._in_main_thread():
            self._show_progress()

    # Pausar / Detener: se aplican en el siguiente punto seguro (entre archivos), nunca a mitad
    # de una transferencia USB, porque el S5000 no admite abortar un archivo a medias.
    def job_toggle_pause(self):
        j = self._job
        if not j or j["stop"].is_set():
            return
        if j["pause"].is_set():
            j["pause"].clear()
            self.log("▶ Reanudando…")
        else:
            j["pause"].set()
            self.log("⏸ Pausa solicitada: se detendra al terminar el archivo en curso.")
        self._show_progress()

    def job_request_stop(self):
        j = self._job
        if not j or j["stop"].is_set():
            return
        j["stop"].set()
        j["pause"].clear()
        self.log("⏹ Deteniendo: se parara al terminar el archivo en curso…")
        self._show_progress()

    def job_checkpoint(self):
        """Punto seguro entre archivos. Lanza OperationCancelled si se pidio Detener; espera si hay pausa."""
        j = self._job
        if j is None:
            return
        main = self._in_main_thread()
        if main:
            self.update()  # atender clics en Pausa/Detener pulsados durante la transferencia
        if j["stop"].is_set():
            raise OperationCancelled()
        if j["pause"].is_set():
            j["paused_at"] = time.time()
            if main:
                self._show_progress()
            while j["pause"].is_set() and not j["stop"].is_set():
                if main:
                    self.update()
                time.sleep(0.05)
            j["t0"] += time.time() - j["paused_at"]  # la pausa no cuenta para el tiempo restante
            j["paused_at"] = None
            if j["stop"].is_set():
                raise OperationCancelled()

    def job_next(self, phases=1) -> bool:
        """Version para bucles de la ventana principal: False si el usuario pidio Detener."""
        try:
            self.job_file(phases)
            return True
        except OperationCancelled:
            self.log("⏹ Operacion detenida por el usuario.")
            return False

    def _set_job_controls(self, visible: bool):
        if visible and not self._job_ctl_visible:
            self.btn_job_pause.pack(side=tk.LEFT, padx=(0, 3), after=self.lbl_progress)
            self.btn_job_stop.pack(side=tk.LEFT, padx=(0, 6), after=self.btn_job_pause)
            self._job_ctl_visible = True
        elif not visible and self._job_ctl_visible:
            self.btn_job_pause.pack_forget()
            self.btn_job_stop.pack_forget()
            self._job_ctl_visible = False
        j = self._job
        if visible and j:
            paused = j["pause"].is_set()
            stopping = j["stop"].is_set()
            self.btn_job_pause.config(text="▶" if paused else "⏸", bg="#2ea043" if paused else "#d29922",
                                      state=tk.DISABLED if stopping else tk.NORMAL)
            self.btn_job_stop.config(state=tk.DISABLED if stopping else tk.NORMAL)

    def job_total(self, total):
        if self._job is not None:
            self._job["total"] = total
            self._job["t0"] = time.time()

    def job_file(self, phases=1):
        self.job_checkpoint()
        if self._job is not None:
            self._job.update(phases=max(1, phases), phase=0)
        self._progress_state = None

    def job_add(self, n):
        """Suma archivos a la operacion en curso (p.ej. samples de un program con Dependencias)."""
        if self._job is not None and self._job["total"]:
            self._job["total"] += n

    def job_phase(self, i):
        if self._job is not None:
            self._job["phase"] = i
        self._progress_state = None

    def job_file_done(self):
        if self._job is not None:
            self._job["done"] += 1
            self._job["phase"] = 0
        self._progress_state = None

    def job_end(self):
        self._job = None
        self._progress_state = None
        if self._in_main_thread():
            self._show_progress()

    def _job_fraction(self):
        j = self._job
        if not j or not j["total"]:
            return None
        cur = 0.0
        st = self._progress_state
        if st and st[1]:
            cur = min(1.0, st[0] / st[1])
        within = (j["phase"] + cur) / j["phases"]
        return min(1.0, (j["done"] + within) / j["total"])

    @staticmethod
    def _fmt_eta(secs):
        secs = int(secs)
        return f"{secs // 60}:{secs % 60:02d}" if secs >= 60 else f"{secs} s"

    def _show_progress(self):
        st = self._progress_state
        exp = getattr(self, "_explorer", None)
        j = self._job
        if j is not None:
            frac = self._job_fraction()
            if frac is None:
                txt = "Preparando…"
                short = txt
                self._set_progressbar(True, None)
                pct = None
            else:
                pct = int(frac * 100)
                n = min(j["done"] + 1, j["total"])
                txt = f"Total {pct}%  ·  archivo {n} de {j['total']}"
                short = f"{pct}%  ·  {n}/{j['total']}"
                elapsed = time.time() - j["t0"]
                if frac > 0.03 and elapsed > 2 and not j["pause"].is_set():
                    eta = self._fmt_eta(elapsed * (1 - frac) / frac)
                    txt += f"  ·  quedan ~{eta}"
                    short += f"  ·  ~{eta}"
                self._set_progressbar(True, pct)
            if j["stop"].is_set():
                txt = "Deteniendo (termina el archivo actual)…  " + txt
                short = "Deteniendo…"
            elif j["pause"].is_set():
                if j["paused_at"]:
                    txt, short = "⏸ EN PAUSA  ·  " + txt, f"⏸ En pausa · {pct or 0}%"
                else:
                    txt = "Pausando al terminar el archivo actual…  " + txt
                    short = "Pausando…"
            self.lbl_progress.config(text=short if frac is not None or j["stop"].is_set() or j["pause"].is_set() else txt)
            # Con el explorador abierto, sus botones grandes bastan (la barra superior no tiene sitio)
            self._set_job_controls(exp is None)
            if exp is not None:
                exp.show_progress(pct, txt)
                exp.show_job_controls(True)
            return
        self._set_job_controls(False)
        if exp is not None:
            exp.show_job_controls(False)
        if not st:
            self.lbl_progress.config(text="")
            self._set_progressbar(False)
            if exp is not None:
                exp.show_progress(None)
            return
        done, total = st
        if total:
            pct = min(100, int(done * 100 / total))
            self.lbl_progress.config(text=f"{pct}%  ({done / 1048576:.1f} / {total / 1048576:.1f} MB)")
            self._set_progressbar(True, pct)
        else:
            pct = None
            self.lbl_progress.config(text=f"{done / 1048576:.1f} MB")
            self._set_progressbar(True, None)
        if exp is not None:
            exp.show_progress(pct, self.lbl_progress.cget("text"))

    def _pump_ui(self):
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "call":
                    payload()
        except queue.Empty:
            pass
        if self._bg_busy:
            self._show_progress()
        self.after(100, self._pump_ui)

    def run_bg(self, work, on_done, on_error):
        """Ejecuta una transferencia USB en segundo plano para no congelar la ventana."""
        if self._bg_busy or self._job is not None:
            self.log("Espera: hay una transferencia en curso.")
            return False
        self._bg_busy = True
        self._progress_state = None
        self.config(cursor="watch")

        def safe(fn, arg):
            try:
                fn(arg)
            except tk.TclError:
                pass  # la ventana que lanzo la operacion se ha cerrado

        def runner():
            try:
                res = work()
            except Exception as ex:  # noqa
                self._ui_queue.put(("call", self._bg_end))
                self._ui_queue.put(("call", lambda e=ex: safe(on_error, e)))
                return
            self._ui_queue.put(("call", self._bg_end))
            self._ui_queue.put(("call", lambda r=res: safe(on_done, r)))

        threading.Thread(target=runner, daemon=True).start()
        return True

    def _bg_end(self):
        self._blink_stop()
        self._bg_busy = False
        self._job = None
        self._progress_state = None
        self._show_progress()
        self.config(cursor="")
        exp = getattr(self, "_explorer", None)
        if exp is not None:
            exp.on_bg_end()

    def _end_progress(self):
        if not self._in_main_thread():
            self._progress_state = None
            return
        self._progress_state = None
        self._show_progress()

    # --- Reproductor de Audio WAV (PC y AKAI) ---
    def stop_audio(self):
        self._play_id = getattr(self, "_play_id", 0) + 1  # detiene los cabezales visuales
        audio = getattr(self, "audio", None)
        if audio is not None:
            audio.stop()
        if winsound is not None:
            try:
                # SND_PURGE se ignora en Windows modernos; PlaySound(None, 0) detiene el sonido async
                winsound.PlaySound(None, 0)
            except Exception:
                pass

    def _play_wav_file(self, filepath: str, label: str, _internal: bool = False, data: bytes = None):
        audio = getattr(self, "audio", None)
        use_engine = audio is not None and audio.active()
        if winsound is None and not use_engine:
            messagebox.showwarning("Audio no disponible", "El reproductor integrado requiere Windows (modulo winsound).")
            return
        if not _internal:
            self._play_loop_info = None
            if self.loop_play:   # WAV con loop: suena como en el sampler (el loop se repite)
                try:
                    if os.path.getsize(filepath) < 200 * 1048576:
                        with open(filepath, "rb") as f:
                            d = f.read()
                        if wav_info(d).get("loops"):
                            return self._play_preview_bytes(label, d, src="")
                except OSError:
                    pass
        if use_engine:
            self.stop_audio()
            try:
                if data is None:
                    with open(filepath, "rb") as f:
                        data = f.read()
                lat = audio.play(data)
                self._play_id = getattr(self, "_play_id", 0) + 1
                self._play_t0 = time.time() + lat   # la linea arranca cuando el sonido sale de verdad
                self.log(f"▶ Reproduciendo: {label}")
                return
            except Exception as ex:
                self.log(f"Audio ({audio.api}): {ex}; se usa el reproductor de Windows.")
                audio.close()
                if winsound is None:
                    return
                if data is not None and not filepath:
                    filepath = self._preview_tmp_file
                    try:
                        with open(filepath, "wb") as f:
                            f.write(data)
                    except OSError:
                        return
        self.stop_audio()
        try:
            with open(filepath, "rb") as f:
                head = f.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                raise InvalidAudioData(f"'{label}' no es un WAV valido (cabecera: {head.hex(' ')})")
            # SND_NODEFAULT: si Windows no puede abrirlo, que no suene el "ding" del sistema
            winsound.PlaySound(filepath, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            self._play_id = getattr(self, "_play_id", 0) + 1
            self._play_t0 = time.time()
            self.log(f"▶ Reproduciendo: {label}")
        except Exception as ex:
            self.log(f"Error reproduciendo '{label}': {ex}")
            messagebox.showerror("Error de audio", f"No se pudo reproducir '{label}':\n{ex}")

    def play_pc_wav(self):
        sel = self.tree_pc.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona un archivo .WAV en el panel del PC.")
            return
        tags = self.tree_pc.item(sel[0], "tags")
        if not tags or tags[0] != "file" or not tags[1].lower().endswith(".wav"):
            messagebox.showwarning("Formato no compatible", "Solo se pueden reproducir archivos .WAV.")
            return
        self._play_wav_file(tags[1], os.path.basename(tags[1]))

    def play_akai_wav(self):
        if not self.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.")
            return
        sel = self.tree_ak.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona un sample o archivo .WAV en el panel de AKAI.")
            return
        tags = self.tree_ak.item(sel[0], "tags")
        if not tags or tags[0] not in ("ak_file", "ram_sample"):
            messagebox.showwarning("Formato no compatible", "Selecciona un sample en RAM o un archivo .WAV del disco Akai.")
            return

        kind = tags[0]
        name = tags[1]
        if kind == "ak_file" and not name.lower().endswith(".wav"):
            messagebox.showwarning("Formato no compatible", "El archivo seleccionado en Akai no es un .WAV.")
            return

        is_ram = kind == "ram_sample"
        ram_idx = int(tags[2]) if is_ram and len(tags) > 2 else 0

        self.stop_audio()
        key = self._cache_key(name, is_ram)
        if key in self._dl_cache:
            data = self._dl_cache[key]
            self.log(f"'{name}' desde cache ({len(data)} bytes)")
            self._play_preview_bytes(name, data)
            return

        self.log(f"Descargando preescucha de '{name}' desde Akai...")
        t0 = time.time()

        def confirm(mb, t_load, t_xfer):
            return self._ask_ui(lambda: self._ask_big_preview(name, mb, t_load, t_xfer))

        def work():
            return self.akai.download_from_disk_or_ram(name, is_ram=is_ram, ram_index=ram_idx, confirm=confirm)

        def done(data):
            self._blink_stop()
            self.log(f"  Descargado en {time.time() - t0:.1f} s ({len(data) / 1024 / max(0.01, time.time() - t0):.0f} KB/s)")
            self._cache_put(key, data)
            self._play_preview_bytes(name, data)

        def fail(ex):
            self._blink_stop()
            if isinstance(ex, PreviewCancelled):
                if ex.kept:
                    self.log(f"'{name}' se queda en la memoria del Akai: escúchalo en el sampler "
                             f"(teclado MIDI o Enter/Play en la pestaña SAMPLER).")
                    self._remote.request_redraw("SAMPLE")
                    self.show_tab("sampler")
                else:
                    self.log(f"Preescucha de '{name}' cancelada.")
                return
            self.akai.recover_bus()
            self.log(f"Error en preescucha de '{name}': {ex}")
            self.log(f"Volcado crudo de la ultima respuesta USB: {DEBUG_DUMP_PATH}")
            messagebox.showerror("Error al reproducir desde Akai", f"No se pudo preescuchar '{name}':\n{ex}{self._iso_tip()}")

        self.run_bg(work, done, fail)

    def _ask_ui(self, fn):
        """Desde un hilo de trabajo: ejecuta fn en la ventana (hilo de Tk) y espera su resultado."""
        if threading.current_thread() is threading.main_thread():
            return fn()
        ev, box = threading.Event(), {}

        def call():
            try:
                box["r"] = fn()
            finally:
                ev.set()
        self._ui_queue.put(("call", call))
        ev.wait()
        return box.get("r")

    @staticmethod
    def _fmt_secs(s):
        s = int(round(s))
        return f"{s} s" if s < 60 else f"{s // 60} min {s % 60:02d} s"

    def _ask_big_preview(self, name, mb, t_load, t_xfer):
        """Aviso antes de transferir un sample grande: tiempo estimado, consejo y elegir."""
        self._blink_stop()
        msg = (tr("'{0}' es un sample grande (≈ {1} MB): el Akai ha tardado {2} en cargarlo en su memoria.")
               .format(name, f"{mb:.0f}" if mb >= 10 else f"{mb:.1f}", self._fmt_secs(t_load))
               + "\n\n" + tr("Transferirlo al PC para escucharlo llevará unos {0} (el USB de la tarjeta va a unos 300 KB/s).")
               .format(self._fmt_secs(t_xfer))
               + "\n\n" + tr("Consejo: es mucho más rápido escucharlo en el propio sampler, con el teclado MIDI o con "
                              "Enter/Play en la pestaña SAMPLER. Ya está cargado en su memoria."))
        return ask_choice(self, tr("Sample grande"), msg,
                          [("go", tr("▶ Transferir y escuchar")), ("keep", tr("🎹 Dejarlo en el sampler")),
                           ("cancel", tr("Cancelar"))], default="keep")

    def _play_preview_bytes(self, name: str, data: bytes, src: str = "AKAI", loop=None):
        self._play_loop_info = None
        if (self.loop_play if loop is None else loop) and b"smpl" in data[:4096] + data[-4096:]:
            r = wav_loop_render(data)
            if r:
                data, self._play_loop_info = r
                name = f"{name} 🔁"
        audio = getattr(self, "audio", None)
        if audio is not None and audio.active():   # sin archivo temporal: directo a la tarjeta
            self._play_wav_file("", f"{name} ({src})" if src else name, _internal=True, data=data)
            return
        # Alternar entre dos temporales para no chocar con un archivo aun bloqueado por Windows
        self._preview_toggle = not getattr(self, "_preview_toggle", False)
        tmp = self._preview_tmp_file.replace(".wav", "_b.wav") if self._preview_toggle else self._preview_tmp_file
        try:
            with open(tmp, "wb") as f:
                f.write(data)
        except Exception as ex:
            self.log(f"No se pudo escribir el temporal de preescucha: {ex}")
            return
        self._play_wav_file(tmp, f"{name} ({src})" if src else name, _internal=True)

    # --- Cache de descargas (repetir Play o traer al PC lo ya escuchado es instantaneo) ---
    _CACHE_MAX_BYTES = 300 * 1024 * 1024

    def _cache_key(self, name: str, is_ram: bool):
        if is_ram:
            return ("RAM", AkaiS5000USB.norm_name(name))
        # La ruta mostrada identifica disco + carpeta sin preguntar al Akai
        return (self.lbl_ak_path.cget("text"), name)

    def _cache_clear(self):
        self._dl_cache.clear()

    def _fetch_akai_item(self, name: str, is_ram: bool, ram_idx: int, motivo: str) -> bytes:
        key = self._cache_key(name, is_ram)
        if key in self._dl_cache:
            data = self._dl_cache.pop(key)
            self._dl_cache[key] = data  # marcar como usado recientemente
            self.log(f"'{name}' desde cache ({len(data)} bytes)")
            return data
        self.log(f"Descargando {motivo} de '{name}' desde Akai...")
        self.update_idletasks()
        t0 = time.time()
        try:
            data = self.akai.download_from_disk_or_ram(name, is_ram=is_ram, ram_index=ram_idx)
        finally:
            self._end_progress()
        self.log(f"  Descargado en {time.time() - t0:.1f} s")
        self._cache_put(key, data)
        return data

    def _cache_put(self, key, data: bytes):
        self._dl_cache.pop(key, None)
        self._dl_cache[key] = data
        while sum(len(v) for v in self._dl_cache.values()) > self._CACHE_MAX_BYTES and len(self._dl_cache) > 1:
            self._dl_cache.pop(next(iter(self._dl_cache)))

    def _iso_tip(self) -> str:
        try:
            path = self.akai.get_disk_path() if self.cmb_disk.current() < len(self.disks) else ""
        except Exception:
            path = ""
        if ".iso" not in path.lower():
            return ""
        return (
            "\n\nNota: estas dentro de una imagen .iso montada en el SCSI2SD. "
            "Si el fallo persiste, carga el sample con LOAD desde el frontal del S5000, "
            "elige 'RAM (Memoria Interna)' en el desplegable y prueba Play desde ahi."
        )

    # --- Navegacion PC ---
    def refresh_pc_list(self):
        self._update_pin_button()
        self.tree_pc.delete(*self.tree_pc.get_children())
        self.lbl_pc_path.config(text=self.pc_dir)
        try:
            entries = sorted(os.scandir(self.pc_dir), key=lambda e: (not e.is_dir(), e.name.lower()))
            flt = self.pc_filter.get().strip().lower() if hasattr(self, "pc_filter") else ""
            for e in entries:
                if flt and flt not in e.name.lower():
                    continue
                try:
                    st = e.stat()
                    date = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))  # ordenable como texto
                except OSError:
                    st, date = None, ""
                if e.is_dir():
                    self.tree_pc.insert("", tk.END, text=f"📁 {e.name}", values=("Carpeta", "", date), tags=("dir", e.path))
                else:
                    sz = st.st_size if st else 0
                    sz_str = f"{sz / 1024:.1f} KB" if sz < 1024 * 1024 else f"{sz / (1024 * 1024):.2f} MB"
                    ext = os.path.splitext(e.name)[1].upper() or "Archivo"
                    icon = {".WAV": "🎵", ".AKP": "🎹", ".AKM": "🎛", ".ISO": "💿", ".IMG": "💿"}.get(ext, "📄")
                    self.tree_pc.insert("", tk.END, text=f"{icon} {e.name}", values=(ext, sz_str, date),
                                        tags=("file", e.path))
        except Exception as ex:
            self.log(f"Error leyendo carpeta PC: {ex}")

    def open_akai_image(self, path=None):
        if not path:
            sel = self.tree_pc.selection()
            tags = self.tree_pc.item(sel[0], "tags") if sel else ()
            if tags and tags[0] == "file" and tags[1].lower().endswith((".iso", ".img")):
                path = tags[1]
            else:
                path = filedialog.askopenfilename(parent=self, initialdir=self.pc_dir,
                                                  title="Abrir imagen de CD Akai S1000/S3000",
                                                  filetypes=[("Imagen Akai", "*.iso *.img *.bin"), ("Todos", "*.*")])
        if not path:
            return
        self.log(f"Abriendo imagen Akai: {os.path.basename(path)}")
        try:
            w = IsoWindow(self, path)
            self.log(f"  {len(w.img.partitions)} partición(es), {len(w.vols)} volumen(es), {len(w.files)} archivo(s)")
        except Exception as ex:
            self.log(f"  No se pudo abrir: {ex}")

    def set_loop_play(self, on: bool):
        self.loop_play = bool(on)
        cfg = load_config()
        cfg["loop_play"] = self.loop_play
        save_config(cfg)

    def multi_from_pc(self):
        paths = [self.tree_pc.item(i, "tags")[1] for i in self.tree_pc.selection()
                 if self.tree_pc.item(i, "tags") and self.tree_pc.item(i, "tags")[0] == "file"]
        akms = [p for p in paths if p.lower().endswith(".akm")]
        if akms:
            MultiBuilder(self, os.path.dirname(akms[0]), akm_path=akms[0])
        else:
            MultiBuilder(self, self.pc_dir, programs=[p for p in paths if p.lower().endswith(".akp")])

    def program_from_pc(self):
        paths = [self.tree_pc.item(i, "tags")[1] for i in self.tree_pc.selection()
                 if self.tree_pc.item(i, "tags") and self.tree_pc.item(i, "tags")[0] == "file"]
        akps = [p for p in paths if p.lower().endswith(".akp")]
        if akps:
            ProgramBuilder(self, os.path.dirname(akps[0]), akp_path=akps[0])
        else:
            ProgramBuilder(self, self.pc_dir, wavs=[p for p in paths if p.lower().endswith(".wav")])

    def edit_selected_pc(self):
        sel = self.tree_pc.selection()
        tags = self.tree_pc.item(sel[0], "tags") if sel else ()
        if not tags or tags[0] != "file" or not tags[1].lower().endswith(".wav"):
            messagebox.showinfo("Editor", "Selecciona un archivo .WAV en el panel del PC.")
            return
        try:
            with open(tags[1], "rb") as f:
                data = f.read()
        except Exception as ex:
            messagebox.showerror("Error", str(ex))
            return
        AudioEditor(self, os.path.basename(tags[1]), data, tags[1])

    def chop_selected_pc(self):
        sel = self.tree_pc.selection()
        tags = self.tree_pc.item(sel[0], "tags") if sel else ()
        if not tags or tags[0] != "file" or not tags[1].lower().endswith(".wav"):
            messagebox.showinfo("CHOP", "Selecciona un archivo .WAV en el panel del PC.")
            return
        path = tags[1]
        try:
            with open(path, "rb") as f:
                data = f.read()
        except Exception as ex:
            messagebox.showerror("Error", str(ex))
            return
        ChopWindow(self, os.path.basename(path), data, os.path.dirname(path))

    def pc_pin_start(self):
        """Fija (o quita) la carpeta actual del PC como carpeta de inicio del programa."""
        cfg = load_config()
        current = os.path.normcase(os.path.abspath(self.pc_dir))
        pinned = cfg.get("pc_start_dir", "")
        if pinned and os.path.normcase(os.path.abspath(pinned)) == current:
            cfg.pop("pc_start_dir", None)
            save_config(cfg)
            self.log("Carpeta de inicio del PC: vuelve a ser la carpeta personal.")
        else:
            cfg["pc_start_dir"] = self.pc_dir
            save_config(cfg)
            self.log(f"Carpeta de inicio del PC fijada: {self.pc_dir}")
        self._update_pin_button()

    def _update_pin_button(self):
        if not hasattr(self, "btn_pc_pin"):
            return
        pinned = load_config().get("pc_start_dir", "")
        is_pinned = bool(pinned) and os.path.normcase(os.path.abspath(pinned)) == \
            os.path.normcase(os.path.abspath(self.pc_dir))
        self.btn_pc_pin.config(bg="#d29922" if is_pinned else "#2b3242", fg="black" if is_pinned else "white")

    def pc_up(self):
        parent = os.path.dirname(self.pc_dir)
        if parent and parent != self.pc_dir:
            self.pc_dir = parent
            self.refresh_pc_list()

    def pc_browse(self):
        chosen = filedialog.askdirectory(initialdir=self.pc_dir)
        if chosen:
            self.pc_dir = chosen
            self.refresh_pc_list()

    def on_pc_double_click(self, _event):
        sel = self.tree_pc.selection()
        if not sel:
            return
        tags = self.tree_pc.item(sel[0], "tags")
        if tags and tags[0] == "dir":
            self.pc_dir = tags[1]
            if hasattr(self, "pc_filter"):
                self.pc_filter.set("")
            self.refresh_pc_list()
        elif tags and tags[0] == "file" and tags[1].lower().endswith((".iso", ".img")):
            self.open_akai_image(tags[1])
        elif tags and tags[0] == "file" and tags[1].lower().endswith(".akm"):
            MultiBuilder(self, os.path.dirname(tags[1]), akm_path=tags[1])
        elif tags and tags[0] == "file" and tags[1].lower().endswith((".wav", ".akp")):
            path = tags[1]
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except Exception as ex:
                messagebox.showerror("Error", str(ex))
                return
            folder = os.path.dirname(path)
            FileInspector(self, os.path.basename(path), data,
                          lookup=(lambda ref: find_pc_wav_for_ref(folder, ref) is not None),
                          on_play=(lambda n, d, pth=path: self._play_wav_file(pth, n)), chop_dir=folder,
                          edit_path=path)

    def _pc_selected_paths(self):
        out = []
        for iid in self.tree_pc.selection():
            tags = self.tree_pc.item(iid, "tags")
            if tags and tags[0] in ("file", "dir"):
                out.append((tags[0], tags[1]))
        return out

    def pc_delete(self):
        """Borra del PC lo seleccionado. En Windows va a la Papelera de reciclaje (se puede recuperar)."""
        items = self._pc_selected_paths()
        if not items:
            messagebox.showinfo("Eliminar", "Selecciona en el panel del PC los archivos o carpetas que quieres eliminar.")
            return
        names = [os.path.basename(p) + ("\\" if k == "dir" else "") for k, p in items]
        listing = "\n".join(names[:12]) + (f"\n… (+{len(names) - 12})" if len(names) > 12 else "")
        where = "a la Papelera de reciclaje" if sys.platform == "win32" else "definitivamente"
        if not messagebox.askyesno("Eliminar", f"¿Eliminar {len(items)} elemento(s) {where}?\n\n{listing}",
                                   icon="warning"):
            return
        self.stop_audio()   # un WAV que esta sonando estaria bloqueado
        ok, failed = 0, []
        for kind, path in items:
            try:
                if sys.platform == "win32":
                    _recycle(path)
                elif kind == "dir":
                    import shutil
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                ok += 1
            except Exception as ex:
                failed.append(f"{os.path.basename(path)}: {ex}")
        self.log(f"Eliminados del PC: {ok} elemento(s)" + (f", {len(failed)} con error" if failed else ""))
        if failed:
            messagebox.showerror("Eliminar", "\n".join(failed[:8]))
        self.refresh_pc_list()

    def pc_fix_akp_levels(self):
        """Repara AKP con las zonas a nivel -100 (ConvertWithMoss) en lo seleccionado (carpetas: con subcarpetas)."""
        targets = []
        for kind, path in self._pc_selected_paths():
            if kind == "file" and path.lower().endswith(".akp"):
                targets.append(path)
            elif kind == "dir":
                for root, _dirs, fs in os.walk(path):
                    targets += [os.path.join(root, f) for f in fs if f.lower().endswith(".akp")]
        if not targets:
            return
        fixes = []
        for t in targets:
            try:
                with open(t, "rb") as f:
                    data = f.read()
                new, n = akp_fix_levels(data)
                if n:
                    fixes.append((t, new, n))
            except Exception:
                pass
        if not fixes:
            messagebox.showinfo("Reparar AKP", f"Revisados {len(targets)} AKP: ninguno tiene zonas a nivel −100.")
            return
        if not messagebox.askyesno("Reparar AKP", f"{len(fixes)} de {len(targets)} AKP tienen zonas a nivel −100 "
                                                  f"({sum(n for _t, _d, n in fixes)} zonas). ¿Ponerlas a nivel 0?\n\n"
                                                  "Se guarda una copia .AKP.bak de cada archivo original."):
            return
        for t, new, _n in fixes:
            try:
                if not os.path.exists(t + ".bak"):
                    os.replace(t, t + ".bak")
                with open(t, "wb") as f:
                    f.write(new)
            except Exception as ex:
                self.log(f"No se pudo reparar {os.path.basename(t)}: {ex}")
        self.log(f"AKP reparados: {len(fixes)} (zonas puestas a nivel 0)")
        self.refresh_pc_list()

    def pc_rename(self):
        items = self._pc_selected_paths()
        if len(items) != 1:
            return
        kind, path = items[0]
        new = simpledialog.askstring("Renombrar", "Nuevo nombre:", initialvalue=os.path.basename(path), parent=self)
        if not new or new == os.path.basename(path):
            return
        if any(c in new for c in '\\/:*?"<>|'):
            messagebox.showwarning("Renombrar", "El nombre no puede contener \\ / : * ? \" < > |")
            return
        dst = os.path.join(os.path.dirname(path), new)
        if os.path.exists(dst):
            messagebox.showwarning("Renombrar", f"Ya existe: {new}")
            return
        try:
            os.rename(path, dst)
            self.log(f"Renombrado: {os.path.basename(path)} → {new}")
        except Exception as ex:
            messagebox.showerror("Renombrar", str(ex))
        self.refresh_pc_list()

    def _pc_context(self, e):
        iid = self.tree_pc.identify_row(e.y)
        if iid and iid not in self.tree_pc.selection():
            self.tree_pc.selection_set(iid)
        items = self._pc_selected_paths()
        m = tk.Menu(self, tearoff=0)
        files = [p for k, p in items if k == "file"]
        if len(items) == 1:
            m.add_command(label="Abrir / Inspeccionar", command=lambda: self.on_pc_double_click(None))
        if files and all(p.lower().endswith(".wav") for p in files):
            m.add_command(label="✎ Editar", command=self.edit_selected_pc)
            m.add_command(label="🎹 Crear programa con ellos", command=self.program_from_pc)
        if files and all(p.lower().endswith(".akp") for p in files):
            m.add_command(label="🎹 Editar programa", command=self.program_from_pc)
            m.add_command(label="🎛 Crear multi con ellos", command=self.multi_from_pc)
        if any(p.lower().endswith(".akp") for p in files) or any(k == "dir" for k, _p in items):
            m.add_command(label="🔧 Reparar AKP mudos (nivel −100)…", command=self.pc_fix_akp_levels)
        if files and all(p.lower().endswith(".akm") for p in files):
            m.add_command(label="🎛 Editar multi", command=self.multi_from_pc)
        if items:
            m.add_separator()
            if len(items) == 1:
                m.add_command(label="Renombrar           F2", command=self.pc_rename)
            m.add_command(label="🗑 Eliminar            Supr", command=self.pc_delete)
        m.add_separator()
        m.add_command(label="↻ Actualizar", command=self.refresh_pc_list)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def clean_selected_wav(self):
        sel = self.tree_pc.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona primero un archivo .WAV en el panel izquierdo.")
            return
        srcs = [self.tree_pc.item(i, "tags")[1] for i in sel
                if self.tree_pc.item(i, "tags") and self.tree_pc.item(i, "tags")[0] == "file"
                and self.tree_pc.item(i, "tags")[1].lower().endswith(".wav")]
        if not srcs:
            messagebox.showwarning("Aviso", "«Limpiar WAV» solo trabaja con archivos .WAV (crea copias sin metadatos "
                                            "extra en AKAI_READY). Para borrar archivos usa 🗑 o la tecla Supr.")
            return
        for src in srcs:
            out_dir = os.path.join(os.path.dirname(src), "AKAI_READY")
            os.makedirs(out_dir, exist_ok=True)
            dst = os.path.join(out_dir, akai_safe_name(os.path.basename(src)))
            with open(dst, "wb") as f:
                f.write(clean_wav_bytes(src))
            self.log(f"WAV limpio guardado en: {dst}")
        self.refresh_pc_list()

    def clean_folder_wavs(self):
        wavs = [f for f in os.listdir(self.pc_dir) if f.lower().endswith(".wav")]
        if not wavs:
            messagebox.showinfo("Aviso", "No hay archivos .WAV directamente en la carpeta actual.")
            return
        out_dir = os.path.join(self.pc_dir, "AKAI_READY")
        os.makedirs(out_dir, exist_ok=True)
        for w in wavs:
            src = os.path.join(self.pc_dir, w)
            dst = os.path.join(out_dir, akai_safe_name(w))
            with open(dst, "wb") as f:
                f.write(clean_wav_bytes(src))
        self.log(f"Limpiados {len(wavs)} archivos WAV en {out_dir}")
        self.refresh_pc_list()

    # --- Conexion y Navegacion Akai ---
    def toggle_connect(self):
        if self.connected:
            self.stop_audio()
            exp = getattr(self, "_explorer", None)
            if exp is not None and exp.winfo_exists():
                exp.destroy()
            self._explorer = None
            self.akai.disconnect()
            self.connected = False
            self.lbl_status.config(text="● Desconectado", fg="#f85149")
            self.btn_conn.config(text="Conectar Akai S5000 (USB)", bg="#238636")
            self.tree_ak.delete(*self.tree_ak.get_children())
            self.cmb_disk["values"] = []
            self.lbl_ak_path.config(text="Ruta activa: Sin conectar")
            self.btn_ram.config(text="🧠 Ver RAM", bg="#8957e5")
            self.log("Puerto USB del Akai S5000 liberado.")
            return

        if self._s56k_proc is not None and self._s56k_proc.poll() is None:
            if not messagebox.askyesno("S56K Editor abierto",
                                       "S56K Editor esta abierto y usa el USB del Akai.\n"
                                       "Cierralo antes de conectar. ¿Intentar conectar igualmente?"):
                return
        try:
            self.akai.connect()
            self.akai.disk_get_ok = None
            self._cache_clear()
            self.connected = True
            self.lbl_status.config(text="● Conectado: AKAI S5000", fg="#3fb950")
            self.btn_conn.config(text="Desconectar USB", bg="#da3633")
            self.log("Handshake ak.Sys completado (03 14 / 04 03 / 00 01 00).")
            self.load_disks_list()
        except Exception as ex:
            self.log(f"Error al conectar: {ex}")
            if sys.platform == "win32" and "No se detecta" in str(ex):
                if messagebox.askyesno("Error USB", f"{ex}\n\n"
                                       "Si Windows muestra un 'Dispositivo USB desconocido', se puede reparar "
                                       "automaticamente.\n¿Intentar reparar la detección USB?"):
                    self.repair_usb(connect_after=True)
                return
            messagebox.showerror("Error USB", str(ex))

    def load_disks_list(self):
        try:
            self.disks = self.akai.list_disks()
            labels = [disk_label(d) for d in self.disks]
            labels.append(tr("RAM (Memoria Interna)"))
            self.cmb_disk["values"] = labels
            if labels:
                self.cmb_disk.current(0)
                self.on_disk_selected(None)
            self.log(f"Discos detectados en el sampler: {len(self.disks)}")
        except Exception as ex:
            self.log(f"Error listando discos (10 05): {ex}")

    # --- Boton Ver RAM / Volver al disco ---
    def _ram_index(self) -> int:
        return len(self.disks)  # "RAM (Memoria Interna)" es la ultima opcion del desplegable

    def _in_ram_view(self) -> bool:
        return self.cmb_disk.current() >= len(self.disks)

    def _update_ram_button(self):
        if self._in_ram_view():
            self.btn_ram.config(text="💾 Volver al disco", bg="#1f6feb")
            self.btn_delete.config(text="🗑 Eliminar de RAM")
        else:
            self.btn_ram.config(text="🧠 Ver RAM", bg="#8957e5")
            self.btn_delete.config(text="🗑 Eliminar")

    # --- Dependencias (programs + sus samples) ---
    def toggle_deps(self):
        self.deps_on = not self.deps_on
        cfg = load_config()
        cfg["deps"] = self.deps_on
        save_config(cfg)
        self._update_deps_button()
        self.log("Dependencias: ON (los programs viajan con sus samples)" if self.deps_on else "Dependencias: OFF")

    def _update_deps_button(self):
        if self.deps_on:
            self.btn_deps.config(text="🔗 Dependencias: ON", bg="#1f6feb", fg="white")
        else:
            self.btn_deps.config(text="🔗 Dependencias: OFF", bg="#30363d", fg="#8b949e")

    def expand_pc_deps(self, paths):
        """
        Lista de (ruta, nombre_en_akai) a enviar. Con Dependencias ON, cada .AKP arrastra los WAV
        que usa (buscados en su misma carpeta del PC) y estos se envian ANTES que el program,
        con el nombre exacto que espera el program.
        """
        paths = list(paths)
        refs_by_norm = {}
        extra = []
        missing = []
        if self.deps_on:   # un multi arrastra sus programas (y estos, sus samples)
            for pth in list(paths):
                if not pth.lower().endswith(".akm"):
                    continue
                try:
                    with open(pth, "rb") as f:
                        progs = [pp["program"] for pp in akm_parse(f.read())["parts"]]
                except Exception:
                    progs = []
                folder = os.path.dirname(pth)
                found = 0
                for prog in dict.fromkeys(progs):
                    cand = next((e.path for e in os.scandir(folder) if e.is_file() and e.name.lower().endswith(".akp")
                                 and AkaiS5000USB.norm_name(e.name) == AkaiS5000USB.norm_name(prog)), None)
                    if cand is None:
                        missing.append(prog + ".AKP")
                    elif os.path.normcase(cand) not in {os.path.normcase(x) for x in paths}:
                        paths.insert(0, cand)
                        found += 1
                    else:
                        found += 1
                self.log(f"Programas del multi '{os.path.basename(pth)}': {found} de {len(set(progs))} encontrados")
        if self.deps_on:
            for pth in paths:
                if not pth.lower().endswith(".akp"):
                    continue
                try:
                    with open(pth, "rb") as f:
                        refs = akp_sample_refs(f.read())
                except Exception:
                    refs = []
                miss_here = []
                for ref in refs:
                    refs_by_norm.setdefault(AkaiS5000USB.norm_name(ref), ref)
                    wav = find_pc_wav_for_ref(os.path.dirname(pth), ref)
                    if wav is None:
                        miss_here.append(ref)
                    elif os.path.normcase(wav) not in {os.path.normcase(x) for x in paths + extra}:
                        extra.append(wav)
                missing += miss_here
                if refs:
                    self.log(f"Dependencias de '{os.path.basename(pth)}': "
                             f"{len(refs) - len(miss_here)} de {len(refs)} sample(s) encontrados")
        if missing:
            self.log("  Faltan en la carpeta del PC: " + ", ".join(sorted(set(missing))))

        def ak_name_for(pth):
            if pth.lower().endswith(".wav"):
                ref = refs_by_norm.get(AkaiS5000USB.norm_name(os.path.basename(pth)))
                if ref:
                    return ref.strip()[:20] + ".WAV"  # nombre exacto que usa el program
            return akai_safe_name(os.path.basename(pth))

        all_paths = paths + extra
        wavs = [x for x in all_paths if x.lower().endswith(".wav")]
        progs = [x for x in all_paths if x.lower().endswith(".akp")]
        multis = [x for x in all_paths if x.lower().endswith(".akm")]
        return [(x, ak_name_for(x)) for x in wavs + progs + multis]   # samples, programas y por ultimo multis

    # --- Reparar deteccion USB (Windows) ---
    def repair_usb(self, connect_after=False):
        if sys.platform != "win32":
            messagebox.showinfo("Aviso", "Esta funcion solo esta disponible en Windows.")
            return
        if self.connected:
            messagebox.showinfo("Reparar detección USB", "El Akai ya esta conectado y funcionando: no hace falta reparar.")
            return
        if self._job is not None or self._bg_busy:
            messagebox.showinfo("Aviso", "Espera: hay una operacion en curso.")
            return
        try:
            devs = usb_check_windows()
        except Exception as ex:
            devs = None
            self.log(f"No se pudo consultar el estado USB: {ex}")
        if devs is not None:
            bad = [d for d in devs if is_failed_usb(*d)]
            good = [d for d in devs if d[0].upper().startswith("USB\\VID_09E8&PID_005E") and d[2] == "OK"]
            for d in devs:
                self.log(f"  USB: {d[1] or '?'} [{d[2]}] {d[0]}" + (f"  ({d[3]})" if len(d) > 3 and d[3] else ""))
            if not devs:
                self.log("  USB: ningun dispositivo USB con error ni ningun AKAI presente")
            if good and not bad:
                self.log("Windows ya detecta bien el AKAI: no hace falta reparar.")
                if connect_after or messagebox.askyesno("Reparar detección USB",
                                                        "Windows ya detecta bien el AKAI S5000.\n¿Conectar ahora?"):
                    self.toggle_connect()
                return
            if not bad and not good:
                if not messagebox.askyesno(
                        "Reparar detección USB",
                        "Windows no ve el sampler (ni con error).\n\n"
                        "Comprueba que esta encendido, que ha terminado de arrancar y que el cable USB esta "
                        "conectado.\n\n¿Buscar cambios de hardware igualmente?"):
                    return
        if not messagebox.askyesno(
                "Reparar detección USB",
                "Se quitara el 'Dispositivo USB desconocido (Error de establecimiento de direccion)' "
                "y se volvera a buscar hardware, como harias a mano en el Administrador de dispositivos.\n\n"
                "Windows te pedira permiso de administrador. ¿Continuar?"):
            return
        self.log("Reparando detección USB (quitar dispositivo fallido + buscar cambios de hardware)…")

        def done(res):
            for r in res.get("errors", []):
                self.log(f"  Con error: {r}")
            for r in res["removed"]:
                self.log(f"  Quitado: {r}")
            if not res["removed"]:
                self.log("  No se encontro ningun dispositivo USB fallido que quitar.")
            if res["akai_ok"]:
                self.log("Windows detecta ahora el AKAI S5000 correctamente.")
                self.after(800, lambda: (not self.connected) and self.toggle_connect())
            else:
                self.log("Windows sigue sin detectar el AKAI correctamente.")
                messagebox.showwarning(
                    "Reparar detección USB",
                    "Windows sigue sin detectar el AKAI correctamente.\n\n"
                    "Prueba a desenchufar y volver a enchufar el cable USB con el sampler ya arrancado, "
                    "usar un puerto trasero de la placa o un hub USB 2.0 con alimentacion, y repite.")

        def fail(ex):
            self.log(f"Reparacion USB no realizada: {ex}")
            messagebox.showwarning("Reparar detección USB", str(ex))

        self.run_bg(usb_repair_windows, done, fail)

    # --- Traza USB completa (para adjuntar a informes de fallos) ---
    TRACE_DIR = os.path.join(APP_DIR, "trazas")

    def _update_trace_button(self):
        if self.akai.trace is not None:
            self.btn_trace.config(text="⏺ Grabando traza USB… (pulsa para parar)", bg="#da3633", fg="white")
        else:
            self.btn_trace.config(text="📝 Grabar traza USB", bg="#2b3242", fg="white")

    def toggle_trace(self):
        if self.akai.trace is not None:
            path = getattr(self, "_trace_path", "")
            self.log("Traza USB detenida.")
            self.akai.stop_trace()
            self._update_trace_button()
            try:
                size = os.path.getsize(path)
            except Exception:
                size = 0
            self.log(f"Traza guardada: {path} ({size / 1024:.0f} KB)")
            if messagebox.askyesno("Traza USB", f"Traza guardada en:\n{path}\n\n¿Abrir la carpeta de trazas?"):
                try:
                    if sys.platform == "win32":
                        os.startfile(self.TRACE_DIR)
                except Exception:
                    pass
            return
        path = os.path.join(self.TRACE_DIR, time.strftime("s5000_traza_%Y%m%d_%H%M%S.txt"))
        import platform
        header = [
            "S5000 Manager v27 - traza USB",
            f"Inicio: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Sistema: {platform.platform()}  ·  Python {platform.python_version()}",
            f"USB: VID {VENDOR_ID:04X} PID {PRODUCT_ID:04X}  ·  conectado: {'si' if self.connected else 'no'}",
        ]
        for d in self.disks:
            header.append(f"Disco: {d['name']}  tipo={d['type']} formato={d['format']} "
                          f"scsi_id={d['scsi_id']} handle={d['handle']} escribible={d['writable']}")
        try:
            self.akai.start_trace(path, header)
        except Exception as ex:
            messagebox.showerror("Error", f"No se pudo crear la traza:\n{ex}")
            return
        self._trace_path = path
        self._update_trace_button()
        self.log(f"Grabando traza USB en: {path}")
        self.log("Reproduce ahora el problema y despues pulsa el boton otra vez para parar.")

    # --- S56K Editor: ceder el USB y recuperarlo al cerrarlo ---
    def launch_s56k(self):
        if self._s56k_proc is not None and self._s56k_proc.poll() is None:
            self.log("S56K Editor ya esta abierto.")
            return
        if self._job is not None or self._bg_busy:
            messagebox.showinfo("Aviso", "Espera: hay una operacion en curso.")
            return
        path = self.s56k_path
        if not path or not os.path.isfile(path):
            path = filedialog.askopenfilename(title="Busca S56K-Editor.exe",
                                              filetypes=[("S56K Editor", "S56K-Editor.exe"), ("Programas", "*.exe")])
            if not path:
                return
            self.s56k_path = path
            cfg = load_config()
            cfg["s56k_path"] = path
            save_config(cfg)
        was_connected = self.connected
        if self.connected:
            self.toggle_connect()  # libera el USB para S56K Editor
        try:
            import subprocess
            self._s56k_proc = subprocess.Popen([path], cwd=os.path.dirname(path))
        except Exception as ex:
            messagebox.showerror("Error", f"No se pudo abrir S56K Editor:\n{ex}")
            if was_connected:
                self.toggle_connect()
            return
        self._s56k_reconnect = was_connected
        self.log("S56K Editor abierto: USB cedido. Al cerrarlo, se reconectara solo.")
        self.lbl_status.config(text="● USB en uso por S56K Editor", fg="#d29922")
        self.btn_s56k.config(state=tk.DISABLED)
        self.after(1000, self._watch_s56k)

    def _watch_s56k(self):
        p = self._s56k_proc
        if p is None:
            return
        if p.poll() is None:
            self.after(1000, self._watch_s56k)
            return
        self._s56k_proc = None
        try:
            self.btn_s56k.config(state=tk.NORMAL)
        except tk.TclError:
            pass
        self.log("S56K Editor cerrado.")
        if getattr(self, "_s56k_reconnect", False) and not self.connected:
            self.log("Reconectando con el Akai…")
            self.after(1500, lambda: (not self.connected) and self.toggle_connect())
        elif not self.connected:
            self.lbl_status.config(text="● Desconectado", fg="#f85149")

    def make_shortcut(self):
        try:
            path = create_desktop_shortcut()
            self.log(f"Acceso directo creado: {path}")
            messagebox.showinfo("S5000 Manager", "Acceso directo creado en el Escritorio.\n"
                                                 "Abre la aplicacion sin la ventana de Python y con su icono.")
        except Exception as ex:
            self.log(f"No se pudo crear el acceso directo: {ex}")
            messagebox.showerror("Error", f"No se pudo crear el acceso directo:\n{ex}")

    # --- Ayuda ---
    def show_help(self):
        dlg = getattr(self, "_about", None)
        if dlg is not None and dlg.winfo_exists():
            dlg.lift()
            return
        self._about = AboutDialog(self)

    # --- Idioma ---
    def set_language(self, lang: str):
        global LANG
        if lang == LANG:
            return
        if self._job is not None or self._bg_busy:
            messagebox.showinfo("Aviso", "Espera: hay una operacion en curso.")
            self.cmb_lang.current([c for c, _ in LANGS].index(LANG))
            return
        LANG = lang
        cfg = load_config()
        cfg["lang"] = lang
        save_config(cfg)
        self._rebuild_ui()

    def set_theme(self, theme: str):
        global THEME
        if theme == THEME:
            return
        if self._job is not None or self._bg_busy:
            messagebox.showinfo("Aviso", "Espera: hay una operacion en curso.")
            self.cmb_theme.current(0 if THEME == "formal" else 1)
            return
        THEME = theme
        cfg = load_config()
        cfg["theme"] = theme
        save_config(cfg)
        for w in list(self.winfo_children()):   # ventanas auxiliares (inspector, CHOP...) se cierran
            if isinstance(w, tk.Toplevel) and w is not getattr(self, "_explorer", None):
                w.destroy()
        self._rebuild_ui()

    def _rebuild_ui(self):
        """Reconstruye la ventana en el nuevo idioma sin perder la conexion ni el estado."""
        old_log = self.txt_log.get("1.0", tk.END).rstrip("\n")
        exp = getattr(self, "_explorer", None)
        exp_loc = None
        if exp is not None and exp.winfo_exists():
            exp_loc = exp.loc
            exp.destroy()
        self._explorer = None
        disk_idx = self.cmb_disk.current() if hasattr(self, "cmb_disk") else -1
        self.stop_audio()
        if getattr(self, "_remote", None) is not None:
            self._remote.close()
        for w in list(self.winfo_children()):
            w.destroy()
        self._build_ui()
        self.txt_log.delete("1.0", tk.END)
        if old_log:
            self.txt_log.insert(tk.END, old_log + "\n")
        self.refresh_pc_list()
        if self.connected:
            self.lbl_status.config(text="● Conectado: AKAI S5000", fg="#3fb950")
            self.btn_conn.config(text="Desconectar USB", bg="#da3633")
            labels = [disk_label(d) for d in self.disks]
            labels.append(tr("RAM (Memoria Interna)"))
            self.cmb_disk["values"] = labels
            if 0 <= disk_idx < len(labels):
                self.cmb_disk.current(disk_idx)
            self.refresh_akai_view()
            if self.clipboard_akai:
                label_mode = "Mover" if self.clipboard_akai[0][4] == "move" else "Copiar"
                self.btn_paste_ak.config(state=tk.NORMAL, text=f"📥 Pegar aquí ({len(self.clipboard_akai)} - {label_mode})")
            if exp_loc is not None:
                self.open_explorer()
                if self._explorer is not None and exp_loc != self._explorer.loc:
                    self._explorer.go(exp_loc)
        self.log({"es": "Idioma: Español", "en": "Language: English", "fr": "Langue : Français"}.get(LANG, ""))

    # --- Explorador tipo Windows ---
    def open_remote(self):
        self.show_tab("sampler")

    def show_tab(self, key):
        """Cambia de pestaña (SAMPLER / ARCHIVOS)."""
        self._tab = key
        pages = {"sampler": self._remote, "files": self._files_page}
        for k, page in pages.items():
            if k == key:
                page.pack(fill=tk.BOTH, expand=True, **({"padx": 12, "pady": 8} if k == "files" else {}))
            else:
                page.pack_forget()
        for k, b in self._tab_btns.items():
            on = k == key
            b.config(bg="#0f2a33" if on else "#181c24", fg="#39c5cf" if on else "#c9d1d9",
                     activebackground="#0f2a33", activeforeground="#39c5cf",
                     highlightbackground="#39c5cf" if on else "#181c24", relief=tk.SOLID if on else tk.FLAT)
        self._remote.set_active(key == "sampler")
        # en SAMPLER la consola se queda en 3 lineas para dejar sitio a la pantalla
        self.txt_log.config(height=3 if key == "sampler" else 6)

    def open_explorer(self):
        if not self.connected or not self.disks:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.")
            return
        if getattr(self, "_explorer", None) is not None and self._explorer.winfo_exists():
            self._explorer.lift()
            self._explorer.focus_force()
            return
        # Recordar donde estaba la ventana principal para volver al cerrar el explorador
        self._main_loc_before_explorer = None
        if not self._in_ram_view() and self.cmb_disk.current() >= 0:
            try:
                handle = self.disks[self.cmb_disk.current()]["handle"]
                self._main_loc_before_explorer = (handle, self._split_akai_path(self.akai.get_disk_path()))
                self.akai.cur_loc = self._main_loc_before_explorer
            except Exception:
                self.akai.recover_bus()
        self._explorer = AkaiExplorer(self)

    def on_explorer_closed(self):
        self._cache_clear()
        loc = getattr(self, "_main_loc_before_explorer", None)
        if self._bg_busy:
            return  # se refrescara al terminar la transferencia
        try:
            if loc and not self._in_ram_view():
                self.akai.nav_to(*loc)
        except Exception:
            self.akai.recover_bus()
        self.refresh_akai_view()

    def toggle_ram_view(self):
        if not self.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.")
            return
        if not self._in_ram_view():
            # Recordar donde estabamos para volver luego a la misma carpeta
            self._last_disk_idx = self.cmb_disk.current()
            self.cmb_disk.current(self._ram_index())
            self.refresh_akai_view()
        else:
            idx = getattr(self, "_last_disk_idx", 0)
            if not self.disks:
                return
            idx = min(max(idx, 0), len(self.disks) - 1)
            self.cmb_disk.current(idx)
            # Ver la RAM no mueve la carpeta del sampler: basta con refrescar
            self.refresh_akai_view()
        self._update_ram_button()

    def on_disk_selected(self, _event):
        if not self.connected:
            return
        idx = self.cmb_disk.current()
        if idx < 0:
            return
        if idx < len(self.disks):
            handle = self.disks[idx]["handle"]
            try:
                self.akai.select_disk(handle)
                self.akai.open_folder("")
                self.refresh_akai_view()
            except Exception as ex:
                if str(self.disks[idx].get("name", "")).strip().lower().startswith("no disk"):
                    self.log(f"{self.disks[idx]['name']}: unidad sin disco (nada que mostrar).")
                    self.refresh_akai_view()
                else:
                    self.log(f"Error seleccionando disco {handle}: {ex}")
        else:
            self.refresh_akai_view()

    def refresh_akai_view(self):
        if not self.connected:
            return
        self.tree_ak.delete(*self.tree_ak.get_children())
        idx = self.cmb_disk.current()
        if idx < 0:
            return
        self._update_ram_button()

        if idx >= len(self.disks):
            self.lbl_ak_path.config(text="Ruta activa: RAM (Memoria Interna)")
            try:
                samples = self.akai.list_ram_samples()
                for i, s in enumerate(samples):
                    self.tree_ak.insert("", tk.END, text=f"🎵 {s}", values=("Sample RAM", "RAM"), tags=("ram_sample", s, str(i)))
                progs = self.akai.list_ram_programs()
                for i, p in enumerate(progs):
                    self.tree_ak.insert("", tk.END, text=f"🎹 {p}", values=("Program RAM", "RAM"), tags=("ram_prog", p, str(i)))
                self.lbl_ak_path.config(text=f"Ruta activa: RAM (Memoria Interna)  —  {len(samples)} samples, {len(progs)} programs")
                if not samples and not progs:
                    self.tree_ak.insert("", tk.END, text="(La RAM del sampler esta vacia)", values=("", "RAM"), tags=("empty",))
                self.log(f"RAM actualizada: {len(samples)} samples, {len(progs)} programs.")
            except Exception as ex:
                self.log(f"Error leyendo RAM: {ex}")
            return

        disk = self.disks[idx]
        try:
            path = self.akai.get_disk_path()
            self.lbl_ak_path.config(text=f"Ruta activa: {disk['name']} : /{path}")
            folders = self.akai.list_folders()
            files = self.akai.list_files()
            for fld in folders:
                self.tree_ak.insert("", tk.END, text=f"📁 {fld}", values=("Carpeta", disk["name"]), tags=("ak_dir", fld))
            for fl in files:
                ext = os.path.splitext(fl)[1].upper() or "Archivo"
                self.tree_ak.insert("", tk.END, text=f"📄 {fl}", values=(ext, disk["name"]), tags=("ak_file", fl))
            self.log(f"{disk['name']}: {len(folders)} carpetas, {len(files)} archivos.")
        except Exception as ex:
            if str(disk.get("name", "")).strip().lower().startswith("no disk"):
                self.lbl_ak_path.config(text=f"{disk['name']}: (sin disco)")
                self.log(f"{disk['name']}: unidad sin disco (nada que mostrar).")
            else:
                self.log(f"Error leyendo directorio en {disk['name']}: {ex}")

    def _select_akai_items_by_names(self, names_to_select):
        """Resalta en el explorador derecho los archivos recien transferidos."""
        targets = {os.path.splitext(n)[0].strip().upper() for n in names_to_select}
        matched = []
        for iid in self.tree_ak.get_children():
            tags = self.tree_ak.item(iid, "tags")
            if tags and len(tags) >= 2:
                stem = os.path.splitext(tags[1])[0].strip().upper()
                if stem in targets or tags[1].strip().upper() in {n.strip().upper() for n in names_to_select}:
                    matched.append(iid)
        if matched:
            self.tree_ak.selection_set(matched)
            self.tree_ak.focus(matched[0])
            self.tree_ak.see(matched[0])

    def on_ak_double_click(self, _event):
        if not self.connected:
            return
        sel = self.tree_ak.selection()
        if not sel:
            return
        tags = self.tree_ak.item(sel[0], "tags")
        if tags and tags[0] == "ak_dir":
            try:
                self.akai.open_folder(tags[1])
                self.refresh_akai_view()
            except Exception as ex:
                self.log(f"Error abriendo carpeta '{tags[1]}': {ex}")
        elif tags and tags[0] in ("ak_file", "ram_sample", "ram_prog"):
            name = tags[1]
            if tags[0] == "ak_file" and not name.lower().endswith((".wav", ".akp")):
                return
            self.inspect_akai_item(tags[0], name, int(tags[2]) if len(tags) > 2 and tags[0] != "ak_file" else 0)

    def _akai_panel_lookup(self):
        """Funcion que dice si un sample (por nombre) esta en la carpeta/RAM que se ve en el panel AKAI."""
        names = set()
        for iid in self.tree_ak.get_children():
            t = self.tree_ak.item(iid, "tags")
            if t and t[0] in ("ak_file", "ram_sample"):
                if t[0] == "ram_sample" or t[1].lower().endswith(".wav"):
                    names.add(AkaiS5000USB.norm_name(t[1]))
        return lambda ref: AkaiS5000USB.norm_name(ref) in names

    def inspect_akai_item(self, kind, name, ram_idx=0):
        is_ram = kind in ("ram_sample", "ram_prog")
        fname = name
        if kind == "ram_sample" and not fname.lower().endswith(".wav"):
            fname += ".WAV"
        if kind == "ram_prog" and not fname.lower().endswith(".akp"):
            fname += ".AKP"
        key = self._cache_key(name, is_ram)
        lookup = self._akai_panel_lookup()
        play = None if fname.lower().endswith(".akp") else (lambda n, d: self._play_preview_bytes(n, d))
        if key in self._dl_cache:
            FileInspector(self, fname, self._dl_cache[key], lookup=lookup, on_play=play)
            return
        self.log(f"Descargando '{name}' para inspeccionar…")

        def work():
            return self.akai.download_from_disk_or_ram(fname if kind == "ram_prog" else name,
                                                      is_ram=is_ram, ram_index=ram_idx)

        def done(data):
            self._cache_put(key, data)
            FileInspector(self, fname, data, lookup=lookup, on_play=play)

        def fail(ex):
            self.akai.recover_bus()
            messagebox.showerror("Error", f"No se pudo leer '{name}':\n{ex}")

        self.run_bg(work, done, fail)

    def akai_up(self):
        if not self.connected or self.cmb_disk.current() >= len(self.disks):
            return
        try:
            self.akai.parent_folder()
            self.refresh_akai_view()
        except Exception as ex:
            self.log(f"Ya estas en la raiz o error subiendo: {ex}")

    def akai_root(self):
        if not self.connected or self.cmb_disk.current() >= len(self.disks):
            return
        try:
            self.akai.open_folder("")
            self.refresh_akai_view()
        except Exception as ex:
            self.log(f"Error volviendo a raiz: {ex}")

    def akai_mkdir(self):
        if not self.connected or self.cmb_disk.current() >= len(self.disks):
            return
        name = simpledialog.askstring("Nueva carpeta en Akai", "Nombre de carpeta (max. 16 caracteres ASCII):")
        if not name:
            return
        safe = "".join(c if c.isalnum() or c in ("_", "-", " ") else "_" for c in name).strip()[:16].upper()
        try:
            self.akai.create_folder(safe)
            self.log(f"Carpeta creada en Akai: {safe}")
            self.refresh_akai_view()
        except Exception as ex:
            self.log(f"Error creando carpeta: {ex}")
            messagebox.showerror("Error", str(ex))

    def akai_rename(self):
        self._cache_clear()
        if not self.connected or self.cmb_disk.current() >= len(self.disks):
            return
        sel = self.tree_ak.selection()
        if not sel:
            return
        tags = self.tree_ak.item(sel[0], "tags")
        if not tags or tags[0] != "ak_file":
            messagebox.showinfo("Aviso", "Selecciona un archivo para renombrar.")
            return
        old_name = tags[1]
        new_name = simpledialog.askstring("Renombrar archivo", f"Nuevo nombre para '{old_name}' (sin extension, max 12 car.):")
        if not new_name:
            return
        safe = "".join(c if c.isalnum() or c in ("_", "-", " ") else "_" for c in new_name).strip()[:12].upper()
        try:
            self.akai.rename_file(old_name, safe)
            self.log(f"Renombrado '{old_name}' -> '{safe}'")
            self.refresh_akai_view()
        except Exception as ex:
            self.log(f"Error renombrando: {ex}")
            messagebox.showerror("Error", str(ex))

    def akai_delete(self):
        self._cache_clear()
        if not self.connected:
            return
        if self._in_ram_view():
            self.akai_delete_ram()
            return
        if self.cmb_disk.current() >= len(self.disks):
            return
        sel = self.tree_ak.selection()
        if not sel:
            return
        if not messagebox.askyesno("Confirmar borrado", f"¿Eliminar {len(sel)} elemento(s) seleccionado(s) del Akai S5000?"):
            return
        for item in sel:
            tags = self.tree_ak.item(item, "tags")
            if not tags:
                continue
            kind, name = tags[0], tags[1]
            try:
                if kind == "ak_dir":
                    self.akai.delete_folder(name)
                elif kind == "ak_file":
                    self.akai.delete_file(name)
                self.log(f"Eliminado de disco: {name}")
            except Exception as ex:
                self.log(f"Error eliminando '{name}': {ex}")
        self.refresh_akai_view()

    def akai_delete_ram(self):
        """Borra de la RAM del sampler los samples/programs seleccionados (no toca el disco)."""
        sel = self.tree_ak.selection()
        items = []
        for s_ in sel:
            tags = self.tree_ak.item(s_, "tags")
            if tags and tags[0] in ("ram_sample", "ram_prog"):
                items.append((tags[0] == "ram_prog", tags[1]))
        if not items:
            messagebox.showinfo("Aviso", "Selecciona uno o varios samples o programs de la RAM.")
            return
        n_s = sum(1 for p, _ in items if not p)
        n_p = len(items) - n_s
        detalle = ", ".join(x for x in (f"{n_s} sample(s)" if n_s else "", f"{n_p} program(s)" if n_p else "") if x)
        nombres = "\n".join(f"  • {nm}" for _, nm in items[:12]) + ("\n  ..." if len(items) > 12 else "")
        if not messagebox.askyesno(
            "Eliminar de la RAM",
            f"¿Eliminar {detalle} de la RAM del Akai?\n\n{nombres}\n\n"
            "Lo que no hayas guardado en disco se perdera. Los archivos del disco no se tocan."):
            return
        ok = 0
        for is_prog, name in items:
            try:
                self.akai.delete_ram_by_name(name, is_program=is_prog)
                ok += 1
                self.log(f"Eliminado de RAM: {name}")
            except Exception as ex:
                self.akai.recover_bus()
                self.log(f"Error eliminando '{name}' de RAM: {ex}")
            self.update_idletasks()
        self.log(f"RAM: {ok}/{len(items)} elemento(s) eliminados.")
        self.refresh_akai_view()

    def _get_selected_pc_files(self):
        if not self.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.")
            return []
        sel = self.tree_pc.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona uno o varios archivos .WAV o .AKP en el panel izquierdo.")
            return []
        items = []
        for s in sel:
            tags = self.tree_pc.item(s, "tags")
            if tags and tags[0] == "file":
                ext = os.path.splitext(tags[1])[1].lower()
                if ext in (".wav", ".akp", ".akm"):
                    items.append(tags[1])
        if not items:
            messagebox.showwarning("Formato no soportado", "Selecciona archivos .WAV, .AKP o .AKM.")
        return items

    def upload_to_ram(self):
        if self._job is not None or self._bg_busy:
            self.log("Espera: hay una operacion en curso.")
            return
        self._cache_clear()
        files = self._get_selected_pc_files()
        if not files:
            return
        uploaded_names = []
        plan = self.expand_pc_deps(files)
        if any(p.lower().endswith(".akm") for p, _n in plan):
            self.log("Los multis (.AKM) solo se pueden guardar en disco: se envian a RAM sus programas y samples.")
            plan = [(p, n) for p, n in plan if not p.lower().endswith(".akm")]
        self.job_start(len(plan))
        for path, ak_name in plan:
            if not self.job_next(1):
                break
            is_prog = path.lower().endswith(".akp")
            raw = clean_wav_bytes(path) if not is_prog else open(path, "rb").read()
            if path.lower().endswith(".akp"):
                raw = akp_safe_refs(raw)
            try:
                self.log(f"Enviando '{ak_name}' ({len(raw)} bytes) a RAM...")
                self.update_idletasks()
                self.akai.send_item_to_ram(raw, ak_name, is_program=is_prog)
                self._end_progress()
                # Ya tenemos los bytes: el Play de este sample en RAM sera instantaneo
                self._cache_put(("RAM", AkaiS5000USB.norm_name(ak_name)), raw)
                uploaded_names.append(ak_name)
                self.job_file_done()
                self.log(f"Transferido a RAM con exito: {ak_name}")
            except Exception as ex:
                self.log(f"Fallo enviando '{ak_name}' a RAM: {ex}")
                messagebox.showerror("Error de transferencia", str(ex))
                break

        self.job_end()
        if uploaded_names:
            # Cambiar la vista de AKAI a RAM y refrescar automaticamente
            ram_idx = len(self.disks)
            if self.cmb_disk.current() != ram_idx:
                self.cmb_disk.current(ram_idx)
            time.sleep(0.15)
            self.refresh_akai_view()
            self._select_akai_items_by_names(uploaded_names)

    def upload_and_save_disk(self):
        if self._job is not None or self._bg_busy:
            self.log("Espera: hay una operacion en curso.")
            return
        self._cache_clear()
        if self.cmb_disk.current() >= len(self.disks):
            messagebox.showinfo("Aviso", "Selecciona uno de tus discos (AKAI HD1-HD4) en el desplegable superior.")
            return
        files = self._get_selected_pc_files()
        if not files:
            return
        saved_names = []
        plan = self.expand_pc_deps(files)
        self.job_start(len(plan))
        for path, ak_name in plan:
            if not self.job_next(1):
                break
            is_prog = path.lower().endswith((".akp", ".akm"))
            raw = clean_wav_bytes(path) if not is_prog else open(path, "rb").read()
            if path.lower().endswith(".akp"):
                raw = akp_safe_refs(raw)
            try:
                self.log(f"Escribiendo '{ak_name}' ({len(raw)} bytes) directamente en el disco activo...")
                self.update_idletasks()
                self.akai.put_file_to_disk(raw, ak_name)
                self._end_progress()
                if not self.akai.wait_file_on_disk(ak_name):
                    raise RuntimeError(f"El Akai acepto la orden de guardar pero '{ak_name}' no aparece en la carpeta del disco.")
                saved_names.append(ak_name)
                self.job_file_done()
                self._cache_put((self.lbl_ak_path.cget("text"), ak_name), raw)
                self.log(f"Guardado y verificado en disco: {ak_name}")
            except Exception as ex:
                self._end_progress()
                self.akai.recover_bus()
                self.log(f"Error subiendo/guardando '{ak_name}': {ex}")
                messagebox.showerror("Error", str(ex))
                break

        self.job_end()
        if saved_names:
            time.sleep(0.2)
            self.refresh_akai_view()
            self._select_akai_items_by_names(saved_names)

    # --- AKAI -> PC ---
    def download_selected_to_pc(self):
        if self._job is not None or self._bg_busy:
            self.log("Espera: hay una operacion en curso.")
            return
        if not self.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.")
            return
        sel = self.tree_ak.selection()
        if not sel:
            messagebox.showinfo("Aviso", "Selecciona uno o varios archivos en el panel derecho del Akai.")
            return

        current_disk_path = ""
        if self.cmb_disk.current() < len(self.disks):
            try:
                current_disk_path = self.akai.get_disk_path()
            except Exception:
                pass

        downloaded = 0
        work = []
        for item in sel:
            tags = self.tree_ak.item(item, "tags")
            if tags and tags[0] in ("ak_file", "ram_sample", "ram_prog"):
                work.append((tags[0], tags[1], int(tags[2]) if len(tags) > 2 and tags[0] != "ak_file" else 0))
        # Para Dependencias: samples visibles en la carpeta/RAM actual
        panel_wavs = {}
        for iid in self.tree_ak.get_children():
            t = self.tree_ak.item(iid, "tags")
            if t and (t[0] == "ram_sample" or (t[0] == "ak_file" and t[1].lower().endswith(".wav"))):
                panel_wavs[AkaiS5000USB.norm_name(t[1])] = (t[0], t[1], int(t[2]) if len(t) > 2 and t[0] != "ak_file" else 0)
        queued = {AkaiS5000USB.norm_name(w[1]) + w[0] for w in work}
        self.job_start(len(work) or 1)
        wi = 0
        while wi < len(work):
            kind, name, ram_idx = work[wi]
            wi += 1
            if not self.job_next(1):
                break
            is_ram = kind in ("ram_sample", "ram_prog")

            out_name = name
            if kind == "ram_sample" and not out_name.upper().endswith(".WAV"):
                out_name += ".WAV"
            elif kind == "ram_prog" and not out_name.upper().endswith(".AKP"):
                out_name += ".AKP"

            try:
                self.log(f"Extrayendo '{name}' hacia PC...")
                self.update_idletasks()
                data = self._fetch_akai_item(name, is_ram, ram_idx, "archivo")
                dst = os.path.join(self.pc_dir, out_name)
                with open(dst, "wb") as f:
                    f.write(data)
                downloaded += 1
                self.job_file_done()
                self.log(f"Guardado en PC ({len(data)} bytes): {dst}")
                if self.deps_on and out_name.lower().endswith(".akp"):
                    refs = akp_sample_refs(data)
                    added, missing = 0, []
                    for ref in refs:
                        hit = panel_wavs.get(AkaiS5000USB.norm_name(ref))
                        if hit is None:
                            missing.append(ref)
                            continue
                        k = AkaiS5000USB.norm_name(hit[1]) + hit[0]
                        if k not in queued:
                            queued.add(k)
                            work.append(hit)
                            added += 1
                    if added:
                        self.job_add(added)
                    self.log(f"Dependencias de '{out_name}': {added} sample(s) mas a traer" +
                             (f" (no estan aqui: {', '.join(missing)})" if missing else ""))
            except Exception as ex:
                self.akai.recover_bus()
                self.log(f"Error trayendo '{name}': {ex}")
                self.log(f"Volcado crudo de la ultima respuesta USB: {DEBUG_DUMP_PATH}")
                extra_tip = ""
                if ".iso" in current_disk_path.lower():
                    extra_tip = (
                        "\n\nNota: Estas dentro de una imagen virtual (.iso) montada en el SCSI2SD. "
                        "El firmware del S5000 suele bloquear la descarga directa desde archivos .iso virtuales por USB.\n"
                        "Solucion directa: pulsa LOAD en el frontal del Akai S5000 para cargar el sample/programa en RAM, "
                        "elige 'RAM (Memoria Interna)' en el desplegable superior y pulsa 'Traer al PC'."
                    )
                messagebox.showerror("Error al traer al PC", f"Fallo con '{name}':\n{ex}{extra_tip}")
                break

        self.job_end()
        if downloaded > 0:
            self.refresh_pc_list()

    def _ak_context(self, e):
        iid = self.tree_ak.identify_row(e.y)
        if not iid:
            return
        if iid not in self.tree_ak.selection():
            self.tree_ak.selection_set(iid)
        t = self.tree_ak.item(iid, "tags")
        m = tk.Menu(self, tearoff=0)
        if t and t[0] == "ak_file" and t[1].lower().endswith((".wav", ".akp", ".akm")):
            m.add_command(label="▶ Cargar en memoria", command=self.load_selected_to_memory)
        m.add_command(label="⬅ Traer al PC", command=self.download_selected_to_pc)
        m.tk_popup(e.x_root, e.y_root)

    def load_selected_to_memory(self):
        """Disco del Akai -> memoria del Akai (sin pasar por el PC)."""
        if self._job is not None or self._bg_busy:
            self.log("Espera: hay una operacion en curso.")
            return
        if not self.connected:
            messagebox.showwarning("Aviso", "Conecta primero el Akai S5000 por USB.")
            return
        files = []
        for iid in self.tree_ak.selection():
            t = self.tree_ak.item(iid, "tags")
            if t and t[0] == "ak_file" and t[1].lower().endswith((".wav", ".akp", ".akm")):
                files.append(t[1])
        if not files:
            messagebox.showinfo("Aviso", "Selecciona en el disco del Akai uno o varios WAV, AKP o AKM.\n"
                                         "(Lo que ya está en RAM no hace falta cargarlo.)")
            return
        # primero multis, luego programas y al final samples sueltos
        files.sort(key=lambda n: {".akm": 0, ".akp": 1}.get(n.lower()[-4:], 2))
        self.job_start(len(files))
        ns = np_ = 0
        for name in files:
            if not self.job_next(1):
                break
            try:
                self.log(f"Cargando '{name}' en la memoria del Akai...")
                self.update_idletasks()
                a, b = self.akai.load_disk_to_memory(name)
                ns += a
                np_ += b
                self.job_file_done()
                self.log(f"  '{name}' cargado: +{a} sample(s), +{b} programa(s) en RAM")
            except Exception as ex:
                self.akai.recover_bus()
                self.log(f"Error cargando '{name}': {ex}")
                messagebox.showerror("Error al cargar", f"No se pudo cargar '{name}' en la memoria del Akai:\n{ex}")
                break
        self.job_end()
        if ns or np_:
            first = files[0].lower()
            self._remote.request_redraw("MULTI" if first.endswith(".akm") else
                                        "PROGRAM" if first.endswith(".akp") else "SAMPLE")
        self.log(f"Carga terminada: {ns} sample(s) y {np_} programa(s) nuevos en la memoria del Akai. "
                 f"Puedes tocarlos con el teclado MIDI o verlos en 🧠 Ver RAM.")
        self._cache_clear()

    # --- MOVER / COPIAR ENTRE CARPETAS Y DISCOS ---
    def stage_akai_clipboard(self, mode: str):
        if not self.connected or self.cmb_disk.current() >= len(self.disks):
            messagebox.showinfo("Aviso", "Selecciona archivos dentro de un disco del Akai (AKAI HD1-HD4).")
            return
        sel = self.tree_ak.selection()
        files = [self.tree_ak.item(s, "tags")[1] for s in sel if self.tree_ak.item(s, "tags") and self.tree_ak.item(s, "tags")[0] == "ak_file"]
        if not files:
            messagebox.showinfo("Aviso", "Selecciona uno o varios archivos en el disco del Akai.")
            return
        disk = self.disks[self.cmb_disk.current()]
        try:
            cur_path = self.akai.get_disk_path()
        except Exception:
            cur_path = ""
        self.clipboard_akai = [(disk["handle"], disk["name"], cur_path, f, mode) for f in files]
        label_mode = "Mover" if mode == "move" else "Copiar"
        self.btn_paste_ak.config(state=tk.NORMAL, text=f"📥 Pegar aquí ({len(files)} - {label_mode})")
        self.log(f"{label_mode} en cola: {len(files)} archivo(s) desde {disk['name']}:/{cur_path}")

    @staticmethod
    def _split_akai_path(folder_path: str):
        return tuple(p for p in (folder_path or "").replace("\\", "/").split("/") if p)

    def _navigate_to_akai_path(self, disk_handle: int, folder_path: str):
        self.akai.nav_to(disk_handle, self._split_akai_path(folder_path))

    def paste_akai_clipboard(self):
        self._cache_clear()
        if not self.connected or not self.clipboard_akai or self.cmb_disk.current() >= len(self.disks):
            return
        dst_disk = self.disks[self.cmb_disk.current()]
        try:
            dst_path = self.akai.get_disk_path()
        except Exception:
            dst_path = ""

        moved_or_copied = 0
        for src_handle, src_disk_name, src_path, filename, mode in list(self.clipboard_akai):
            if src_handle == dst_disk["handle"] and src_path == dst_path:
                self.log(f"Omitido '{filename}': origen y destino son la misma carpeta.")
                continue
            try:
                self.log(f"{'Moviendo' if mode == 'move' else 'Copiando'} '{filename}' -> {dst_disk['name']}:/{dst_path}...")
                self.update_idletasks()

                # 1) Leer el archivo del origen (descarga USB, ya probada)
                self._navigate_to_akai_path(src_handle, src_path)
                data = self.akai.download_from_disk_or_ram(filename)
                self._end_progress()

                # 2) Escribirlo directamente en la carpeta destino (0x40, sin pasar por RAM)
                self._navigate_to_akai_path(dst_disk["handle"], dst_path)
                self.akai.put_file_to_disk(data, filename)
                self._end_progress()
                if not self.akai.wait_file_on_disk(filename):
                    raise RuntimeError(
                        f"No se pudo verificar '{filename}' en el destino. "
                        + ("El original NO se ha borrado." if mode == "move" else ""))

                # Solo se borra el original cuando la copia esta verificada en destino
                if mode == "move":
                    self._navigate_to_akai_path(src_handle, src_path)
                    self.akai.delete_file(filename)
                    self._navigate_to_akai_path(dst_disk["handle"], dst_path)

                moved_or_copied += 1
                self.log(f"Completado: {filename}")
            except Exception as ex:
                self._end_progress()
                self.akai.recover_bus()
                try:
                    self._navigate_to_akai_path(dst_disk["handle"], dst_path)
                except Exception:
                    pass
                self.log(f"Error con '{filename}': {ex}")
                messagebox.showerror("Error al pegar", f"Fallo procesando '{filename}':\n{ex}")
                break

        self.clipboard_akai = []
        self.btn_paste_ak.config(state=tk.DISABLED, text="📥 Pegar aquí (0)")
        self.refresh_akai_view()


if __name__ == "__main__":
    _cfg0 = load_config()
    LANG = _cfg0.get("lang", "es")
    if LANG not in ("es", "en", "fr"):
        LANG = "es"
    THEME = _cfg0.get("theme", "formal")
    app = S5000ManagerApp()
    app.mainloop()
