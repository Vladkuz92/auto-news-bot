"""
Автоновостной бот для Telegram-канала @CarlifeAvtonov.

Расписание (по Берлину) — 10 постов в день:
  📰 9:00, 15:00, 18:00, 21:00          — новость: сухой факт + живое обсуждение
  🇺🇦 12:00                              — рубрика для украинцев: авторынок Украины и ЕС
                                           (растаможка, цены, законы, ПДР, штрафы, правила ЕС)
  😁 10:30, 13:30, 16:30, 19:30, 21:30   — короткий живой пост с иронией

Как работает:
  1. Собирает свежие новости (последние 24 часа) из RSS мировых автосайтов.
  2. Gemini выбирает ОДНУ самую обсуждаемую историю, которой ещё не было в канале.
  3. Бот открывает саму статью и даёт Gemini её полный текст — так меньше неточностей.
  4. Gemini пишет пост на украинском; бот публикует его с картинкой из статьи
     и запоминает в posted.json, чтобы не повторяться.
"""

import base64
import datetime as dt
import html
import json
import os
import re
import sys
import time
from io import BytesIO
from urllib.parse import quote_plus, urljoin
from zoneinfo import ZoneInfo

import feedparser
import requests
from PIL import Image

# ----------------------------- НАСТРОЙКИ -----------------------------

TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Europe/Berlin"))


def _times(name, default):
    return [t.strip() for t in os.getenv(name, default).split(",") if t.strip()]


# Время постов (по Берлину), формат ЧЧ:ММ через запятую.
NEWS_TIMES = _times("NEWS_TIMES", "9:00,18:00,21:00")
# С 22.12.2026: в 15:00 вместо новости — серия «🚗 ТЕСТ-ДРАЙВ» из 5 сообщений с фото
REVIEW_TIMES = _times("REVIEW_TIMES", "15:00")
# Рубрика для украинцев: авторынок Украины и ЕС
UKRAINE_TIMES = _times("UKRAINE_TIMES", "12:00")
LIVELY_TIMES = _times("LIVELY_TIMES", "10:30,13:30,16:30,19:30,21:30")
STYLES = ("news", "ukraine", "lively", "review")
MANUAL_STYLE = os.getenv("POST_STYLE", "news")  # для ручного запуска: news, ukraine, lively или review
SLOT_WINDOW_MIN = 90  # GitHub часто опаздывает — пост выходит, если опоздание до 1,5 часа (берётся самый поздний слот)
LANGUAGE = os.getenv("POST_LANGUAGE", "українською мовою")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHANNEL = os.getenv("TELEGRAM_CHANNEL", "")  # @CarlifeAvtonov
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "")  # можно задать вручную; иначе бот выберет сам
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
PREFERRED_MODELS = [m.strip() for m in os.getenv("PREFERRED_MODELS", "gemini-3.8-flash,gemini-3.6-flash,gemini-3-flash-preview").split(",") if m.strip()]
GEMINI_TIME_BUDGET = 6 * 60  # не дольше 6 минут на один запрос к ИИ
GEMINI_ROUNDS = 2            # кругов по моделям при перегрузке (было 4) — неудачные попытки тоже съедают дневной лимит
GEMINI_PAUSE = 13            # секунд между попытками: бесплатно 5 запросов в минуту на модель

FORCE = os.getenv("FORCE", "false").lower() == "true"     # запуск вручную — постить сразу
DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"  # не отправлять, только показать

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "posted.json")
MAX_AGE_HOURS = 24
MAX_ITEMS_FOR_AI = 80
ARTICLE_CHARS = 6000  # сколько текста статьи отдаём ИИ


def _gnews(query, lang="uk", days=3):
    """Лента Google News по запросу за последние N дней."""
    region = {"uk": "hl=uk&gl=UA&ceid=UA:uk", "en": "hl=en&gl=DE&ceid=DE:en",
              "gb": "hl=en-GB&gl=GB&ceid=GB:en", "us": "hl=en-US&gl=US&ceid=US:en",
              "de": "hl=de&gl=DE&ceid=DE:de"}[lang]
    return f"https://news.google.com/rss/search?q={quote_plus(query + f' when:{days}d')}&{region}"


# Мировые автоновости
FEEDS = {
    "Motor1": "https://www.motor1.com/rss/news/all/",
    "Carscoops": "https://www.carscoops.com/feed/",
    "Autocar": "https://www.autocar.co.uk/rss",
    "Car and Driver": "https://www.caranddriver.com/rss/all.xml/",
    "Electrek": "https://electrek.co/feed/",
    "InsideEVs": "https://insideevs.com/rss/news/all/",
    "autoevolution": "https://www.autoevolution.com/rss/backend.xml",
    "The Drive": "https://www.thedrive.com/feed",
    "Motor Authority": "https://www.motorauthority.com/rss",
    "Jalopnik": "https://jalopnik.com/rss",
    "CarNewsChina": "https://carnewschina.com/feed/",
    # с 22.12.2026: рынок подержанных авто (решение пользователя: «не только про новые автомобили»)
    "Google News: used car market": _gnews("\"used car\" prices OR \"used car market\" OR \"used EV\" prices", "en", 2),
    "Google News: вживані авто": _gnews("ринок вживаних авто OR вживані авто ціни OR пригон авто з Європи", "uk", 2),
}

# Источники для рубрики 🇺🇦. True — брать только новости с авто-словами (общие ленты).
UKRAINE_FEEDS = {
    "Google News: розмитнення і ціни": (_gnews(
        "розмитнення авто OR акциз авто OR ціни на авто Україна OR авторинок України "
        "OR ввезення авто OR вживані авто з Європи"), False),
    "Google News: ПДР і штрафи": (_gnews(
        "ПДР OR штраф водіям OR водії OR автоцивілка OR техогляд OR водійське посвідчення "
        "OR сервісний центр МВС OR патрульна поліція водії"), False),
    "Google News: електромобілі Україна": (_gnews(
        "електромобілі Україна OR розмитнення електромобілів OR зарядні станції Україна"), False),
    "Google News: EU car rules": (_gnews(
        "EU car ban 2035 OR EU tariffs Chinese electric cars OR Euro 7 OR EU CO2 cars "
        "OR European car market", "en"), False),
}
UKRAINE_MAX_AGE_HOURS = 72
AUTO_WORDS = re.compile(r"авто|машин|воді|пдр|розмитн|акциз|електромоб|дизел|бензин|пальн|"
                        r"car\b|cars\b|vehicle|automotive", re.I)
UKRAINE_WORDS = re.compile(r"україн|украин|ukrain|\beu\b|europe|європ|єс\b|brussels|euro 7|"
                           r"tariff|ban\b|2035|emission|co2|regulat|закон|розмитн|акциз|пдр|штраф", re.I)

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AutoNewsBot/1.0)"}
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9,uk;q=0.8",
}


# ----------------------------- СОСТОЯНИЕ -----------------------------

def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state.setdefault("posted", [])
    state.setdefault("slots", [])
    return state


def save_state(state):
    state["posted"] = state["posted"][-400:]
    state["slots"] = state["slots"][-60:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def current_slot(now=None):
    """Возвращает (метка слота, вид поста) или (None, None), если сейчас не время поста.
    Если подходят несколько слотов (например 21:00 и 21:30), берётся самый поздний."""
    now = now or dt.datetime.now(TIMEZONE)
    if FORCE:
        style = MANUAL_STYLE if MANUAL_STYLE in STYLES else "news"
        return now.strftime("%Y-%m-%d %H:%M manual"), style
    minutes_now = now.hour * 60 + now.minute
    best = None
    for times, style in ((NEWS_TIMES, "news"), (UKRAINE_TIMES, "ukraine"), (LIVELY_TIMES, "lively"),
                         (REVIEW_TIMES, "review")):
        for t in times:
            h, m = (int(x) for x in t.split(":"))
            start = h * 60 + m
            if start <= minutes_now < start + SLOT_WINDOW_MIN and (best is None or start > best[0]):
                best = (start, now.strftime("%Y-%m-%d ") + f"{h:02d}:{m:02d}", style)
    return (best[1], best[2]) if best else (None, None)


# ----------------------------- НОВОСТИ -----------------------------

def clean_text(raw, limit=300):
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)", re.I)


def image_from_entry(entry):
    """Ищет картинку новости прямо в RSS."""
    for key in ("media_content", "media_thumbnail"):
        for media in entry.get(key) or []:
            url = media.get("url", "")
            if url.startswith("http") and media.get("medium", "image") == "image":
                return url
    for enc in entry.get("enclosures") or []:
        if str(enc.get("type", "")).startswith("image") and enc.get("href", "").startswith("http"):
            return enc["href"]
    raw = " ".join([entry.get("summary") or ""] + [c.get("value", "") for c in entry.get("content") or []])
    found = IMG_RE.search(raw)
    return html.unescape(found.group(1)) if found and found.group(1).startswith("http") else ""


