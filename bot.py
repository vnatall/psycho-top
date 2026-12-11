"""PSYCHO · топ урона за неделю -> Discord.

Берёт капты семьи с mitsuki-hub.ru (открытое API), суммирует урон/киллы/капты
каждого игрока за неделю (пн 00:00 – вс 23:59 по Москве) и отправляет в Discord
через вебхук.

Запуск:
  python bot.py                  промежуточный рейтинг за текущую неделю
  python bot.py --final          итоги прошлой недели
  python bot.py --dry-run        только напечатать, ничего не отправлять
  python bot.py --only-if-today  отправлять, только если сегодня были капты

Вебхук берётся из переменной окружения DISCORD_WEBHOOK.
Только стандартная библиотека Python 3.9+, ничего ставить не надо.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ---- настройки -------------------------------------------------------------
SERVER_ID = os.environ.get("SERVER_ID", "ru12")       # ru12 = Boston
SERVER_NAME = os.environ.get("SERVER_NAME", "Boston")
FAMILY_NAME = os.environ.get("FAMILY_NAME", "PSYCHO")
FAMILY_ID = os.environ.get("FAMILY_ID", "1203")       # id семьи на Boston
TOP_N = int(os.environ.get("TOP_N", "15"))
# премии за места (1-е, 2-е, ...); пустой список — без премий
PRIZES = [500_000, 300_000, 200_000, 150_000, 100_000]
API = "https://mitsuki-hub.ru/api/ext-captures"
MSK = timezone(timedelta(hours=3))
# ---------------------------------------------------------------------------

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]
# значки мест 1–15 (как в образце); дальше — по кругу с 4-го
ICONS = ["🥇", "🥈", "🥉", "🔥", "⚡️", "💀", "🎯", "🔥", "🗡️", "⚡️", "🛡️", "🎯", "🔥", "💀", "🗡️"]


def get(path, **params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 psycho-top-bot"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:  # сеть/5xx — пробуем ещё раз
            if attempt == 3:
                raise
            print(f"повтор запроса ({e})", file=sys.stderr)
            time.sleep(5 * (attempt + 1))


def week_bounds(final):
    now = datetime.now(MSK)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    if final:
        monday -= timedelta(days=7)
    return monday, monday + timedelta(days=7)


def fmt(n):
    return f"{n:,}".replace(",", " ")


def collect(start, end):
    base = dict(serverId=SERVER_ID, name=FAMILY_NAME, familyId=FAMILY_ID, period="all")
    start_ms, end_ms = start.timestamp() * 1000, end.timestamp() * 1000

    # 1. список каптов семьи (новые сверху), листаем до начала недели
    caps, cursor = [], None
    while True:
        page = get("/family-captures", **base, **({"cursor": cursor} if cursor else {}))
        items = page.get("captures") or []
        caps += items
        cursor = page.get("nextCursor")
        if not cursor or not items or items[-1]["at"] < start_ms:
            break
    week = [c for c in caps if start_ms <= c["at"] < end_ms]
    ids = [c["id"] for c in week]
    won = {str(c["id"]): bool(c.get("won")) for c in week}

    # 2. подробности каптов (урон каждого игрока), пачками по 50
    details = []
    for i in range(0, len(ids), 50):
        d = get("", serverId=SERVER_ID, captureIds=",".join(ids[i:i + 50]))
        details += list((d.get("captures") or {}).values())
    details = [c for c in details if c.get("status", "finished") == "finished"]

    # старые капты первыми: у игрока остаётся ник из его последнего капта
    details.sort(key=lambda c: c.get("endTime") or c.get("startTime") or 0)
    players, per_day, total, wins = {}, {}, 0, 0
    for c in details:
        w = won.get(str(c["id"]), False)
        wins += w
        t = datetime.fromtimestamp((c.get("endTime") or c.get("startTime")) / 1000, MSK)
        per_day[t.weekday()] = per_day.get(t.weekday(), 0) + 1
        for p in c["players"]:
            if str(p.get("familyId")) != FAMILY_ID:
                continue
            s = str(p["static"])
            a = players.setdefault(s, {"static": s, "damage": 0, "kills": 0, "caps": 0, "wins": 0})
            a["nick"] = p.get("nickname") or p.get("name") or a.get("nick") or s
            a["damage"] += p["damage"]
            a["kills"] += p["kills"]
            a["caps"] += 1
            a["wins"] += w
            total += p["damage"]
    top = sorted(players.values(), key=lambda a: (-a["damage"], -a["kills"]))
    return {"caps": len(details), "wins": wins, "per_day": per_day, "total": total, "top": top}


def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def build_message(final, start, st):
    last = start + timedelta(days=6)
    if start.month == last.month:
        period = f"{start.day}–{last.day} {MONTHS[last.month - 1]}"
    else:
        period = f"{start.day} {MONTHS[start.month - 1]} – {last.day} {MONTHS[last.month - 1]}"
    if final:
        when = "итоги недели"
    else:
        now = datetime.now(MSK)
        when = f"рейтинг на {now.day} {MONTHS[now.month - 1]}"
    n, w = st["caps"], st["wins"]
    head = [
        f"## {FAMILY_NAME} · ТОП‑{TOP_N} ПО УРОНУ",
        f"-# {SERVER_NAME} · {period} · {when}",
        f"{n} {plural(n, 'капт', 'капта', 'каптов')} · {w} {plural(w, 'победа', 'победы', 'побед')}"
        f" · {fmt(st['total'])} урона",
    ]
    blocks = []
    for i, a in enumerate(st["top"][:TOP_N]):
        icon = ICONS[i] if i < len(ICONS) else ICONS[3 + (i - 3) % (len(ICONS) - 3)]
        prize = f" · ${fmt(PRIZES[i])}" if i < len(PRIZES) else ""
        avg = round(a["damage"] / a["caps"]) if a["caps"] else 0
        blocks.append(
            f"{icon} {i + 1:02d} · {a['nick']} #{a['static']}{prize}\n"
            f"Урон {fmt(a['damage'])} · Киллы {a['kills']} · Капты {a['caps']}/{n}"
            f" · Победы {a['wins']}/{a['caps']} · Ср. урон {fmt(avg)}")
    return "\n".join(head) + "\n\n" + "\n\n".join(blocks)


def split(text, limit=2000):
    parts, cur = [], ""
    for block in text.split("\n\n"):
        cand = f"{cur}\n\n{block}" if cur else block
        if len(cand) > limit and cur:
            parts.append(cur)
            cand = block
        cur = cand
    return parts + [cur]


def send(text):
    hook = os.environ.get("DISCORD_WEBHOOK")
    if not hook:
        sys.exit("Нет DISCORD_WEBHOOK — добавьте секрет в настройках репозитория.")
    for part in split(text):
        post(hook, part)


def post(hook, text):
    body = json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode()
    req = urllib.request.Request(hook, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "psycho-top-bot"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("Отправлено, код", r.status)


def main():
    args = set(sys.argv[1:])
    final = "--final" in args
    start, end = week_bounds(final)
    st = collect(start, end)

    if "--only-if-today" in args and datetime.now(MSK).weekday() not in st["per_day"]:
        print("Сегодня каптов не было — ничего не отправляю.")
        return
    if st["caps"] == 0:
        print("За неделю каптов нет — ничего не отправляю.")
        return

    text = build_message(final, start, st)
    print(text)
    if "--dry-run" not in args:
        send(text)


if __name__ == "__main__":
    main()
