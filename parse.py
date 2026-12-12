import re, os, json, time, base64, socket, random, shutil, subprocess, itertools, requests
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FTimeout
from urllib.parse import urlparse, parse_qs, quote, unquote

N_BLACK, N_WHITE = 8, 10
FETCH_BUDGET = 100  # секунд на скачивание всех источников
CHECK_BUDGET = 40   # секунд на проверку конфигов каждой группы
MAX_CHECK = 1000    # сколько конфигов максимум проверять по TCP в каждой группе
XRAY_CANDIDATES = 240  # сколько случайных TCP-живых конфигов отдать на проверку через xray
XRAY_BUDGET = 80       # секунд на реальную проверку каждой группы
XRAY_THREADS = 40
TEST_URL = os.environ.get("TEST_URL", "http://cp.cloudflare.com/generate_204")
XRAY = shutil.which("xray")
PREFIX = "[KrolekVPNReborn]"
TAG_BLACK = "Черный список🏴"
TAG_WHITE = "Белый список🏳️"
TG_NAME = "🐇Только для Telegram!"

# Хосты, которые не открываются с серверов GitHub (только тратят время)
SKIP_HOSTS = ("p.kfwl.lol", "hub.mos.ru")

HEADER = """#profile-title: 🐇𝗞𝗿𝗼𝗹𝗲𝗸𝗩𝗣𝗡𝗥𝗲𝗯𝗼𝗿𝗻🐰
#profile-update-interval: 1
#support-url: https://t.me/Kr0l3k
#profile-web-page-url: https://t.me/KrolekVPNReborn
#announce:🐇𝗞𝗿𝗼𝗹𝗲𝗸𝗩𝗣𝗡𝗥𝗲𝗯𝗼𝗿𝗻 — чиᴄᴛый ᴠᴘɴ бᴇᴣ ᴄᴋᴩыᴛых ʏᴄᴧᴏʙий ❄️
#subscription-userinfo: upload=0; download=0; total=0; expire=2383718400
"""

TG_HEADER = """#profile-title: 🐇Только для Telegram!
#profile-update-interval: 1
#support-url: https://t.me/Kr0l3k
#profile-web-page-url: https://t.me/KrolekVPNReborn
#announce: Обновляется раз в 1 час
#subscription-userinfo: upload=0; download=0; total=0; expire=2383718400
"""

# SNI, которые обычно проходят в режиме белых списков
WL_DOMAINS = (
    "yandex.ru", "ya.ru", "yandex.net", "vk.com", "vk.ru", "mail.ru",
    "ok.ru", "dzen.ru", "rutube.ru", "kinopoisk.ru", "sber.ru",
    "gosuslugi.ru", "ozon.ru", "wildberries.ru", "avito.ru",
    "2gis.ru", "tbank.ru",
)
PATTERN = re.compile(r'vless://[^\s"\'<>]+')
FAILED_SOURCES = []


def parse_link(link):
    """Возвращает разобранную ссылку или None, если она битая
    (например, vless://...@[emailprotected]:443 из HTML-страниц)."""
    try:
        u = urlparse(link)
        if u.hostname and u.port and u.username:
            return u
    except ValueError:
        pass
    return None


def fetch(url):
    try:
        t = requests.get(url, timeout=(5, 8)).text.strip()
        if "vless://" not in t:
            try:
                t = base64.b64decode(t + "=" * (-len(t) % 4)).decode()
            except Exception:
                pass
        return PATTERN.findall(t)
    except Exception:
        FAILED_SOURCES.append(url)
        return []


def fetch_all(urls, budget=FETCH_BUDGET):
    """Скачивает все URL параллельно, но не дольше budget секунд."""
    res = {}
    ex = ThreadPoolExecutor(60)
    futs = {ex.submit(fetch, u): u for u in urls}
    try:
        for f in as_completed(futs, timeout=budget):
            res[futs[f]] = f.result()
    except FTimeout:
        print(f"fetch budget exceeded: {len(res)} of {len(futs)} done")
    ex.shutdown(wait=False, cancel_futures=True)
    print(f"sources: {len(res) - len(FAILED_SOURCES)} ok, {len(FAILED_SOURCES)} failed")
    return res


def read_items(path):
    return [l.strip() for l in open(path, encoding="utf-8")
            if l.strip() and not l.startswith("#")]


def is_fetchable(item):
    if not item.startswith("http"):
        return False
    return urlparse(item).hostname not in SKIP_HOSTS


def load(path, fetched):
    items = read_items(path)
    direct = [i for i in items if i.startswith("vless://")]
    from_urls = [l for i in items if is_fetchable(i) for l in fetched.get(i, [])]
    out = {}
    for l in direct + from_urls:
        u = parse_link(l)
        if u is None:
            continue
        out[f"{u.username}@{u.hostname}:{u.port}"] = l
    return list(out.values())


