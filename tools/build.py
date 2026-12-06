#!/usr/bin/env python3
"""
Genera el paquete de distribucion de S5000 Manager a partir del paquete de desarrollo.

    py tools/build.py                 -> sube el numero de compilacion (1.27.0 -> 1.27.1) y genera el instalador
    py tools/build.py --minor         -> sube la version menor (1.27.5 -> 1.28.0)
    py tools/build.py --same          -> recompila con la misma version
    py tools/build.py --out <carpeta> -> carpeta de salida (por defecto ../DISTRIBUCION junto a este paquete)
    py tools/build.py --note "texto"  -> añade la linea al CHANGELOG.md en la nueva version

Pasos:
  1. Calcula la version (archivo VERSION) y la escribe en APP_BUILD dentro del programa.
  2. Comprueba que el programa compila (sintaxis).
  3. Prepara build/stage con el programa, iconos, manuales, LEEME y las librerias USB (wheels).
  4. Compila installer/S5000_Manager.nsi con NSIS (makensis) -> S5000_Manager_Setup_<version>.exe
  5. Lo empaqueta todo en un solo S5000_Manager_<version>.zip: el instalador, los LEEME en
     español, ingles y frances y la carpeta Portable (el programa sin instalar).

En Windows hace falta NSIS (https://nsis.sourceforge.io). El script lo busca en el PATH y en
"C:\\Program Files (x86)\\NSIS". Si no lo encuentra, el ZIP lleva solo la version portable y lo avisa.
"""
import argparse
import datetime
import os
import py_compile
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "S5000_Manager.pyw")
DOCS = os.path.join(ROOT, "docs")
ASSETS = os.path.join(ROOT, "assets")
INST = os.path.join(ROOT, "installer")
VERSION_FILE = os.path.join(ROOT, "VERSION")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
README_FILES = ("LEEME.txt", "README_EN.txt", "LISEZMOI_FR.txt")   # español, ingles, frances


def find_makensis():
    for name in ("makensis", "makensis.exe"):
        p = shutil.which(name)
        if p:
            return p
    for base in (os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 os.environ.get("ProgramFiles", r"C:\Program Files")):
        p = os.path.join(base, "NSIS", "makensis.exe")
        if os.path.isfile(p):
            return p
    return None


def bump(ver, how):
    a, b, c = (int(x) for x in ver.strip().split("."))
    if how == "minor":
        return f"{a}.{b + 1}.0"
    if how == "same":
        return f"{a}.{b}.{c}"
    return f"{a}.{b}.{c + 1}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minor", action="store_true")
    ap.add_argument("--same", action="store_true")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(ROOT), "DISTRIBUCION"))
    ap.add_argument("--note", action="append", default=[])
    a = ap.parse_args()

    old = open(VERSION_FILE, encoding="utf-8").read().strip()
    ver = bump(old, "minor" if a.minor else "same" if a.same else "patch")
    print(f"Version: {old} -> {ver}")

    # 1. version dentro del programa
    code = open(SRC, encoding="utf-8").read()
    code, n = re.subn(r'^APP_BUILD = "[^"]*"', f'APP_BUILD = "{ver}"', code, count=1, flags=re.M)
    if n != 1:
        sys.exit("No se encuentra la linea APP_BUILD en el programa.")
    with open(SRC, "w", encoding="utf-8", newline="\n") as f:
        f.write(code)
    with open(VERSION_FILE, "w", encoding="utf-8") as f:
        f.write(ver + "\n")
    if a.note:
        log = open(CHANGELOG, encoding="utf-8").read() if os.path.isfile(CHANGELOG) else "# Cambios\n"
        head, _, rest = log.partition("\n")
        entry = f"\n## {ver} — {datetime.date.today():%Y-%m-%d}\n" + "".join(f"- {t}\n" for t in a.note)
        with open(CHANGELOG, "w", encoding="utf-8") as f:
            f.write(head + "\n" + entry + rest)

    # 2. sintaxis
    py_compile.compile(SRC, doraise=True)

    # 3. carpeta de preparacion
    stage = os.path.join(ROOT, "build", "stage")
    shutil.rmtree(os.path.join(ROOT, "build"), ignore_errors=True)
    os.makedirs(os.path.join(stage, "wheels"))
    shutil.copy2(SRC, os.path.join(stage, "S5000_Manager.pyw"))
    for fn in ("s5000_icon.ico", "s5000_icon.png"):
        shutil.copy2(os.path.join(ASSETS, fn), stage)
    for fn in ("Manual_S5000_Manager.html", "Manual_S5000_Manager_EN.html", "Manual_S5000_Manager_FR.html"):
        shutil.copy2(os.path.join(DOCS, fn), stage)
    for fn in os.listdir(os.path.join(INST, "wheels")):
        if fn.endswith(".whl"):
            shutil.copy2(os.path.join(INST, "wheels", fn), os.path.join(stage, "wheels"))
    for rd in README_FILES:
        txt = open(os.path.join(INST, rd), encoding="utf-8").read().replace("{VERSION}", ver)
        with open(os.path.join(stage, rd), "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(txt)
    with open(os.path.join(stage, "VERSION.txt"), "w", encoding="utf-8") as f:
        f.write(f"S5000 Manager {ver}\nGenerado: {datetime.datetime.now():%Y-%m-%d %H:%M}\n")

    os.makedirs(a.out, exist_ok=True)
    # 4. instalador (en build/, luego va dentro del ZIP)
    setup = os.path.join(ROOT, "build", f"S5000_Manager_Setup_{ver}.exe")
    mk = find_makensis()
    if mk:
        cmd = [mk, "-V2", "-INPUTCHARSET", "UTF8", f"-DVERSION={ver}", f"-DSTAGE={stage}", f"-DOUTFILE={setup}",
               os.path.join(INST, "S5000_Manager.nsi")]
        if subprocess.run(cmd, cwd=INST).returncode != 0:
            sys.exit("Error compilando el instalador con NSIS.")
    else:
        setup = None
        print("AVISO: no se encuentra NSIS (makensis); el ZIP llevara solo la version portable.")

    # 5. un solo ZIP de distribucion:
    #    S5000_Manager_<ver>/  Setup.exe + LEEME (es/en/fr) + Portable/ (el programa sin instalar)
    top = f"S5000_Manager_{ver}"
    zpath = os.path.join(a.out, f"{top}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        if setup:
            z.write(setup, f"{top}/{os.path.basename(setup)}")
        for rd in README_FILES:
            z.write(os.path.join(stage, rd), f"{top}/{rd}")
        for base, _dirs, files in os.walk(stage):
            for fn in files:
                full = os.path.join(base, fn)
                z.write(full, f"{top}/Portable/" + os.path.relpath(full, stage).replace(os.sep, "/"))
    print("Distribucion:", zpath)

    # se quitan las distribuciones anteriores (el historial queda en el CHANGELOG)
    for fn in os.listdir(a.out):
        full = os.path.join(a.out, fn)
        if full != zpath and fn.startswith("S5000_Manager_") or fn in README_FILES:
            try:
                os.remove(full)
            except OSError:
                pass


if __name__ == "__main__":
    main()
