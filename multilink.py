"""
multilink — объединяет несколько интернет-подключений (Ethernet, Wi-Fi, USB-модем)
через локальный прокси. Каждое новое соединение уходит через один из адаптеров,
поэтому многопоточные загрузки (браузер, торрент, менеджер загрузок) используют все каналы.

Только стандартная библиотека Python 3.8+, права администратора не нужны.

    python multilink.py                 # автопоиск адаптеров, прокси на 127.0.0.1:1080
    python multilink.py --list          # показать найденные адаптеры и их внешние IP
    python multilink.py --ip 192.168.1.10 --ip 172.20.10.2    # задать адаптеры вручную
    python multilink.py --system-proxy  # на время работы включить системный прокси Windows

Один порт понимает и SOCKS5, и HTTP-прокси (определяется по первому байту).
"""
import argparse
import asyncio
import ipaddress
import json
import socket
import struct
import subprocess
import sys
import time

CONNECT_TIMEOUT = 5       # быстрее переключаемся на другой канал, если этот завис
DOWN_COOLDOWN = 20        # секунд, на которые отключаем адаптер после ошибки
HEALTH_INTERVAL = 15
HEALTH_TARGETS = [("1.1.1.1", 443), ("8.8.8.8", 443)]
BUF = 256 * 1024

PAC_PATH = "/multilink.pac"


# мессенджеры и звонки держат одно долгое соединение: ускорять нечего, а через нестабильный
# канал (раздача с телефона) оно может зависнуть — пусть идут напрямую через основной канал
DIRECT_DOMAINS = ["whatsapp.net", "whatsapp.com", "whatsapp.biz", "wa.me",
                  "telegram.org", "t.me", "discord.gg", "discord.media", "discordapp.net",
                  "discord.com", "discordapp.com", "viber.com", "skype.com", "teams.microsoft.com",
                  "zoom.us", "signal.org", "vk.me", "messenger.com"]


def pac_script(port):
    """Прокси, а если он недоступен (программа закрыта или упала) — напрямую."""
    direct = " ||\n      ".join(f"host == '{d}' || dnsDomainIs(host, '.{d}')" for d in DIRECT_DOMAINS)
    return (
        "function FindProxyForURL(url, host) {\n"
        f"  if ({direct})\n"
        "    return 'DIRECT';\n"
        "  if (isPlainHostName(host) || shExpMatch(host, '*.local') || shExpMatch(host, 'localhost') ||\n"
        "      shExpMatch(host, '127.*') || shExpMatch(host, '10.*') || shExpMatch(host, '192.168.*') ||\n"
        "      shExpMatch(host, '172.20.10.*') || shExpMatch(host, '169.254.*'))\n"
        "    return 'DIRECT';\n"
        f"  return 'PROXY 127.0.0.1:{port}; DIRECT';\n"
        "}\n"
    )



# ---------------------------------------------------------------- адаптеры

class Link:
    def __init__(self, ip, name, index=0, gw=""):
        self.ip = ip
        self.gw = gw             # шлюз (для маршрутов Steam)
        self.gw6 = ""            # шлюз IPv6 (если есть)
        self.public = ""         # внешний IP (заполняется проверкой)
        self.name = name
        self.index = index       # индекс интерфейса Windows (для счётчиков адаптера)
        self.enabled = True      # можно выключить канал из интерфейса
        self.limit = 0           # ограничение скорости приёма, байт/с (0 — без ограничения)
        self._tokens = 0.0
        self._tstamp = time.monotonic()
        self.active = 0
        self.pending = 0         # соединения, которые сейчас устанавливаются через этот канал
        self.total = 0
        self.rx = 0              # байт принято (из интернета)
        self.tx = 0
        self.rate = 0.0          # текущая скорость приёма, байт/с
        self.peak = 0.0          # сглаженный пик — оценка пропускной способности
        self.down_until = 0.0
        self.fails = 0
        self._last_rx = 0

    @property
    def up(self):
        return time.monotonic() >= self.down_until

    def weight(self, best):
        # Неизмеренный канал считаем не хуже лучшего — иначе он никогда не получит трафик
        # и так и останется неизмеренным. Измеренный — пропорционально пику, но не ниже 50% лучшего.
        w = best if self.peak <= 0 else max(self.peak, 0.5 * best)
        return min(w, self.limit) if self.limit else w   # ограниченный канал получает меньше соединений

    async def throttle(self, n):
        """Ограничение скорости приёма (token bucket): задерживаем чтение, TCP сам замедляет отправителя."""
        if not self.limit:
            return
        now = time.monotonic()
        self._tokens = min(max(self.limit * 0.2, 32 * 1024), self._tokens + (now - self._tstamp) * self.limit)
        self._tstamp = now
        self._tokens -= n
        if self._tokens < 0:
            await asyncio.sleep(-self._tokens / self.limit)

    def mark_down(self):
        self.fails += 1
        self.down_until = time.monotonic() + DOWN_COOLDOWN