def latency(link):
    u = urlparse(link)
    t = time.time()
    try:
        socket.create_connection((u.hostname, u.port), timeout=2.5).close()
        return time.time() - t
    except Exception:
        return None


def is_wl(link):
    q = parse_qs(urlparse(link).query)
    sni = (q.get("sni", [""])[0] or q.get("host", [""])[0]).lower()
    return q.get("security", [""])[0] == "reality" and \
        any(sni == d or sni.endswith("." + d) for d in WL_DOMAINS)


def resolve(host):
    try:
        return socket.gethostbyname(host)
    except Exception:
        return None


def flag(cc):
    if not cc or len(cc) != 2:
        return "🌐"
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in cc.upper())


def geo(ips):
    """ip -> (страна, флаг). Один batch-запрос к ip-api.com (до 100 IP)."""
    ips = list({i for i in ips if i})
    info = {}
    if not ips:
        return info
    try:
        r = requests.post(
            "http://ip-api.com/batch?fields=status,country,countryCode,query&lang=ru",
            json=ips[:100], timeout=15,
        ).json()
        for x in r:
            if x.get("status") == "success":
                info[x["query"]] = (x["country"], flag(x["countryCode"]))
    except Exception as e:
        print("geo fail", e)
    return info


def tcp_alive(links, keep, budget=CHECK_BUDGET):
    """Грубый отбор: TCP-подключение к серверу. Берём не больше MAX_CHECK случайных."""
    links = list(links)
    random.shuffle(links)
    links = links[:MAX_CHECK]
    ex = ThreadPoolExecutor(200)
    futs = {ex.submit(latency, l): l for l in links}
    ok = []
    try:
        for f in as_completed(futs, timeout=budget):
            r = f.result()
            if r is not None:
                ok.append((r, futs[f]))
    except FTimeout:
        print(f"check budget exceeded: {len(ok)} alive so far")
    ex.shutdown(wait=False, cancel_futures=True)
    ok.sort()
    return [l for _, l in ok[:keep]]


# ---------- Реальная проверка через xray ----------

_ports = itertools.count(20000)


def build_xray(link, port):
    """Собирает конфиг xray из vless-ссылки. None, если транспорт не поддерживается."""
    u = parse_link(link)
    if u is None:
        return None
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    net = q.get("type", "tcp")
    sec = q.get("security", "none")
    if net not in ("tcp", "ws", "grpc", "httpupgrade") or sec not in ("none", "tls", "reality"):
        return None
    if net == "tcp" and q.get("headerType", "none") != "none":
        return None

    user = {"id": unquote(u.username), "encryption": q.get("encryption", "none")}
    if q.get("flow"):
        user["flow"] = q["flow"]

    host = q.get("host") or q.get("sni") or u.hostname
    stream = {"network": net, "security": sec}

    if sec == "tls":
        tls = {
            "serverName": q.get("sni") or host,
            "fingerprint": q.get("fp") or "chrome",
            "allowInsecure": q.get("allowInsecure") == "1" or q.get("insecure") == "1",
        }
        if q.get("alpn"):
            tls["alpn"] = unquote(q["alpn"]).split(",")
        stream["tlsSettings"] = tls
    elif sec == "reality":
        if not q.get("pbk"):
            return None
        stream["realitySettings"] = {
            "serverName": q.get("sni") or host,
            "fingerprint": q.get("fp") or "chrome",
            "publicKey": q["pbk"],
            "shortId": q.get("sid", ""),
            "spiderX": unquote(q.get("spx", "")),
        }

    if net == "ws":
        stream["wsSettings"] = {"path": unquote(q.get("path", "/")) or "/",
                                "headers": {"Host": host}}
    elif net == "grpc":
        stream["grpcSettings"] = {"serviceName": unquote(q.get("serviceName", "")),
                                  "multiMode": q.get("mode") == "multi"}
    elif net == "httpupgrade":
        stream["httpupgradeSettings"] = {"path": unquote(q.get("path", "/")) or "/",
                                         "host": host}

    return {
        "log": {"loglevel": "none"},
        "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks",
                      "settings": {"udp": False}}],
        "outbounds": [{
            "protocol": "vless",
            "settings": {"vnext": [{"address": u.hostname, "port": u.port, "users": [user]}]},
            "streamSettings": stream,
        }],
    }


REASONS = {}
SAMPLE_ERRORS = []


def _reason(key, detail=None):
    REASONS[key] = REASONS.get(key, 0) + 1
    if detail and len(SAMPLE_ERRORS) < 6:
        SAMPLE_ERRORS.append(f"{key}: {detail}"[:200])