def decode_google_link(url):
    """Раскрывает ссылку Google News (news.google.com/rss/articles/…) в настоящий адрес статьи.
    Google прячет адрес: берём подпись со страницы новости и спрашиваем у Google сам адрес."""
    found = re.search(r"/articles/([^/?#]+)", url)
    if not found:
        return ""
    gid = found.group(1)
    for page_url in (f"https://news.google.com/articles/{gid}", f"https://news.google.com/rss/articles/{gid}"):
        try:
            page = requests.get(page_url, headers=BROWSER_HEADERS, timeout=20).text
            sig = re.search(r'data-n-a-sg="([^"]+)"', page)
            ts = re.search(r'data-n-a-ts="([^"]+)"', page)
            if not sig or not ts:
                continue
            inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
                     f'"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{gid}",{ts.group(1)},"{sig.group(1)}"]')
            r = requests.post("https://news.google.com/_/DotsSplashUi/data/batchexecute",
                              headers={**BROWSER_HEADERS,
                                       "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                              data={"f.req": json.dumps([[["Fbv4je", inner]]])}, timeout=20)
            r.raise_for_status()
            chunk = r.text.split("\n\n", 1)[1]
            data = json.loads(chunk)
            real = json.loads(data[0][2])[1]
            if isinstance(real, str) and real.startswith("http") and "news.google.com" not in real:
                return real
        except Exception as e:
            print(f"[!] Не удалось раскрыть ссылку Google News ({page_url[:40]}…): {e}")
    return ""


def resolve_google_link(url):
    """Google News даёт ссылку-переадресацию — пробуем узнать настоящий адрес статьи."""
    if "news.google.com" not in url:
        return url
    real = decode_google_link(url)
    if real:
        return real
    try:
        r = requests.get(url, headers=BROWSER_HEADERS, timeout=20, allow_redirects=True)
        if "news.google.com" not in r.url:
            return r.url
        for pattern in (r'data-n-au="(https?://[^"]+)"', r'<a[^>]+href="(https?://(?!news\.google|www\.google)[^"]+)"'):
            found = re.search(pattern, r.text)
            if found:
                return html.unescape(found.group(1))
    except Exception as e:
        print(f"[!] Не удалось раскрыть ссылку Google News: {e}")
    return url


def fetch_news(feeds=None, max_age_hours=MAX_AGE_HOURS):
    """feeds: {имя: url} или {имя: (url, только_авто_новости)}."""
    now = dt.datetime.now(dt.timezone.utc)
    items = []
    for source, cfg in (feeds or FEEDS).items():
        url, auto_only = cfg if isinstance(cfg, tuple) else (cfg, False)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as e:  # один сломанный сайт не должен ломать всё
            print(f"[!] {source}: не удалось загрузить ({e})")
            continue

        count = 0
        for entry in feed.entries[:40]:
            title = clean_text(entry.get("title"), 200)
            link = entry.get("link", "").strip()
            if not title or not link:
                continue
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            if stamp:
                published = dt.datetime(*stamp[:6], tzinfo=dt.timezone.utc)
                age_h = (now - published).total_seconds() / 3600
                if age_h > max_age_hours or age_h < -2:
                    continue
            else:
                age_h = None
            content = " ".join(c.get("value", "") for c in entry.get("content") or [])
            summary = clean_text(entry.get("summary") or entry.get("description"))
            if auto_only and not AUTO_WORDS.search(title + " " + summary):
                continue
            real_source = source
            if "news.google.com" in url:
                src_tag = entry.get("source") or {}
                real_source = src_tag.get("title") or source
                summary = title  # у Google News описание — это просто заголовок
                image = ""       # картинка в ленте Google — это значок Google, берём из самой статьи
            else:
                image = image_from_entry(entry)
            items.append({
                "source": real_source,
                "title": title,
                "link": link,
                "summary": summary,
                "rss_text": clean_text(content or entry.get("summary") or "", ARTICLE_CHARS),
                "image": image,
                "age_h": age_h,
            })
            count += 1
        print(f"[ok] {source}: {count} свежих новостей (всего в ленте {len(feed.entries)})")
    return items


def normalize_link(link):
    return link.split("?")[0].rstrip("/").lower()


# ---- защита от повторов по смыслу заголовка (как у пражского бота, 8.12.2026) ----
REPEAT_DAYS = 3          # сколько дней помнить опубликованные истории
REPEAT_SIMILARITY = 0.6  # доля общих слов, при которой заголовки считаются одной историей


def title_words(title):
    """Значимые слова заголовка: без хвоста « - Источник», без коротких слов, в нижнем регистре."""
    t = str(title or "")
    parts = re.split(r"\s+[-–—|]\s+", t)
    if len(parts) > 1 and len(parts[-1]) <= 40:  # хвост с названием сайта (« - Cointelegraph»)
        t = " ".join(parts[:-1])
    return {w[:6] for w in re.findall(r"[^\W\d_]{4,}", t.lower())}


def same_story(a, b):
    wa, wb = title_words(a), title_words(b)
    if len(wa) < 3 or len(wb) < 3:
        return False
    common = len(wa & wb)
    return common >= 4 and common / min(len(wa), len(wb)) >= REPEAT_SIMILARITY


def recent_posted(state, days=REPEAT_DAYS):
    border = (dt.datetime.now(TIMEZONE) - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    return [p for p in state["posted"] if p.get("date", "") >= border]


def already_posted(item_title, link, state):
    """True, если эта статья (по ссылке — за всё время) или эта же история (за REPEAT_DAYS дней) уже выходили."""
    key = normalize_link(link)
    if any(normalize_link(p["link"]) == key for p in state["posted"]):
        return True
    return any(same_story(item_title, p.get("source_title")) or same_story(item_title, p.get("headline"))
               for p in recent_posted(state))


IMG_ATTR_RE = re.compile(r'(?:src|data-src|data-lazy-src|data-original)=["\']([^"\']+)["\']', re.I)
SRCSET_RE = re.compile(r'(?:srcset|data-srcset)=["\']([^"\']+)["\']', re.I)
BAD_IMG_WORDS = re.compile(r"logo|icon|avatar|sprite|favicon|placeholder|blank|pixel|banner|badge|author|"
                           r"emoji|gravatar|doubleclick|/ads?/|advert|tracking|spacer|\.svg|\.gif|"
                           # с 15.12.2026: заглушки сайта (общая обложка для соцсетей) и вставки с чужих сайтов (фото автора)
                           r"meta-image|default|fallback|share-image|og-image-default|/embed/", re.I)


def _best_from_srcset(srcset):
    """Из srcset берём самый большой вариант картинки."""
    # с 22.12.2026: адреса могут содержать запятые (Car and Driver: ?crop=0.7xw:0.3xh;0,0.1xh) —
    # поэтому ищем пары «адрес ширинаw», а не делим по запятой
    pairs = re.findall(r"(\S+)\s+(\d+)w", srcset)
    if pairs:
        return max(pairs, key=lambda p: int(p[1]))[0].lstrip(",")
    first = srcset.strip().split()
    return first[0].rstrip(",") if first else ""


def photo_key(u):
    """Ключ «одно и то же фото»: без параметров, расширения и размеров в адресе
    (у Motor1 одно фото лежит как …/s1/….jpg, …/s3/….webp и т.д.)."""
    key = re.sub(r"\?.*$", "", u).lower()
    key = re.sub(r"\.(jpe?g|png|webp|avif)$", "", key)
    key = re.sub(r"/s\d/", "/s/", key)
    key = re.sub(r"[-_]\d{2,4}x\d{2,4}(?=[-_.]|$)", "", key)
    return key


def article_image_urls(page, url):
    """Все кандидаты в картинки статьи: og:image, JSON-LD, фото внутри текста статьи и её галереи."""
    found = []
    for prop in ("og:image", "twitter:image"):
        for pattern in (rf'<meta[^>]+(?:property|name)=["\']{prop}(?::url)?["\'][^>]+content=["\']([^"\']+)',
                        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{prop}(?::url)?["\']'):
            found += re.findall(pattern, page, re.I)
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page):
        found += re.findall(r'"(?:url|contentUrl)"\s*:\s*"(https?://[^"]+\.(?:jpe?g|png|webp)[^"]*)"', block, re.I)
    body = re.sub(r"(?is)<(script|style|noscript|nav|header|footer|aside|form)[^>]*>.*?</\1>", " ", page)
    article = re.search(r"(?is)<article[^>]*>(.*?)</article>", body)
    for tag in re.findall(r"(?is)<img\b[^>]*>|<source\b[^>]*>", article.group(1) if article else body):
        w = re.search(r'width=["\']?(\d+)', tag)
        if w and int(w.group(1)) < 400:
            continue
        srcset = SRCSET_RE.search(tag)
        if srcset:
            found.append(_best_from_srcset(srcset.group(1)))
        else:
            found += IMG_ATTR_RE.findall(tag)[:1]
    out, seen = [], set()
    for u in found:
        u = urljoin(url, html.unescape(u.strip()))
        key = photo_key(u)
        if not u.startswith("http") or BAD_IMG_WORDS.search(u) or u.startswith("data:") or key in seen:
            continue
        seen.add(key)
        out.append(u)
    return out


def load_article(url):
    """Открывает статью: возвращает (полный текст, список адресов картинок)."""
    try:
        r = requests.get(url, headers=BROWSER_HEADERS, timeout=20)
        r.raise_for_status()
        page = r.text[:1500000]
    except Exception as e:
        print(f"[!] Не удалось открыть статью: {e}")
        return "", []

    images = article_image_urls(page, r.url)

    body = re.sub(r"(?is)<(script|style|noscript|nav|header|footer|aside|form)[^>]*>.*?</\1>", " ", page)
    article = re.search(r"(?is)<article[^>]*>(.*?)</article>", body)
    if article:
        body = article.group(1)
    paragraphs = [clean_text(p, 2000) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", body)]
    paragraphs = [p for p in paragraphs if len(p) > 40]
    text = "\n".join(paragraphs)[:ARTICLE_CHARS]
    return text, images


# ----------------------------- КАРТИНКИ (3 фото к посту, с 14.12.2026) -----------------------------

PHOTOS_PER_POST = 3
MIN_PHOTO_WIDTH = 500    # меньше — это значки, логотипы, превью
MIN_PHOTO_HEIGHT = 280
MAX_PHOTO_CANDIDATES = 12
MIN_LANDSCAPE = 1.2      # с 15.12.2026: только горизонтальные фото (портреты авторов — квадратные/вертикальные)
PHOTO_MEMORY = 150       # сколько отпечатков фото прошлых постов помнить (общие картинки сайта не повторяем)


def _tiny_hash(img):
    """Отпечаток картинки 8×8 — чтобы не взять одно и то же фото в двух размерах."""
    small = img.convert("L").resize((8, 8))
    px = list(small.getdata())
    avg = sum(px) / len(px)
    return sum(1 << i for i, v in enumerate(px) if v > avg)


def _same_photo(fp, hashes):
    return any(bin(fp ^ int(other)).count("1") <= 6 for other in hashes)


CAR_BRANDS = ["abarth", "acura", "alfa romeo", "alpine", "aston martin", "audi", "bentley", "bmw", "bugatti", "buick",
              "byd", "cadillac", "chery", "chevrolet", "chrysler", "citroen", "cupra", "dacia", "dodge", "ferrari", "fiat",
              "ford", "geely", "gmc", "honda", "hyundai", "infiniti", "jaguar", "jeep", "kia", "koenigsegg", "lada",
              "lamborghini", "lancia", "land rover", "range rover", "lexus", "lincoln", "lotus", "lucid", "maserati",
              "mazda", "mclaren", "mercedes", "mitsubishi", "nissan", "opel", "pagani", "peugeot", "polestar", "porsche",
              "renault", "rivian", "rolls royce", "skoda", "subaru", "suzuki", "tesla", "toyota", "vauxhall",
              "volkswagen", "volvo", "xiaomi", "xpeng", "zeekr", "nio", "li auto", "gwm", "haval", "omoda", "jaecoo"]
BRAND_SYNONYMS = {"vw": "volkswagen", "benz": "mercedes", "amg": "mercedes", "chevy": "chevrolet", "maybach": "mercedes",
                  "range rover": "land rover", "škoda": "skoda", "citroën": "citroen"}


def brands_in(text):
    """Марки в тексте (заголовок статьи или имя файла фото)."""
    t = " " + re.sub(r"[^a-z0-9šë]+", " ", str(text or "").lower()) + " "
    found = {b for b in CAR_BRANDS if f" {b} " in t}
    found |= {v for k, v in BRAND_SYNONYMS.items() if f" {k} " in t}
    return {BRAND_SYNONYMS.get(b, b) for b in found}


def drop_other_brand_photos(urls, title):
    """С 30.12.2026: фото, в имени файла которого марка, которой нет в заголовке статьи, — из блока «похожие статьи»
    (пример: Motor1, ретромод Mercedes G63 от Carlex — под статьёй Ford Ranger и Ferrari Purosangue от Carlex).
    В заголовке нет марок — ничего не отсеиваем."""
    want = brands_in(title)
    if not want:
        return urls
    kept = []
    for u in urls:
        name = re.sub(r"\?.*$", "", u).rsplit("/", 1)[-1]
        have = brands_in(name)
        if have and not (have & want):
            print(f"[..] Картинка пропущена — другая марка ({', '.join(sorted(have))}): {u[:90]}")
            continue
        kept.append(u)
    return kept


def download_photos(urls, used_hashes=(), limit=PHOTOS_PER_POST, max_candidates=MAX_PHOTO_CANDIDATES):
    """Скачивает картинки, отсеивает мелкие, не горизонтальные, одинаковые и уже бывшие в прошлых постах,
    перекодирует в JPEG. Возвращает список (адрес, байты JPEG, отпечаток).
    Лучше меньше фото, чем чужие: если подходящее одно — в посте будет одно."""
    photos, hashes = [], []
    keys, uniq = set(), []  # с 30.12.2026: одно фото по разным адресам (лента + страница статьи) — один кандидат
    for u in urls:
        if photo_key(u) not in keys:
            keys.add(photo_key(u))
            uniq.append(u)
    for url in uniq[:max_candidates]:
        if len(photos) >= limit:
            break
        try:
            r = requests.get(url, headers=BROWSER_HEADERS, timeout=20)
            r.raise_for_status()
            if len(r.content) > 15_000_000:
                continue
            img = Image.open(BytesIO(r.content))
            img.load()
        except Exception as e:
            print(f"[..] Картинка пропущена ({url[:80]}): {e}")
            continue
        w, h = img.size
        if w < MIN_PHOTO_WIDTH or h < MIN_PHOTO_HEIGHT or w > 4 * h or w < MIN_LANDSCAPE * h:
            print(f"[..] Картинка пропущена — размер {w}×{h} (нужна горизонтальная): {url[:80]}")
            continue
        fp = _tiny_hash(img)
        if _same_photo(fp, hashes):
            print(f"[..] Картинка пропущена — повтор: {url[:80]}")
            continue
        if _same_photo(fp, used_hashes):
            print(f"[..] Картинка пропущена — уже была в прошлых постах (общая картинка сайта): {url[:80]}")
            continue
        if max(w, h) > 2560:
            img.thumbnail((2560, 2560))
        out = BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=88)
        hashes.append(fp)
        photos.append((url, out.getvalue(), fp))
        print(f"[ok] Фото {len(photos)}: {w}×{h} {url[:100]}")
    return photos


# ----------------------------- GEMINI -----------------------------

def list_gemini_models():
    """Спрашивает у Google, какие модели доступны прямо сейчас, и сортирует их: лучшие — первыми."""
    if GEMINI_MODEL:
        return [GEMINI_MODEL]
    names = []
    try:
        r = requests.get(f"{GEMINI_API}/models", params={"key": GEMINI_KEY, "pageSize": 200}, timeout=30)
        r.raise_for_status()
        for m in r.json().get("models", []):
            name = m.get("name", "").replace("models/", "")
            if "generateContent" not in m.get("supportedGenerationMethods", []):
                continue
            if "flash" not in name or any(bad in name for bad in (
                    "image", "tts", "audio", "live", "embed", "thinking", "learnlm", "robotics", "computer")):
                continue
            names.append(name)
    except Exception as e:
        print(f"[!] Не удалось получить список моделей Gemini: {e}")

    def rank(name):
        version = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
        v = float(version.group(1)) if version else (50.0 if "latest" in name else 0.0)
        unstable = any(w in name for w in ("preview", "exp"))
        return (unstable, "lite" in name, re.search(r"-\d{3}$", name) is not None, -v)

    names = sorted(set(names), key=rank)
    # С 14.12.2026: берём только модели с бесплатным лимитом (у 3.7/3.5 его нет, flash-latest = та же 3.8)
    print(f"[..] Flash-модели у Google: {', '.join(names)}")
    usable = [m for m in PREFERRED_MODELS if m in names]
    if usable:
        print(f"[ok] Модели Gemini по порядку: {', '.join(usable)}")
        return usable
    # Модели, которые у нас стабильно отвечают, — в начало очереди
    for preferred in reversed(PREFERRED_MODELS):
        if preferred in names:
            names.remove(preferred)
            names.insert(0, preferred)
    names = names[:5]
    if not names:  # если список получить не вышло — пробуем известные имена
        names = ["gemini-flash-latest", "gemini-flash-lite-latest"]
    print(f"[ok] Модели Gemini по порядку: {', '.join(names)}")
    return names


_MODELS_CACHE = []


def ask_gemini(prompt, required_field, images=None, labels=None):
    """Пробует модели по очереди; при перегрузке Google ждёт и повторяет. Возвращает JSON-ответ.
    images — список JPEG (байты): Gemini видит их как «Фото 0», «Фото 1»… (для серии «Тест-драйв»)."""
    if not _MODELS_CACHE:
        _MODELS_CACHE.extend(list_gemini_models())
    models = _MODELS_CACHE
    parts = [{"text": prompt}]
    for i, jpeg in enumerate(images or []):
        label = f" (файл: {labels[i]})" if labels and i < len(labels) and labels[i] else ""
        parts.append({"text": f"Фото {i}{label}:"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}})
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"},
    }
    deadline = time.time() + GEMINI_TIME_BUDGET
    last_error = None
    for round_no in range(1, GEMINI_ROUNDS + 1):
        for model in list(models):
            if time.time() > deadline:
                raise RuntimeError(f"Gemini не ответил вовремя: {last_error}")
            try:
                r = requests.post(f"{GEMINI_API}/models/{model}:generateContent",
                                  params={"key": GEMINI_KEY}, json=body, timeout=120)
                if r.status_code == 404:
                    models.remove(model)
                    raise LookupError(f"модель {model} недоступна")
                if r.status_code == 429:
                    # С 14.12.2026: лимит этой модели исчерпан — до конца запуска к ней не обращаемся,
                    # чтобы не тратить попытки и время впустую.
                    models.remove(model)
                    raise LookupError(f"у модели {model} исчерпан лимит запросов — больше её не трогаем")
                r.raise_for_status()
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
                result = json.loads(text)
                if not result.get(required_field) and result.get(required_field) != 0:
                    raise ValueError(f"в ответе нет поля «{required_field}»")
                print(f"[ok] Gemini ({model}) ответил")
                # удачную модель ставим первой для следующих запросов
                models.remove(model)
                models.insert(0, model)
                return result
            except Exception as e:
                last_error = e
                print(f"[!] Gemini {model}, круг {round_no}: {e}")
                time.sleep(GEMINI_PAUSE)
        if not models or round_no == GEMINI_ROUNDS:
            break
        pause = 60
        print(f"[..] Google перегружен — ждём {pause} сек и пробуем снова")
        time.sleep(pause)
    raise RuntimeError(f"Gemini не ответил: {last_error}")


def news_list(items):
    lines = []
    for i, it in enumerate(items):
        age = f"{it['age_h']:.0f} год. тому" if it["age_h"] is not None else "нещодавно"
        lines.append(f"[{i}] ({it['source']}, {age}) {it['title']} — {it['summary'][:200]}")
    return "\n".join(lines)


def pick_prompt(items, recent_titles, style):
    recent = "\n".join(f"- {t}" for t in recent_titles) or "- (поки нічого)"
    if style == "ukraine":
        return f"""Ти — редактор українського Telegram-каналу про автомобілі.
Обери ОДНУ свіжу новину, найважливішу саме для УКРАЇНЦІВ-АВТОМОБІЛІСТІВ (в Україні та в ЄС), на одну з тем:
- розмитнення, акциз, ввезення авто з-за кордону, ціни на нові та вживані авто в Україні;
- авторинок України: продажі, популярні моделі, електромобілі, пальне;
- ПДР, штрафи, техогляд, автоцивілка, водійські посвідчення, реєстрація авто;
- правила ЄС для автомобілів: заборона ДВЗ з 2035 року, Euro 7, норми CO2, мита на китайські електромобілі,
  ціни та ринок авто в Європі;
- що змінюється для українців, які живуть в ЄС і мають авто (реєстрація, страховка, в'їзд).
Новина має бути саме про ці теми. Уникай реклами.
Якщо жодна новина не підходить — поверни {{"index": -1, "related": []}}.

ДУЖЕ ВАЖЛИВО: не обирай історію, яка вже була в каналі — навіть якщо про неї пише інше джерело
або заголовок звучить інакше (та сама подія, той самий закон, те саме рішення = та сама історія).
Виняток — НОВИЙ ЕТАП історії (закон ухвалили/підписали, нові конкретні цифри чи дати) — тоді це нова новина.
Вже опубліковано за останні дні (наші заголовки й заголовки статей):
{recent}

Новини:
{news_list(items)}

Поверни ТІЛЬКИ JSON:
{{"index": <номер новини або -1>, "related": [<номери інших новин про ту саму історію>]}}"""
    if style == "lively":
        what = ("історію з емоцією, яку зараз обговорюють: дивний дизайн, курйоз, скандал, масове відкликання авто, "
                "рекорд, гучна заява керівника автоконцерну, несподівана ціна")
    else:
        what = ("історію, яку зараз найбільше обговорюють: її пишуть кілька різних джерел, вона важлива "
                "або дуже цікава автомобілістам (прем'єри нових моделей, ринок вживаних авто (ціни, попит, пригон), "
                "електромобілі, рішення великих "
                "автоконцернів, ціни, відкликання авто, нові технології, тренди авторинку)")
    return f"""Ти — редактор популярного Telegram-каналу про автомобілі.
Нижче — свіжі новини з різних автомобільних сайтів за останню добу.
Обери ОДНУ {what}. Уникай рекламних, дрібних і суто технічних новин, а також оглядів-порівнянь «що купити».

ДУЖЕ ВАЖЛИВО: не обирай історію, яка вже була в каналі — навіть якщо про неї пише інше джерело
або заголовок звучить інакше (та сама подія, той самий закон, те саме рішення = та сама історія).
Виняток — НОВИЙ ЕТАП історії (закон ухвалили/підписали, нові конкретні цифри чи дати) — тоді це нова новина.
Вже опубліковано за останні дні (наші заголовки й заголовки статей):
{recent}

Новини:
{news_list(items)}

Поверни ТІЛЬКИ JSON:
{{"index": <номер головної новини>, "related": [<номери інших новин про ту саму історію>]}}"""


TAGS_RULE = """ТЕГИ (англійською, щоб розуміли автолюбителі з усього світу):
- "hashtags": 2-4 тематичні хештеги англійською в стилі CamelCase без пробілів:
  марка авто, якщо вона є в новині, і тема (наприклад "#Toyota", "#BMW", "#Tesla", "#EV",
  "#NewCar", "#Recall", "#Hybrid", "#CarPrices", "#AutoIndustry")."""

# С 13.12.2026 (решение пользователя): стиль «спокойный редактор», как у пражского бота.
STYLE_RULES = """ПРАВИЛА СТИЛЮ (обов'язково):
1. Пиши як спокійний живий редактор каналу про автомобілі: по суті, з фокусом на практичну користь для читачів.
2. ЗАБОРОНЕНО: жарти, іронія, мораль у кінці, заклики «стежте за оновленнями», знаки оклику, запитання до читачів.
   Закінчуй текст останнім корисним фактом.
3. Заголовок — БЕЗ емодзі, просто зміст новини.
4. У тексті — максимум ОДНЕ емодзі і лише там, де воно справді доречне (можна й без жодного).
5. Не використовуй довге тире «—», пиши дефіс «-» або коми.
6. Назви компаній, бірж, монет, марок і моделей, законів і абревіатури копіюй ТОЧНО як у статті.
7. Якщо є умови, строки, перелік змін - оформи коротким списком, кожен пункт з нового рядка через «- ».
8. НЕ давай обіцянок від імені каналу («розповімо», «повідомимо», «стежимо»).
9. Не копіюй чужі тексти — пиши своїми словами.
10. Номери телефонів, адреси, дати, суми, ціни, e-mail переписуй зі статті ТОЧНО, нічого не пропускай.
    Якщо пишеш «телефонуйте», «пишіть», «звертайтесь» - поруч обов'язково має бути сам номер / адреса.
    Якщо в статті цього немає - напиши «подробиці - у джерелі», а не «за спеціальним номером»."""


VIDEO_RULE = """
Окремо "video_query" — короткий пошуковий запит АНГЛІЙСЬКОЮ (3-6 слів) для пошуку на YouTube відео саме про цю подію
(марка, модель, що сталося: напр. "Toyota RAV4 2027 reveal", "Tesla Cybercab production"). Якщо подія не має
сенсу у відео (податки, статистика продажів, закони, ціни) - поверни "".
"""


NEWS_TASK = """Напиши пост {lang} з двох частин:
1) "news" — сама новина СУХОЮ, ОФІЦІЙНОЮ мовою, як в інформаційному агентстві:
   2-3 речення, лише факти — що сталося, хто, коли, які цифри (ціна, потужність, запас ходу тощо). Без емоцій і оцінок.
2) "discussion" — спокійне пояснення простою мовою:
   2 короткі абзаци (розділи їх порожнім рядком), 3-4 речення разом — що ця новина
   означає для звичайних водіїв і покупців авто, на що звернути увагу.
   Не давай прямих порад «купуй/продавай» і не рекламуй конкретні магазини.
3) "summary" — 1-2 короткі речення (до 200 символів): суть новини для тих, хто не розгортає повний текст
   (з 27.12.2026 повна новина в каналі згорнута, видно лише заголовок і "summary"). Не повторюй дослівно перше речення "news".
ДОВЖИНА: "news" і "discussion" разом - НЕ БІЛЬШЕ 650 символів (пост іде підписом до фото, ліміт Telegram).
""" + VIDEO_RULE + STYLE_RULES + """
Поверни ТІЛЬКИ JSON такого вигляду:
{{
  "headline": "<короткий заголовок без емодзі, до 90 символів>",
  "summary": "<1-2 речення суті, до 200 символів>",
  "news": "<суха новина>",
  "discussion": "<обговорення>",
  "video_query": "<запит для YouTube англійською або порожньо>",
  "hashtags": ["#Toyota", "..."]
}}
""" + TAGS_RULE

LIVELY_TASK = """Напиши КОРОТКИЙ пост {lang} — як редактор популярного автоканалу,
що спокійно розповідає підписникам яскраву новину.
Формат:
- заголовок — просто зміст події, без емодзі;
- далі 3-4 коротких абзаци по 1-2 речення, розділених порожнім рядком:
  суть простими словами, важливі деталі, що це означає для читачів;
- ДОВЖИНА "body" - НЕ БІЛЬШЕ 600 символів (пост іде підписом до фото, ліміт Telegram);
- окремо "summary" — 1-2 короткі речення (до 200 символів) суті: з 27.12.2026 текст "body" в каналі згорнутий,
  видно лише заголовок і "summary". Не повторюй дослівно перший абзац "body".
Без хештегів у самому тексті, без посилань, без реклами.
Не копіюй чужі пости — пиши своїми словами.
""" + VIDEO_RULE + STYLE_RULES + """
Поверни ТІЛЬКИ JSON такого вигляду:
{{
  "headline": "<заголовок без емодзі, до 80 символів>",
  "summary": "<1-2 речення суті, до 200 символів>",
  "body": "<короткі абзаци, розділені порожнім рядком>",
  "video_query": "<запит для YouTube англійською або порожньо>",
  "hashtags": ["#Tesla", "..."]
}}
""" + TAGS_RULE

UKRAINE_EXTRA = """
ОСОБЛИВІСТЬ: це рубрика для українців. В обговоренні простими словами поясни,
що ця новина означає САМЕ для українських водіїв (в Україні або тих, хто живе в ЄС):
чи змінюються ціни, розмитнення, штрафи, документи, страховка; що варто перевірити чи зробити.
Не давай юридичних порад як остаточних — радь уточнювати деталі в офіційних джерелах.
У "hashtags" додай доречні теги, наприклад "#Ukraine", "#EU", "#CarImport", "#TrafficRules", "#CarPrices"."""


def write_prompt(main_item, related, article_text, style):
    others = "\n".join(f"- ({it['source']}) {it['title']} — {it['summary'][:200]}" for it in related[:4])
    task = (LIVELY_TASK if style == "lively" else NEWS_TASK).format(lang=LANGUAGE)
    if style == "ukraine":
        task += UKRAINE_EXTRA
    return f"""Ти — автор популярного українського Telegram-каналу про автомобілі.

Головна новина ({main_item['source']}): {main_item['title']}
Короткий опис: {main_item['summary']}

Текст статті:
{article_text or '(текст статті недоступний — спирайся на заголовок і опис)'}

Інші джерела про цю ж історію:
{others or '- (немає)'}

ВАЖЛИВО: використовуй лише факти з цих матеріалів. Нічого не вигадуй —
ні цифр, ні цитат, ні подробиць, яких тут немає. Назви марок і моделей пиши латиницею, як в оригіналі.

НЕ ВТРАЧАЙ ГОЛОВНИЙ КОНТЕКСТ: заголовок і текст поста мають передавати головне з заголовка статті —
привід, причину, місце й подію (наприклад, якщо стаття «пожертвує 100 млн після ударів по Запоріжжю» —
у пості обов'язково має бути «після ударів по Запоріжжю»). Не обрізай новину до однієї деталі.

{task}"""


# ----------------------------- TELEGRAM -----------------------------

CHANNEL_TAG = os.getenv("CHANNEL_HASHTAG", "#CarNews")


def tag_line(hashtags):
    """Строка тегов в конце поста: #Toyota #EV #CarNews (только латиница)."""
    channel = re.sub(r"[^A-Za-z0-9_]", "", CHANNEL_TAG)
    seen, out = {channel.lower()}, []
    for h in list(hashtags or [])[:4]:
        h = re.sub(r"[^A-Za-z0-9_]", "", str(h))
        if len(h) > 1 and not h.isdigit() and h.lower() not in seen:
            seen.add(h.lower())
            out.append(f"#{h}")
    out.append(f"#{channel}")
    return " ".join(out)


CAPTION_LIMIT = 1024  # лимит Telegram для подписи к фото и альбому


def tg_len(text_html):
    """Сколько символов Telegram насчитает в подписи (без HTML-тегов, эмодзи = 2)."""
    plain = html.unescape(re.sub(r"<[^>]+>", "", text_html))
    return len(plain.encode("utf-16-le")) // 2


COLLAPSE_FULL_TEXT = True  # с 27.12.2026 (решение пользователя): видно заголовок и суть, полный текст — свёрнутая цитата


def _summary(choice, style):
    """1-2 предложения сути. Нет от ИИ — первое предложение текста."""
    s = str(choice.get("summary") or "").strip()
    if s:
        return s
    src = str(choice.get("body" if style == "lively" else "news") or "").strip()
    m = re.match(r"(.+?[.!?])(\s|$)", src, re.S)
    return (m.group(1) if m else src[:200]).strip()


def _build_post(choice, item, style):
    esc = lambda s: html.escape(str(s or "").strip().replace("—", "-").replace("–", "-"))
    tags = tag_line(choice.get("hashtags"))
    headline = f"<b>{esc(EMOJI_RE.sub('', str(choice.get('headline') or '')))}</b>"
    v = choice.get("_video")  # с 30.12.2026: ссылка на ролик по теме новости
    video = (f'🎬 <a href="https://youtu.be/{html.escape(v["id"], quote=True)}">Відео: {esc(v["title"][:90])}</a>\n\n'
             if v else "")
    if style == "lively":
        full = esc(choice.get("body"))
        if COLLAPSE_FULL_TEXT and full:
            return (f"{headline}\n\n{esc(_summary(choice, style))}\n\n"
                    f"<blockquote expandable>{full}</blockquote>\n\n{video}{esc(tags)}")
        return f"{headline}\n\n{full}\n\n{video}{esc(tags)}"
    body_parts = [esc(choice.get("news")),
                  esc(choice.get('discussion')) if str(choice.get("discussion") or "").strip() else ""]
    full = "\n\n".join(p for p in body_parts if p)
    if COLLAPSE_FULL_TEXT and full:
        middle = [esc(_summary(choice, style)), f"<blockquote expandable>{full}</blockquote>"]
    else:
        middle = [full]
    parts = [
        headline,
        *middle,
        video.strip(),
        f'🔗 <a href="{html.escape(item["link"], quote=True)}">Джерело: {esc(item["source"])}</a>',
        esc(tags),
    ]
    return "\n\n".join(p for p in parts if p)


def _drop_last_sentence(text):
    """Убирает последнее предложение (или последний пустой абзац)."""
    text = str(text or "").rstrip()
    cut = max(text.rfind(". ", 0, len(text) - 1), text.rfind(".\n", 0, len(text) - 1),
              text.rfind("\n\n"))
    return text[:cut + 1].rstrip() if cut > 0 else ""


def format_post(choice, item, style="news"):
    """Собирает пост; если длиннее 1024 символов — подрезает целыми предложениями
    (сначала пояснение/текст, потом сухую новость). Заголовок, ссылка и теги остаются."""
    choice = dict(choice)
    text = _build_post(choice, item, style)
    order = ["body"] if style == "lively" else ["discussion", "news"]
    for field in order:
        while tg_len(text) > CAPTION_LIMIT and str(choice.get(field) or "").strip():
            choice[field] = _drop_last_sentence(choice[field])
            text = _build_post(choice, item, style)
    if tg_len(text) > CAPTION_LIMIT and choice.get("_video"):  # не влезает — без ролика
        choice.pop("_video")
        text = _build_post(choice, item, style)
    if tg_len(text) > CAPTION_LIMIT:  # крайний случай: укоротить заголовок
        choice["headline"] = str(choice.get("headline") or "")[:60]
        text = _build_post(choice, item, style)
    return text


def _tg(method, **kwargs):
    return requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}", timeout=90, **kwargs).json()


def send_to_telegram(text, photos):
    """2-3 фото — альбом с подписью; 1 фото — фото с подписью; без фото — просто текст.
    Если Telegram отказал — пробуем проще: одно фото, потом только текст."""
    attempts = []
    if len(photos) >= 2:
        attempts.append(photos)
    if photos:
        attempts.append(photos[:1])
    attempts.append([])
    data = {}
    for group in attempts:
        if len(group) >= 2:
            media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(group))]
            media[0].update(caption=text, parse_mode="HTML")
            data = _tg("sendMediaGroup", data={"chat_id": TELEGRAM_CHANNEL, "media": json.dumps(media)},
                       files={f"p{i}": (f"p{i}.jpg", b, "image/jpeg") for i, (_, b, _h) in enumerate(group)})
        elif group:
            data = _tg("sendPhoto", data={"chat_id": TELEGRAM_CHANNEL, "caption": text, "parse_mode": "HTML"},
                       files={"photo": ("p0.jpg", group[0][1], "image/jpeg")})
        else:
            data = _tg("sendMessage", json={"chat_id": TELEGRAM_CHANNEL, "text": text, "parse_mode": "HTML",
                                            "link_preview_options": {"is_disabled": True}})
        if data.get("ok"):
            break
        print(f"[!] Telegram отказал ({len(group)} фото): {data.get('description')} — пробую проще")
    if not data.get("ok"):
        raise RuntimeError(f"Telegram ответил ошибкой: {data}")
    print("[ok] Пост опубликован в канале")


EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u2B00-\u2BFF]+")


def publish(text, photos):
    # длинное тире → дефис (правило 13.12.2026) — уже сделано в format_post
    print("\n----- ПОСТ -----\n" + text + "\n----------------\n")
    print(f"[ok] Длина подписи: {tg_len(text)} из {CAPTION_LIMIT}")
    print(f"[ok] Фото к посту: {len(photos)}")
    for url, _b, _h in photos:
        print(f"     {url}")
    if DRY_RUN:
        print("DRY_RUN: в Telegram не отправляем.")
        return False
    send_to_telegram(text, photos)
    return True


# ----------------------------- СЕРИЯ «ТЕСТ-ДРАЙВ» (с 22.12.2026) -----------------------------
# Раз в день (15:00) — обзор машины серией сообщений подряд: у каждой части свои фото
# (вступ, зовнішність, салон, двигун і їзда, підсумок / що перевірити при покупці) + до 2 видео из статьи
# в середине серии. Gemini за один запрос пишет части, раскладывает фото и ставит видео.
# Все сообщения с меткой «🚗 ТЕСТ-ДРАЙВ · модель · 2/6 · часть».
# Решения пользователя 22.12.2026: живой язык в манере известного британского автоведущего (ирония, яркие сравнения)
# — ТОЛЬКО в этой рубрике; честная подача «по источникам» (не «я сам їздив»); новинки и б/у — по ситуации;
# украинские источники — приоритет; мнения владельцев с Reddit (если задан ключ Reddit).

