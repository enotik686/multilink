"""
Multilink — приложение в трее Windows с окном статистики.
Объединяет интернет-подключения (Ethernet, Wi-Fi, USB-модем) для браузеров, торрентов, Steam, лаунчеров и др.

  Multilink.exe              запустить (значок в трее, окно — щелчок по значку)
  Multilink.exe --minimized  запустить свёрнутым в трей (автозапуск)
  Multilink.exe --uninstall  удалить программу (вызывается из «Приложения» Windows)
"""
import asyncio
import ctypes
import ipaddress
import json
import os
import queue
import socket
import ssl
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
import winreg
from collections import Counter, deque

import customtkinter as ctk
import pystray
from PIL import Image, ImageDraw

import ifstats
import multilink as ml
from i18n import LANGUAGES, language, set_language, tr

APP = "Multilink"
VERSION = "1.6"
PORT = 1080
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
STATE_FILE = os.path.join(DATA_DIR, "state.json")   # что вернуть, если программа упала + счётчики за месяц
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ROUTE_INTERVAL = 10                                  # как часто раскладывать соединения приложений, сек
LINK_SCAN_INTERVAL = 10                              # как часто искать новые/пропавшие подключения, сек
PING_INTERVAL = 5
PING_TARGETS = [("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443)]
PING_TIMEOUT = 5
DEAD_AFTER = 3                                       # неудачных проверок подряд, чтобы счесть канал без связи
ALIVE_TRAFFIC = 100_000                              # байт/с: столько принимается — начатые загрузки идут
HISTORY = 3600                                       # сколько секунд скорости хранить для графика
PERIODS = {"1 мин": 60, "3 мин": 180, "5 мин": 300, "10 мин": 600, "30 мин": 1800, "60 мин": 3600}
GRAPH_POINTS = 240                                   # сколько точек рисовать (длинные периоды усредняются)
# игровой режим: замер пинга до региона игровых серверов (TCP-подключение к адресам AWS / Яндекса)
GAME_REGIONS = {"Франкфурт": "ec2.eu-central-1.amazonaws.com", "Стокгольм": "ec2.eu-north-1.amazonaws.com",
                "Ирландия": "ec2.eu-west-1.amazonaws.com", "Милан": "ec2.eu-south-1.amazonaws.com",
                "Москва": "ya.ru", "Тель-Авив": "ec2.il-central-1.amazonaws.com",
                "ОАЭ": "ec2.me-central-1.amazonaws.com"}
GAME_DEFAULT_REGION = "Франкфурт"
GAME_PING_INTERVAL = 10
GAME_SWITCH_MS = 20                                  # «Авто» меняет канал, только если другой лучше на 20+ мс
GAME_METRIC, GAME_METRIC_OTHER = 5, 50               # метрики интерфейсов: меньше — основной канал
QBT_INI = os.path.join(os.environ.get("APPDATA", ""), "qBittorrent", "qBittorrent.ini")
# резерв: подключается, когда основные каналы загружены, и отключается, когда нагрузка спала
RESERVE_ON_UTIL, RESERVE_ON_SECONDS = 0.8, 5
RESERVE_OFF_UTIL, RESERVE_OFF_SECONDS = 0.6, 60
RESERVE_MIN_LOAD = 500_000                           # байт/с: при меньшей нагрузке резерв не нужен
# Проверка обновлений: адрес JSON вида {"version": "1.5", "url": "https://.../Multilink-Setup.exe", "notes": "..."}.
# Пусто — проверка выключена (нужно место, куда выкладывать новые версии, например GitHub Releases).
UPDATE_URL = ""
UPDATE_INTERVAL = 6 * 3600
DEV = "--dev" in sys.argv                            # проверка из исходников: свой порт и папка, без системных настроек
if DEV:
    PORT = 18081
    DATA_DIR += "-dev"
    SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
    STATE_FILE = os.path.join(DATA_DIR, "state.json")

# Программы, которые не умеют работать через прокси: их соединения раскладываются по каналам маршрутами.
#   net — какой сетью маршрутизировать: "cdn" — подсеть сервера (/24, IPv6 /64), "peer" — один адрес,
#         "auto" — порты 80/443 как cdn, остальные как peer
#   ports — только эти удалённые порты (None — любые)
#   stale — через сколько секунд убрать маршрут, если соединений с адресом больше нет
APP_PROFILES = [
    {"name": "Steam", "procs": {"steam", "steamwebhelper", "steamservice"},
     "net": "cdn", "ports": {80}, "stale": 1800},
    {"name": "Торренты", "procs": {"qbittorrent", "utorrent", "bittorrent", "transmission-qt", "transmission-daemon",
                                   "deluge", "tixati", "biglybt", "bitcomet", "motrix", "aria2c", "picotorrent"},
     "net": "peer", "ports": None, "stale": 600},
    {"name": "Xbox и Windows", "procs": {"dosvc", "bits", "wuauserv", "gamingservices", "gamingservicesnet",
                                         "xboxpcapp", "xboxpcappft", "winstore.app"},
     "net": "cdn", "ports": {80, 443}, "stale": 1800},
    {"name": "Epic Games", "procs": {"epicgameslauncher", "epicwebhelper", "epiconlineservicesuserhelper"},
     "net": "cdn", "ports": {80, 443}, "stale": 1800},
    {"name": "Лаунчеры", "procs": {"battle.net", "agent", "eadesktop",
                                   "eabackgroundservice", "upc", "uplaywebcore", "galaxyclient", "rockstarservice",
                                   "riotclientservices", "riotclientux", "leagueclient", "wgc", "hyp",
                                   "minecraftlauncher", "robloxplayerbeta", "bsglauncher", "playnite.desktopapp"},
     "net": "cdn", "ports": {80, 443}, "stale": 1800},
    {"name": "Облака", "procs": {"onedrive", "googledrivefs", "dropbox", "megasync", "yandexdisk2", "yandexdisk",
                                 "nextcloud", "icloud", "icloudservices"},
     "net": "auto", "ports": None, "stale": 1200},
    {"name": "Загрузчики", "procs": {"idman", "fdm", "freedownloadmanager", "telegram", "ayugram", "jdownloader2"},
     "net": "auto", "ports": None, "stale": 1200},
]
CUSTOM_PROFILE = "Свои программы"
IGNORED_PROCS = {"system", "idle", "svchost", "lsass", "services", "multilink", "python", "pythonw", "powershell",
                 "searchhost", "searchapp", "msedgewebview2", "explorer", "smartscreen", "", None}
MAX_NEW_ROUTES = 300                                 # за один проход, чтобы не забить таблицу маршрутов
MAX_PEERS_PER_EXTRA_LINK = 40                        # пиров торрента на неосновной канал: раздача телефона
                                                     # не выдерживает сотни соединений и перестаёт пускать новые

# цвета
BG, CARD, CARD2, FG, MUTED, GRID = "#0f1115", "#181b22", "#20242d", "#eef0f4", "#8a91a0", "#262a33"
ACCENT, WARN, BAD = "#4f8cff", "#f5b942", "#ff6b6b"
DOWN, UP = "#36d399", "#ff5c6c"                      # загрузка — зелёный, отдача — красный
LINK_COLORS = ["#4f8cff", "#36d399", "#ff9f43", "#b47cff", "#ff6b9a", "#22d3ee"]


def ps(cmd):
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop'; " + cmd],
        capture_output=True, creationflags=NO_WINDOW, timeout=120,
    )
    return r.stdout.decode("utf-8", "replace").strip()


def ps_json(cmd):
    out = ps(cmd)
    if not out:
        return []
    d = json.loads(out)
    return d if isinstance(d, list) else [d]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def msg(text, title=APP, icon=0x40):
    ctypes.windll.user32.MessageBoxW(0, text, title, icon)


UNIT = "MB"                                           # "MB" — МБ/с (как в торрентах), "Mbit" — Мбит/с


def sp(bps):
    """Скорость (байт/с) в выбранных единицах."""
    return bps / (1e6 if UNIT == "MB" else 125_000)


def unit():
    return tr("МБ/с") if UNIT == "MB" else tr("Мбит/с")


def to_unit(mbit):
    return mbit / 8 if UNIT == "MB" else mbit


def from_unit(v):
    return v * 8 if UNIT == "MB" else v


def fmt_bytes(n):
    for u, size in (("ГБ", 1 << 30), ("МБ", 1 << 20), ("КБ", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f} {tr(u)}" if u != "КБ" else f"{n / size:.0f} {tr(u)}"
    return f"{n} {tr('Б')}"


def blend(c1, c2, k):
    """Смешать два цвета #rrggbb: k=0 — c1, k=1 — c2."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * k):02x}" for x, y in zip(a, b))


def public_ip(s):
    """Адрес из интернета (не локальный)? IPv4-адрес внутри IPv6 разворачивается. None — не публичный."""
    try:
        ip = ipaddress.ip_address(s.split("%")[0])
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip if ip.is_global else None


INF = "∞"                                             # «без ограничения»


def num(text):
    try:
        return max(float(text.replace(",", ".").replace(INF, "").strip() or 0), 0)
    except ValueError:
        return None


# ---------------------------------------------------------------- маршруты для программ без поддержки прокси

class AppRouter:
    """Раскладывает соединения программ, не умеющих работать через прокси, по каналам —
    временными маршрутами Windows. Быстрый канал получает больше адресов."""

    def __init__(self, state, custom):
        self.state = state
        self.custom = custom      # список имён процессов, добавленных пользователем (живой список из настроек)
        # [{"prefix", "index", "name", "routed", "app", "seen"}]; routed=False — оставлено на основном канале
        self.routes = state.setdefault("routes", [])
        self.key = None
        self.active = {}          # имя профиля -> число соединений сейчас
        self.procs = Counter()    # все программы с интернет-соединениями (для «Ускорять программу…»)

    @staticmethod
    def _primary_index():
        out = ps("(Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object { $_.RouteMetric + $_.InterfaceMetric } "
                 "| Select-Object -First 1).InterfaceIndex")
        return int(out) if out.strip().isdigit() else None

    @staticmethod
    def _connections():
        """Установленные TCP-соединения: [{"p": имя процесса или службы, "ip", "port"}]."""
        return ps_json(
            "$svc = @{}; Get-CimInstance Win32_Service -Filter \"Name='DoSvc' or Name='BITS' or Name='wuauserv'\" | "
            "ForEach-Object { if ($_.ProcessId) { $svc[[int]$_.ProcessId] = $_.Name.ToLower() } }; "
            "$names = @{}; Get-Process | ForEach-Object { $names[$_.Id] = $_.ProcessName.ToLower() }; "
            "Get-NetTCPConnection -State Established | ForEach-Object { $id = [int]$_.OwningProcess; "
            "$n = if ($svc.ContainsKey($id)) { $svc[$id] } else { $names[$id] }; "
            "[pscustomobject]@{ p = $n; ip = $_.RemoteAddress; port = $_.RemotePort } } | ConvertTo-Json -Compress"
        )

    def profiles(self):
        return APP_PROFILES + [{"name": CUSTOM_PROFILE, "procs": set(self.custom), "net": "auto", "ports": None,
                                "stale": 1200}]

    @staticmethod
    def _prefix(ip, net, port):
        kind = net if net != "auto" else ("cdn" if port in (80, 443) else "peer")
        if ip.version == 4:
            return str(ipaddress.ip_network(f"{ip}/24", strict=False)) if kind == "cdn" else f"{ip}/32"
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if kind == "cdn" else f"{ip}/128"

    def step(self, links):
        """links: [{"index", "name", "gw", "gw6", "enabled", "weight"}] — все каналы."""
        now = time.time()
        primary = self._primary_index()
        enabled = [l for l in links if l["enabled"] and l["gw"]]
        key = (primary, tuple(sorted(l["index"] for l in enabled)))
        if key != self.key:                       # набор каналов изменился — раскладываем заново
            self.clear()
            self.key = key

        # что сейчас качают программы из профилей
        wanted = {}                               # prefix -> имя профиля
        active = Counter()
        procs = Counter()
        profiles = self.profiles()
        for c in self._connections():
            ip = public_ip(str(c.get("ip", "")))
            if ip is None:
                continue
            proc = c.get("p") or ""
            procs[proc] += 1
            for prof in profiles:
                if proc in prof["procs"] and (prof["ports"] is None or c["port"] in prof["ports"]):
                    active[prof["name"]] += 1
                    wanted.setdefault(self._prefix(ip, prof["net"], c["port"]), prof["name"])
                    break
        self.active = dict(active)
        self.procs = procs

        if len(links) < 2 or not enabled or [l["index"] for l in enabled] == [primary]:
            if self.routes:
                self.clear()
                self.key = key
            return                                # всё и так идёт через основной канал

        present = {l["index"] for l in links}
        stale_after = {p["name"]: p["stale"] for p in profiles}
        keep, drop = [], []
        for r in self.routes:
            if r["prefix"] in wanted:
                r["seen"] = now
            if r["index"] not in present:
                continue                          # адаптер пропал — маршрут исчез вместе с ним
            if now - r.get("seen", now) > stale_after.get(r.get("app"), 600):
                drop.append(r)
            else:
                keep.append(r)
        self.routes[:] = keep
        self._remove(drop)

        known = {r["prefix"] for r in self.routes}
        count = {l["index"]: sum(1 for r in self.routes if r["index"] == l["index"]) for l in enabled}
        peers = {l["index"]: sum(1 for r in self.routes if r["index"] == l["index"] and self._is_peer(r["prefix"]))
                 for l in enabled}
        new_cmds = []
        for prefix, app in wanted.items():
            if prefix in known or len(new_cmds) >= MAX_NEW_ROUTES:
                continue
            v6 = ":" in prefix
            cands = [l for l in enabled if not v6 or l["index"] == primary or l.get("gw6")]
            if self._is_peer(prefix):
                cands = [l for l in cands if l["index"] == primary or peers[l["index"]] < MAX_PEERS_PER_EXTRA_LINK]
            if not cands:
                continue
            best = min(cands, key=lambda l: (count[l["index"]] + 1) / l["weight"])
            if self._is_peer(prefix):
                peers[best["index"]] += 1
            count[best["index"]] += 1
            routed = best["index"] != primary
            self.routes.append({"prefix": prefix, "index": best["index"], "name": best["name"],
                                "routed": routed, "app": app, "seen": now})
            if routed:
                hop = best["gw6"] if v6 else best["gw"]
                new_cmds.append(f"try {{ New-NetRoute -DestinationPrefix '{prefix}' -InterfaceIndex {best['index']} "
                                f"-NextHop '{hop}' -RouteMetric 1 -PolicyStore ActiveStore | Out-Null }} catch {{}}")
        self._run_batch(new_cmds)
        save_json(STATE_FILE, self.state)

    @staticmethod
    def _is_peer(prefix):
        return prefix.endswith("/32") or prefix.endswith("/128")

    @staticmethod
    def _run_batch(cmds):
        for i in range(0, len(cmds), 100):
            try:
                ps("; ".join(cmds[i:i + 100]))
            except Exception:
                pass

    def _remove(self, routes):
        self._run_batch([f"Remove-NetRoute -DestinationPrefix '{r['prefix']}' -InterfaceIndex {r['index']} "
                         f"-Confirm:$false -ErrorAction SilentlyContinue"
                         for r in routes if r.get("routed", bool(r.get("index")))])

    def clear(self):
        self._remove(self.routes)
        self.routes.clear()
        self.key = None
        save_json(STATE_FILE, self.state)

    def per_link_apps(self):
        """{индекс канала: {программа: число адресов}}."""
        out = {}
        for r in list(self.routes):
            d = out.setdefault(r["index"], Counter())
            d[r.get("app", "?")] += 1
        return out


# ---------------------------------------------------------------- ядро

class Engine:
    def __init__(self, settings):
        self.settings = settings
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.server = None
        self.links = ml.detect_links()
        self.bal = ml.Balancer(self.links)
        self.tasks = []
        self.state = load_json(STATE_FILE, {})
        self.custom = settings.setdefault("custom_apps", [])
        self.router = AppRouter(self.state, self.custom)
        self.router_on = False
        self._router_thread = None
        self.hist = {}            # index -> deque скоростей приёма, байт/с
        self.session = {}         # index -> принято за сессию, байт
        self.os_rate = {}         # index -> (приём, отдача) байт/с
        self._prev = None
        self.warnings = []
        self.reserve_on = False
        self._res_hi = self._res_lo = 0
        self._last_save = 0.0
        self.speedtests = {}      # index -> текст результата
        self.update_info = None   # {"version", "url", "notes"}, если есть новая версия
        self.game_pings = {}      # index -> пинг до игрового региона, мс
        self._game_current = None # индекс канала, назначенного основным игровым режимом
        self._game_lock = threading.Lock()
        self.on_links_changed = None   # (добавленные, пропавшие) — из фонового потока
        self.notify = lambda text: None
        self.apply_link_settings()
        self.recover()

    # --- настройки каналов
    def conf(self, l):
        return self.settings["links"][l.name]

    def apply_link_settings(self):
        conf = self.settings.setdefault("links", {})
        for l in self.links:
            c = conf.setdefault(l.name, {"enabled": True})
            c.pop("limit_gb", None)
            l.enabled = c.get("enabled", True)
            l.limit = c.get("limit_mbit", 0) * 1e6 / 8
            if not hasattr(l, "ping"):
                l.ping = None
                l.dead = False
                l.ping_fails = 0
                l.cap = 0.0               # пропускная способность (максимум скорости, медленно забывается)
                l.usable = l.enabled
            self.hist.setdefault(l.index, deque(maxlen=HISTORY))
            self.session.setdefault(l.index, 0)

    def save_settings(self):
        save_json(SETTINGS_FILE, self.settings)

    def set_link_enabled(self, link, on):
        link.enabled = on
        self.conf(link)["enabled"] = on
        self.save_settings()
        self.update_usable()

    def set_mode(self, link, mode):
        self.conf(link)["mode"] = mode
        self.save_settings()
        self.update_usable()

    def mode(self, link):
        return self.conf(link).get("mode", "always")

    def set_limit(self, link, mbit):
        link.limit = mbit * 1e6 / 8
        self.conf(link)["limit_mbit"] = mbit
        self.save_settings()

    def set_up_limit(self, link, mbit):
        self.conf(link)["up_limit_mbit"] = mbit
        self.save_settings()
        if self.running:
            threading.Thread(target=self.apply_qos, args=(link,), daemon=True).start()

    def add_custom(self, proc):
        if proc and proc not in self.custom:
            self.custom.append(proc)
            self.save_settings()

    def remove_custom(self, proc):
        if proc in self.custom:
            self.custom.remove(proc)
            self.save_settings()

    # --- ограничение отдачи через QoS Windows (действует на всю отдачу через адаптер, включая торренты)
    def apply_qos(self, link):
        mbit = self.conf(link).get("up_limit_mbit", 0)
        cmd = f"Remove-NetQosPolicy -Name 'Multilink-{link.index}' -PolicyStore ActiveStore -Confirm:$false " \
              f"-ErrorAction SilentlyContinue"
        if mbit and self.running:
            cmd += f"; New-NetQosPolicy -Name 'Multilink-{link.index}' -IPSrcPrefixMatchCondition '{link.ip}/32' " \
                   f"-ThrottleRateActionBitsPerSecond {int(mbit * 1e6)} -PolicyStore ActiveStore | Out-Null"
        try:
            ps(cmd)
        except Exception:
            pass

    @staticmethod
    def clear_qos():
        try:
            ps("Get-NetQosPolicy -PolicyStore ActiveStore -ErrorAction SilentlyContinue | "
               "Where-Object { $_.Name -like 'Multilink-*' } | ForEach-Object { "
               "Remove-NetQosPolicy -Name $_.Name -PolicyStore ActiveStore -Confirm:$false }")
        except Exception:
            pass


    # --- игровой режим: какой канал Windows считает основным (через него идут игры и всё прочее)
    def game_choice(self):
        return self.settings.get("game_link", "off")

    def set_game_choice(self, value):
        self.settings["game_link"] = value
        self.save_settings()
        threading.Thread(target=self.apply_game_mode, daemon=True).start()

    def game_link(self):
        """Канал для игр сейчас или None (режим выключен / канал недоступен)."""
        choice = self.game_choice()
        links = [l for l in list(self.links) if l.enabled and not l.dead]
        if choice == "off" or not links:
            return None
        if choice == "auto":
            measured = [l for l in links if self.game_pings.get(l.index) is not None]
            if not measured:
                return None
            best = min(measured, key=lambda l: self.game_pings[l.index])
            cur = next((l for l in measured if l.index == self._game_current), None)
            # не переключаемся из-за мелочей: смена канала посреди матча может выкинуть из игры
            if cur and self.game_pings[cur.index] <= self.game_pings[best.index] + GAME_SWITCH_MS:
                return cur
            return best
        return next((l for l in links if l.name == choice), None)

    def apply_game_mode(self):
        with self._game_lock:
            target = self.game_link() if self.running else None
            idx = target.index if target else None
            if idx == self._game_current:
                return
            saved = self.state.setdefault("metrics", {})
            cmds = []
            if idx is None:
                cmds = self._restore_metrics_cmds()
            else:
                for l in list(self.links):
                    if l.name not in saved:
                        try:
                            out = ps_json(f"Get-NetIPInterface -InterfaceIndex {l.index} -AddressFamily IPv4 | "
                                          "Select-Object InterfaceMetric, AutomaticMetric | ConvertTo-Json -Compress")
                            m = out[0]
                            saved[l.name] = {"metric": m["InterfaceMetric"],
                                             "auto": str(m["AutomaticMetric"]) in ("1", "Enabled")}
                        except Exception:
                            continue
                    metric = GAME_METRIC if l.index == idx else GAME_METRIC_OTHER
                    for fam in ("IPv4", "IPv6"):
                        cmds.append(f"Set-NetIPInterface -InterfaceIndex {l.index} -AddressFamily {fam} "
                                    f"-InterfaceMetric {metric} -ErrorAction SilentlyContinue")
            save_json(STATE_FILE, self.state)
            try:
                ps("; ".join(cmds) if cmds else "$null")
            except Exception:
                pass
            if idx is None:
                self._forget_restored_metrics()
            self._game_current = idx
            self.kick_router()                        # основной канал сменился — пересчитать маршруты приложений
            if target:
                self.notify(tr("Игровой режим: игры идут через «{name}».", name=target.name))

    @staticmethod
    def _iface_arg(key):
        """Ключ сохранённой метрики: имя адаптера (1.5.1+) или номер (1.5)."""
        if str(key).isdigit():
            return f"-InterfaceIndex {key}"
        return "-InterfaceAlias '" + str(key).replace("'", "''") + "'"

    def _restore_metrics_cmds(self):
        cmds = []
        for key, m in self.state.get("metrics", {}).items():
            arg = self._iface_arg(key)
            for fam in ("IPv4", "IPv6"):
                if m.get("auto"):
                    cmds.append(f"Set-NetIPInterface {arg} -AddressFamily {fam} "
                                f"-AutomaticMetric Enabled -ErrorAction SilentlyContinue")
                else:
                    cmds.append(f"Set-NetIPInterface {arg} -AddressFamily {fam} "
                                f"-InterfaceMetric {m.get('metric', 25)} -ErrorAction SilentlyContinue")
        return cmds

    def _forget_restored_metrics(self):
        """Убрать из state только те адаптеры, где метрика действительно вернулась.
        Отключённый адаптер (например, телефон) остаётся в списке — вернём, когда появится."""
        saved = self.state.get("metrics", {})
        for key, m in list(saved.items()):
            if str(key).isdigit():
                saved.pop(key)                     # старый формат: номер мог смениться, проверять нечем
                continue
            try:
                cur = ps_json(f"Get-NetIPInterface {self._iface_arg(key)} -AddressFamily IPv4 | "
                              "Select-Object InterfaceMetric, AutomaticMetric | ConvertTo-Json -Compress")[0]
            except Exception:
                continue                           # адаптера сейчас нет
            auto = str(cur["AutomaticMetric"]) in ("1", "Enabled")
            if (auto if m.get("auto") else cur["InterfaceMetric"] == m.get("metric", 25)):
                saved.pop(key)
        save_json(STATE_FILE, self.state)

    def restore_metrics(self):
        cmds = self._restore_metrics_cmds()
        if cmds:
            try:
                ps("; ".join(cmds))
            except Exception:
                pass
        self._forget_restored_metrics()
        self._game_current = None

    async def _game_probe(self, l, host):
        """Медиана трёх TCP-подключений к серверу региона, мс."""
        res = []
        for _ in range(3):
            t0 = time.perf_counter()
            try:
                _, w = await asyncio.wait_for(ml.open_via(l, host, 443), 3)
                res.append((time.perf_counter() - t0) * 1000)
                w.close()
            except Exception:
                pass
        return sorted(res)[len(res) // 2] if res else None

    async def _game_loop(self):
        while True:
            host = GAME_REGIONS.get(self.settings.get("game_region", GAME_DEFAULT_REGION),
                                    GAME_REGIONS[GAME_DEFAULT_REGION])
            links = list(self.links)
            results = await asyncio.gather(*(self._game_probe(l, host) for l in links))
            for l, ms in zip(links, results):
                old = self.game_pings.get(l.index)
                self.game_pings[l.index] = ms if (ms is None or old is None) else old * 0.5 + ms * 0.5
            if self.running and self.game_choice() != "off":
                threading.Thread(target=self.apply_game_mode, daemon=True).start()
            await asyncio.sleep(GAME_PING_INTERVAL)

    def set_game_region(self, region):
        self.settings["game_region"] = region
        self.save_settings()
        self.game_pings.clear()

    # --- трафик за месяц (хранится между запусками)
    def traffic(self, link):
        month = time.strftime("%Y-%m")
        t = self.state.setdefault("traffic", {}).setdefault(link.name, {"month": month, "bytes": 0})
        if t.get("month") != month:
            t.clear()
            t.update({"month": month, "bytes": 0})
        return t

    def _count_month(self, link, n):
        t = self.traffic(link)
        t["bytes"] = t.get("bytes", 0) + n

    # --- торренты: шифрование протокола мешает провайдеру распознавать и резать торренты
    @staticmethod
    def qbt_encryption_forced():
        """True — в qBittorrent включено «Требовать шифрование»; None — qBittorrent не найден."""
        try:
            with open(QBT_INI, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return None
        return any(line.strip().replace(" ", "") in ("Session\\Encryption=1", "Session\\Encryption=Forced")
                   for line in text.splitlines())

    # --- каналы появляются и пропадают
    def watch_links(self):
        threading.Thread(target=self._watch_loop, daemon=True).start()

    def _watch_loop(self):
        self.check_links()
        n = 0
        while True:
            time.sleep(LINK_SCAN_INTERVAL)
            n += 1
            try:
                diff = self.refresh_links()
                if not diff and n % 6 == 0:
                    self.check_links()           # раз в минуту — вдруг телефон переподключился
                if diff:
                    self.check_links()
                    self.update_usable()
                    if self.running:
                        for l in list(self.links):
                            self.apply_qos(l)
                    if self.on_links_changed:
                        self.on_links_changed(*diff)
            except Exception:
                pass

    def refresh_links(self):
        found = ml.detect_links()
        if not found and self.links:
            return None                           # разовый сбой опроса — не трогаем
        cur = {l.index: l for l in self.links}
        changed = [l.index for l in found] != [l.index for l in self.links]
        merged = []
        for f in found:
            l = cur.get(f.index)
            if l is None:
                l = f
            elif (l.ip, l.gw, l.gw6, l.name) != (f.ip, f.gw, f.gw6, f.name):
                l.ip, l.gw, l.gw6, l.name = f.ip, f.gw, f.gw6, f.name
                changed = True
            merged.append(l)
        if not changed:
            return None
        added = [l.name for l in merged if l.index not in cur]
        gone = [l.name for i, l in cur.items() if i not in {m.index for m in merged}]
        self.links[:] = merged                    # тот же список, что у балансировщика
        self.apply_link_settings()
        self._prev = None
        return added, gone

    def check_links(self):
        """Предупреждения: одинаковые адреса, одно и то же подключение дважды."""
        warn = []
        links = list(self.links)
        by_ip = {}
        for l in links:
            by_ip.setdefault(l.ip, []).append(l.name)
        for ip, names in by_ip.items():
            if len(names) > 1:
                warn.append(("У «{a}» и «{b}» одинаковый адрес {ip} — работать будет только один. "
                             "Переподключи один из телефонов.", {"a": names[0], "b": names[1], "ip": ip}))
        pubs = {}
        for l in links:
            try:
                l.public = asyncio.run_coroutine_threadsafe(ml.public_ip(l), self.loop).result(20)
            except Exception:
                l.public = ""
            if l.public and l.public[0].isdigit():
                pubs.setdefault(l.public, []).append(l.name)
        for pub, names in pubs.items():
            if len(names) > 1:
                warn.append(("«{a}» и «{b}» выходят в интернет с одного адреса — похоже, это одно "
                             "и то же подключение (например, один телефон по кабелю и по Wi-Fi). Прироста не будет.",
                             {"a": names[0], "b": names[1]}))
        self.warnings = warn

    # --- пинг каждого канала
    @staticmethod
    async def _probe(l):
        """Время TCP-подключения к ближайшему из нескольких адресов, мс; None — никто не ответил."""
        async def one(host, port):
            t0 = time.perf_counter()
            _, w = await ml.open_via(l, host, port)
            w.close()
            return (time.perf_counter() - t0) * 1000
        tasks = [asyncio.ensure_future(one(*t)) for t in PING_TARGETS]
        try:
            for fut in asyncio.as_completed(tasks, timeout=PING_TIMEOUT):
                try:
                    return await fut
                except Exception:
                    continue
        except asyncio.TimeoutError:
            pass
        finally:
            for t in tasks:
                t.cancel()
        return None

    async def _ping_loop(self):
        while True:
            links = list(self.links)
            results = await asyncio.gather(*(self._probe(l) for l in links))
            changed = False
            for l, ms in zip(links, results):
                if ms is not None:
                    l.ping = ms
                    l.ping_fails = 0
                    l.down_until = 0
                    if l.dead:
                        l.dead = False
                        changed = True
                    continue
                l.ping_fails += 1
                if l.ping_fails >= DEAD_AFTER:
                    l.mark_down()             # прокси не даёт ему новые соединения
                    if not l.dead:
                        l.dead = True
                        l.ping = None
                        changed = True
            if changed:
                self.update_usable()
            await asyncio.sleep(PING_INTERVAL)

    # --- тест скорости канала: 4 потока, до 8 секунд
    async def _speedtest(self, l, seconds=8, streams=4):
        host, path = "speed.cloudflare.com", "/__down?bytes=25000000"
        ctx = ssl.create_default_context()
        got = [0]
        t0 = time.perf_counter()
        deadline = t0 + seconds

        async def one():
            r, w = await asyncio.wait_for(asyncio.open_connection(
                host, 443, ssl=ctx, server_hostname=host, local_addr=(l.ip, 0), family=socket.AF_INET), 8)
            w.write(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            try:
                while (left := deadline - time.perf_counter()) > 0:
                    data = await asyncio.wait_for(r.read(256 * 1024), left)
                    if not data:
                        break
                    got[0] += len(data)
            except asyncio.TimeoutError:
                pass
            finally:
                w.close()

        await asyncio.gather(*(one() for _ in range(streams)), return_exceptions=True)
        return got[0] / max(time.perf_counter() - t0, 0.1)

    def speedtest(self, link):
        self.speedtests[link.index] = ("run", 0)

        def run():
            try:
                bps = asyncio.run_coroutine_threadsafe(self._speedtest(link), self.loop).result(30)
                self.speedtests[link.index] = ("ok", bps) if bps > 1000 else ("none", 0)
            except Exception:
                self.speedtests[link.index] = ("fail", 0)
        threading.Thread(target=run, daemon=True).start()

    # --- восстановление после сбоя
    def recover(self):
        if self.state.get("saved_proxy") is not None:
            try:
                ml.restore_system_proxy(self.state["saved_proxy"])
            except Exception:
                pass
            self.state["saved_proxy"] = None
        if self.state.get("routes"):
            self.router.clear()
        if self.state.get("metrics"):
            self.restore_metrics()               # игровой режим не успел вернуть метрики
        if self.state.get("qos") and not DEV:
            self.clear_qos()
        self.state["qos"] = False
        save_json(STATE_FILE, self.state)

    @property
    def running(self):
        return self.server is not None

    def start(self):
        if self.running:
            return
        if not self.links:
            raise RuntimeError(tr("Не найдено ни одного подключения к интернету."))
        asyncio.run_coroutine_threadsafe(self._start(), self.loop).result(30)
        self.set_router(True)
        threading.Thread(target=self.apply_game_mode, daemon=True).start()
        if DEV:
            return
        set_proxy_guard(True)                     # до смены прокси: страховка на случай сбоя / выключения ПК
        self.state["saved_proxy"] = ml.set_system_proxy(f"127.0.0.1:{PORT}")
        self.state["qos"] = True
        save_json(STATE_FILE, self.state)
        threading.Thread(target=lambda: [self.apply_qos(l) for l in list(self.links)], daemon=True).start()

    async def _start(self):
        self.server = await asyncio.start_server(ml.make_handler(self.bal), "127.0.0.1", PORT, limit=ml.BUF)

    def start_background(self):
        asyncio.run_coroutine_threadsafe(self._ping_loop(), self.loop)
        asyncio.run_coroutine_threadsafe(self._game_loop(), self.loop)
        if UPDATE_URL or self.settings.get("update_url"):
            threading.Thread(target=self._update_loop, daemon=True).start()

    def stop(self):
        if not self.running:
            return
        self.set_router(False)
        asyncio.run_coroutine_threadsafe(self._stop(), self.loop).result(10)
        self.restore_metrics()
        if self.state.get("saved_proxy") is not None:
            ml.restore_system_proxy(self.state["saved_proxy"])
            self.state["saved_proxy"] = None
        if self.state.get("qos"):
            self.clear_qos()
            self.state["qos"] = False
        save_json(STATE_FILE, self.state)

    async def _stop(self):
        self.server.close()
        self.server = None

    def sample(self):
        """Раз в секунду: скорости адаптеров, история, трафик за месяц, резерв."""
        now = time.monotonic()
        links = list(self.links)
        cur = ifstats.read_counters([l.index for l in links])
        if self._prev:
            t0, prev = self._prev
            dt = max(now - t0, 0.001)
            for l in links:
                if l.index in cur and l.index in prev:
                    rx = max(cur[l.index][0] - prev[l.index][0], 0)
                    tx = max(cur[l.index][1] - prev[l.index][1], 0)
                    self.os_rate[l.index] = (rx / dt, tx / dt)
                    self.hist[l.index].append(rx / dt)
                    self.session[l.index] += rx
                    l.rate = rx / dt
                    l.peak = max(l.rate, l.peak * 0.97)
                    l.cap = max(l.rate, l.cap * 0.9995, 125_000)
                    self._count_month(l, rx + tx)
        self._prev = (now, cur)
        self._reserve_tick(links)
        if time.time() - self._last_save > 30:
            self._last_save = time.time()
            save_json(STATE_FILE, self.state)

    # --- резерв: каналы в режиме «Резерв» работают, только когда основные загружены или пропали
    def _reserve_tick(self, links):
        main = [l for l in links if l.enabled and not l.dead and self.mode(l) == "always"]
        reserve = [l for l in links if l.enabled and not l.dead and self.mode(l) == "reserve"]
        if not reserve:
            self.reserve_on = False
        elif not main:
            self.reserve_on = True                # основные пропали — работаем на резерве
        else:
            cap = sum(l.cap for l in main)
            load_main = sum(l.rate for l in main)
            demand = load_main + sum(l.rate for l in reserve)
            if not self.reserve_on:
                busy = load_main > RESERVE_MIN_LOAD and load_main >= cap * RESERVE_ON_UTIL
                self._res_hi = self._res_hi + 1 if busy else 0
                if self._res_hi >= RESERVE_ON_SECONDS:
                    self.reserve_on = True
                    self._res_lo = 0
            else:
                calm = demand < cap * RESERVE_OFF_UTIL
                self._res_lo = self._res_lo + 1 if calm else 0
                if self._res_lo >= RESERVE_OFF_SECONDS:
                    self.reserve_on = False
                    self._res_hi = 0
        self.update_usable()

    def update_usable(self):
        changed = False
        for l in list(self.links):
            u = l.enabled and not l.dead and (self.mode(l) == "always" or self.reserve_on)
            if getattr(l, "usable", None) != u:
                l.usable = u
                changed = True
        if changed:
            self.kick_router()

    # --- маршруты приложений (всегда вместе с объединением)
    def router_links(self):
        best = max([l.peak for l in self.links] + [1.0])
        return [{"index": l.index, "name": l.name, "gw": l.gw, "gw6": getattr(l, "gw6", ""),
                 "weight": l.weight(best), "enabled": bool(getattr(l, "usable", l.enabled))}
                for l in list(self.links)]

    def set_router(self, on):
        self.router_on = on
        if on and not (self._router_thread and self._router_thread.is_alive()):
            self._router_thread = threading.Thread(target=self._router_loop, daemon=True)
            self._router_thread.start()
        elif not on:
            threading.Thread(target=self.router.clear, daemon=True).start()

    def _router_loop(self):
        while self.router_on:
            try:
                self.router.step(self.router_links())
            except Exception:
                pass
            for _ in range(ROUTE_INTERVAL):
                if not self.router_on:
                    return
                time.sleep(1)

    def kick_router(self):
        if self.router_on:
            threading.Thread(target=lambda: self.router.step(self.router_links()), daemon=True).start()

    # --- проверка обновлений
    def _update_loop(self):
        url = self.settings.get("update_url") or UPDATE_URL
        while True:
            try:
                with urllib.request.urlopen(url, timeout=15) as r:
                    info = json.loads(r.read().decode("utf-8"))
                newer = tuple(int(x) for x in str(info["version"]).split(".")) > \
                    tuple(int(x) for x in VERSION.split("."))
                if newer and not self.update_info:
                    self.update_info = info
                    self.notify(tr("Доступна новая версия {app} {version}.", app=APP, version=info["version"]))
            except Exception:
                pass
            time.sleep(UPDATE_INTERVAL)

    def shutdown(self):
        self.router_on = False
        try:
            self.stop()
        except Exception:
            pass
        self.router.clear()
        save_json(STATE_FILE, self.state)


# ---------------------------------------------------------------- автозапуск (планировщик задач, с правами админа)

def autostart_enabled():
    r = subprocess.run(["schtasks", "/Query", "/TN", APP], capture_output=True, creationflags=NO_WINDOW)
    return r.returncode == 0


def set_autostart(on):
    if on:
        subprocess.run(["schtasks", "/Create", "/F", "/TN", APP, "/SC", "ONLOGON", "/RL", "HIGHEST",
                        "/TR", f'"{sys.executable}" --minimized'], capture_output=True, creationflags=NO_WINDOW)
    else:
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", APP], capture_output=True, creationflags=NO_WINDOW)


# ---------------------------------------------------------------- страховка прокси
# Пока Multilink работает, Windows берёт настройки прокси с 127.0.0.1:1080. Если программа закрылась не сама
# (сбой, выключение ПК без выхода, «снять задачу»), адрес остаётся в настройках, а отвечать некому — часть программ
# теряет интернет. Поэтому при входе в Windows скрытая команда проверяет: Multilink не запущен, а прокси указывает
# на него — убрать. Исходные настройки пользователя вернёт recover() при следующем запуске (они в state.json).

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
GUARD_NAME = "MultilinkProxyGuard"


def guard_command():
    ps_cmd = ("if (-not (Get-Process Multilink -ErrorAction SilentlyContinue)) { "
              "$p = 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings'; "
              f"if ((Get-ItemProperty $p).AutoConfigURL -like '*127.0.0.1:{PORT}{ml.PAC_PATH}*') "
              "{ Remove-ItemProperty $p AutoConfigURL } }")
    return f'conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "{ps_cmd}"'


def set_proxy_guard(on):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, GUARD_NAME, 0, winreg.REG_SZ, guard_command())
            else:
                try:
                    winreg.DeleteValue(k, GUARD_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


# ---------------------------------------------------------------- значок

def make_icon(on):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c1, c2 = ((54, 211, 153), (79, 140, 255)) if on else ((140, 140, 140), (100, 100, 100))
    d.line([(10, 46), (32, 14)], fill=c1, width=9)
    d.line([(54, 46), (32, 14)], fill=c2, width=9)
    d.ellipse([22, 4, 42, 24], fill=(255, 255, 255) if on else (190, 190, 190))
    d.ellipse([2, 38, 20, 56], fill=c1)
    d.ellipse([44, 38, 62, 56], fill=c2)
    return img


# ---------------------------------------------------------------- окно

def font(size, bold=False):
    return ctk.CTkFont(family="Segoe UI Variable Display" if bold else "Segoe UI", size=size,
                       weight="bold" if bold else "normal")


def small_entry(parent, var, width=50):
    return ctk.CTkEntry(parent, textvariable=var, width=width, height=24, corner_radius=8, font=font(11),
                        fg_color=CARD2, border_width=0, justify="center")


def limit_entry(parent, var, width=50):
    """Поле ограничения: пусто или 0 показывается как «∞» (без ограничения)."""
    e = small_entry(parent, var, width)

    def show_inf(*_):
        if not num(var.get()):
            var.set(INF)
        e.configure(text_color=MUTED if var.get() == INF else FG)

    def edit(*_):
        if var.get() == INF:
            var.set("")
        e.configure(text_color=FG)

    e.bind("<FocusIn>", edit)
    e.bind("<FocusOut>", show_inf)
    e.bind("<Return>", lambda _: e.master.focus_set())
    show_inf()
    return e


class Debounce:
    """Вызвать функцию, когда пользователь перестал печатать (не на каждую цифру)."""

    def __init__(self, root, fn, ms=700):
        self.root, self.fn, self.ms, self.job = root, fn, ms, None

    def __call__(self, *a):
        if self.job:
            self.root.after_cancel(self.job)
        self.job = self.root.after(self.ms, self.fn)


class SpeedPill:
    """Плашка «стрелка + число + единицы» с фиксированной шириной числа — цифры не прыгают."""

    def __init__(self, parent, arrow, color, caption):
        self.color = color
        self.frame = ctk.CTkFrame(parent, fg_color=CARD2, corner_radius=12, height=52)
        self.arrow = ctk.CTkLabel(self.frame, text=arrow, font=font(20, True), text_color=color, width=22)
        self.arrow.pack(side="left", padx=(12, 2))
        self.value = ctk.CTkLabel(self.frame, text="0.0", font=ctk.CTkFont(family="Bahnschrift", size=24,
                                                                           weight="bold"),
                                  text_color=FG, width=64, anchor="e")
        self.value.pack(side="left")
        col = ctk.CTkFrame(self.frame, fg_color="transparent")
        col.pack(side="left", padx=(6, 10))
        self.unit = ctk.CTkLabel(col, text=unit(), font=font(11, True), text_color=MUTED, height=14, anchor="w")
        self.unit.pack(anchor="w")
        ctk.CTkLabel(col, text=caption, font=font(10), text_color=MUTED, height=12, anchor="w").pack(anchor="w")

    def set(self, bps, on):
        v = sp(bps)
        self.value.configure(text=f"{v:.1f}" if v < 1000 else f"{v:.0f}", text_color=FG if on else MUTED)
        self.arrow.configure(text_color=self.color if on else MUTED)
        self.unit.configure(text=unit())


class LinkCard:
    def __init__(self, win, parent, link, color):
        self.win, self.link, self.color = win, link, color
        eng = win.eng
        c = eng.conf(link)
        self.frame = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=14)
        self.frame.pack(fill="x", pady=5)
        self.frame.grid_columnconfigure(1, weight=1)

        # заголовок: имя, адрес, пинг, режим, включатель
        dot = ctk.CTkFrame(self.frame, width=10, height=10, corner_radius=5, fg_color=color)
        dot.grid(row=0, column=0, padx=(14, 8), pady=(12, 0), sticky="w")
        title = ctk.CTkFrame(self.frame, fg_color="transparent")
        title.grid(row=0, column=1, sticky="w", pady=(10, 0))
        ctk.CTkLabel(title, text=link.name, font=font(14, True), text_color=FG).pack(side="left")
        ctk.CTkLabel(title, text=link.ip, font=font(11), text_color=MUTED).pack(side="left", padx=(8, 0))
        self.ping = ctk.CTkLabel(title, text="", font=font(11), text_color=MUTED, fg_color=CARD2,
                                 corner_radius=8, height=20, padx=8)
        self.ping.pack(side="left", padx=(8, 0))
        self.reserve = ctk.CTkLabel(title, text="", font=font(11, True), text_color=MUTED, fg_color=CARD2,
                                    corner_radius=8, height=20, padx=8)
        self.mode = ctk.CTkSegmentedButton(self.frame, values=[tr("Всегда"), tr("Резерв")], font=font(11),
                                           height=24, command=lambda v: eng.set_mode(
                                               link, "reserve" if v == tr("Резерв") else "always"))
        self.mode.set(tr("Резерв") if eng.mode(link) == "reserve" else tr("Всегда"))
        self.mode.grid(row=0, column=2, padx=(0, 8), pady=(10, 0), sticky="e")
        self.sw = ctk.CTkSwitch(self.frame, text="", width=46, progress_color=color,
                                command=lambda: eng.set_link_enabled(link, bool(self.sw.get())))
        self.sw.grid(row=0, column=3, padx=(0, 6), pady=(10, 0), sticky="e")
        if link.enabled:
            self.sw.select()

        # скорость
        speeds = ctk.CTkFrame(self.frame, fg_color="transparent")
        speeds.grid(row=1, column=0, columnspan=4, sticky="ew", padx=14, pady=(8, 0))
        self.down = SpeedPill(speeds, "▼", DOWN, tr("загрузка"))
        self.down.frame.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.up = SpeedPill(speeds, "▲", UP, tr("отдача"))
        self.up.frame.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.bar = ctk.CTkProgressBar(self.frame, height=6, corner_radius=3, progress_color=color, fg_color=GRID)
        self.bar.grid(row=2, column=0, columnspan=4, sticky="ew", padx=14, pady=(8, 4))
        self.bar.set(0)
        self.info = ctk.CTkLabel(self.frame, text="", font=font(11), text_color=MUTED, anchor="w", justify="left",
                                 wraplength=470)
        self.info.grid(row=3, column=0, columnspan=4, sticky="ew", padx=14)

        # ограничения скорости + тест
        lim = ctk.CTkFrame(self.frame, fg_color="transparent")
        lim.grid(row=4, column=0, columnspan=4, sticky="ew", padx=14, pady=(6, 0))
        ctk.CTkLabel(lim, text=tr("макс."), font=font(11), text_color=MUTED).pack(side="left")
        ctk.CTkLabel(lim, text="▼", font=font(12, True), text_color=DOWN).pack(side="left", padx=(6, 2))
        self.v_down = tk.StringVar(value=self._fmt(c.get("limit_mbit", 0)))
        limit_entry(lim, self.v_down).pack(side="left")
        ctk.CTkLabel(lim, text="▲", font=font(12, True), text_color=UP).pack(side="left", padx=(8, 2))
        self.v_up = tk.StringVar(value=self._fmt(c.get("up_limit_mbit", 0)))
        limit_entry(lim, self.v_up).pack(side="left")
        ctk.CTkLabel(lim, text=unit() + "   " + tr("(∞ — без ограничения)"), font=font(11),
                     text_color=MUTED).pack(side="left", padx=(6, 0))
        self.test = ctk.CTkButton(lim, text=tr("Тест скорости"), width=104, height=24, corner_radius=8, font=font(11, True),
                                  fg_color=CARD2, hover_color=GRID, command=lambda: eng.speedtest(link))
        self.test.pack(side="right")
        self.v_down.trace_add("write", Debounce(win.root, self.on_down))
        self.v_up.trace_add("write", Debounce(win.root, self.on_up))

        # трафик за месяц
        self.month = ctk.CTkLabel(self.frame, text="", font=font(11), text_color=MUTED, anchor="w")
        self.month.grid(row=5, column=0, columnspan=4, sticky="ew", padx=14, pady=(4, 12))

    @staticmethod
    def _fmt(mbit):
        return f"{to_unit(mbit):g}" if mbit else ""

    def on_down(self):
        v = num(self.v_down.get())
        if v is not None:
            self.win.eng.set_limit(self.link, from_unit(v))

    def on_up(self):
        v = num(self.v_up.get())
        if v is not None:
            self.win.eng.set_up_limit(self.link, from_unit(v))

    def update(self, rx, tx, share, apps):
        l, eng = self.link, self.win.eng
        on = bool(getattr(l, "usable", l.enabled))
        if bool(self.sw.get()) != l.enabled:
            self.sw.select() if l.enabled else self.sw.deselect()
        self.down.set(rx, on)
        self.up.set(tx, on)
        self.bar.set(share)
        self.bar.configure(progress_color=self.color if on else MUTED)

        if l.dead and rx > ALIVE_TRAFFIC:
            self.ping.configure(text=tr("перегружен"), text_color=WARN)
        elif l.dead:
            self.ping.configure(text=tr("нет связи"), text_color=BAD)
        elif l.ping is None:
            self.ping.configure(text=tr("проверка…"), text_color=MUTED)
        else:
            self.ping.configure(text=f"{l.ping:.0f} " + tr("мс"), text_color=MUTED if l.ping < 120 else WARN)

        if eng.mode(l) == "reserve" and l.enabled:
            if on:
                self.reserve.configure(text=tr("резерв в работе"), text_color=DOWN)
            else:
                self.reserve.configure(text=tr("резерв ждёт"), text_color=MUTED)
            self.reserve.pack(side="left", padx=(6, 0))
        else:
            self.reserve.pack_forget()

        parts = [f"{share * 100:.0f}%", tr("{size} за сессию", size=fmt_bytes(eng.session.get(l.index, 0)))]
        through = [f"{tr(name)} {n}" for name, n in apps.most_common()] if apps else []
        if l.active:
            through.append(tr("прокси {n} соед.", n=l.active))
        if through:
            parts.append(tr("через канал:") + " " + ", ".join(through))
        test = eng.speedtests.get(l.index)
        if test:
            kind, bps = test
            parts.append({"run": tr("тест…"), "none": tr("тест: нет связи"), "fail": tr("тест: ошибка")}.get(
                kind) or tr("тест: {speed}", speed=f"{sp(bps):.1f} {unit()}"))
        self.info.configure(text=" · ".join(parts))

        self.month.configure(text=tr("трафик за месяц: {size}", size=fmt_bytes(eng.traffic(l).get("bytes", 0))))


class AppPicker:
    """Окно «Ускорять программу…»: список программ, которые сейчас ходят в интернет."""

    def __init__(self, win):
        eng = win.eng
        known = set().union(*(p["procs"] for p in APP_PROFILES)) | set(eng.custom) | IGNORED_PROCS
        procs = [(p, n) for p, n in eng.router.procs.most_common() if p not in known]
        top = ctk.CTkToplevel(win.root)
        top.title(tr("Ускорять программу"))
        top.configure(fg_color=BG)
        top.geometry("380x460")
        top.transient(win.root)
        top.after(100, top.lift)
        ctk.CTkLabel(top, text=tr("Выбери программу, которая сейчас качает — её соединения\n"
                                  "будут раскладываться по всем каналам."), wraplength=340,
                     font=font(12), text_color=FG, justify="left").pack(anchor="w", padx=16, pady=(14, 8))
        box = ctk.CTkScrollableFrame(top, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        if not procs:
            ctk.CTkLabel(box, text=tr("Нет новых программ с интернет-соединениями.\n"
                                      "Запусти загрузку в нужной программе и открой это окно снова."),
                         wraplength=320,
                         font=font(11), text_color=MUTED, justify="left").pack(anchor="w", padx=10, pady=10)
        for p, n in procs[:40]:
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(fill="x", pady=2)
            ctk.CTkLabel(row, text=p, font=font(12, True), text_color=FG).pack(side="left", padx=(8, 6))
            ctk.CTkLabel(row, text=tr("{n} соед.", n=n), font=font(11), text_color=MUTED).pack(side="left")

            def add(proc=p):
                eng.add_custom(proc)
                eng.kick_router()
                win.update_custom()
                top.destroy()
            ctk.CTkButton(row, text=tr("Ускорять"), width=80, height=24, corner_radius=8, font=font(11, True),
                          command=add).pack(side="right", padx=6)


class Window:
    def __init__(self, root, eng):
        self.root, self.eng = root, eng
        ctk.set_appearance_mode("dark")
        root.title(APP)
        root.configure(fg_color=BG)
        root.resizable(False, True)
        root.protocol("WM_DELETE_WINDOW", self.hide)

        wrap = ctk.CTkScrollableFrame(root, fg_color=BG, width=540, height=820,
                                      scrollbar_button_color=CARD2, scrollbar_button_hover_color=GRID)
        wrap.pack(fill="both", expand=True, padx=(10, 4), pady=8)

        # шапка
        head = ctk.CTkFrame(wrap, fg_color="transparent")
        head.pack(fill="x", padx=4)
        left = ctk.CTkFrame(head, fg_color="transparent")
        left.pack(side="left")
        ctk.CTkLabel(left, text=f"{APP.upper()}  {VERSION}", font=font(11, True), text_color=MUTED).pack(anchor="w")
        row = ctk.CTkFrame(left, fg_color="transparent")
        row.pack(anchor="w")
        ctk.CTkLabel(row, text="▼", font=font(26, True), text_color=DOWN).pack(side="left", padx=(0, 4))
        self.total = ctk.CTkLabel(row, text="0.0", font=ctk.CTkFont(family="Bahnschrift", size=40, weight="bold"),
                                  text_color=FG, width=92, anchor="e")
        self.total.pack(side="left")
        self.unit_lbl = ctk.CTkLabel(row, text=" " + unit(), font=font(16), text_color=MUTED)
        self.unit_lbl.pack(side="left", pady=(14, 0))
        self.sub = ctk.CTkLabel(left, text="", font=font(11), text_color=MUTED)
        self.sub.pack(anchor="w")
        right = ctk.CTkFrame(head, fg_color="transparent")
        right.pack(side="right", anchor="n", pady=(14, 0))
        self.power = ctk.CTkSwitch(right, text=tr("Объединение"), font=font(13, True), switch_width=52, switch_height=26,
                                   progress_color=DOWN, command=self.on_power)
        self.power.pack(anchor="e")
        self.units = ctk.CTkSegmentedButton(right, values=[tr("МБ/с"), tr("Мбит/с")], font=font(11, True), height=26,
                                            command=self.on_unit)
        self.units.set(unit())
        self.units.pack(anchor="e", pady=(8, 0))

        self.update_btn = ctk.CTkButton(wrap, text="", height=30, corner_radius=10, font=font(12, True),
                                        fg_color=ACCENT, command=self.open_update)
        self.update_shown = False

        # график
        gcard = ctk.CTkFrame(wrap, fg_color=CARD, corner_radius=16)
        gcard.pack(fill="x", pady=(12, 8), padx=4)
        ghead = ctk.CTkFrame(gcard, fg_color="transparent")
        ghead.pack(fill="x", padx=12, pady=(10, 0))
        self.graph_title = ctk.CTkLabel(ghead, text="", font=font(11), text_color=MUTED)
        self.graph_title.pack(side="left")
        self.period_keys = {tr(k): k for k in PERIODS}          # подпись на экране -> ключ в настройках
        self.period = ctk.CTkSegmentedButton(ghead, values=list(self.period_keys), font=font(11), height=24,
                                             command=self.on_period)
        saved = eng.settings.get("graph_period", "1 мин")
        self.period.set(tr(saved if saved in PERIODS else "1 мин"))
        self.period.pack(side="right")
        self.W, self.H = 500, 150
        self.canvas = tk.Canvas(gcard, width=self.W, height=self.H, bg=CARD, highlightthickness=0)
        self.canvas.pack(padx=10, pady=(4, 10))

        # игровой режим
        game = ctk.CTkFrame(wrap, fg_color=CARD, corner_radius=16)
        game.pack(fill="x", pady=(0, 8), padx=4)
        grow = ctk.CTkFrame(game, fg_color="transparent")
        grow.pack(fill="x", padx=12, pady=(10, 0))
        ctk.CTkLabel(grow, text="🎮  " + tr("Игровой режим"), font=font(13, True), text_color=FG).pack(side="left")
        self.region_keys = {tr(k): k for k in GAME_REGIONS}
        self.region = ctk.CTkOptionMenu(grow, values=list(self.region_keys), width=130, height=24, font=font(11),
                                        fg_color=CARD2, button_color=CARD2, button_hover_color=GRID,
                                        command=self.on_region)
        self.region.set(tr(eng.settings.get("game_region", GAME_DEFAULT_REGION)))
        self.region.pack(side="right")
        ctk.CTkLabel(grow, text=tr("пинг до"), font=font(11), text_color=MUTED).pack(side="right", padx=(0, 6))
        self.game_sel = ctk.CTkSegmentedButton(game, values=[tr("Выкл"), tr("Авто")], font=font(11), height=26,
                                               command=self.on_game)
        self.game_sel.pack(fill="x", padx=12, pady=(8, 0))
        self.game_info = ctk.CTkLabel(game, text="", font=font(11), text_color=MUTED, anchor="w", justify="left",
                                      wraplength=480)
        self.game_info.pack(fill="x", padx=12, pady=(6, 10))
        self.update_game_values()

        # что ускоряется
        apps_row = ctk.CTkFrame(wrap, fg_color="transparent")
        apps_row.pack(fill="x", pady=(0, 4), padx=4)
        ctk.CTkButton(apps_row, text=tr("+ Программа"), width=96, height=26, corner_radius=12, font=font(11, True),
                      fg_color=CARD2, hover_color=GRID, command=lambda: AppPicker(self)).pack(side="right")
        self.apps = ctk.CTkFrame(apps_row, fg_color="transparent", height=26)
        self.apps.pack(side="left", fill="x", expand=True)
        self.app_chips = {}
        self.apps_empty = ctk.CTkLabel(self.apps, text="", font=font(11), text_color=MUTED, height=26)
        self.custom_row = ctk.CTkFrame(wrap, fg_color="transparent", height=1)   # показывается, если есть свои
        self.tip = ctk.CTkLabel(wrap, text="💡  " + tr("Провайдеры могут распознавать и резать торренты. В qBittorrent "
                                                  "включи шифрование: Настройки → BitTorrent → Режим шифрования → "
                                                  "«Требовать шифрование». Так торрент-трафик выглядит как обычный "
                                                  "зашифрованный."),
                                font=font(11), text_color=FG, fg_color="#1d2a45", corner_radius=12,
                                wraplength=480, justify="left", anchor="w", padx=12, pady=8)
        self.tip_shown = None
        self._tip_check = 0

        # предупреждения
        self.warn = ctk.CTkLabel(wrap, text="", font=font(11), text_color="#1d1500", fg_color=WARN, corner_radius=12,
                                 wraplength=480, justify="left", anchor="w", padx=12, pady=8)
        self.shown_warn = None

        self.cards_box = ctk.CTkFrame(wrap, fg_color="transparent")
        self.cards_box.pack(fill="x", padx=4)
        self.cards = []
        self.build_cards()

        # низ
        foot = ctk.CTkFrame(wrap, fg_color="transparent")
        foot.pack(fill="x", pady=(10, 0), padx=4)
        self.auto = ctk.CTkSwitch(foot, text=tr("Запускать при входе в Windows"), font=font(12), switch_width=40,
                                  command=lambda: set_autostart(bool(self.auto.get())))
        self.auto.pack(side="left", anchor="w")
        self.lang = ctk.CTkOptionMenu(foot, values=list(LANGUAGES.values()), width=150, height=26, font=font(11),
                                      dropdown_font=font(12), fg_color=CARD2, button_color=CARD2,
                                      button_hover_color=GRID, command=self.on_language)
        self.lang.set(LANGUAGES[language()])
        self.lang.pack(side="right")
        ctk.CTkLabel(foot, text="🌐", font=font(14)).pack(side="right", padx=(0, 4))
        foot2 = ctk.CTkFrame(wrap, fg_color="transparent")
        foot2.pack(fill="x", padx=4)
        if autostart_enabled():
            self.auto.select()
        ctk.CTkLabel(foot2, text=tr("«Резерв» — канал подключается, только когда основные загружены больше чем на "
                                    "80% или пропали (бережёт мобильный трафик). «макс. ▼/▲» — ограничение "
                                    "загрузки и отдачи канала. «+ Программа» — ускорять любую программу. "
                                    "«Игровой режим» — игры идут через выбранный канал («Авто» — через канал с "
                                    "меньшим пингом до выбранного региона); переключение посреди матча может "
                                    "выкинуть из игры. Окно можно закрыть — программа останется в трее."),
                     font=font(11), text_color=MUTED, wraplength=500, justify="left").pack(anchor="w", pady=(8, 0))

        self.update_custom()
        self.refresh_power()
        self.tick()

    def build_cards(self):
        for c in self.cards:
            c.frame.destroy()
        self.cards = [LinkCard(self, self.cards_box, l, LINK_COLORS[i % len(LINK_COLORS)])
                      for i, l in enumerate(list(self.eng.links))]

    def rebuild(self):
        self.build_cards()
        self.update_game_values()
        self.tick()

    def update_custom(self):
        for w in self.custom_row.winfo_children():
            w.destroy()
        if not self.eng.custom:
            self.custom_row.pack_forget()
            return
        self.custom_row.pack(fill="x", padx=4, before=self.cards_box)
        ctk.CTkLabel(self.custom_row, text=tr("Свои программы:"), font=font(11), text_color=MUTED).pack(side="left")
        for p in list(self.eng.custom):
            def rm(proc=p):
                self.eng.remove_custom(proc)
                self.eng.kick_router()
                self.update_custom()
            ctk.CTkButton(self.custom_row, text=f"{p}  ✕", height=24, width=40, corner_radius=12, font=font(11),
                          fg_color=CARD2, hover_color=BAD, command=rm).pack(side="left", padx=(6, 0), pady=(0, 4))

    # --- игровой режим
    def update_game_values(self):
        names = [l.name for l in list(self.eng.links)]
        self.game_sel.configure(values=[tr("Выкл"), tr("Авто")] + names)
        choice = self.eng.game_choice()
        self.game_sel.set({"off": tr("Выкл"), "auto": tr("Авто")}.get(
            choice, choice if choice in names else tr("Выкл")))

    def on_game(self, value):
        self.eng.set_game_choice({tr("Выкл"): "off", tr("Авто"): "auto"}.get(value, value))

    def on_region(self, value):
        self.eng.set_game_region(self.region_keys.get(value, value))

    def update_game(self):
        eng = self.eng
        pings = []
        for l in list(eng.links):
            ms = eng.game_pings.get(l.index)
            pings.append(f"{l.name} {ms:.0f} " + tr("мс") if ms is not None else f"{l.name} —")
        line = tr("Пинг:") + " " + " · ".join(pings) if pings else ""
        cur = next((l for l in list(eng.links) if l.index == eng._game_current), None)
        if eng.game_choice() == "off":
            state = tr("Выключен — Windows сама выбирает основной канал.")
        elif not eng.running:
            state = tr("Включится вместе с объединением.")
        elif cur:
            state = tr("Игры и всё, что не распределяет Multilink, идут через «{name}».", name=cur.name)
        else:
            state = tr("Нет подходящего канала — работает как обычно.")
        self.game_info.configure(text=line + "\n" + state)

    def on_period(self, value):
        self.eng.settings["graph_period"] = self.period_keys.get(value, value)
        self.eng.save_settings()
        self.draw_graph()

    def on_unit(self, value):
        global UNIT
        UNIT = "MB" if value == tr("МБ/с") else "Mbit"
        self.eng.settings["unit"] = UNIT
        self.eng.save_settings()
        self.unit_lbl.configure(text=" " + unit())
        self.rebuild()

    def on_language(self, value):
        code = next((c for c, n in LANGUAGES.items() if n == value), "en")
        if code == language():
            return
        set_language(code)
        self.eng.settings["lang"] = code
        self.eng.save_settings()
        callback = getattr(self, "on_lang_changed", None)
        for w in self.root.winfo_children():
            w.destroy()
        self.__init__(self.root, self.eng)          # тот же объект: ссылки из трея остаются рабочими
        self.on_lang_changed = callback
        if callback:
            callback()

    def on_power(self):
        try:
            if bool(self.power.get()):
                self.eng.start()
            else:
                self.eng.stop()
        except Exception as e:
            msg(tr("Не удалось включить: {error}", error=e), icon=0x10)
        self.eng.settings["enabled"] = self.eng.running
        self.eng.save_settings()
        self.refresh_power()

    def refresh_power(self):
        if bool(self.power.get()) != self.eng.running:
            self.power.select() if self.eng.running else self.power.deselect()

    def open_update(self):
        if self.eng.update_info:
            os.startfile(self.eng.update_info.get("url", ""))

    def tick(self):
        eng = self.eng
        rates = {c.link.index: eng.os_rate.get(c.link.index, (0, 0)) for c in self.cards}
        total = sum(r[0] for r in rates.values())
        self.total.configure(text=f"{sp(total):.1f}")
        working = sum(1 for c in self.cards if getattr(c.link, "usable", c.link.enabled))
        sub = (tr("каналов в работе: {n} из {total}", n=working, total=len(self.cards)) if eng.running
               else tr("объединение выключено"))
        if eng.running and eng.reserve_on:
            sub += " · " + tr("резерв подключён")
        self.sub.configure(text=sub)
        apps = eng.router.per_link_apps()
        for c in self.cards:
            rx, tx = rates.get(c.link.index, (0, 0))
            c.update(rx, tx, rx / total if total > 0 else 0, apps.get(c.link.index))
        if eng.update_info and not self.update_shown:
            self.update_shown = True
            self.update_btn.configure(text=tr("Доступна версия {version} — скачать", version=eng.update_info["version"]))
            self.update_btn.pack(fill="x", padx=4, pady=(8, 0), after=self.units.master.master)
        self.update_apps()
        self.update_game()
        self.update_tip()
        self.update_warn()
        self.draw_graph()

    def update_tip(self):
        """Показать совет про шифрование, если качает торрент, а в qBittorrent оно не обязательное."""
        now = time.time()
        if now - self._tip_check < 5 and self.tip_shown is not None:
            return
        self._tip_check = now
        show = bool(self.eng.router.active.get("Торренты")) and self.eng.qbt_encryption_forced() is False
        if show == self.tip_shown:
            return
        self.tip_shown = show
        if show:
            self.tip.pack(fill="x", padx=4, pady=(4, 4), before=self.cards_box)
        else:
            self.tip.pack_forget()

    def update_apps(self):
        act = self.eng.router.active if self.eng.running else {}
        for name in list(self.app_chips):
            if name not in act:
                self.app_chips.pop(name).destroy()
        for name, n in act.items():
            text = f"⚡ {tr(name)} · {n}"
            if name not in self.app_chips:
                self.app_chips[name] = ctk.CTkLabel(self.apps, text=text, font=font(11, True), text_color=FG,
                                                    fg_color="#1d2a45", corner_radius=12, height=26, padx=10)
                self.app_chips[name].pack(side="left", padx=(0, 6))
            else:
                self.app_chips[name].configure(text=text)
        if act:
            self.apps_empty.pack_forget()
        else:
            self.apps_empty.configure(text=tr("Сейчас ничего не качается через маршруты") if self.eng.running else "")
            self.apps_empty.pack(side="left")

    def update_warn(self):
        eng = self.eng
        live = []
        for c in self.cards:
            l = c.link
            if not (l.enabled and l.dead and eng.running):
                continue
            if eng.os_rate.get(l.index, (0, 0))[0] > ALIVE_TRAFFIC:
                live.append(tr("«{name}» перегружен: начатые загрузки идут, а новые подключения не проходят — "
                                "новые соединения пока идут через другие каналы.", name=l.name))
            else:
                live.append(tr("«{name}»: сейчас нет интернета — канал временно не используется.", name=l.name))
        warn = "\n".join("⚠  " + w for w in live + [tr(k, **kw) for k, kw in eng.warnings])
        if warn == self.shown_warn:
            return
        self.shown_warn = warn
        if warn:
            self.warn.configure(text=warn)
            self.warn.pack(fill="x", pady=(4, 6), padx=4, before=self.cards_box)
        else:
            self.warn.pack_forget()

    def draw_graph(self):
        c, W, H = self.canvas, self.W, self.H
        c.delete("all")
        seconds = PERIODS.get(self.period_keys.get(self.period.get()), 60)
        self.graph_title.configure(text=tr("приём, {unit}", unit=unit()))
        buckets = min(seconds, GRAPH_POINTS)
        per = seconds / buckets

        def resample(h):
            h = list(h)[-seconds:]
            h = [0.0] * (seconds - len(h)) + h            # ещё не накопилось — слева нули
            return [sum(h[int(i * per):int((i + 1) * per)]) / max(int((i + 1) * per) - int(i * per), 1)
                    for i in range(buckets)]

        series = [(card.color if getattr(card.link, "usable", card.link.enabled) else MUTED,
                   resample(self.eng.hist[card.link.index])) for card in self.cards]
        if not series:
            return
        n = len(series[0][1])
        stacked = [[0.0] * n]
        for _, h in series:
            stacked.append([a + b for a, b in zip(stacked[-1], h)])
        peak = max(max(stacked[-1]), 125_000)
        top = sp(peak) * 1.2
        step = next(s for s in (0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000)
                    if top / s <= 3)
        pt, pb = 18, 4
        y = lambda v: H - pb - (sp(v) / top) * (H - pt - pb)
        x = lambda i: i * (W - 1) / (n - 1)
        g = step
        while g < top:
            yy = H - pb - g / top * (H - pt - pb)
            c.create_line(0, yy, W, yy, fill=GRID, dash=(2, 4))
            c.create_text(W - 2, yy - 8, text=f"{g:g}", fill=MUTED, font=("Segoe UI", 8), anchor="e")
            g += step
        for k, (color, _) in enumerate(series):
            lower, upper = stacked[k], stacked[k + 1]
            pts = [(x(i), y(upper[i])) for i in range(n)] + [(x(i), y(lower[i])) for i in range(n - 1, -1, -1)]
            c.create_polygon(*[v for p in pts for v in p], fill=blend(color, CARD, 0.55), outline="", smooth=True)
            c.create_line(*[v for i in range(n) for v in (x(i), y(upper[i]))], fill=color, width=2, smooth=True)
        c.create_text(2, H - 2, text=f"−{self.period.get()}", fill=MUTED, font=("Segoe UI", 8), anchor="sw")

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide(self):
        self.root.withdraw()


# ---------------------------------------------------------------- запуск

def run_app(minimized):
    global UNIT
    settings = load_json(SETTINGS_FILE, {"enabled": True})
    UNIT = settings.get("unit", "MB")
    set_language(settings.get("lang", "en"))
    eng = Engine(settings)
    root = ctk.CTk()
    if getattr(sys, "frozen", False):
        root.after(300, lambda: root.iconbitmap(sys.executable))   # CTk ставит свой значок — заменяем
    win = Window(root, eng)
    if minimized:
        root.withdraw()
    calls = queue.Queue()                       # действия из других потоков выполняются в потоке окна
    icons = {True: make_icon(True), False: make_icon(False)}

    def ui(fn):
        return lambda icon, item: calls.put(fn)

    def toggle():
        win.power.toggle()

    def quit_app():
        icon.stop()
        eng.shutdown()
        root.destroy()

    menu = pystray.Menu(
        pystray.MenuItem(lambda item: tr("Открыть окно"), ui(win.show), default=True),
        pystray.MenuItem(lambda item: tr("Объединение подключений"), ui(toggle),
                         checked=lambda item: eng.running),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(f"{APP} {VERSION}", None, enabled=False),
        pystray.MenuItem(lambda item: tr("Выход"), ui(quit_app)),
    )
    icon = pystray.Icon(APP, icons[False], APP, menu)
    icon.run_detached()
    win.on_lang_changed = lambda: icon.update_menu()

    def notify(text):
        try:
            icon.notify(text, APP)
        except Exception:
            pass
    eng.notify = lambda text: calls.put(lambda: notify(text))

    def session_end():
        """Выход из Windows / выключение ПК: вернуть прокси сразу, пока система ещё ждёт программы."""
        try:
            if eng.state.get("saved_proxy") and not DEV:
                ml.restore_system_proxy(eng.state["saved_proxy"])
                eng.state["saved_proxy"] = None
                save_json(STATE_FILE, eng.state)
        except Exception:
            pass
    root.protocol("WM_SAVE_YOURSELF", session_end)   # Tk присылает это на WM_QUERYENDSESSION

    if settings.get("enabled", True):
        try:
            eng.start()
        except Exception as e:
            msg(tr("Не удалось включить: {error}", error=e), icon=0x10)
        win.refresh_power()
    eng.start_background()

    def links_changed(added, gone):
        win.rebuild()
        if added:
            notify(tr("Подключение добавлено:") + " " + ", ".join(added))
        elif gone:
            notify(tr("Подключение пропало: {names}. Работаю на оставшихся.", names=", ".join(gone)))

    eng.on_links_changed = lambda added, gone: calls.put(lambda: links_changed(added, gone))
    eng.watch_links()

    def loop():
        try:
            while True:
                calls.get_nowait()()
        except queue.Empty:
            pass
        try:
            root.after(200, loop)
        except tk.TclError:
            pass                                # окно уже закрыто (выход)

    def every_second():
        try:
            update()
        except tk.TclError:
            return
        except Exception:
            pass
        root.after(1000, every_second)

    def update():
        eng.sample()
        if root.state() != "withdrawn":
            win.tick()
        icon.icon = icons[eng.running]
        total = sum(eng.os_rate.get(l.index, (0, 0))[0] for l in eng.links)
        parts = [f"{l.name}: {sp(eng.os_rate.get(l.index, (0, 0))[0]):.1f}" + ("" if l.enabled else " (" + tr("выкл") + ")")
                 for l in eng.links]
        icon.title = (f"{APP}: {sp(total):.1f} {unit()}\n" + "\n".join(parts))[:127] if eng.running \
            else f"{APP}: " + tr("выключено")
        win.refresh_power()

    loop()
    every_second()
    try:
        root.mainloop()
    finally:
        eng.shutdown()
        try:
            icon.stop()
        except Exception:
            pass


# ---------------------------------------------------------------- удаление

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Multilink"


def uninstall():
    if ctypes.windll.user32.MessageBoxW(0, tr("Удалить Multilink?"), APP, 0x24) != 6:
        return
    subprocess.run(["taskkill", "/F", "/IM", "Multilink.exe", "/FI", f"PID ne {os.getpid()}"],
                   capture_output=True, creationflags=NO_WINDOW)
    eng = Engine(load_json(SETTINGS_FILE, {}))   # recover() вернёт прокси, маршруты и ограничения отдачи
    eng.clear_qos()
    eng.shutdown()
    set_autostart(False)
    set_proxy_guard(False)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except FileNotFoundError:
        pass
    start_menu = os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs", f"{APP}.lnk")
    for p in (start_menu, os.path.join(os.path.expanduser("~"), "Desktop", f"{APP}.lnk")):
        try:
            os.remove(p)
        except OSError:
            pass
    app_dir = os.path.dirname(sys.executable)
    subprocess.Popen(f'cmd /c timeout /t 2 /nobreak >nul & rmdir /s /q "{app_dir}" & rmdir /s /q "{DATA_DIR}"',
                     shell=True, creationflags=NO_WINDOW)
    msg(tr("Multilink удалён."))


_mutex = None


def already_running():
    global _mutex
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _mutex = k32.CreateMutexW(None, False, "Global\\MultilinkTrayApp")
    return ctypes.get_last_error() == 183   # ERROR_ALREADY_EXISTS


if __name__ == "__main__":
    set_language(load_json(SETTINGS_FILE, {}).get("lang", "en"))
    if "--uninstall" in sys.argv:
        uninstall()
    elif not DEV and already_running():
        msg(tr("Multilink уже запущен — значок в трее (возможно, за стрелкой ^ у часов)."))
    else:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        run_app("--minimized" in sys.argv)
