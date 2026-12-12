import re, time, base64, socket, random, requests
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FTimeout
from urllib.parse import urlparse, parse_qs, quote

N_BLACK, N_WHITE = 8, 10
FETCH_BUDGET = 100  # секунд на скачивание всех источников
CHECK_BUDGET = 40   # секунд на проверку конфигов каждой группы
MAX_CHECK = 1000    # сколько конфигов максимум проверять в каждой группе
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
    except Exception as e:
        print("fail", url[:80], type(e).__name__)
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


def top(links, n, budget=CHECK_BUDGET):
    """Проверяет не больше MAX_CHECK случайных конфигов и не дольше budget секунд."""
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
    return [l for _, l in ok[:n]]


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