REVIEW_FEEDS = {
    "Motor1 Reviews": "https://www.motor1.com/rss/reviews/all/",
    "InsideEVs Reviews": "https://insideevs.com/rss/reviews/all/",
    "Car and Driver Reviews": "https://www.caranddriver.com/rss/reviews.xml/",
    "Carscoops Reviews": "https://www.carscoops.com/category/reviews/feed/",
    "Electrek Reviews": "https://electrek.co/guides/review/feed/",
}
# Общие ленты (берутся только статьи с «review / first drive / test / used…» в заголовке)
REVIEW_GENERAL_FEEDS = {
    "Road & Track": "https://www.roadandtrack.com/rss/all.xml/",
    "Auto Express": "https://www.autoexpress.co.uk/feeds/all",
    "Google News: Top Gear": _gnews("site:topgear.com review", "gb", 7),
    "Google News: The Drive": _gnews("site:thedrive.com review", "us", 7),
    "Google News: Auto Bild": _gnews("site:autobild.de Test OR Gebrauchtwagen", "de", 7),
    "Google News: auto motor und sport": _gnews("site:auto-motor-und-sport.de Fahrbericht OR Test", "de", 7),
    # б/у (с 22.12.2026)
    "Google News: used car reviews": _gnews("used car review OR \"buying guide\" used OR \"should you buy\" used", "gb", 7),
}
# Украинские тест-драйвы — ПРИОРИТЕТ
REVIEW_UA_FEEDS = {
    "Google News: тест-драйв": _gnews("тест-драйв", "uk", 7),
    "Google News: огляд авто": _gnews("огляд авто OR огляд автомобіля OR тест авто", "uk", 7),
    "Google News: вживані авто": _gnews("вживане авто огляд OR б/у авто що ламається OR вживаний автомобіль слабкі місця", "uk", 7),
}
REVIEW_MAX_AGE_HOURS = 7 * 24
REVIEW_WORDS = re.compile(r"review|first drive|test drive|driven|road test|tested|we drove|drive:|buying guide|"
                          r"should you buy|used|reliability|"
                          r"тест-драйв|тест|огляд|вживан|б/у|слабкі місця|ламається|"
                          r"im test|fahrbericht|erste fahrt|testbericht|gebrauchtwagen|\btest\b", re.I)
REVIEW_PHOTOS = 10           # до 10 фото на всю серию
REVIEW_MIN_PHOTOS = 5        # меньше подходящих фото в статье — берём другой обзор
REVIEW_CANDIDATE_PHOTOS = 14 # сколько фото показать Gemini на выбор
REVIEW_MAX_VIDEOS = 2        # видео из статьи в середине серии
# С 22.12.2026 21:06 видео ВЫКЛЮЧЕНЫ (решение пользователя: Telegram не показывает плеер, ссылка открывается вне Telegram).
# Вернуть — REVIEW_VIDEOS = True (код поиска видео и сообщений «Відео» сохранён).
REVIEW_VIDEOS = False
REVIEW_MARK = "🚗"
REVIEW_PAUSE = 2             # секунд между сообщениями серии

