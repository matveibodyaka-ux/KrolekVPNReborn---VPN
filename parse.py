import re, os, json, time, base64, socket, random, shutil, subprocess, itertools, requests
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FTimeout
from urllib.parse import urlparse, parse_qs, quote, unquote

N_BLACK, N_WHITE = 8, 10
FETCH_BUDGET = 100  # секунд на скачивание всех источников
CHECK_BUDGET = 40   # секунд на проверку конфигов каждой группы
MAX_CHECK = 2000    # сколько конфигов максимум проверять по TCP в каждой группе
XRAY_CANDIDATES = 300  # сколько случайных TCP-живых конфигов отдавать на проверку через xray за запуск
XRAY_BUDGET = 90       # секунд на реальную проверку каждой группы
XRAY_THREADS = 50
# Источники, где конфиги делятся по подписи в названии:
# с этой подписью -> белый список, остальные -> чёрный
SPLIT_SOURCES = {
    "https://sub.vlessfo.ru/vlessforu/working_configs.txt": "LTE/5G Все операторы",
}
SPECIAL_MAX = 100      # сколько новых конфигов из SPLIT_SOURCES проверять за запуск на группу
POOL_FILE = "pool.txt"  # накопленные рабочие конфиги (хранится в ветке sub)
POOL_MAX = 40          # сколько рабочих хранить в пуле на группу
POOL_TARGET = {"B": 24, "W": 30}  # если рабочих в пуле не меньше, новые не ищем
MAX_FAILS = 3          # сколько проверок подряд конфиг может провалить до удаления из пула
TEST_URL = os.environ.get("TEST_URL", "http://cp.cloudflare.com/generate_204")
XRAY = shutil.which("xray")
PREFIX = "[KrolekVPNReborn]"
TAG_BLACK = "Черный список🏴"
TAG_WHITE = "Белый список🏳️"
TG_NAME = "🐇Только для Telegram!"

# Хосты, которые не открываются с серверов GitHub (только тратят время)
SKIP_HOSTS = ("p.kfwl.lol",)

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


def get_text(url):
    # Декодируем как UTF-8 сами: requests по умолчанию читает text/* без charset
    # как latin-1, и кириллица в названиях конфигов превращается в мусор.
    t = requests.get(url, timeout=(5, 8)).content.decode("utf-8", errors="replace").strip()
    if "vless://" not in t:
        try:
            t = base64.b64decode(t + "=" * (-len(t) % 4)).decode()
        except Exception:
            pass
    return t


def fetch(url):
    try:
        return PATTERN.findall(get_text(url))
    except Exception:
        FAILED_SOURCES.append(url)
        return []


def norm(text):
    """Для сравнения подписей: без регистра, пробелов и разницы е/ё."""
    return re.sub(r"\s+", "", text.lower().replace("ё", "е"))


def split_links(text, marker):
    """Делит конфиги из текста на (с подписью marker, остальные).
    Подпись ищется в названии конфига (после #) или в ближайшей строке-заголовке выше."""
    m = norm(marker)
    marked, other = [], []
    header = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if "vless://" not in line:
            header = line
            continue
        for part in line.split("vless://")[1:]:
            base, _, frag = part.partition("#")
            base = base.strip().split()[0] if base.strip() else ""
            if not base:
                continue
            link = "vless://" + base
            label = unquote(frag)
            (marked if (m in norm(label) or m in norm(header)) else other).append(link)
    return marked, other


def fetch_split(url, marker):
    try:
        return split_links(get_text(url), marker)
    except Exception as e:
        print("split source failed:", url, type(e).__name__)
        return [], []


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
    if not item.startswith("http") or item in SPLIT_SOURCES:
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


COUNTRY_FIX = {"ФРГ": "Германия"}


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
                info[x["query"]] = (COUNTRY_FIX.get(x["country"], x["country"]), flag(x["countryCode"]))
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


def check_many(links, budget=XRAY_BUDGET):
    """Реально проверяет конфиги через xray. Возвращает {ссылка: задержка} для рабочих."""
    REASONS.clear()
    SAMPLE_ERRORS.clear()
    if not links:
        return {}
    ex = ThreadPoolExecutor(XRAY_THREADS)
    futs = {ex.submit(real_test, l): l for l in links}
    ok = {}
    try:
        for f in as_completed(futs, timeout=budget):
            r = f.result()
            if r is not None:
                ok[futs[f]] = r
    except FTimeout:
        print(f"xray budget exceeded: {len(ok)} working so far")
    ex.shutdown(wait=False, cancel_futures=True)
    print(f"xray: {len(ok)} working of {len(links)} tested")
    print("reasons:", dict(sorted(REASONS.items(), key=lambda x: -x[1])))
    for e in SAMPLE_ERRORS:
        print("  sample", e)
    return ok


# ---------- Пул накопленных рабочих конфигов ----------

def key_of(link):
    u = parse_link(link)
    return f"{u.username}@{u.hostname}:{u.port}" if u else None


