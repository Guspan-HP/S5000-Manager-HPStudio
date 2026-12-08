S5000 Manager {VERSION}
PC <-> AKAI S5000 / S6000 file manager over USB (IB-S56USB card)
Guspan · Habitaculo Perfecto Studios · Gustavo@com-3.es
======================================================================

INSTALLATION
------------
1. If you do not have it yet, install Python 3.10 or later from https://www.python.org
   ticking the "Add python.exe to PATH" box.
2. Run S5000_Manager_Setup_{VERSION}.exe and follow the steps.
   - It installs for your user (no administrator rights needed) in
     %LOCALAPPDATA%\Programs\S5000 Manager
   - It installs the USB libraries (pyusb, libusb-package) included in the installer.
   - It installs sounddevice to listen through ASIO/WASAPI with low delay (🔊 Audio button).
   - It creates the "S5000 Manager" icon on the Desktop and in the Start menu.
3. The IB-S56USB card must use the WinUSB driver (if S56K Editor works on your
   PC, it is already fine).

To update to a new version, just run the new installer: your preferences are kept.

To uninstall: Start menu > S5000 Manager > Uninstall S5000 Manager,
or Windows Settings > Apps.

If Windows shows "Windows protected your PC", click "More info" and then
"Run anyway" (the installer is not digitally signed).

PORTABLE VERSION (no installation)
----------------------------------
Copy the Portable folder wherever you like, open a command prompt and run once:
    py -m pip install pyusb libusb-package
Then open S5000_Manager.pyw by double-clicking it.

The full manual (Español, English, Français) is in the program folder and opens
with the "❓ Help" button. Choose the program language with the 🌐 selector at the
bottom right.

Español: LEEME.txt   ·   Français : LISEZMOI_FR.txt