YOUTUBE_KEY = os.getenv("YOUTUBE_API_KEY", "")
YT_MIN_SUBSCRIBERS = 50_000  # официальный канал марки — крупный; дилеры и фанаты обычно меньше
YT_NOT_OFFICIAL = re.compile(r"\bof\b|dealer|дилер|motors\b|autohaus|sales|club|клуб|fans?\b|news|review|"
                             r"автосалон|центр|center|centre|used|garage|reviews?\b|tv\b", re.I)
REDDIT_ID = os.getenv("REDDIT_CLIENT_ID", "")
REDDIT_SECRET = os.getenv("REDDIT_CLIENT_SECRET", "")
REDDIT_UA = "AutoNewsBot/1.0 (Telegram channel @CarlifeAvtonov; by u/Vladkuz92)"
REDDIT_CHARS = 3500          # сколько текста мнений владельцев отдаём ИИ

REVIEW_PICK = """Ти — редактор українського Telegram-каналу про автомобілі.
Нижче — свіжі статті з автомобільних сайтів. Обери до 5 найкращих для рубрики «Тест-драйв»:
- справжній ТЕСТ-ДРАЙВ або детальний ОГЛЯД конкретної моделі (журналіст їздив на машині або детально її оглянув), АБО
- огляд конкретної ВЖИВАНОЇ (б/у) моделі: що ламається, на що дивитись при покупці, скільки коштує.
Новинка чи б/у - обирай за ситуацією, найцікавіше для широкої аудиторії.
НЕ підходять: новини, чутки, тизери, підбірки «топ-10», відкликання, статті про продажі чи компанії, реклама автосалонів.
ПРІОРИТЕТ УКРАЇНСЬКИМ: статті з позначкою [UA] (українські сайти) став ПЕРШИМИ, якщо вони підходять.
Статті англійською чи німецькою - теж підходять.
Не обирай модель, про яку вже був пост:
{recent}

Статті:
{items}

Поверни ТІЛЬКИ JSON:
{{"order": [<номери статей від найкращої, до 5 шт., або []>],
  "models": {{"<номер>": "<марка і модель англійською без року, напр. Toyota RAV4>"}},
  "used": [<номери статей, які про вживані (б/у) авто>]}}"""

REVIEW_STYLE = """СТИЛЬ (тільки для цієї рубрики; з 31.12.2026 - «коротко, по ділу, з сарказмом», рішення власника каналу):
1. ЩІЛЬНО: КОЖНЕ речення містить конкретний факт - цифру, розмір, ціну, назву вузла, порівняння з конкурентом.
   Речення без факту ВИКИНЬ. Одну думку не повторюй (одна фраза про двері, а не чотири).
2. САРКАЗМ: 1-2 сухі колючі фрази на частину, ОДРАЗУ після факту і саме про цей факт, з серйозним обличчям.
   Приклад: «Двері на 30 см довші, ніж у седана - на тісній парковці відчиняєш їх, як ворота гаража.»
   Жарт без факту поруч - заборонено. Іронія над машиною, не над людьми.
3. ЗАБОРОНЕНІ штампи: «слон у посудній лавці», «головна страва», «ігнорує тренди», «змушує озиратися», «не підвів»,
   «тримає марку», «друзі вас зненавидять», «справжній/справжня», «просто велетенський», «неабиякий», «це квест»,
   «за стиль доводиться платити», «рідкість для». А також канцелярит: «пропонує», «орієнтований на», «варто відзначити»,
   «варто зазначити», «забезпечує», «демонструє», «характеризується», «здійснює», «є одним із», «на сьогоднішній день»,
   «в цілому», «зберігає концепцію», «дозволяє оцінити», «компроміс між».
4. БЕЗ вступів і красивих кінцівок у частинах: починай одразу з факту, закінчуй останнім фактом або колючою фразою.
5. ЧЕСНІСТЬ: автор каналу НЕ їздив на цій машині. Не пиши «я їздив», «я тестував». Подавай за джерелами:
   «журналісти {source} тиждень їздили…».
6. Факти й цифри - ТІЛЬКИ з наданих матеріалів, точно як там. Рік моделі - лише якщо він є в статті. Нічого не вигадуй.
7. Не використовуй довге тире «—», пиши дефіс «-». Списки - через «- ».
8. Назви марок, моделей, компаній - точно як у джерелі, латиницею.
9. Не копіюй тексти джерел - пиши своїми словами."""

REVIEW_TASK = """Ти — автор українського Telegram-каналу про автомобілі. Зроби рубрику «Тест-драйв» {lang}:
серію повідомлень, які виходять одне за одним. До кожного повідомлення - свої фото.

Стаття ({source}): {title}
{kind_note}
Текст статті:
{text}

{reddit}

{videos}

Нижче додано {n} фото зі статті (Фото 0 … Фото {last}). Подивись на них і розклади по частинах:
1. "Вступ" - що це за машина і чим цікава (1 найкраще фото машини зовні).
2. "Зовнішність" - ТІЛЬКИ дизайн, розміри, колеса, кольори, фари (до 3 фото машини ЗОВНІ з різних ракурсів).
   Якщо в статті мало фактів про зовнішність - коротко і лише про зовнішність.
3. "Салон" - інтер'єр, екрани, місце, багажник (до 3 фото САЛОНУ; якщо фото салону немає - "photos": []).
4. "Двигун і їзда" - мотор/батарея, потужність, розгін, витрата або запас ходу, як їде
   (до 2 фото: в русі, мотора, керма, приладів).
5. {last_part}
   Фото - 1, якщо лишилось доречне, інакше [].
{reddit_rule}
ПРАВИЛА ДЛЯ ФОТО: використай якомога більше доречних фото, до {photos} на всю серію; кожне фото - тільки один раз;
фото має ТОЧНО показувати те, про що частина (салон - тільки до «Салон», зовні - до «Вступ»/«Зовнішність»);
не бери фото, де не ця машина, логотипи, людей крупним планом, графіки.
ДУЖЕ ВАЖЛИВО: на сторінці бувають фото ІНШИХ моделей (блок «схожі статті») - вони дуже схожі, але це інша машина.
Дивись на назву файлу поруч із фото: якщо там інша модель, інший тип кузова (SUV, coupe, wagon) або інший рік - НЕ бери це фото.
ВІДЕО: з наданого списку обери до {max_videos} відео саме про цю модель (не інші моделі). Підходить БУДЬ-ЯКЕ відео,
де видно цю машину: прем'єра, презентація, реклама моделі, їзда, огляд - мова відео не важлива (рішення власника каналу).
Відео з офіційного каналу марки бери ОБОВ'ЯЗКОВО, якщо воно про цю модель. Якщо є відео про їзду чи огляд - вони кращі.
Не бери два варіанти того самого відео різними мовами. Куди ставити: прем'єра/презентація/зовнішній вигляд -
після "Зовнішність"; салон - після "Салон"; їзда/тест - після "Двигун і їзда".
Для ВЖИВАНОГО авто - тільки відео того самого покоління (тих самих років), НЕ про нову модель.
Якщо відео немає або всі про інші моделі - "videos": [].
ДОВЖИНА: кожна частина 250-450 символів (з 31.12.2026 - коротше і щільніше; краще 300 символів фактів, ніж 450 води).
СПИСКИ: «Плюси:», «Мінуси:» (і «Слабкі місця:») - кожен пункт з НОВОГО рядка через «- », між блоками порожній рядок.
""" + REVIEW_STYLE + """
Поверни ТІЛЬКИ JSON:
{{
  "model": "<марка і модель; рік лише якщо він є в статті>",
  "headline": "<короткий живий заголовок вступу без емодзі, до 80 символів>",
  "parts": [
    {{"section": "Вступ", "text": "...", "photos": [0]}},
    {{"section": "Зовнішність", "text": "...", "photos": [1, 2, 3]}},
    {{"section": "Салон", "text": "...", "photos": [4, 5, 6]}},
    {{"section": "Двигун і їзда", "text": "...", "photos": [7, 8]}},
    {{"section": "{last_section}", "text": "...", "photos": [9]}}
  ],
  "videos": [{{"index": 0, "after": "Двигун і їзда"}}],
  "hashtags": ["#Toyota", "#RAV4", "#TestDrive"]
}}
""" + TAGS_RULE

LAST_NEW = ('"Підсумок" - "Плюси:" і "Мінуси:" списками через «- », гострий висновок, ціна (якщо є в статті).', "Підсумок")
LAST_USED = ('"Що перевірити при покупці" - слабкі місця й типові поломки списком через «- », на що дивитись при огляді, '
             'ціни на ринку та ремонт (якщо є в джерелах), гострий висновок.', "Що перевірити при покупці")


def _small_jpeg(jpeg, side=768):
    """Уменьшенная копия фото для Gemini (меньше трафика и быстрее)."""
    img = Image.open(BytesIO(jpeg))
    img.thumbnail((side, side))
    out = BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=80)
    return out.getvalue()


def _fit(text, limit):
    while tg_len(text) > limit:
        shorter = _drop_last_sentence(text)
        if not shorter or shorter == text:
            return text[: max(0, limit - 1)]
        text = shorter
    return text


# ---------- видео из статьи (с 22.12.2026) ----------

YT_ID_RE = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?v=|shorts/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def article_videos(url):
    """Ролики YouTube, вставленные в статью: [{"id","title","channel"}]. Название и канал — через oEmbed (без ключа)."""
    try:
        page = requests.get(url, headers=BROWSER_HEADERS, timeout=20).text
    except Exception:
        return []
    ids = []
    for vid in YT_ID_RE.findall(page):
        if vid not in ids:
            ids.append(vid)
    videos = []
    for vid in ids[:6]:
        try:
            r = requests.get("https://www.youtube.com/oembed",
                             params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"}, timeout=15)
            if r.status_code != 200:
                continue  # удалено, приватное или запрещено к показу
            d = r.json()
            videos.append({"id": vid, "title": d.get("title", ""), "channel": d.get("author_name", "")})
        except Exception:
            continue
    print(f"[ok] Видео в статье: {len(videos)}" + "".join(f"\n     {v['title']} ({v['channel']})" for v in videos))
    return videos


BRAND_ALIASES = {"vw": "volkswagen", "mercedes-amg": "mercedes", "amg": "mercedes", "chevy": "chevrolet",
                 "land": "land rover", "alfa": "alfa romeo", "aston": "aston martin", "range": "land rover"}


def _yt(path, **params):
    r = requests.get(f"https://www.googleapis.com/youtube/v3/{path}", timeout=20,
                     params={**params, "key": YOUTUBE_KEY})
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code} {r.text[:150]}")
    return r.json()


YT_BAD_TITLE = re.compile(r"#shorts|how to|how-to|tutorial|manual|owner'?s guide|seat\b|button|setup|pairing|"
                          r"connect|bluetooth|app\b|live\b|livestream|press conference|ad\b|commercial", re.I)


def _iso_seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    days, h, mi, sec = (int(x or 0) for x in m.groups())
    return days * 86400 + h * 3600 + mi * 60 + sec


NEWS_VIDEOS = True             # с 30.12.2026 (решение пользователя): ролик по теме к новостям, рубрике 🇺🇦 и живым постам
NEWS_VIDEO_DAYS = 7            # ролик не старше 7 дней (за 3 дня по точным запросам — пусто)
NEWS_VIDEO_MIN_SUBS = 10_000   # 30.12: канал от 10 000 подписчиков ИЛИ ролик от NEWS_VIDEO_MIN_VIEWS просмотров (решение пользователя)
NEWS_VIDEO_MIN_VIEWS = 5_000
NEWS_VIDEO_MIN_SEC = 10        # 30.12: Shorts тоже подходят (решение пользователя)
NEWS_VIDEO_BAD = re.compile(YT_BAD_TITLE.pattern.replace("#shorts|", ""), re.I)
NEWS_VIDEO_STOP = {"the", "and", "for", "with", "new", "news", "car", "cars", "2025", "2026", "2027", "from", "into"}


