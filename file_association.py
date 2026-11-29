# -*- coding: utf-8 -*-
"""Register U Draw's Windows project extensions for the current user."""
import os

from project_format import NATIVE_PROJECT_SUFFIXES


def register_project_associations(executable):
    import ctypes
    import winreg

    executable = os.path.normpath(executable)
    classes = r"Software\Classes"
    prog = "UDraw.Project"
    app_key = rf"Applications\{os.path.basename(executable)}"
    command = f'"{executable}" "%1"'
    changed = False

    def write(key, name, value, *, respect_existing=False):
        nonlocal changed
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, rf"{classes}\{key}", 0,
                                winreg.KEY_READ | winreg.KEY_WRITE) as target:
            try:
                current, _ = winreg.QueryValueEx(target, name)
            except FileNotFoundError:
                current = None
            if current == value or (respect_existing and current):
                return
            winreg.SetValueEx(target, name, 0, winreg.REG_SZ, value)
            changed = True

    try:
        write(prog, "", "U Draw 工程")
        write(rf"{prog}\DefaultIcon", "", executable + ",0")
        write(rf"{prog}\shell\open\command", "", command)
        write(app_key, "FriendlyAppName", "U Draw")
        write(rf"{app_key}\shell\open\command", "", command)
        for suffix in NATIVE_PROJECT_SUFFIXES:
            write(suffix, "", prog, respect_existing=True)
            write(rf"{suffix}\OpenWithProgids", prog, "")
            write(rf"{app_key}\SupportedTypes", suffix, "")
    except OSError:
        # The user can still select U Draw in the Windows Open With dialog.
        return
    if changed:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