def real_test(link):
    """Поднимает xray с этим конфигом и делает запрос через него. Возвращает задержку или None."""
    port = next(_ports)
    cfg = build_xray(link, port)
    if cfg is None:
        _reason("unsupported")
        return None
    path = f"/tmp/xr_{port}.json"
    with open(path, "w") as f:
        json.dump(cfg, f)
    p = subprocess.Popen([XRAY, "run", "-c", path],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):  # ждём запуска порта до 5 сек
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except Exception:
                time.sleep(0.1)
        else:
            _reason("xray_start_failed")
            return None
        proxy = f"socks5h://127.0.0.1:{port}"
        t = time.time()
        r = requests.get(TEST_URL, proxies={"http": proxy, "https": proxy}, timeout=8)
        if r.status_code in (200, 204):
            _reason("ok")
            return time.time() - t
        _reason(f"bad_status_{r.status_code}")
        return None
    except Exception as e:
        _reason("request_" + type(e).__name__, str(e).replace("\n", " "))
        return None
    finally:
        p.kill()
        try:
            p.wait(timeout=2)
        except Exception:
            pass
        try:
            os.remove(path)
        except OSError:
            pass


def selftest():
    """Проверка самой связки xray + requests + сеть раннера (без чужих серверов)."""
    port = next(_ports)
    cfg = {"log": {"loglevel": "none"},
           "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks",
                         "settings": {"udp": False}}],
           "outbounds": [{"protocol": "freedom"}]}
    path = f"/tmp/xr_self_{port}.json"
    with open(path, "w") as f:
        json.dump(cfg, f)
    p = subprocess.Popen([XRAY, "run", "-c", path],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        proxy = f"socks5h://127.0.0.1:{port}"
        r = requests.get(TEST_URL, proxies={"http": proxy, "https": proxy}, timeout=8)
        print("selftest:", "OK" if r.status_code in (200, 204) else f"FAIL status {r.status_code}")
    except Exception as e:
        print("selftest: FAIL", type(e).__name__, str(e)[:150])
    finally:
        p.kill()


def real_check(links, n, budget=XRAY_BUDGET):
    REASONS.clear()
    SAMPLE_ERRORS.clear()
    ex = ThreadPoolExecutor(XRAY_THREADS)
    futs = {ex.submit(real_test, l): l for l in links}
    ok = []
    try:
        for f in as_completed(futs, timeout=budget):
            r = f.result()
            if r is not None:
                ok.append((r, futs[f]))
    except FTimeout:
        print(f"xray budget exceeded: {len(ok)} working so far")
    ex.shutdown(wait=False, cancel_futures=True)
    ok.sort()
    print(f"xray: {len(ok)} working of {len(links)} tested")
    print("reasons:", dict(sorted(REASONS.items(), key=lambda x: -x[1])))
    for e in SAMPLE_ERRORS:
        print("  sample", e)
    return [l for _, l in ok[:n]]


def top(links, n):
    if not XRAY:
        print("xray not found: using TCP check only")
        return tcp_alive(links, n)
    alive = tcp_alive(links, 10**6)
    print(f"tcp alive: {len(alive)}")
    random.shuffle(alive)
    return real_check(alive[:XRAY_CANDIDATES], n)


def rename(links, tag):
    hosts = [urlparse(l).hostname for l in links]
    with ThreadPoolExecutor(20) as ex:
        ips = list(ex.map(resolve, hosts))
    info = geo(ips)
    out = []
    for l, ip in zip(links, ips):
        country, fl = info.get(ip, ("Неизвестно", "🌐"))
        name = f"{PREFIX} {country} {fl} | {tag}"
        out.append(f"{l.split('#')[0]}#{quote(name)}")
    return out


# Каждый источник скачивается один раз, даже если он есть в обоих файлах
all_urls = {i for p in ("sources_black.txt", "sources_white.txt")
            for i in read_items(p) if is_fetchable(i)}
print(len(all_urls), "sources to fetch")
fetched = fetch_all(all_urls)

black_all = [l for l in load("sources_black.txt", fetched) if not is_wl(l)]
white_all = [l for l in load("sources_white.txt", fetched) if is_wl(l)]
print(len(black_all), "black candidates,", len(white_all), "white candidates")

if XRAY:
    selftest()

black = top(black_all, N_BLACK)
white = top(white_all, N_WHITE)
result = rename(black, TAG_BLACK) + rename(white, TAG_WHITE)

if not result:
    raise SystemExit("no configs found, keeping previous subscription")

# Основная подписка
with open("sub.txt", "w", encoding="utf-8") as f:
    f.write(HEADER + "\n".join(result) + "\n")

# Подписка «Только для Telegram»: один самый быстрый конфиг чёрного списка
if black:
    tg_link = f"{black[0].split('#')[0]}#{quote(TG_NAME)}"
    with open("tg.txt", "w", encoding="utf-8") as f:
        f.write(TG_HEADER + tg_link + "\n")

print(len(black), "black,", len(white), "white")