def news_video(query):
    """Свежий ролик на YouTube по теме новости (не обязательно из статьи). Нет подходящего — None.
    Условия: не старше NEWS_VIDEO_DAYS, 10 с - 20 минут (Shorts можно), канал от NEWS_VIDEO_MIN_SUBS подписчиков или ролик от NEWS_VIDEO_MIN_VIEWS просмотров,
    в названии ролика — хотя бы 2 значимых слова запроса. Расход: ~102 единицы из 10 000."""
    query = str(query or "").strip()
    if not (NEWS_VIDEOS and YOUTUBE_KEY and query):
        return None
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) >= 3 and w not in NEWS_VIDEO_STOP]
    if len(words) < 2:
        print(f"[ok] Видео: запрос «{query}» слишком общий — без ролика")
        return None
    need = 2  # 30.12: «половина слов» оказалась слишком строгой (Honda Nissan capital alliance NHK — 0 роликов)
    try:
        after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=NEWS_VIDEO_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items = []
        for q in dict.fromkeys([query, " ".join(query.split()[:3])]):  # точный запрос, потом короче (марка + модель)
            items = _yt("search", part="snippet", q=q, type="video", maxResults=15, order="relevance",
                        publishedAfter=after, safeSearch="strict").get("items", [])
            print(f"[ok] YouTube «{q}»: {len(items)} роликов за {NEWS_VIDEO_DAYS} дн.")
            if items:
                break
        res = {"items": items}
        cands = []
        for it in res.get("items", []):
            title = html.unescape(it["snippet"]["title"])
            low = title.lower()
            if sum(1 for w in words if w in low) < need or NEWS_VIDEO_BAD.search(title):
                print(f"     [-] не по теме: {title[:80]}")
                continue
            cands.append({"id": it["id"]["videoId"], "title": title, "channel": it["snippet"]["channelTitle"],
                          "cid": it["snippet"]["channelId"]})
        if not cands:
            print(f"[ok] Видео по запросу «{query}»: подходящих нет")
            return None
        det = _yt("videos", part="contentDetails,statistics", id=",".join(c["id"] for c in cands))
        dur = {d["id"]: _iso_seconds(d["contentDetails"].get("duration", "")) for d in det.get("items", [])}
        views = {d["id"]: int(d.get("statistics", {}).get("viewCount") or 0) for d in det.get("items", [])}
        st = _yt("channels", part="statistics", id=",".join({c["cid"] for c in cands}))
        subs = {c["id"]: int(c.get("statistics", {}).get("subscriberCount") or 0) for c in st.get("items", [])}
        for c in cands:
            big = subs.get(c["cid"], 0) >= NEWS_VIDEO_MIN_SUBS or views.get(c["id"], 0) >= NEWS_VIDEO_MIN_VIEWS
            if NEWS_VIDEO_MIN_SEC <= dur.get(c["id"], 0) <= 1200 and big:
                print(f"[ok] Видео по теме: {c['title']} ({c['channel']}, {subs.get(c['cid'], 0):,} подп., "
                      f"{views.get(c['id'], 0):,} просм., {dur.get(c['id'], 0)} с)")
                return c
            print(f"     [-] {c['title'][:70]} ({c['channel']}): {dur.get(c['id'], 0)} с, {subs.get(c['cid'], 0):,} подп., {views.get(c['id'], 0):,} просм.")
        print(f"[ok] Видео по запросу «{query}»: подходящих нет")
        return None
    except Exception as e:
        print(f"[!] YouTube не ответил, пост без ролика: {e}")
        return None


def youtube_official(model):
    """С 22.12.2026: ролики про модель только с ОФИЦИАЛЬНЫХ каналов марки (решение пользователя).
    Сначала находим официальные каналы марки (большие, с маркой в названии), потом ищем модель внутри них.
    Нужен ключ YOUTUBE_API_KEY; без него — пусто. Расход: ~400 из 10 000 бесплатных единиц в день."""
    if not (YOUTUBE_KEY and model):
        return []
    words = model.split()
    first = words[0].lower()
    brand = BRAND_ALIASES.get(first, re.split(r"[-\s]", first)[0])
    name = [w for w in words[1:] if not re.fullmatch(r"20\d\d", w)]
    key_word = (name[0] if name else "").lower()
    try:
        items = []
        for q in (f"{brand} official", f"{brand} global europe"):
            items += _yt("search", part="snippet", q=q, type="channel", maxResults=10).get("items", [])
        cands, seen_ch = [], set()
        for it in items:
            cid, ch = it["snippet"]["channelId"], it["snippet"]["channelTitle"].strip()
            if cid in seen_ch:
                continue
            seen_ch.add(cid)
            # название канала должно НАЧИНАТЬСЯ с марки («Kia Europe» — да, «Baby Kia», «KIA TIGERS» — нет)
            if ch.lower().startswith(brand) and not YT_NOT_OFFICIAL.search(ch) and "tigers" not in ch.lower():
                cands.append((cid, ch))
            else:
                print(f"     [-] не официальный канал: {ch}")
        if not cands:
            print(f"[ok] YouTube: официальных каналов «{brand}» не найдено")
            return []
        stats = _yt("channels", part="statistics", id=",".join(c for c, _ in cands))
        subs = {c["id"]: int(c.get("statistics", {}).get("subscriberCount") or 0) for c in stats.get("items", [])}
        def prio(ch):  # глобальный / европейский / украинский канал марки — первым, региональные (India…) — потом
            rest = ch.lower()[len(brand):].strip(" -")
            if rest in ("", "official", "global", "worldwide", "international", "europe", "uk", "ukraine", "україна",
                        "group", "deutschland", "brand", "global newsroom"):
                return 0
            if rest in ("usa", "us", "canada", "australia", "nederland", "france", "españa", "italia", "polska"):
                return 1
            return 2
        channels = sorted([(prio(ch), -subs.get(c, 0), c, ch) for c, ch in cands if subs.get(c, 0) >= YT_MIN_SUBSCRIBERS])[:4]
        print("[ok] YouTube: официальные каналы — " + (", ".join(f"{ch} ({-n:,})" for _, n, _, ch in channels) or "нет"))
        videos = []
        for _, _, cid, ch in channels:
            res = _yt("search", part="snippet", channelId=cid, q=" ".join(name) or model, type="video",
                      maxResults=8, order="relevance")
            picked = []
            for it in res.get("items", []):
                title = html.unescape(it["snippet"]["title"])
                if key_word and key_word not in title.lower().replace(" ", "") and key_word not in title.lower():
                    continue  # ролик не про эту модель
                if YT_BAD_TITLE.search(title):
                    continue  # Shorts, инструкции, кнопки, сиденья
                picked.append({"id": it["id"]["videoId"], "title": title, "channel": f"{ch} (офіційний канал)"})
            if picked:  # длительность: от 1 до 20 минут (не Shorts и не часовые трансляции)
                det = _yt("videos", part="contentDetails", id=",".join(v["id"] for v in picked))
                dur = {d["id"]: _iso_seconds(d["contentDetails"].get("duration", "")) for d in det.get("items", [])}
                for v in picked:
                    v["sec"] = dur.get(v["id"], 0)
                    if not 60 <= v["sec"] <= 1200 or v["id"] in {x["id"] for x in videos}:
                        continue
                    # тот же ролик на другом языке: тот же канал и та же длительность (±3 с) — берём один (первый, обычно англ.)
                    if any(x["channel"] == v["channel"] and abs(x.get("sec", 0) - v["sec"]) <= 3 for x in videos):
                        print(f"     [-] языковая копия: {v['title'][:70]}")
                        continue
                    videos.append(v)
            if len(videos) >= REVIEW_MAX_VIDEOS:
                break
        videos = videos[:REVIEW_MAX_VIDEOS]
        print(f"[ok] YouTube: официальных роликов {len(videos)}" +
              "".join(f"\n     {v['title']} ({v['channel']})" for v in videos))
        return videos
    except Exception as e:
        print(f"[!] YouTube не ответил: {e}")
        return []


# ---------- мнения владельцев с Reddit (с 22.12.2026, работает только при заданном ключе) ----------

# ---------- мнения владельцев: комментарии YouTube и отзывы AUTO.RIA (с 22.12.2026, бесплатно) ----------

OPINION_CHARS = 2500   # на каждый источник мнений


def youtube_comments(model, used=False):
    """Лучшие комментарии под популярными обзорами модели на YouTube (там владельцы пишут про расход, поломки).
    Нужен ключ YOUTUBE_API_KEY. Расход: поиск 100 + по 1 единице на ролик."""
    if not (YOUTUBE_KEY and model):
        return ""
    try:
        q = f"{model} owner review problems" if used else f"{model} review"
        res = _yt("search", part="snippet", q=q, type="video", maxResults=6, order="relevance",
                  relevanceLanguage="en")
        key_word = (model.split()[1] if len(model.split()) > 1 else model).lower()
        vids = [it for it in res.get("items", []) if key_word in html.unescape(it["snippet"]["title"]).lower()][:3]
        lines = []
        for it in vids:
            vid, title = it["id"]["videoId"], html.unescape(it["snippet"]["title"])
            try:
                th = _yt("commentThreads", part="snippet", videoId=vid, maxResults=40, order="relevance",
                         textFormat="plainText")
            except Exception:
                continue  # комментарии отключены
            comments = []
            for c in th.get("items", []):
                top = c["snippet"]["topLevelComment"]["snippet"]
                text = clean_text(top.get("textDisplay", ""), 400)
                if len(text) >= 40 and top.get("likeCount", 0) >= 2:
                    comments.append((top.get("likeCount", 0), text))
            comments.sort(reverse=True)
            if comments:
                lines.append(f"Під відео «{title}»:")
                lines += [f"  - ({likes} лайків) {t}" for likes, t in comments[:8]]
        text = "\n".join(lines)[:OPINION_CHARS]
        print(f"[ok] Комментарии YouTube: {len(vids)} роликов, {len(text)} символов")
        return text
    except Exception as e:
        print(f"[!] Комментарии YouTube не получены: {e}")
        return ""


AUTORIA_BRANDS = {"vw": "volkswagen", "mercedes": "mercedes-benz", "mercedes-amg": "mercedes-benz",
                  "land": "land-rover", "range": "land-rover", "alfa": "alfa-romeo", "aston": "aston-martin"}


def autoria_reviews(model):
    """Отзывы владельцев на AUTO.RIA (auto.ria.com/uk/reviews/<марка>/<модель>/): общий рейтинг и тексты отзывов."""
    words = [w for w in model.split() if not re.fullmatch(r"20\d\d", w)]
    if len(words) < 2:
        return ""
    brand = AUTORIA_BRANDS.get(words[0].lower(), words[0].lower())
    if words[0].lower() == "land" and len(words) > 2:
        words = words[1:]
    slugs = [re.sub(r"[^a-z0-9]+", "-", "-".join(words[1:n]).lower()).strip("-") for n in (2, 3)]
    for slug in dict.fromkeys(slugs):
        url = f"https://auto.ria.com/uk/reviews/{brand}/{slug}/"
        try:
            r = requests.get(url, headers=BROWSER_HEADERS, timeout=20)
        except Exception as e:
            print(f"[!] AUTO.RIA не ответил: {e}")
            return ""
        if r.status_code != 200 or "відгук" not in r.text.lower():
            print(f"[..] AUTO.RIA: {url} — {r.status_code}")
            continue
        page = re.sub(r"(?is)<(script|style|noscript|nav|header|footer|svg)[^>]*>.*?</\1>", " ", r.text)
        page = html.unescape(re.sub(r"<[^>]+>", "\n", page))
        lines = [l.strip() for l in page.splitlines() if l.strip()]
        page = "\n".join(lines)
        found = re.search(r"Знайдено\s+(\d+)\s+відгук", page)
        if not found or found.group(1) == "0":
            print(f"[..] AUTO.RIA: {url} — отзывов нет")
            return ""
        # сводка: общие оценки и частые плюсы/минусы
        summary = page[page.find("Загальний рейтинг"):page.find("Середня ціна")] if "Загальний рейтинг" in page else ""
        # сами отзывы — после «Мої відгуки», без кнопок и служебных строк
        body = page[page.rfind("Мої відгуки") + 12:] if "Мої відгуки" in page else page
        body = body.lstrip("→ \n")
        junk = re.compile(r"^(Читати (весь|короткий) відгук|Відгук був корисний\??|Так|Ні|Поскаржитися|Залишити відгук|"
                          r"Відповісти|Показати ще|Фільтр|Сортування:?|По даті|По наповненню|За рейтингом|\d+ місце)$", re.I)
        body = "\n".join(l for l in body.splitlines() if not junk.match(l))
        text = (f"Оцінки власників ({found.group(1)} відгуків):\n" + summary.replace("\n", " ")[:400]
                + "\n\nВідгуки:\n" + body)[:OPINION_CHARS + 1000]
        print(f"[ok] AUTO.RIA: {url} — {found.group(1)} отзывов, {len(text)} символов")
        return f"Відгуки власників на AUTO.RIA ({url}):\n{text}"
    return ""


