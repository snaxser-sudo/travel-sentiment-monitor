"""RSS fetcher for Russian travel sentiment monitoring."""

import os
import re
import email.utils
from datetime import datetime, timedelta, timezone

import feedparser
import psycopg2
import psycopg2.extras
import requests

MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}

MOSCOW_TZ = timezone(timedelta(hours=3))


def _gnews(query: str) -> str:
    from urllib.parse import quote
    return (
        f"https://news.google.com/rss/search"
        f"?q={quote(query)}&hl=ru&gl=RU&ceid=RU:ru"
    )


FEEDS = [
    {
        "url": _gnews("россияне планируют поехать куда отдыхать 2026"),
        "name": "Google·планы",
        "color": "#0891B2",
        "all_travel": True,
    },
    {
        "url": _gnews("опрос россиян отпуск путешествия настроения 2026"),
        "name": "Google·опросы",
        "color": "#7C3AED",
        "all_travel": True,
    },
    {
        "url": _gnews("популярные направления россияне куда едут рейтинг"),
        "name": "Google·направления",
        "color": "#059669",
        "all_travel": True,
    },
    {
        "url": _gnews("туроператоры спрос прогноз бронирование россияне"),
        "name": "Google·туроп",
        "color": "#D97706",
        "all_travel": True,
    },
    {
        "url": _gnews("авиабилеты цены спрос россияне бронируют летят"),
        "name": "Google·авиа",
        "color": "#DC2626",
        "all_travel": True,
    },
    {
        "url": "https://www.kommersant.ru/RSS/news.xml",
        "name": "Коммерсантъ",
        "color": "#374151",
        "all_travel": False,
        "title_only": True,
    },
    {
        "url": "https://www.vedomosti.ru/rss/news",
        "name": "Ведомости",
        "color": "#475569",
        "all_travel": False,
        "title_only": True,
    },
]

KEYWORDS = [
    "туризм", "туристы", "туристов", "туристам", "туристическ",
    "туроператор", "турагент", "турпоток", "турсезон",
    "путешествия", "путешествие", "путешественник",
    "поездк", "заграниц",
    "выездной туризм", "въездной туризм", "внутренний туризм",
    "путёвка", "путевк", "турист",
    "чартер", "экскурси", "отдыхающ",
    "авиабилет", "авиарейс", "авиаперевозк", "перелёт", "перелет",
    "гостиниц", "курорт", "санаторий",
    "виза", "загранпаспорт",
    "куда поедут", "куда едут",
    "спрос на отдых", "спрос на туризм",
    "настроени россиян", "россияне предпочит",
    "популярные направления", "рейтинг направлений",
]

KEYWORDS_STRICT = [
    "туризм", "туристы", "туристов",
    "туроператор", "турагент", "турпоток",
    "путешествия", "путешествие",
    "выездной туризм", "въездной туризм", "внутренний туризм",
    "авиабилет", "авиарейс",
    "туристическая виза", "туристических виз",
    "курорт", "санаторий",
    "турист",
]

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


def _get_conn():
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL not set. "
            "Create a .env file with DATABASE_URL=postgresql://... "
            "or set the environment variable."
        )
    return psycopg2.connect(url)


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    for ent, ch in [("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"),
                    ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'")]:
        text = text.replace(ent, ch)
    return re.sub(r"\s+", " ", text).strip()


def is_relevant(title: str, summary: str, title_only: bool = False) -> bool:
    if title_only:
        text = title.lower()
        return any(kw in text for kw in KEYWORDS_STRICT)
    text = (title + " " + summary).lower()
    return any(kw in text for kw in KEYWORDS)


def parse_date(entry) -> str:
    for attr in ("published_parsed", "updated_parsed"):
        t = getattr(entry, attr, None)
        if t:
            try:
                dt = datetime(t[0], t[1], t[2], t[3], t[4], t[5], tzinfo=timezone.utc)
                return dt.isoformat()
            except Exception:
                pass
    for attr in ("published", "updated"):
        val = getattr(entry, attr, None)
        if val:
            try:
                dt = email.utils.parsedate_to_datetime(val)
                return dt.isoformat()
            except Exception:
                pass
    return datetime.now(timezone.utc).isoformat()


def init_db() -> None:
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS articles (
                    id           SERIAL PRIMARY KEY,
                    title        TEXT NOT NULL,
                    summary      TEXT,
                    url          TEXT UNIQUE NOT NULL,
                    source       TEXT NOT NULL,
                    source_color TEXT DEFAULT '#4B5563',
                    published_at TEXT NOT NULL,
                    created_at   TIMESTAMPTZ DEFAULT NOW()
                )
            """)
        conn.commit()
    finally:
        conn.close()


def fetch_all_news() -> int:
    init_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    new_count = 0

    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            for feed_info in FEEDS:
                name = feed_info["name"]
                print(f"  → {name}...", end=" ", flush=True)
                try:
                    try:
                        resp = requests.get(feed_info["url"], headers=_HEADERS, timeout=12)
                    except requests.exceptions.SSLError:
                        resp = requests.get(feed_info["url"], headers=_HEADERS,
                                            timeout=12, verify=False)
                    resp.raise_for_status()
                    feed = feedparser.parse(resp.content)
                    added = 0

                    for entry in feed.entries:
                        title = strip_html(entry.get("title", "")).strip()
                        if not title:
                            continue
                        summary = strip_html(
                            entry.get("summary", entry.get("description", ""))
                        )[:500]
                        url = entry.get("link", "").strip()
                        if not url:
                            continue
                        published = parse_date(entry)
                        if published < cutoff:
                            continue
                        if not feed_info["all_travel"] and not is_relevant(
                            title, summary, title_only=feed_info.get("title_only", False)
                        ):
                            continue

                        try:
                            cur.execute(
                                """INSERT INTO articles
                                   (title, summary, url, source, source_color, published_at)
                                   VALUES (%s, %s, %s, %s, %s, %s)
                                   ON CONFLICT (url) DO NOTHING""",
                                (title, summary, url, name, feed_info["color"], published),
                            )
                            if cur.rowcount:
                                added += 1
                                new_count += 1
                        except Exception:
                            conn.rollback()

                    conn.commit()
                    print(f"+{added}")

                except Exception as exc:
                    print(f"ошибка ({exc})")
    finally:
        conn.close()

    return new_count


def get_articles(days: int = 30) -> list[dict]:
    init_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    conn = _get_conn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """SELECT title, summary, url, source, source_color, published_at
                   FROM articles
                   WHERE published_at >= %s
                   ORDER BY published_at DESC""",
                (cutoff,),
            )
            return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def format_date_ru(dt: datetime) -> str:
    return f"{dt.day} {MONTHS_RU[dt.month]} {dt.year}"
