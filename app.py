"""Flask app — travel sentiment monitor."""

import json
import os
import sys

from dotenv import load_dotenv
load_dotenv()
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta

from flask import Flask, jsonify, render_template

from fetcher import (
    MONTHS_RU, MOSCOW_TZ,
    fetch_all_news, format_date_ru, get_articles,
)

app = Flask(__name__)
app.config['TEMPLATES_AUTO_RELOAD'] = True

DESTINATIONS = [
    # Зарубежные направления
    "Турция", "Египет", "ОАЭ", "Таиланд", "Индия", "Бали", "Мальдивы",
    "Вьетнам", "Грузия", "Армения", "Азербайджан", "Беларусь", "Казахстан",
    "Китай", "Кипр", "Черногория", "Сербия", "Болгария", "Иран",
    # Российские направления
    "Сочи", "Крым", "Алтай", "Байкал", "Карелия", "Краснодар", "Дагестан",
    "Камчатка", "Санкт-Петербург", "Казань", "Екатеринбург",
]


def parse_dt(iso: str) -> datetime:
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(MOSCOW_TZ)
    except Exception:
        return datetime.now(MOSCOW_TZ)


def format_day_ru(iso_date: str) -> str:
    """'2026-06-28' → '28 июня'"""
    try:
        parts = iso_date.split("-")
        return f"{int(parts[2])} {MONTHS_RU[int(parts[1])]}"
    except Exception:
        return iso_date


def group_articles(articles: list) -> list:
    groups: dict[str, list] = defaultdict(list)
    for a in articles:
        dt = parse_dt(a["published_at"])
        a["time"] = dt.strftime("%H:%M")
        a["date_key"] = format_date_ru(dt)
        a["_sort"] = dt.strftime("%Y-%m-%d")
        groups[a["date_key"]].append(a)
    return sorted(
        groups.items(),
        key=lambda x: x[1][0]["_sort"],
        reverse=True,
    )


def compute_analytics(articles: list) -> dict:
    # Daily counts — fill all 30 days so chart has no gaps
    daily_raw: dict[str, int] = {}
    for a in articles:
        dt = parse_dt(a["published_at"])
        day = dt.strftime("%Y-%m-%d")
        daily_raw[day] = daily_raw.get(day, 0) + 1

    today = datetime.now(MOSCOW_TZ)
    all_days = [
        (today - timedelta(days=i)).strftime("%Y-%m-%d")
        for i in range(29, -1, -1)
    ]
    daily = [{"date": d, "count": daily_raw.get(d, 0)} for d in all_days]

    # Source counts
    src_counts = Counter(a["source"] for a in articles)
    src_colors = {a["source"]: a["source_color"] for a in articles}
    sources_data = [
        {"name": n, "count": c, "color": src_colors.get(n, "#4B5563")}
        for n, c in src_counts.most_common()
    ]

    # Destination mentions in article titles
    dest_counts: Counter = Counter()
    for a in articles:
        t = a["title"].lower()
        for dest in DESTINATIONS:
            if dest.lower() in t:
                dest_counts[dest] += 1
    dest_data = [
        {"name": n, "count": c}
        for n, c in dest_counts.most_common(10)
        if c > 0
    ]

    # Trend: last 7 days vs previous 7 days
    last7 = sum(d["count"] for d in daily[-7:])
    prev7 = sum(d["count"] for d in daily[-14:-7])
    if prev7 == 0:
        trend = "stable"
    elif last7 > prev7 * 1.15:
        trend = "up"
    elif last7 < prev7 * 0.85:
        trend = "down"
    else:
        trend = "stable"

    peak = max(daily, key=lambda x: x["count"], default=None)
    days_covered = sum(1 for d in daily if d["count"] > 0)
    total = len(articles)

    return {
        "daily": daily,
        "sources": sources_data,
        "destinations": dest_data,
        "insights": {
            "total": total,
            "sources_count": len(src_counts),
            "days_covered": days_covered,
            "avg_per_day": round(total / max(days_covered, 1), 1),
            "trend": trend,
            "trend_label": {
                "up": "растёт ↗",
                "down": "снижается ↘",
                "stable": "стабильна →",
            }[trend],
            "peak_date": format_day_ru(peak["date"]) if peak and peak["count"] > 0 else None,
            "peak_count": peak["count"] if peak else 0,
            "top_destination": dest_data[0]["name"] if dest_data else None,
            "top_source": sources_data[0]["name"] if sources_data else None,
            "top_source_count": sources_data[0]["count"] if sources_data else 0,
        },
    }


@app.template_global()
def plural(n, a, b, c):
    mod10, mod100 = n % 10, n % 100
    if mod10 == 1 and mod100 != 11:
        return a
    if mod10 >= 2 and mod10 <= 4 and (mod100 < 10 or mod100 >= 20):
        return b
    return c


@app.route("/")
def index():
    articles = get_articles(days=30)
    groups = group_articles(articles)
    sources = sorted({a["source"] for a in articles})
    source_colors = {a["source"]: a["source_color"] for a in articles}

    now = datetime.now(MOSCOW_TZ)
    last_update = f"{now.day} {MONTHS_RU[now.month]}, {now.strftime('%H:%M')} МСК"

    analytics = compute_analytics(articles)

    return render_template(
        "index.html",
        groups=groups,
        sources=sources,
        source_colors=source_colors,
        total=len(articles),
        last_update=last_update,
        analytics=analytics,
        analytics_json=json.dumps(analytics, ensure_ascii=False),
    )


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    try:
        new_count = fetch_all_news()
        total = len(get_articles(days=30))
        return jsonify({"status": "ok", "new": new_count, "total": total})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 500


if __name__ == "__main__":
    no_fetch = "--no-fetch" in sys.argv
    if not no_fetch:
        print("Загружаю новости из RSS-источников...")
        fetch_all_news()
        print()
    port = int(os.environ.get("PORT", 5001))
    host = "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"
    print(f"Открывайте → http://localhost:{port}\n")
    app.run(debug=False, host=host, port=port, use_reloader=False)