def reddit_opinions(model):
    """Свежие обсуждения модели на Reddit: заголовки и лучшие комментарии. Без ключа — пусто."""
    if not (REDDIT_ID and REDDIT_SECRET and model):
        return ""
    try:
        tok = requests.post("https://www.reddit.com/api/v1/access_token", auth=(REDDIT_ID, REDDIT_SECRET),
                            data={"grant_type": "client_credentials"}, headers={"User-Agent": REDDIT_UA},
                            timeout=20).json().get("access_token")
        if not tok:
            print("[!] Reddit: не удалось получить доступ (проверьте ключ)")
            return ""
        h = {"Authorization": f"bearer {tok}", "User-Agent": REDDIT_UA}
        found = requests.get("https://oauth.reddit.com/search", headers=h, timeout=20,
                             params={"q": f'"{model}"', "sort": "relevance", "t": "year", "limit": 15,
                                     "type": "link"}).json()
        posts = [c["data"] for c in found.get("data", {}).get("children", [])]
        posts = [p for p in posts if p.get("num_comments", 0) >= 5 and not p.get("over_18")]
        posts.sort(key=lambda p: p.get("score", 0), reverse=True)
        chunks = []
        for p in posts[:4]:
            lines = [f"Тема r/{p.get('subreddit')}: {p.get('title')}"]
            if p.get("selftext"):
                lines.append("  " + clean_text(p["selftext"], 300))
            tree = requests.get(f"https://oauth.reddit.com/comments/{p['id']}", headers=h, timeout=20,
                                params={"limit": 15, "sort": "top", "depth": 1}).json()
            comments = [c["data"] for c in tree[1]["data"]["children"] if c.get("kind") == "t1"] if len(tree) > 1 else []
            for c in comments[:6]:
                if c.get("body") and c.get("score", 0) >= 3:
                    lines.append("  - " + clean_text(c["body"], 280))
            chunks.append("\n".join(lines))
        text = "\n".join(chunks)[:REDDIT_CHARS]
        print(f"[ok] Reddit: {len(posts[:4])} обсуждений, {len(text)} символов мнений")
        return text
    except Exception as e:
        print(f"[!] Reddit не ответил: {e}")
        return ""


# ---------- сборка серии ----------

def photo_name(u):
    """Имя файла фото без размеров и расширения: «2027-mercedes-amg-gt-55-4-door-coupe»."""
    return photo_key(u).rsplit("/", 1)[-1][:80]


def same_car_photos(photos, title):
    """Отсев фото из блока «похожие статьи»: если в имени файла стоит год модели, которого нет
    ни в заголовке статьи, ни у главного фото (2028-…-suv рядом с обзором 2027 года) — это другая машина."""
    years_of = lambda t: set(re.findall(r"(?<!\d)(20[1-3]\d)(?!\d)", t))
    allowed = years_of(title) | (years_of(photo_name(photos[0][0])) if photos else set())
    if not allowed:
        return photos
    out = []
    for p in photos:
        years = years_of(photo_name(p[0]))
        if years and not (years & allowed):
            print(f"[..] Фото другой модели (год {', '.join(sorted(years))}) — пропущено: {p[0][:90]}")
            continue
        out.append(p)
    return out


def _tidy_lists(text):
    """«Плюси: - а, - б Мінуси: - в» → каждый пункт с новой строки."""
    if "\n- " in str(text):  # ИИ уже разбил по строкам — не трогаем (чтобы не ломать «5 - 6 літрів»)
        return str(text)
    text = re.sub(r"\s*(Плюси:|Мінуси:|Слабкі місця:|Що перевірити:)\s*", r"\n\n\1\n", str(text)).strip()
    text = re.sub(r"[,;]?\s+-\s+(?=\S)", "\n- ", text)
    text = re.sub(r"\n- (\S[^\n]*?)[,;]\s*(?=\n)", r"\n- \1", text)
    text = re.sub(r"(\n- [^\n]*?\.)\s+(?=[А-ЯІЇЄҐA-Z])", r"\1\n\n", text)  # вывод после списка — отдельным абзацем
    return re.sub(r"\n{3,}", "\n\n", text)


def _drop_reddit(text):
    """Если мнений с Reddit не было, а ИИ всё равно про них написал — убираем такие предложения."""
    parts = re.split(r"(?<=[.!?])\s+", str(text))
    return " ".join(p for p in parts if not re.search(r"reddit|реддит|власник|коментар|auto\.ria", p, re.I))


def build_review_messages(choice, item, photos, videos=(), had_reddit=True):
    """Из ответа Gemini собирает сообщения серии: [(html-текст, [фото…], адрес видео или "")]."""
    esc = lambda t: html.escape(str(t or "").strip().replace("—", "-").replace("–", "-"))
    model = EMOJI_RE.sub("", str(choice.get("model") or "")).strip() or "огляд авто"
    parts = [p for p in (choice.get("parts") or []) if str(p.get("text") or "").strip()][:5]
    used, plan = set(), []
    for p in parts:
        idx = []
        for j in p.get("photos") or []:
            if isinstance(j, int) and 0 <= j < len(photos) and j not in used and len(idx) < 3 \
                    and len(used) < REVIEW_PHOTOS:
                used.add(j)
                idx.append(j)
        plan.append(("part", p, idx))
    # видео — после указанной части (по умолчанию после «Двигун і їзда»), не больше REVIEW_MAX_VIDEOS
    taken = []
    for v in choice.get("videos") or []:
        i = v.get("index") if isinstance(v, dict) else None
        if isinstance(i, int) and 0 <= i < len(videos) and i not in taken and len(taken) < REVIEW_MAX_VIDEOS:
            taken.append(i)
            after = str(v.get("after") or "Двигун і їзда").lower()
            pos = next((k for k, (kind, p, _) in enumerate(plan)
                        if kind == "part" and str(p.get("section", "")).lower() == after), None)
            if pos is None:
                pos = next((k for k, (kind, p, _) in enumerate(plan)
                            if kind == "part" and "двигун" in str(p.get("section", "")).lower()), len(plan) - 2)
            while pos + 1 < len(plan) and plan[pos + 1][0] == "video":
                pos += 1
            plan.insert(pos + 1, ("video", videos[i], []))
    if not taken and REVIEW_VIDEOS:  # официальный ролик модели есть, а ИИ его не поставил — ставим после «Зовнішність»
        off = next((v for v in videos if "офіційний канал" in v.get("channel", "")), None)
        if off:
            pos = next((k for k, (kind, p, _) in enumerate(plan)
                        if kind == "part" and "зовніш" in str(p.get("section", "")).lower()), min(1, len(plan) - 1))
            plan.insert(pos + 1, ("video", off, []))
            print(f"[ok] Официальное видео добавлено после «Зовнішність»: {off['title'][:70]}")
    total = len(plan)
    tags = tag_line(choice.get("hashtags"))
    src_name = re.sub(r"\s*Reviews$", "", re.sub(r"\s+-\s+[^-]+$", "", item["source"]))
    source = f'🔗 <a href="{html.escape(item["link"], quote=True)}">Джерело: {esc(src_name)}</a>'
    messages = []
    for n, (kind, p, idx) in enumerate(plan, 1):
        if kind == "video":
            url = f"https://www.youtube.com/watch?v={p['id']}"
            head = f"{REVIEW_MARK} <b>ТЕСТ-ДРАЙВ · {esc(model)} · {n}/{total} · Відео</b>"
            body = f"{esc(p['title'])}" + (f" ({esc(p['channel'])})" if p.get("channel") else "")
            # с 22.12.2026: Telegram не строит плеер для ссылок YouTube (проверено) — поэтому обложка ролика
            # большой картинкой (send_video_message) и ссылка «▶️ Дивитися відео»
            messages.append((f'{head}\n\n{body}\n\n<a href="{url}">▶️ Дивитися відео</a>', [], url))
            continue
        section = "" if n == 1 else f" · {esc(p.get('section'))}"
        head = f"{REVIEW_MARK} <b>ТЕСТ-ДРАЙВ · {esc(model)} · {n}/{total}{section}</b>"
        if n == 1 and choice.get("headline"):
            head += f"\n<b>{esc(EMOJI_RE.sub('', str(choice['headline'])))}</b>"
        tail = f"\n\n{source}\n\n{esc(tags)}" if n == total else ""
        room = CAPTION_LIMIT - tg_len(head + "\n\n" + tail) - 5
        raw_text = str(p.get("text") or "")
        if not had_reddit:
            raw_text = _drop_reddit(raw_text)
        if re.search(r"Плюси:|Мінуси:|Слабкі місця:", raw_text):
            raw_text = _tidy_lists(raw_text)
        body = _fit(esc(raw_text), room)
        messages.append((f"{head}\n\n{body}{tail}", [photos[j] for j in idx], ""))
    return model, messages


def youtube_thumbnail(url):
    """Обложка ролика YouTube (JPEG) или пусто."""
    vid = YT_ID_RE.search(url)
    if not vid:
        return b""
    for size in ("maxresdefault", "sddefault", "hqdefault"):
        try:
            r = requests.get(f"https://i.ytimg.com/vi/{vid.group(1)}/{size}.jpg", timeout=20)
            if r.status_code == 200 and len(r.content) > 5000:
                return r.content
        except Exception:
            pass
    return b""


def send_video_message(text, url):
    """С 22.12.2026: обложка ролика картинкой + подпись со ссылкой «▶️ Дивитися відео».
    (Плеер Telegram для ссылок YouTube не появлялся.) Нет обложки — просто текст со ссылкой."""
    thumb = youtube_thumbnail(url)
    if thumb:
        data = _tg("sendPhoto", data={"chat_id": TELEGRAM_CHANNEL, "caption": text, "parse_mode": "HTML"},
                   files={"photo": ("video.jpg", thumb, "image/jpeg")})
        if data.get("ok"):
            print("[ok] Видео (обложка + ссылка) опубликовано в канале")
            return
        print(f"[!] Обложка видео не отправилась: {data.get('description')} — отправляю текстом")
    data = _tg("sendMessage", json={"chat_id": TELEGRAM_CHANNEL, "text": text, "parse_mode": "HTML",
                                    "link_preview_options": {"url": url, "prefer_large_media": True,
                                                             "show_above_text": True}})
    if not data.get("ok"):
        raise RuntimeError(f"Telegram ответил ошибкой: {data}")
    print("[ok] Видео опубликовано в канале")


