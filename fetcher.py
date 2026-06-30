"""RSS fetcher for Russian travel sentiment monitoring."""

import re
import sqlite3
import email.utils
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests

DB_PATH = Path(__file__).parent / "data" / "articles.db"

MOSCOW_TZ = timezone(timedelta(hours=3))

MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}

def _gnews(query: str) -> str:
    """Build Google News RSS URL for a search query (Russian)."""
    from urllib.parse import quote
    return (
        f"https://news.google.com/rss/search"
        f"?q={quote(query)}&hl=ru&gl=RU&ceid=RU:ru"
    )


FEEDS = [
    # ── Планы и намерения россиян ──────────────────────────────────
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
    # ── Направления и тренды ───────────────────────────────────────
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
    # ── Авиа и цены ───────────────────────────────────────────────
    {
        "url": _gnews("авиабилеты цены спрос россияне бронируют летят"),
        "name": "Google·авиа",
        "color": "#DC2626",
        "all_travel": True,
    },
    # ── Деловые СМИ (аналитика, статистика) ─────────────────────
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

# Широкие ключевые слова — для Google News (already topic-filtered)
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

# Строгие ключевые слова — только для деловых СМИ с title_only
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


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    for ent, ch in [("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"),
                    ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'")]:
        text = text.replace(ent, ch)
    return re.sub(r"\s+", " ", text).strip()


def is_relevant(title: str, summary: str, title_only: bool = False) -> bool:
    """Check if article is relevant to travel topics.
    title_only=True uses headline only + stricter keyword set.
    """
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
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS articles (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                title        TEXT NOT NULL,
                summary      TEXT,
                url          TEXT UNIQUE NOT NULL,
                source       TEXT NOT NULL,
                source_color TEXT DEFAULT '#4B5563',
                published_at TEXT NOT NULL,
                created_at   TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.commit()


def fetch_all_news() -> int:
    init_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    new_count = 0

    with sqlite3.connect(DB_PATH) as conn:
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
                        title, summary, title_only=feed_info.get("title_only", False)):
                        continue

                    try:
                        conn.execute(
                            """INSERT OR IGNORE INTO articles
                               (title, summary, url, source, source_color, published_at)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            (title, summary, url,
                             name, feed_info["color"], published),
                        )
                        if conn.execute("SELECT changes()").fetchone()[0]:
                            added += 1
                            new_count += 1
                    except Exception:
                        pass

                conn.commit()
                print(f"+{added}")

            except Exception as exc:
                print(f"ошибка ({exc})")

    return new_count


def get_articles(days: int = 30) -> list[dict]:
    init_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT title, summary, url, source, source_color, published_at
               FROM articles
               WHERE published_at >= ?
               ORDER BY published_at DESC""",
            (cutoff,),
        ).fetchall()
    return [dict(r) for r in rows]


def format_date_ru(dt: datetime) -> str:
    return f"{dt.day} {MONTHS_RU[dt.month]} {dt.year}"
