"""Установщик Multilink: копирует программу в профиль пользователя, создаёт ярлыки и запись для удаления."""
import ctypes
import os
import shutil
import subprocess
import sys
import winreg

from i18n import set_language, tr

APP = "Multilink"
VERSION = "1.6"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Multilink"


def box(text, flags=0x40):
    return ctypes.windll.user32.MessageBoxW(0, text, tr("Установка {app} {version}", app=APP, version=VERSION), flags)


def shortcut(path, target):
    cmd = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); "
           f"$s.TargetPath='{target}'; $s.WorkingDirectory='{os.path.dirname(target)}'; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, creationflags=NO_WINDOW)


def restore_internet_settings():
    """Если старая версия была закрыта принудительно, вернуть сохранённые ею настройки прокси."""
    import json
    state = os.path.join(os.environ["LOCALAPPDATA"], APP, "state.json")
    try:
        with open(state, encoding="utf-8") as f:
            data = json.load(f)
        saved = data.get("saved_proxy")
        if not saved:
            return
        key = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_ALL_ACCESS) as k:
            for name, val in saved.items():
                if val is None:
                    try:
                        winreg.DeleteValue(k, name)
                    except FileNotFoundError:
                        pass
                else:
                    winreg.SetValueEx(k, name, 0, val[1], val[0])
        ctypes.windll.wininet.InternetSetOptionW(0, 39, 0, 0)
        ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)
        data["saved_proxy"] = None
        with open(state, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def load_language():
    """Язык установщика — как в уже установленной программе, иначе английский."""
    import json
    try:
        with open(os.path.join(os.environ["LOCALAPPDATA"], APP, "settings.json"), encoding="utf-8") as f:
            set_language(json.load(f).get("lang", "en"))
    except Exception:
        set_language("en")


def main():
    load_language()
    text = tr(
        "{app} объединяет несколько интернет-подключений (Ethernet, Wi-Fi, телефон по USB) "
        "и ускоряет загрузки: браузер, торренты, Steam, игровые лаунчеры — автоматически.\n\n"
        "Программа живёт в трее у часов; двойной щелчок по значку открывает окно со скоростью каждого канала, "
        "там же каналы можно включать и выключать. "
        "При запуске Windows спросит разрешение администратора — оно нужно, чтобы ускорять Steam.\n\n"
        "Установить?", app=APP)
    if box(text, 0x24) != 6:
        return

    src = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(__file__)), "Multilink.exe")
    dest_dir = os.path.join(os.environ["LOCALAPPDATA"], "Programs", APP)
    exe = os.path.join(dest_dir, "Multilink.exe")
    subprocess.run(["taskkill", "/F", "/IM", "Multilink.exe"], capture_output=True, creationflags=NO_WINDOW)
    restore_internet_settings()
    os.makedirs(dest_dir, exist_ok=True)
    try:
        shutil.copy2(src, exe)
    except OSError as e:
        box(tr("Не удалось заменить файлы — похоже, Multilink сейчас запущен.\n\n"
               "Щёлкни правой кнопкой по значку Multilink в трее → «Выход» и запусти установку ещё раз."), 0x30)
        return

    start_menu = os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs", f"{APP}.lnk")
    shortcut(start_menu, exe)
    desktop = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP}.lnk")
    if box(tr("Создать ярлык на рабочем столе?"), 0x24) == 6:
        shortcut(desktop, exe)

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, val in {
            "DisplayName": APP,
            "DisplayVersion": VERSION,
            "Publisher": APP,
            "DisplayIcon": exe,
            "InstallLocation": dest_dir,
            "UninstallString": f'"{exe}" --uninstall',
        }.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, os.path.getsize(exe) // 1024)

    if box(tr("Готово! Запустить Multilink сейчас?\n\nЗначок появится в трее у часов "
              "(может прятаться за стрелкой ^)."), 0x24) == 6:
        os.startfile(exe)


if __name__ == "__main__":
    main()