def run_review(state, slot, recent_titles, prepare, all_items):
    """Серия «Тест-драйв». Возвращает True, если опубликовано (или показано в пробном запуске)."""
    ua = [dict(it, ua=True) for it in fetch_news(REVIEW_UA_FEEDS, REVIEW_MAX_AGE_HOURS)
          if REVIEW_WORDS.search(it["title"])]
    raw = fetch_news(REVIEW_FEEDS, REVIEW_MAX_AGE_HOURS)
    raw += [it for it in fetch_news(REVIEW_GENERAL_FEEDS, REVIEW_MAX_AGE_HOURS) if REVIEW_WORDS.search(it["title"])]
    raw += [it for it in all_items if REVIEW_WORDS.search(it["title"])]
    pool = prepare(ua)[:15] + prepare(raw)[:35]
    print(f"[ok] Обзоров-кандидатов: {len(pool)} (украинских: {sum(1 for it in pool if it.get('ua'))})")
    if not pool:
        return False
    recent = "\n".join(f"- {t}" for t in recent_titles) or "- (поки нічого)"
    listing = "\n".join(f"[{i}] {'[UA] ' if it.get('ua') else ''}({it['source']}) {it['title']}"
                        for i, it in enumerate(pool))
    pick = ask_gemini(REVIEW_PICK.format(recent=recent, items=listing), "order")
    order = [i for i in pick.get("order") or [] if isinstance(i, int) and 0 <= i < len(pool)][:5]
    order.sort(key=lambda i: not pool[i].get("ua"))  # украинские — первыми (приоритет), порядок ИИ внутри групп
    models = {str(k): str(v) for k, v in (pick.get("models") or {}).items()}
    used_set = {i for i in pick.get("used") or [] if isinstance(i, int)}
    for i in order:
        item = pool[i]
        is_used = i in used_set
        print(f"[ok] Обзор-кандидат: {'[UA] ' if item.get('ua') else ''}{'[б/у] ' if is_used else ''}"
              f"({item['source']}) {item['title']}")
        if "news.google.com" in item["link"]:
            item["link"] = resolve_google_link(item["link"])
            print(f"[ok] Настоящая ссылка: {item['link']}")
            if "news.google.com" in item["link"] or already_posted(item["title"], item["link"], state):
                print("[..] Статью не открыть или она уже была — следующий обзор")
                continue
        text, page_images = load_article(item["link"])
        if len(text) < 800:
            print(f"[..] Текст статьи короткий ({len(text)} символов) — следующий обзор")
            continue
        candidates = ([item["image"]] if item.get("image") else []) + page_images
        photos = download_photos(candidates, state.get("photo_hashes", []), limit=REVIEW_CANDIDATE_PHOTOS,
                                 max_candidates=40)
        photos = same_car_photos(photos, item["title"])
        if len(photos) < REVIEW_MIN_PHOTOS:
            print(f"[..] Подходящих фото {len(photos)} из {REVIEW_MIN_PHOTOS} — следующий обзор")
            continue
        videos = article_videos(item["link"]) if REVIEW_VIDEOS else []
        for v in (youtube_official(models.get(str(i), "")) if REVIEW_VIDEOS else []):
            if v["id"] not in {x["id"] for x in videos}:
                videos.append(v)
        if is_used:  # с 22.12.2026: к б/у — не ролики про новое поколение (премьеры, «new», «all-new»)
            new_re = re.compile(r"\bnew\b|all-new|premiere|прем'єр|world premiere|first driving footage|reveal|debut|"
                                r"\bneue?\b|nouvelle|нов(ий|а|е)\b", re.I)
            for v in [v for v in videos if new_re.search(v["title"])]:
                print(f"     [-] видео про новое поколение, к б/у не подходит: {v['title'][:70]}")
            videos = [v for v in videos if not new_re.search(v["title"])]
        videos = videos[:4]
        mname = models.get(str(i), "")
        yt_c = youtube_comments(mname, is_used)
        opinions = [reddit_opinions(mname), autoria_reviews(mname), ("Коментарі на YouTube:\n" + yt_c) if yt_c else ""]
        reddit = "\n\n".join(t for t in opinions if t)
        last_part, last_section = LAST_USED if is_used else LAST_NEW
        video_list = ("Відео зі статті:\n" + "\n".join(f"Відео {k}: {v['title']} (канал: {v['channel']})"
                                                       for k, v in enumerate(videos))) if videos else "Відео: немає."
        src_name = re.sub(r"\s*Reviews$", "", re.sub(r"\s+-\s+[^-]+$", "", item["source"]))
        prompt = REVIEW_TASK.format(
            lang=LANGUAGE, source=src_name, title=item["title"], text=text,
            kind_note="Це огляд ВЖИВАНОГО (б/у) авто." if is_used else "",
            reddit=("ДУМКИ ВЛАСНИКІВ І ГЛЯДАЧІВ (це думки людей, не факти; можуть бути про інші роки/версії моделі):\n"
                    + reddit) if reddit else "",
            reddit_rule=("Думки власників є вище - вибери 2-4 найчастіші/найкорисніші (витрата, поломки, що хвалять) і вплети. "
                         "ТІЛЬКИ відгуки про ЦЕ САМЕ покоління (ті самі роки, той самий кузов): якщо стаття про нову модель, "
                         "а відгуки та оцінки AUTO.RIA про попередні покоління - НЕ використовуй їх зовсім (не пиши «власники "
                         "минулих поколінь хвалять» і не переноси старі оцінки на нову модель). Вплітай "
                         "в доречні частини (особливо в останню), чесно вказуючи джерело: «власники на AUTO.RIA пишуть…», "
                         "«у коментарях на YouTube власники кажуть…». Не вигадуй думок, яких там немає; ігноруй жарти, "
                         "спам і коментарі не про цю модель." if reddit else
                         "Думок власників НЕМАЄ: НЕ згадуй Reddit, форуми, YouTube-коментарі чи «власників» узагалі - тільки факти статті."),
            videos=video_list, n=len(photos), last=len(photos) - 1, photos=REVIEW_PHOTOS,
            max_videos=REVIEW_MAX_VIDEOS, last_part=last_part, last_section=last_section)
        prompt = prompt.replace("{source}", src_name)
        choice = ask_gemini(prompt, "parts", images=[_small_jpeg(b) for _, b, _ in photos],
                            labels=[photo_name(u) for u, _, _ in photos])
        model, messages = build_review_messages(choice, item, photos, videos, had_reddit=bool(reddit))
        if len(messages) < 3:
            raise RuntimeError(f"ИИ вернул слишком мало частей: {len(messages)}")
        print(f"\n===== СЕРИЯ «ТЕСТ-ДРАЙВ»: {model}, сообщений: {len(messages)} =====")
        for text_html, ph, video in messages:
            print("\n----- СООБЩЕНИЕ -----\n" + text_html)
            print(f"[ok] Длина: {tg_len(text_html)} из {CAPTION_LIMIT}; фото: {len(ph)}" + (f"; видео: {video}" if video else ""))
            for url, _b, _h in ph:
                print(f"     {url}")
        if DRY_RUN:
            print("DRY_RUN: в Telegram не отправляем.")
            return True
        sent = []
        for n, (text_html, ph, video) in enumerate(messages, 1):
            try:
                if video:
                    send_video_message(text_html, video)
                else:
                    send_to_telegram(text_html, ph)
                    sent.extend(ph)
            except Exception as e:
                if n == 1:
                    raise
                print(f"[!] Часть {n} не отправилась: {e}")
            time.sleep(REVIEW_PAUSE)
        today = dt.datetime.now(TIMEZONE).strftime("%Y-%m-%d")
        state["posted"].append({"date": today, "link": item["link"], "headline": f"Тест-драйв: {model}",
                                "source_title": item["title"]})
        state["slots"].append(slot)
        state["photo_hashes"] = (state.get("photo_hashes", []) + [str(fp) for _, _, fp in sent])[-PHOTO_MEMORY:]
        save_state(state)
        return True
    return False


# ----------------------------- ГЛАВНОЕ -----------------------------

STYLE_NAMES = {"news": "новость + обсуждение", "lively": "живой короткий", "ukraine": "рубрика для украинцев",
               "review": "серия «Тест-драйв»"}


def main():
    if MANUAL_STYLE == "videotest" and FORCE:  # с 22.12.2026: одно тестовое сообщение с видео — проверить плеер
        url = "https://www.youtube.com/watch?v=5ioOiuE7Mow"
        send_video_message(f'{REVIEW_MARK} <b>ТЕСТ · перевірка відео</b>\n\nThe new Porsche Macan (Porsche, офіційний канал)\n\n'
                           f'<a href="{url}">▶️ Дивитися відео</a>', url)
        return
    if MANUAL_STYLE == "yttest" and FORCE:  # проверка поиска YouTube без Gemini и без публикации
        for m in ("Renault Symbioz", "Toyota RAV4", "VW Tiguan", "Mercedes-AMG GT", "Kia EV4"):
            print(f"\n=== YouTube: {m}")
            youtube_official(m)
        for m in ("Toyota RAV4", "Renault Symbioz", "Volkswagen Golf"):
            print(f"\n=== Мнения: {m}")
            a = autoria_reviews(m)
            print(a[:700])
            c = youtube_comments(m, used=(m == "Volkswagen Golf"))
            print(c[:900])
        return
    slot, style = current_slot()
    if not slot:
        print("Сейчас не время для поста — выходим.")
        return
    print(f"Слот: {slot}, вид: {STYLE_NAMES[style]}" + (" (пробный запуск, без публикации)" if DRY_RUN else ""))
    state = load_state()
    if slot in state["slots"]:
        print(f"В слоте {slot} пост уже был — выходим.")
        return

    if not DRY_RUN and (not TELEGRAM_TOKEN or not TELEGRAM_CHANNEL):
        sys.exit("Не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHANNEL")
    if not GEMINI_KEY:
        sys.exit("Не задан GEMINI_API_KEY")

    all_items = fetch_news()
    if style == "ukraine" or DRY_RUN:
        ua_items = fetch_news(UKRAINE_FEEDS, UKRAINE_MAX_AGE_HOURS)
        relevant = [it for it in all_items if UKRAINE_WORDS.search(it["title"] + " " + it["summary"])]
        print(f"[ok] Для рубрики 🇺🇦: {len(ua_items)} из спец-лент + {len(relevant)} подходящих из общих")

    posted_links = {normalize_link(p["link"]) for p in state["posted"]}
    posted_titles = {p.get("source_title", "").lower() for p in state["posted"]}

    def prepare(raw):
        seen, out = set(), []
        for it in raw:
            key = normalize_link(it["link"])
            if key in seen:
                continue
            seen.add(key)
            if key in posted_links or already_posted(it["title"], it["link"], state):
                continue
            out.append(it)
        return sorted(out, key=lambda x: x["age_h"] if x["age_h"] is not None else 99)[:MAX_ITEMS_FOR_AI]

    items = prepare(all_items)
    recent = recent_posted(state)
    recent_titles = ([p["headline"] for p in recent if p.get("headline")][-20:]
                     + [p["source_title"] for p in recent if p.get("source_title")][-20:])
    def choose(pool, kind, retry=False):
        """ИИ выбирает новость из pool; бот открывает статью. Возвращает (item, related, текст, картинка)
        или None, если ИИ не нашёл подходящей новости."""
        pick = ask_gemini(pick_prompt(pool, recent_titles, kind), "index")
        index = pick.get("index")
        if not isinstance(index, int) or not 0 <= index < len(pool):
            if kind == "ukraine":
                return None
            raise ValueError(f"неверный номер новости: {index}")
        item = pool[index]
        print(f"[ok] Выбрана новость: ({item['source']}) {item['title']}")
        if "news.google.com" in item["link"]:
            item["link"] = resolve_google_link(item["link"])
            print(f"[ok] Настоящая ссылка: {item['link']}")
        # ссылка Google News раскрывается только теперь — проверяем, не было ли этой статьи в канале
        if already_posted(item["title"], item["link"], state):
            print(f"[!] Это уже было в канале: {item['link']} — выбираем другую новость")
            pool.remove(item)
            if retry or not pool:
                raise RuntimeError("подходящей новой новости не нашлось")
            return choose(pool, kind, retry=True)
        related = [pool[j] for j in pick.get("related", [])
                   if isinstance(j, int) and 0 <= j < len(pool) and j != index]
        text, page_images = load_article(item["link"])
        if len(text) < 300 and len(item.get("rss_text", "")) > len(text):
            text = item["rss_text"]
        print(f"[ok] Текст статьи: {len(text)} символов")
        return item, related, text, page_images

    if style == "review":
        try:
            if run_review(state, slot, recent_titles, prepare, all_items):
                return
        except Exception as e:
            print(f"[!] Серия «Тест-драйв» не получилась: {e}")
        print("[..] Публикую вместо обзора обычную новость")
        style = "news"

    try:
        chosen = None
        if style == "ukraine":
            ua_pool = prepare(ua_items + relevant)
            for attempt in range(3):  # если статью не удалось прочитать — берём другую новость
                if not ua_pool:
                    break
                chosen = choose(ua_pool, "ukraine")
                if chosen is None or len(chosen[2]) >= 300:
                    break
                print("[..] Текст статьи не удалось получить — выбираю другую новость для рубрики")
                ua_pool = [it for it in ua_pool if it is not chosen[0]]
                chosen = None
            if chosen is None:
                print("[..] Подходящих новостей для украинцев нет — публикую обычную новость")
                style = "news"
        if chosen is None:
            if not items:
                print("Новых новостей не нашлось — пропускаем этот раз.")
                return
            chosen = choose(items, style)
        item, related, article_text, page_images = chosen

        choice = ask_gemini(write_prompt(item, related, article_text, style),
                            "body" if style == "lively" else "news")
    except Exception as e:
        # Без ИИ не публикуем (иначе пост вышел бы на английском) — ждём следующего раза.
        print(f"[!] ИИ не ответил, этот пост пропускаем: {e}")
        return

    choice["_video"] = news_video(choice.get("video_query"))
    text = format_post(choice, item, style)
    candidates = ([item["image"]] if item.get("image") else []) + page_images
    candidates = drop_other_brand_photos(candidates, f"{item['title']} {choice.get('headline') or ''}")
    photos = download_photos(candidates, state.get("photo_hashes", []))
    if not publish(text, photos):
        return

    today = dt.datetime.now(TIMEZONE).strftime("%Y-%m-%d")
    for it in [item] + related:
        state["posted"].append({
            "date": today,
            "link": it["link"],
            "headline": choice.get("headline") if it is item else "",
            "source_title": it["title"],
        })
    state["slots"].append(slot)
    state["photo_hashes"] = (state.get("photo_hashes", []) + [str(fp) for _, _, fp in photos])[-PHOTO_MEMORY:]
    save_state(state)


if __name__ == "__main__":
    main()