def detect_links():
    """Адаптеры Windows с IPv4-шлюзом по умолчанию."""
    ps = (
        "Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } | "
        "ForEach-Object { [pscustomobject]@{ name = $_.InterfaceAlias; index = $_.InterfaceIndex; gw = $_.IPv4DefaultGateway[0].NextHop; gw6 = @($_.IPv6DefaultGateway.NextHop)[0]; ip = @($_.IPv4Address.IPAddress)[0] } } | "
        "ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + ps],
            capture_output=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("utf-8", "replace").strip()
    except Exception as e:
        print(f"! не удалось получить список адаптеров: {e}")
        return []
    if not out:
        return []
    data = json.loads(out)
    if isinstance(data, dict):
        data = [data]
    links = [Link(d["ip"], d["name"], d.get("index", 0), d.get("gw") or "") for d in data if d.get("ip")]
    for l, d in zip(links, [d for d in data if d.get("ip")]):
        l.gw6 = d.get("gw6") or ""          # шлюз IPv6, если провайдер его даёт
    return links


async def open_via(link, host, port, family=socket.AF_INET):
    """Открыть TCP-соединение, привязанное к IP адаптера."""
    return await asyncio.wait_for(
        asyncio.open_connection(host, port, local_addr=(link.ip, 0), family=family),
        CONNECT_TIMEOUT,
    )


class Balancer:
    def __init__(self, links):
        self.links = links

    def order(self):
        """Адаптеры в порядке предпочтения: меньше всего соединений на единицу скорости."""
        # usable — канал включён, жив и (если он «резервный») резерв сейчас нужен; задаётся приложением
        usable = [l for l in self.links if getattr(l, "usable", l.enabled)] or list(self.links)
        alive = [l for l in usable if l.up] or usable
        best = max([l.peak for l in self.links] + [1.0])
        return sorted(alive, key=lambda l: (l.active + l.pending + 1) / l.weight(best))

    async def connect(self, host, port):
        last = None
        for link in self.order():
            # учитываем соединение сразу, иначе одновременные запросы все выберут один канал
            link.pending += 1
            try:
                r, w = await open_via(link, host, port)
                link.active += 1         # уменьшается в relay() по окончании соединения
                return link, r, w
            except (OSError, asyncio.TimeoutError) as e:
                last = e
                # отказ самого сервера — не вина канала
                if not isinstance(e, ConnectionRefusedError):
                    link.mark_down()
            finally:
                link.pending -= 1
        raise last or OSError("нет доступных подключений")

    async def health_loop(self):
        while True:
            for link in self.links:
                ok = False
                for target in HEALTH_TARGETS:
                    try:
                        _, w = await open_via(link, *target)
                        w.close()
                        ok = True
                        break
                    except Exception:
                        pass
                if ok:
                    link.down_until = 0
                elif link.up:
                    print(f"! {link.name} ({link.ip}) не отвечает — временно отключён")
                    link.mark_down()
            await asyncio.sleep(HEALTH_INTERVAL)

    async def stats_loop(self, every):
        t_prev = time.monotonic()
        while True:
            await asyncio.sleep(every)
            now = time.monotonic()
            dt = now - t_prev
            t_prev = now
            parts = []
            total = 0.0
            for l in self.links:
                l.rate = (l.rx - l._last_rx) / dt
                l._last_rx = l.rx
                l.peak = max(l.rate, l.peak * 0.97)   # пик медленно «забывается»
                total += l.rate
                state = "" if l.up else " DOWN"
                parts.append(f"{l.name}: {mbit(l.rate):6.1f} Мбит/с, {l.active} соед.{state}")
            if total > 0 or every >= 10:
                print(f"[{time.strftime('%H:%M:%S')}] итого {mbit(total):6.1f} Мбит/с | " + " | ".join(parts))


def mbit(bps):
    return bps * 8 / 1e6


# ---------------------------------------------------------------- проксирование

async def pipe(reader, writer, link, inbound):
    try:
        while True:
            data = await reader.read(BUF)
            if not data:
                break
            if inbound:
                await link.throttle(len(data))
                link.rx += len(data)
            else:
                link.tx += len(data)
            writer.write(data)
            await writer.drain()
    except (OSError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except OSError:
            pass


async def relay(c_reader, c_writer, link, r_reader, r_writer):
    link.total += 1
    try:
        await asyncio.gather(
            pipe(c_reader, r_writer, link, inbound=False),
            pipe(r_reader, c_writer, link, inbound=True),
        )
    finally:
        link.active -= 1
        for w in (r_writer, c_writer):
            try:
                w.close()
            except OSError:
                pass


async def handle_socks5(reader, writer, bal):
    # приветствие: VER, NMETHODS, METHODS
    nmethods = (await reader.readexactly(1))[0]
    await reader.readexactly(nmethods)
    writer.write(b"\x05\x00")                      # без авторизации
    ver, cmd, _, atyp = await reader.readexactly(4)
    if atyp == 1:
        host = socket.inet_ntoa(await reader.readexactly(4))
    elif atyp == 3:
        host = (await reader.readexactly((await reader.readexactly(1))[0])).decode()
    elif atyp == 4:
        host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
    else:
        return writer.close()
    port = struct.unpack("!H", await reader.readexactly(2))[0]

    if cmd != 1:                                   # поддерживается только CONNECT
        writer.write(b"\x05\x07\x00\x01" + b"\x00" * 6)
        return writer.close()
    try:
        link, rr, rw = await bal.connect(host, port)
    except Exception:
        writer.write(b"\x05\x04\x00\x01" + b"\x00" * 6)
        return writer.close()
    writer.write(b"\x05\x00\x00\x01" + socket.inet_aton(link.ip) + struct.pack("!H", 0))
    await writer.drain()
    await relay(reader, writer, link, rr, rw)


async def handle_http(first, reader, writer, bal):
    head = first + await reader.readuntil(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ", 2)

    if method.upper() == "CONNECT":
        host, _, port = target.rpartition(":")
        host = host.strip("[]")
        try:
            link, rr, rw = await bal.connect(host, int(port))
        except Exception:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return writer.close()
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        return await relay(reader, writer, link, rr, rw)

    if target.split("?")[0] == PAC_PATH:
        port = writer.get_extra_info("sockname")[1]
        body = pac_script(port).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ns-proxy-autoconfig\r\n"
                     b"Cache-Control: no-cache\r\nContent-Length: " + str(len(body)).encode() +
                     b"\r\nConnection: close\r\n\r\n" + body)
        await writer.drain()
        return writer.close()

    # обычный HTTP: GET http://host/path → GET /path, Host: host
    if not target.lower().startswith("http://"):
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        return writer.close()
    rest = target[7:]
    hostport, slash, path = rest.partition("/")
    host, _, port = hostport.partition(":")
    headers = [h for h in lines[1:] if h and not h.lower().startswith(("proxy-connection:", "proxy-authorization:"))]
    req = f"{method} /{path} {version}\r\n" + "\r\n".join(headers) + "\r\n\r\n"
    try:
        link, rr, rw = await bal.connect(host.strip("[]"), int(port or 80))
    except Exception:
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        return writer.close()
    rw.write(req.encode("latin-1"))
    link.tx += len(req)
    await relay(reader, writer, link, rr, rw)


def make_handler(bal):
    async def handler(reader, writer):
        try:
            first = await asyncio.wait_for(reader.readexactly(1), 30)
            if first == b"\x05":
                await handle_socks5(reader, writer, bal)
            else:
                await handle_http(first, reader, writer, bal)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, ValueError, OSError):
            try:
                writer.close()
            except OSError:
                pass
    return handler


# ---------------------------------------------------------------- системный прокси Windows

INET_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def _refresh_wininet():
    import ctypes
    wininet = ctypes.windll.wininet
    wininet.InternetSetOptionW(0, 39, 0, 0)   # INTERNET_OPTION_SETTINGS_CHANGED
    wininet.InternetSetOptionW(0, 37, 0, 0)   # INTERNET_OPTION_REFRESH


def set_system_proxy(addr):
    """Включает автонастройку прокси через PAC с запасным вариантом DIRECT: если программа закрыта
    или упала, браузеры и приложения сами идут напрямую. Возвращает прежние значения для восстановления."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET_KEY, 0, winreg.KEY_ALL_ACCESS) as k:
        saved = {}
        for name in ("ProxyEnable", "ProxyServer", "ProxyOverride", "AutoConfigURL"):
            try:
                saved[name] = winreg.QueryValueEx(k, name)
            except FileNotFoundError:
                saved[name] = None
        winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
        winreg.SetValueEx(k, "AutoConfigURL", 0, winreg.REG_SZ, f"http://{addr}{PAC_PATH}")
    _refresh_wininet()
    return saved


def restore_system_proxy(saved):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET_KEY, 0, winreg.KEY_ALL_ACCESS) as k:
        for name, val in saved.items():
            if val is None:
                try:
                    winreg.DeleteValue(k, name)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(k, name, 0, val[1], val[0])
    _refresh_wininet()


# ---------------------------------------------------------------- запуск

async def public_ip(link):
    try:
        r, w = await open_via(link, "api.ipify.org", 80)
        w.write(b"GET / HTTP/1.1\r\nHost: api.ipify.org\r\nConnection: close\r\n\r\n")
        data = await asyncio.wait_for(r.read(), CONNECT_TIMEOUT)
        w.close()
        return data.split(b"\r\n\r\n", 1)[1].decode().strip()
    except Exception as e:
        return f"нет связи ({type(e).__name__})"


async def main():
    ap = argparse.ArgumentParser(description="Объединение интернет-подключений через локальный прокси")
    ap.add_argument("--ip", action="append", help="IP адаптера (можно несколько раз); по умолчанию — автопоиск")
    ap.add_argument("--listen", default="127.0.0.1", help="адрес прокси (0.0.0.0 — раздать на локальную сеть)")
    ap.add_argument("--port", type=int, default=1080)
    ap.add_argument("--list", action="store_true", help="показать адаптеры и их внешние IP и выйти")
    ap.add_argument("--system-proxy", action="store_true", help="включить системный прокси Windows на время работы")
    ap.add_argument("--stats", type=float, default=2.0, help="интервал вывода статистики, сек")
    a = ap.parse_args()

    if a.ip:
        links = [Link(ipaddress.ip_address(ip).compressed, ip) for ip in a.ip]
    else:
        links = detect_links()
    if not links:
        sys.exit("Не найдено ни одного подключения со шлюзом по умолчанию.")

    print("Подключения:")
    ips = await asyncio.gather(*(public_ip(l) for l in links))
    for l, pub in zip(links, ips):
        print(f"  {l.name:<24} {l.ip:<16} внешний IP: {pub}")
    if len({p for p in ips if p[0].isdigit()}) < 2 and len(links) > 1:
        print("  ! Внешние IP совпадают или канал без связи — объединение может не дать прироста.")
    if a.list:
        return

    bal = Balancer(links)
    server = await asyncio.start_server(make_handler(bal), a.listen, a.port, limit=BUF)
    addr = f"{a.listen}:{a.port}"
    print(f"\nПрокси запущен: {addr} (SOCKS5 и HTTP на одном порту). Ctrl+C — выход.")

    saved = None
    if a.system_proxy:
        saved = set_system_proxy(f"127.0.0.1:{a.port}")
        print("Системный прокси Windows включён (будет восстановлен при выходе).")

    tasks = [asyncio.create_task(bal.health_loop()), asyncio.create_task(bal.stats_loop(a.stats))]
    try:
        async with server:
            await server.serve_forever()
    finally:
        for t in tasks:
            t.cancel()
        if saved is not None:
            restore_system_proxy(saved)
            print("Системный прокси восстановлен.")


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
