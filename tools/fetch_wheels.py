#!/usr/bin/env python3
"""Descarga en installer/wheels las librerias USB que el instalador instala sin conexion
(pyusb y libusb-package para Windows de 64 bits, y sounddevice para el audio ASIO/WASAPI). Solo hace falta una vez, o para actualizarlas."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "installer", "wheels")
os.makedirs(OUT, exist_ok=True)
for ver in ("3.10", "3.11", "3.12", "3.13", "3.14"):
    subprocess.run([sys.executable, "-m", "pip", "download", "--quiet", "--only-binary=:all:",
                    "--platform", "win_amd64", "--python-version", ver, "--implementation", "cp",
                    "-d", OUT, "pyusb", "libusb-package", "sounddevice"], check=False)
print("Ruedas en", OUT, ":", ", ".join(sorted(os.listdir(OUT))))