def load_pool():
    """pool = {"B": {key: [fails, link]}, "W": {...}}"""
    pool = {"B": {}, "W": {}}
    if not os.path.exists(POOL_FILE):
        return pool
    for line in open(POOL_FILE, encoding="utf-8"):
        parts = line.rstrip("\n").split("\t")
        if len(parts) == 3 and parts[0] in pool and parts[1].isdigit():
            k = key_of(parts[2])
            if k:
                pool[parts[0]][k] = [int(parts[1]), parts[2]]
    return pool


def save_pool(pool):
    with open(POOL_FILE, "w", encoding="utf-8") as f:
        for g in pool:
            for fails, link in pool[g].values():
                f.write(f"{g}\t{fails}\t{link}\n")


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


if not XRAY:
    raise SystemExit("xray not found")
selftest()

pool = load_pool()
delays = {"B": {}, "W": {}}  # key -> задержка (только те, кто прошёл проверку в этом запуске)
print("pool at start:", {g: len(v) for g, v in pool.items()})

# 1. Перепроверяем всё, что накопили раньше
old_links = [v[1] for g in pool for v in pool[g].values()]
res = check_many(old_links)
for g in pool:
    for k, (fails, link) in list(pool[g].items()):
        if link in res:
            pool[g][k] = [0, link]
            delays[g][k] = res[link]
        elif fails + 1 >= MAX_FAILS:
            del pool[g][k]
        else:
            pool[g][k] = [fails + 1, link]
print("still working from pool:", {g: len(v) for g, v in delays.items()})

# 2. Ищем новые конфиги
batches = {"B": [], "W": []}

# 2а. Источники с делением по подписи: проверяем новые конфиги при каждом запуске
split = {"B": [], "W": []}
for url, marker in SPLIT_SOURCES.items():
    marked, other = fetch_split(url, marker)
    print(f"split source: {len(marked)} with '{marker}' -> white, {len(other)} other -> black")
    split["W"] += marked
    split["B"] += other
special_keys = set()
for g in ("B", "W"):
    uniq = {}
    for l in split[g]:
        k = key_of(l)
        if k:
            uniq[k] = l
            special_keys.add(k)
    fresh = [l for k, l in uniq.items() if k not in pool[g]]
    random.shuffle(fresh)
    batches[g] += tcp_alive(fresh[:SPECIAL_MAX * 3], 10**6)[:SPECIAL_MAX]
print("special candidates to test:", {g: len(v) for g, v in batches.items()})

# 2б. Обычные источники: только если рабочих в пуле мало
need = [g for g in ("B", "W") if len(delays[g]) < POOL_TARGET[g]]
if need:
    all_urls = {i for p in ("sources_black.txt", "sources_white.txt")
                for i in read_items(p) if is_fetchable(i)}
    print(len(all_urls), "sources to fetch")
    fetched = fetch_all(all_urls)
    cands = {
        "B": [l for l in load("sources_black.txt", fetched) if not is_wl(l)],
        "W": [l for l in load("sources_white.txt", fetched) if is_wl(l)],
    }
    print("candidates:", {g: len(v) for g, v in cands.items()})
    for g in need:
        fresh = [l.split("#")[0] for l in cands[g]
                 if key_of(l) not in pool[g] and key_of(l) not in special_keys]
        alive = tcp_alive(fresh, 10**6)
        print(f"[{g}] tcp alive: {len(alive)} of {len(fresh)} new")
        random.shuffle(alive)
        batches[g] += alive[:XRAY_CANDIDATES]
else:
    print("pool is full enough, skipping generic source search")

# 2в. Реальная проверка всего набранного
for g in ("B", "W"):
    if not batches[g]:
        continue
    found = check_many(batches[g])
    for link, d in found.items():
        k = key_of(link)
        pool[g][k] = [0, link]
        delays[g][k] = d

# 3. Обрезаем пул: лучшие рабочие + немного «на проверке»
for g in pool:
    best = sorted(delays[g], key=delays[g].get)[:POOL_MAX]
    failing = [k for k in pool[g] if k not in delays[g]][:10]
    pool[g] = {k: pool[g][k] for k in best + failing}
save_pool(pool)

# 4. Собираем подписку из лучших рабочих
def best_links(g, n):
    keys = sorted(delays[g], key=delays[g].get)[:n]
    return [pool[g][k][1] for k in keys]

black = best_links("B", N_BLACK)
white = best_links("W", N_WHITE)
result = rename(black, TAG_BLACK) + rename(white, TAG_WHITE)

if not result:
    print("no working configs this run: keeping previous subscription files")
else:
    with open("sub.txt", "w", encoding="utf-8") as f:
        f.write(HEADER + "\n".join(result) + "\n")
    if black:
        tg_link = f"{black[0].split('#')[0]}#{quote(TG_NAME)}"
        with open("tg.txt", "w", encoding="utf-8") as f:
            f.write(TG_HEADER + tg_link + "\n")

print(len(black), "black,", len(white), "white in subscription;",
      "pool:", {g: len(v) for g, v in pool.items()})
