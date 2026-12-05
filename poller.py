"""Відповідає на команди й кнопки за кілька секунд (long polling) і перевіряє особисті алерти.

Особисте: /list /add /remove — свій список у картці; /alert — алерт на ціну; /hold /portfolio — портфель;
/lang — мова (uk/en). Дані зберігаються зашифрованими (userdata.py).
Запускається з кожним щогодинним тіком і сам завершується о :28 за Берліном, зберігши дані,
тож наступний запуск (о :30) підхоплює все без втрат. Логи не містять chat id чи імен.
"""

import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import bot
import card
import design
import insights
import newsflash
import quotes
import userdata

BERLIN = ZoneInfo("Europe/Berlin")
MAX_WATCH, MAX_ALERTS = 8, 15
ALERT_EVERY = 300  # перевірка особистих алертів, секунд
ASK_PER_DAY = 20  # питань до ШІ на день на людину
DIGEST_FROM, DIGEST_TO = (7, 40), (8, 25)  # вікно ранкового зведення (Берлін)
WEEKLY_DAY, WEEKLY_FROM, WEEKLY_TO = 6, (18, 40), (19, 25)  # неділя — підсумок тижня
NEWS_PER_DAY = 6  # не більше прогнозів на новини на день на людину
QUIET = (0, 7)  # з 00:00 до 07:00 (Берлін) новини не надсилаємо — лише записуємо прогноз
NEWS = {"items": [], "seen": []}  # журнал прогнозів на новини (завантажується з гілки data)
PACKS = {
    "crypto": ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "BNB-USD", "DOGE-USD"],
    "stocks": ["ES=F", "NQ=F", "NVDA", "AAPL", "MSFT", "TSLA"],
    "safe": ["GC=F", "SI=F", "CL=F", "DX-Y.NYB", "ES=F", "BTC-USD"],
    "mix": ["BTC-USD", "ETH-USD", "ES=F", "NQ=F", "GC=F", "CL=F", "NVDA"],
}
tg = design.tg
_cache: dict = {}
store = userdata.Store()

T = {
    "uk": {
        "help": ("MARKET PULSE\n\n"
                 "Ціни\n/prices — картка з твоїм списком\n/list — твій список\n"
                 "/add NVDA ETH — додати (до 8)\n/remove NVDA — прибрати\n\n"
                 "Алерти\n/alert BTC < 50000 — повідомити, коли ціна перетне рівень\n"
                 "/alert fear < 10 — коли індекс страху крипти нижче 10\n/alerts — твої алерти\n\n"
                 "Портфель\n/hold BTC 0.05 60000 — кількість і середня ціна купівлі (необов'язково)\n"
                 "/hold BTC 0 — прибрати\n/portfolio — вартість і прибуток\n\n"
                 "Аналітика\nПросто напиши питання — наприклад «чому впав біткоїн?»\n"
                 "/why NVDA — чому актив рухається\n/events — події тижня і як на них зазвичай реагують твої активи\n"
                 "/risk — перевірка ризику портфеля\n/regime — що з чим зараз рухається разом\n"
                 "/digest — ранкове зведення і підсумок тижня в неділю (вкл/викл)\n/moves — сповіщення «чому рухається» (вкл/викл)\n"
                 "/weekly — підсумок тижня зараз\n/news — прогнози на термінові новини (вкл/викл)\n\n"
                 "/site — огляди, прогнози, календар\n/lang — мова: українська / English\n\nНе фінпорада."),
        "site": "Огляди, прогнози, точність прогнозів, календар, індекси страху й алерти — на сайті.",
        "open": "Відкрити сайт", "prices": "Ціни", "refresh": "Оновити", "site_btn": "Сайт",
        "list": "МІЙ СПИСОК", "list_default": "Зараз стандартний список. Додай свої: /add NVDA ETH",
        "added": "Додано: {}", "not_found": "Не знайшов: {}. Спробуй тикер, наприклад NVDA, BTC, GOLD.",
        "full": "У списку максимум 8 активів. Прибери щось: /remove NVDA", "removed": "Прибрано: {}",
        "reset": "Скинути до стандартного", "reset_done": "Список скинуто до стандартного.",
        "rm": "Прибрати {}", "caption": "МІЙ СПИСОК · {} (Берлін)\nНайбільший рух: {}\n\nЗмінити: /add, /remove, /list",
        "alert_usage": "Формат: /alert BTC < 50000 · /alert NVDA > 200 · /alert fear < 10",
        "alert_set": "Алерт: {} {} {} (зараз {}). Повідомлю один раз.", "alerts": "ТВОЇ АЛЕРТИ",
        "no_alerts": "Алертів немає. Приклад: /alert BTC < 50000", "del": "Видалити {}",
        "alert_hit": "АЛЕРТ: {} {} {}\nЗараз: {}", "too_many": "Максимум 15 алертів.",
        "hold_usage": "Формат: /hold BTC 0.05 60000 (кількість, середня ціна — необов'язково). /hold BTC 0 — прибрати.",
        "hold_set": "Портфель: {} — {}{}", "hold_rm": "Прибрано з портфеля: {}",
        "pf": "ПОРТФЕЛЬ", "pf_empty": "Портфель порожній. Додай: /hold BTC 0.05 60000",
        "total": "РАЗОМ", "day": "за день", "pl": "прибуток", "lang": "Мову змінено: українська.",
        "fear": "страх крипти", "deleted": "Алерт видалено.", "move": "Найбільший рух",
        "why_usage": "Формат: /why NVDA (або BTC, GOLD…)", "why_head": "ЧОМУ РУХАЄТЬСЯ {} ({:+.2f}% за день)",
        "why_none": "Не вдалося знайти пояснення. Спробуй пізніше.", "mv_alert": "РІЗКИЙ РУХ: {} {:+.1f}% за день",
        "moves_on": "Сповіщення «чому рухається» увімкнено: напишу, коли актив зі списку чи портфеля різко рухнеться, і поясню чому.",
        "moves_off": "Сповіщення «чому рухається» вимкнено. Увімкнути: /moves on",
        "dg_on": "Ранкове зведення увімкнено: щодня близько 08:00 (Берлін).", "dg_off": "Ранкове зведення вимкнено. Увімкнути: /digest on",
        "ask_limit": "Ліміт питань на сьогодні вичерпано (20). Спробуй завтра.", "ask_err": "Не вдалося відповісти. Спробуй ще раз трохи пізніше.",
        "ask_short": "Напиши питання трохи детальніше, наприклад: «що зараз з біткоїном?»",
        "ev_head": "ПОДІЇ ТИЖНЯ (Берлін)", "ev_none": "Цього тижня важливих подій США немає.",
        "ev_note": "«±» — середній рух у день останніх таких подій; поруч — звичайний день. Це статистика, не прогноз.",
        "risk_head": "ПЕРЕВІРКА РИЗИКУ", "risk_watch": "Портфель порожній, тож рахую для списку з рівними частками. Додай свої: /hold BTC 0.05",
        "regime_head": "РЕЖИМ РИНКУ · що рухається разом", "nodata": "Даних поки немає, спробуй пізніше.",
        "welcome": ("MARKET PULSE — ринок простою мовою.\n\n"
                    "Я пояснюю, чому рухаються ціни, як твої активи зазвичай реагують на новини й події, "
                    "і чесно показую, як часто мої прогнози збуваються — разом із помилками.\n\n"
                    "Що тобі цікавіше? Обери набір — потім його можна змінити (/add, /remove)."),
        "pack_crypto": "Крипта", "pack_stocks": "Акції США", "pack_safe": "Золото, нафта, долар", "pack_mix": "Всього потроху",
        "pack_set": "Готово, твій список: {}.\n\nСпробуй:\n— просто напиши питання, наприклад «що зараз з біткоїном?»\n"
                    "— /events — події тижня і як на них реагують твої активи\n— /help — усе, що я вмію",
        "all_cmds": "Усі можливості",
        "news_on": "Прогнози на термінові новини увімкнено: коли вийде новина, що може рухнути ринок, напишу, що сталося і куди ймовірніше підуть активи.",
        "news_off": "Прогнози на термінові новини вимкнено. Увімкнути: /news on",
    },
    "en": {
        "help": ("MARKET PULSE\n\n"
                 "Prices\n/prices — card with your list\n/list — your list\n"
                 "/add NVDA ETH — add (up to 8)\n/remove NVDA — remove\n\n"
                 "Alerts\n/alert BTC < 50000 — notify when price crosses a level\n"
                 "/alert fear < 10 — when crypto fear index drops below 10\n/alerts — your alerts\n\n"
                 "Portfolio\n/hold BTC 0.05 60000 — amount and average buy price (optional)\n"
                 "/hold BTC 0 — remove\n/portfolio — value and profit\n\n"
                 "Insights\nJust type a question — e.g. “why is bitcoin down?”\n"
                 "/why NVDA — why an asset is moving\n/events — this week's events and how your assets usually react\n"
                 "/risk — portfolio risk check\n/regime — what is moving together now\n"
                 "/digest — morning briefing and Sunday weekly recap (on/off)\n/moves — “why it's moving” alerts (on/off)\n"
                 "/weekly — weekly recap now\n/news — breaking-news forecasts (on/off)\n\n"
                 "/site — reviews, forecasts, calendar\n/lang — language: українська / English\n\nNot financial advice."),
        "site": "Reviews, forecasts, forecast accuracy, calendar, fear indexes and alerts are on the site.",
        "open": "Open site", "prices": "Prices", "refresh": "Refresh", "site_btn": "Site",
        "list": "MY LIST", "list_default": "Using the default list. Add yours: /add NVDA ETH",
        "added": "Added: {}", "not_found": "Not found: {}. Try a ticker like NVDA, BTC, GOLD.",
        "full": "Max 8 assets in the list. Remove one: /remove NVDA", "removed": "Removed: {}",
        "reset": "Reset to default", "reset_done": "List reset to default.",
        "rm": "Remove {}", "caption": "MY LIST · {} (Berlin)\nBiggest move: {}\n\nEdit: /add, /remove, /list",
        "alert_usage": "Format: /alert BTC < 50000 · /alert NVDA > 200 · /alert fear < 10",
        "alert_set": "Alert: {} {} {} (now {}). I'll notify you once.", "alerts": "YOUR ALERTS",
        "no_alerts": "No alerts. Example: /alert BTC < 50000", "del": "Delete {}",
        "alert_hit": "ALERT: {} {} {}\nNow: {}", "too_many": "Max 15 alerts.",
        "hold_usage": "Format: /hold BTC 0.05 60000 (amount, average price optional). /hold BTC 0 — remove.",
        "hold_set": "Portfolio: {} — {}{}", "hold_rm": "Removed from portfolio: {}",
        "pf": "PORTFOLIO", "pf_empty": "Portfolio is empty. Add: /hold BTC 0.05 60000",
        "total": "TOTAL", "day": "today", "pl": "profit", "lang": "Language changed: English.",
        "fear": "crypto fear", "deleted": "Alert deleted.", "move": "Biggest move",
        "why_usage": "Format: /why NVDA (or BTC, GOLD…)", "why_head": "WHY {} IS MOVING ({:+.2f}% today)",
        "why_none": "Couldn't find an explanation. Try later.", "mv_alert": "SHARP MOVE: {} {:+.1f}% today",
        "moves_on": "“Why it's moving” alerts on: I'll tell you when an asset in your list or portfolio moves sharply, and why.",
        "moves_off": "“Why it's moving” alerts off. Turn on: /moves on",
        "dg_on": "Morning briefing on: daily around 08:00 (Berlin).", "dg_off": "Morning briefing off. Turn on: /digest on",
        "ask_limit": "Daily question limit reached (20). Try tomorrow.", "ask_err": "Couldn't answer. Please try again a bit later.",
        "ask_short": "Please ask in a bit more detail, e.g. “what's going on with bitcoin?”",
        "ev_head": "THIS WEEK'S EVENTS (Berlin)", "ev_none": "No major US events this week.",
        "ev_note": "“±” is the average move on the day of recent such events; next to it — a normal day. Statistics, not a forecast.",
        "risk_head": "RISK CHECK", "risk_watch": "Portfolio is empty, so I use your list with equal weights. Add yours: /hold BTC 0.05",
        "regime_head": "MARKET REGIME · what moves together", "nodata": "No data yet, try later.",
        "welcome": ("MARKET PULSE — the market in plain words.\n\n"
                    "I explain why prices move, how your assets usually react to news and events, "
                    "and honestly show how often my forecasts come true — misses included.\n\n"
                    "What are you most interested in? Pick a set — you can change it later (/add, /remove)."),
        "pack_crypto": "Crypto", "pack_stocks": "US stocks", "pack_safe": "Gold, oil, dollar", "pack_mix": "A bit of everything",
        "pack_set": "Done, your list: {}.\n\nTry:\n— just type a question, e.g. “what's going on with bitcoin?”\n"
                    "— /events — this week's events and how your assets react\n— /help — everything I can do",
        "all_cmds": "All features",
        "news_on": "Breaking-news forecasts on: when market-moving news comes out, I'll tell you what happened and where assets are likely to go.",
        "news_off": "Breaking-news forecasts off. Turn on: /news on",
    },
}


def lang_of(cid) -> str:
    return store.user(cid).get("lang", "uk")


def t(cid, key, *args) -> str:
    s = T[lang_of(cid)][key]
    return s.format(*args) if args else s


def cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


def panel():
    """Загальна панель (для індикаторів на картці)."""
    def f():
        text, markup = bot.build_panel(datetime.now(timezone.utc))
        return text, markup, list(bot.LAST_ROWS)
    return cached("panel", 120, f)


def send(cid, text, markup=None, parse_html=False):
    p = {"chat_id": cid, "text": text, "disable_web_page_preview": True}
    if parse_html:
        p["parse_mode"] = "HTML"
    if markup:
        p["reply_markup"] = markup
    return tg("sendMessage", **p)


def site_kb(cid):
    return {"inline_keyboard": [[design.app_button(t(cid, "open"))], [{"text": t(cid, "prices"), "callback_data": "prices"}]]}


# ---------------------------------------------------------------- особистий список і картка
def watch(cid) -> list[str]:
    return store.user(cid).get("watch") or list(quotes.DEFAULT)


def personal_rows(cid):
    lang = lang_of(cid)
    rows = []
    for sym in watch(cid)[:MAX_WATCH]:
        try:
            p, c = quotes.quote(sym)
        except Exception as e:  # noqa: BLE001
            design.log(f"[poller] quote {sym}: {str(e)[:80]}")
            continue
        name = quotes.label(sym, "uk")  # картка сама перекладає назви
        card.YF[name] = sym
        rows.append((name, p, c, card.spark(name)))
    return rows, lang


def personal_card(cid):
    rows, lang = personal_rows(cid)
    text, _, _ = panel()
    now_utc = datetime.now(timezone.utc)
    markets = bot.open_markets(now_utc)
    if lang == "en":
        status = "Open: " + ", ".join({"Азія": "Asia", "Європа": "Europe", "США": "US"}.get(m, m) for m in markets) \
            if markets else "Markets closed · crypto 24/7"
        sub = f"{now_utc.astimezone(BERLIN):%d.%m.%Y · %H:%M} Berlin"
    else:
        status = "Відкриті: " + ", ".join(markets) if markets else "Біржі закриті · крипта 24/7"
        sub = f"{now_utc.astimezone(BERLIN):%d.%m.%Y · %H:%M} Берлін"
    png = card.render(rows, design.gauges_from(text), sub, status, lang)
    if rows:
        m = max(rows, key=lambda r: abs(r[2]))
        move = f"{card.tr(m[0], lang)} {m[2]:+.2f}%"
    else:
        move = "—"
    cap = t(cid, "caption", f"{datetime.now(BERLIN):%d.%m %H:%M}", move)
    kb = {"inline_keyboard": [[{"text": t(cid, "refresh"), "callback_data": "card:refresh"},
                               design.app_button(t(cid, "site_btn"))]]}
    return png, cap, kb


def do_prices(cid, *_):
    tg("sendChatAction", chat_id=cid, action="upload_photo")
    png, cap, kb = personal_card(cid)
    tg("sendPhoto", files={"photo": ("pulse.png", png, "image/png")}, chat_id=cid, caption=cap, reply_markup=kb)


def do_list(cid, *_):
    u = store.user(cid)
    syms = watch(cid)
    lines = [t(cid, "list")]
    for i, s in enumerate(syms, 1):
        try:
            p, c = quotes.quote(s)
            lines.append(f"{i:02d}  {quotes.label(s, lang_of(cid))}  {quotes.money(s, p)}  {c:+.2f}%")
        except Exception:  # noqa: BLE001
            lines.append(f"{i:02d}  {quotes.label(s, lang_of(cid))}")
    if not u.get("watch"):
        lines += ["", t(cid, "list_default")]
    kb = [[{"text": t(cid, "rm", quotes.label(s, lang_of(cid))), "callback_data": "rm:" + s}] for s in syms]
    kb.append([{"text": t(cid, "reset"), "callback_data": "reset"}, {"text": t(cid, "prices"), "callback_data": "prices"}])
    send(cid, "\n".join(lines), {"inline_keyboard": kb})


def do_add(cid, args):
    if not args:
        send(cid, "/add NVDA ETH GOLD")
        return
    u = store.user(cid)
    cur = u.get("watch") or []
    added, missing = [], []
    for a in args:
        if len(cur) >= MAX_WATCH:
            send(cid, t(cid, "full"))
            break
        r = quotes.resolve(a)
        if not r:
            missing.append(a)
        elif r[0] not in cur:
            cur.append(r[0])
            added.append(quotes.label(r[0], lang_of(cid)))
    u["watch"] = cur
    store.touch()
    msg = []
    if added:
        msg.append(t(cid, "added", ", ".join(added)))
    if missing:
        msg.append(t(cid, "not_found", ", ".join(missing)))
    send(cid, "\n".join(msg) or t(cid, "list_default"),
         {"inline_keyboard": [[{"text": t(cid, "prices"), "callback_data": "prices"}]]})


def remove_sym(cid, key: str) -> str | None:
    u = store.user(cid)
    cur = u.get("watch") or list(quotes.DEFAULT)
    k = key.upper()
    for s in cur:
        if k in (s.upper(), quotes.label(s, "uk").upper(), quotes.label(s, "en").upper(), s.replace("-USD", "").upper()):
            cur.remove(s)
            u["watch"] = cur
            store.touch()
            return quotes.label(s, lang_of(cid))
    return None


def do_remove(cid, args):
    done = [x for x in (remove_sym(cid, a) for a in args) if x]
    send(cid, t(cid, "removed", ", ".join(done)) if done else t(cid, "not_found", " ".join(args) or "—"))


# ---------------------------------------------------------------- алерти
def fear_now() -> float:
    import extras
    return cached("fng", 600, lambda: float(extras.fear_greed()[0]))


def do_alert(cid, args):
    raw = " ".join(args)
    m = re.match(r"^\s*([A-Za-zА-Яа-яІіЇїЄєҐґ0-9&.^=\-]+)\s*([<>])?\s*\$?([\d\s.,]+)\s*$", raw)
    if not m:
        send(cid, t(cid, "alert_usage"))
        return
    key, op, val = m.group(1), m.group(2), float(m.group(3).replace(" ", "").replace(",", "."))
    u = store.user(cid)
    alerts = u.setdefault("alerts", [])
    if len(alerts) >= MAX_ALERTS:
        send(cid, t(cid, "too_many"))
        return
    if key.lower() in ("fear", "страх", "fng"):
        sym, name, now = "FNG", t(cid, "fear"), fear_now()
        now_txt = f"{now:.0f}"
    else:
        r = quotes.resolve(key)
        if not r:
            send(cid, t(cid, "not_found", key))
            return
        sym, name = r[0], quotes.label(r[0], lang_of(cid))
        now = quotes.quote(sym)[0]
        now_txt = quotes.money(sym, now)
    op = op or (">" if val > now else "<")
    alerts.append({"id": int(time.time() * 1000) % 10_000_000, "sym": sym, "op": op, "val": val})
    store.touch()
    shown = f"{val:g}" if sym == "FNG" else quotes.money(sym, val)
    send(cid, t(cid, "alert_set", name, op, shown, now_txt),
         {"inline_keyboard": [[{"text": t(cid, "alerts"), "callback_data": "alerts"}]]})


def alert_name(cid, a) -> str:
    return t(cid, "fear") if a["sym"] == "FNG" else quotes.label(a["sym"], lang_of(cid))


def alert_val(a) -> str:
    return f"{a['val']:g}" if a["sym"] == "FNG" else quotes.money(a["sym"], a["val"])


def do_alerts(cid, *_):
    alerts = store.user(cid).get("alerts") or []
    if not alerts:
        send(cid, t(cid, "no_alerts"))
        return
    lines = [t(cid, "alerts")] + [f"{i}. {alert_name(cid, a)} {a['op']} {alert_val(a)}" for i, a in enumerate(alerts, 1)]
    kb = [[{"text": t(cid, "del", i), "callback_data": f"delal:{a['id']}"}] for i, a in enumerate(alerts, 1)]
    send(cid, "\n".join(lines), {"inline_keyboard": kb})


def check_alerts():
    for cid, u in list(store.data.items()):
        alerts = u.get("alerts") or []
        keep = []
        for a in alerts:
            try:
                now = fear_now() if a["sym"] == "FNG" else quotes.quote(a["sym"], ttl=120)[0]
            except Exception:  # noqa: BLE001
                keep.append(a)
                continue
            hit = now < a["val"] if a["op"] == "<" else now > a["val"]
            if not hit:
                keep.append(a)
                continue
            now_txt = f"{now:.0f}" if a["sym"] == "FNG" else quotes.money(a["sym"], now)
            try:
                send(cid, t(cid, "alert_hit", alert_name(cid, a), a["op"], alert_val(a), now_txt),
                     {"inline_keyboard": [[{"text": t(cid, "prices"), "callback_data": "prices"}]]})
            except Exception as e:  # noqa: BLE001
                design.log(f"[poller] alert send: {str(e)[:80]}")
                keep.append(a)
        if len(keep) != len(alerts):
            u["alerts"] = keep
            store.touch()


# ---------------------------------------------------------------- портфель
def num(s: str) -> float:
    return float(s.replace(" ", "").replace(",", ".").lstrip("$"))


def do_hold(cid, args):
    try:
        key, qty = args[0], num(args[1])
        avg = num(args[2]) if len(args) > 2 else None
    except Exception:  # noqa: BLE001
        send(cid, t(cid, "hold_usage"))
        return
    r = quotes.resolve(key)
    if not r:
        send(cid, t(cid, "not_found", key))
        return
    sym = r[0]
    pf = store.user(cid).setdefault("pf", {})
    name = quotes.label(sym, lang_of(cid))
    if qty <= 0:
        pf.pop(sym, None)
        store.touch()
        send(cid, t(cid, "hold_rm", name))
        return
    pf[sym] = {"qty": qty, "avg": avg}
    store.touch()
    send(cid, t(cid, "hold_set", name, f"{qty:g}", f" @ {quotes.money(sym, avg)}" if avg else ""),
         {"inline_keyboard": [[{"text": t(cid, "pf"), "callback_data": "pf"}]]})


def do_portfolio(cid, *_):
    pf = store.user(cid).get("pf") or {}
    if not pf:
        send(cid, t(cid, "pf_empty"))
        return
    rows, total, total_prev, cost, cost_val = [], 0.0, 0.0, 0.0, 0.0
    for sym, h in pf.items():
        try:
            p, c = quotes.quote(sym)
        except Exception:  # noqa: BLE001
            continue
        val = p * h["qty"]
        prev = val / (1 + c / 100)
        total += val
        total_prev += prev
        pl = ""
        if h.get("avg"):
            cost += h["avg"] * h["qty"]
            cost_val += val
            pl = f"{(p / h['avg'] - 1) * 100:+.1f}%"
        rows.append((quotes.label(sym, lang_of(cid))[:9], f"{h['qty']:g}"[:9], "$" + quotes.fmt(val), f"{c:+.2f}%", pl))
    day = total - total_prev
    head = f"{t(cid, 'pf')} · {datetime.now(BERLIN):%d.%m %H:%M}"
    body = [f"{a:<9} {b:>9} {v:>10} {d:>7} {e:>7}" for a, b, v, d, e in rows]
    sign = "-" if day < 0 else "+"
    foot = [f"{t(cid, 'total')}: ${quotes.fmt(total)}",
            f"{t(cid, 'day')}: {sign}${quotes.fmt(abs(day))} ({(total / total_prev - 1) * 100 if total_prev else 0:+.2f}%)"]
    if cost:
        pl = cost_val - cost
        foot.append(f"{t(cid, 'pl')}: {'-' if pl < 0 else '+'}${quotes.fmt(abs(pl))} ({(cost_val / cost - 1) * 100:+.1f}%)")
    text = f"<b>{html.escape(head)}</b>\n<pre>{html.escape(chr(10).join(body))}</pre>\n" + html.escape("\n".join(foot))
    send(cid, text, {"inline_keyboard": [[{"text": t(cid, "refresh"), "callback_data": "pf"}]]}, parse_html=True)


# ---------------------------------------------------------------- аналітика
def typing(cid):
    try:
        tg("sendChatAction", chat_id=cid, action="typing")
    except Exception:  # noqa: BLE001
        pass


def holdings_of(cid) -> dict:
    """{символ: вартість $} з портфеля; порожньо, якщо портфеля немає."""
    out = {}
    for sym, h in (store.user(cid).get("pf") or {}).items():
        try:
            out[sym] = quotes.quote(sym)[0] * h["qty"]
        except Exception:  # noqa: BLE001
            pass
    return out


def my_syms(cid) -> list[str]:
    return list(dict.fromkeys(watch(cid) + list((store.user(cid).get("pf") or {}).keys())))


DAYS = {"uk": ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"], "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]}


def when(ts, lang) -> str:
    dt = datetime.fromtimestamp(ts, BERLIN)
    return f"{DAYS[lang][dt.weekday()]} {dt:%d.%m %H:%M}"


def do_why(cid, args):
    if not args:
        send(cid, t(cid, "why_usage"))
        return
    r = quotes.resolve(args[0])
    if not r:
        send(cid, t(cid, "not_found", args[0]))
        return
    typing(cid)
    sym = r[0]
    _, chg = quotes.quote(sym)
    why = insights.explain_move(sym, chg, lang_of(cid))
    head = t(cid, "why_head", quotes.label(sym, lang_of(cid)), chg)
    send(cid, f"{head}\n\n{why or t(cid, 'why_none')}")


def toggle(cid, args, key, on_msg, off_msg, default=True):
    u = store.user(cid)
    cur = u.get(key, default)
    if args and args[0].lower() in ("on", "вкл", "1", "так", "yes"):
        cur = True
    elif args and args[0].lower() in ("off", "викл", "0", "ні", "no"):
        cur = False
    else:
        cur = not cur
    u[key] = cur
    store.touch()
    send(cid, t(cid, on_msg if cur else off_msg))


def do_moves(cid, args):
    toggle(cid, args, "moves", "moves_on", "moves_off")


def do_digest(cid, args):
    toggle(cid, args, "digest", "dg_on", "dg_off")


def user_reactions(group: str, syms: list[str]) -> dict:
    sd = insights.site_data()
    base = dict((sd.get("reactions") or {}).get(group) or {})
    dates = (sd.get("evdates") or {}).get(group) or []
    for s in syms:
        if s not in base and dates:
            r = insights.cached(f"re:{group}:{s}", 6 * 3600, lambda s=s: insights.reaction(s, dates))
            if r:
                base[s] = r
    return base


def do_events(cid, *_):
    typing(cid)
    lang = lang_of(cid)
    evs = insights.week_events(lang)
    if not evs:
        send(cid, t(cid, "ev_none"))
        return
    syms = my_syms(cid)
    lines, seen = [f"<b>{t(cid, 'ev_head')}</b>"], set()
    for e in evs[:12]:
        fc = " · ".join(x for x in [(("прогноз " if lang == "uk" else "forecast ") + e["forecast"]) if e.get("forecast") else "",
                                    (("було " if lang == "uk" else "prev ") + e["previous"]) if e.get("previous") else ""] if x)
        lines.append(f"\n<b>{when(e['ts'], lang)}</b> {html.escape(e['title'] or '')}" + (f"\n{html.escape(fc)}" if fc else ""))
        g = e.get("group")
        if g and g not in seen:
            seen.add(g)
            rs = user_reactions(g, syms)
            pick = [s for s in syms if s in rs][:4] or list(rs)[:3]
            for s in pick:
                lines.append("   " + html.escape(insights.reaction_line(s, rs[s], lang)))
            sp = (insights.site_data().get("surprise") or {}).get(g) or {}
            sp_pick = [s for s in pick if s in sp] or list(sp)[:2]
            if sp_pick:
                lines.append("   <i>" + ("якщо вийде вище / нижче прогнозу:" if lang == "uk" else "if above / below forecast:") + "</i>")
                for s in sp_pick[:3]:
                    lines.append("   " + html.escape(insights.surprise_line(s, sp[s], lang)))
    lines.append("\n" + html.escape(t(cid, "ev_note")))
    send(cid, "\n".join(lines), parse_html=True)


def do_risk(cid, *_):
    typing(cid)
    lang = lang_of(cid)
    hold = holdings_of(cid)
    pre = ""
    if not hold:
        hold = {s: 1000.0 for s in watch(cid)}
        pre = t(cid, "risk_watch") + "\n\n"
    notes = []
    for e in insights.week_events(lang):
        g = e.get("group")
        if not g:
            continue
        rs = user_reactions(g, list(hold))
        big = [s for s in hold if s in rs and rs[s]["normal"] and rs[s]["avg_abs"] / rs[s]["normal"] >= 1.3]
        if big:
            names = ", ".join(f"{quotes.label(s, lang)} ±{rs[s]['avg_abs']:.1f}%" for s in big[:3])
            notes.append((f"{when(e['ts'], lang)} {e['title']}: у такі дні {names} — більше, ніж зазвичай." if lang == "uk"
                          else f"{when(e['ts'], lang)} {e['title']}: on such days {names} — more than usual."))
    body = insights.risk(hold, lang, notes[:3])
    send(cid, f"<b>{t(cid, 'risk_head')}</b>\n\n{html.escape(pre + body)}", parse_html=True)


def do_regime(cid, *_):
    lang = lang_of(cid)
    rg = insights.site_data().get("regime") or []
    if not rg:
        send(cid, t(cid, "nodata"))
        return
    send(cid, t(cid, "regime_head") + "\n\n" + "\n".join("— " + r[lang] for r in rg) + "\n\n" + insights.REGIME_NOTE[lang])


def do_ask(cid, question: str):
    u = store.user(cid)
    today = f"{datetime.now(BERLIN):%Y-%m-%d}"
    day, n = (u.get("ask") or [today, 0])
    if day != today:
        n = 0
    if n >= ASK_PER_DAY:
        send(cid, t(cid, "ask_limit"))
        return
    if len(question) < 4:
        send(cid, t(cid, "ask_short"))
        return
    typing(cid)
    try:
        hist = [h for h in (u.get("hist") or []) if time.time() - h[2] < 3 * 3600]
        ans = insights.ask(question[:600], watch(cid), lang_of(cid), holdings_of(cid), hist)
    except Exception as e:  # noqa: BLE001
        design.log(f"[poller] ask: {str(e)[:120]}")
        send(cid, t(cid, "ask_err"))
        return
    u["ask"] = [today, n + 1]
    u["hist"] = (hist + [[question[:300], (ans or "")[:500], int(time.time())]])[-4:]
    store.touch()
    send(cid, design.strip_emoji(ans) or t(cid, "ask_err"))


def check_moves():
    """Різкий рух активу зі списку/портфеля -> коротке пояснення причини (раз на кожен новий поріг за день)."""
    today = f"{datetime.now(BERLIN):%Y-%m-%d}"
    for cid, u in list(store.data.items()):
        if not u.get("moves", True) or not u.get("lang") or u.get("off"):
            continue
        mv = u.setdefault("mv", {})
        for sym in my_syms(cid):
            try:
                _, chg = quotes.quote(sym, ttl=240)
            except Exception:  # noqa: BLE001
                continue
            b = insights.move_bucket(sym, chg)
            day, last = mv.get(sym, ["", 0])
            if day != today:
                last = 0
            if b == 0 or abs(b) <= abs(last) and (b > 0) == (last > 0):
                continue
            lang = lang_of(cid)
            why = insights.explain_move(sym, chg, lang)
            try:
                send(cid, t(cid, "mv_alert", quotes.label(sym, lang), chg) + ("\n\n" + why if why else ""),
                     {"inline_keyboard": [[{"text": t(cid, "prices"), "callback_data": "prices"}]]})
                mv[sym] = [today, b]
                store.touch()
            except Exception as e:  # noqa: BLE001
                if "blocked" in str(e) or "deactivated" in str(e) or "chat not found" in str(e):
                    u["off"] = True  # бот заблокований — більше не пишемо, поки людина не напише сама
                    store.touch()
                    break
                design.log(f"[poller] move send: {str(e)[:80]}")


def check_digest():
    now = datetime.now(BERLIN)
    if not (DIGEST_FROM <= (now.hour, now.minute) < DIGEST_TO):
        return
    today = f"{now:%Y-%m-%d}"
    for cid, u in list(store.data.items()):
        if not u.get("digest", True) or not u.get("lang") or u.get("dg") == today or u.get("off"):
            continue
        try:
            text = insights.digest(watch(cid), lang_of(cid), holdings_of(cid))
            send(cid, text, {"inline_keyboard": [[design.app_button(t(cid, "open"))]]}, parse_html=True)
        except Exception as e:  # noqa: BLE001
            design.log(f"[poller] digest: {str(e)[:120]}")
        u["dg"] = today
        store.touch()


def do_weekly(cid, *_):
    typing(cid)
    send(cid, insights.weekly(watch(cid), lang_of(cid), store.user(cid).get("pf")), parse_html=True)


def check_weekly():
    now = datetime.now(BERLIN)
    if now.weekday() != WEEKLY_DAY or not (WEEKLY_FROM <= (now.hour, now.minute) < WEEKLY_TO):
        return
    today = f"{now:%Y-%m-%d}"
    for cid, u in list(store.data.items()):
        if not u.get("digest", True) or not u.get("lang") or u.get("wk") == today or u.get("off"):
            continue
        try:
            send(cid, insights.weekly(watch(cid), lang_of(cid), u.get("pf")), parse_html=True)
        except Exception as e:  # noqa: BLE001
            if "blocked" in str(e) or "deactivated" in str(e):
                u["off"] = True
            design.log(f"[poller] weekly: {str(e)[:120]}")
        u["wk"] = today
        store.touch()


def owner_id() -> str:
    return (os.environ.get("TELEGRAM_CHAT_ID", "").split(",") or [""])[0].strip()


def do_admin(cid, *_):
    """Статистика лише для власника бота."""
    if str(cid) != owner_id():
        send(cid, t(cid, "help"), site_kb(cid))
        return
    today = datetime.now(BERLIN).date()
    users = [u for u in store.data.values() if u.get("lang")]

    def days_ago(u):
        try:
            return (today - datetime.strptime(u.get("seen", ""), "%Y-%m-%d").date()).days
        except ValueError:
            return 999
    asks = sum(u["ask"][1] for u in users if (u.get("ask") or ["", 0])[0] == f"{today:%Y-%m-%d}")
    top = {}
    for u in users:
        for sym in u.get("watch") or []:
            top[sym] = top.get(sym, 0) + 1
    lines = [
        "АДМІН · MARKET PULSE",
        f"Користувачів: {len(users)} · активних сьогодні: {sum(days_ago(u) == 0 for u in users)} · за 7 днів: {sum(days_ago(u) < 7 for u in users)}",
        f"Заблокували бота: {sum(1 for u in users if u.get('off'))}",
        f"Ранкове зведення увімкнено: {sum(1 for u in users if u.get('digest', True))} · сповіщення про рухи: {sum(1 for u in users if u.get('moves', True))}",
        f"Питань до ШІ сьогодні: {asks} (ліміт {ASK_PER_DAY} на людину)",
        f"Алертів на ціну: {sum(len(u.get('alerts') or []) for u in users)} · портфелів: {sum(1 for u in users if u.get('pf'))}",
        "Найпопулярніші активи: " + (", ".join(f"{quotes.label(k, 'uk')} {v}" for k, v in sorted(top.items(), key=lambda x: -x[1])[:6]) or "—"),
    ]
    acc = (insights.site_data().get("accuracy") or {})
    m, b = acc.get("month") or {}, (acc.get("base") or {})
    if m.get("total"):
        lines.append(f"Точність прогнозів за 30 днів: {m['hits']}/{m['total']}"
                     + (f" · проста стратегія: {b['simple']['hits']}/{b['simple']['total']}" if (b.get("simple") or {}).get("total") else ""))
    send(cid, "\n".join(lines))


def news_targets():
    """Хто отримує прогнози на новини зараз (з урахуванням нічної тиші й денного ліміту)."""
    now = datetime.now(BERLIN)
    if QUIET[0] <= now.hour < QUIET[1]:
        return []
    today = f"{now:%Y-%m-%d}"
    out = []
    for cid, u in list(store.data.items()):
        if not u.get("lang") or u.get("off") or not u.get("news", True):
            continue
        day, n = u.get("nw") or ["", 0]
        if day == today and n >= NEWS_PER_DAY:
            continue
        out.append((cid, u, today, n if day == today else 0))
    return out


def check_news():
    """Термінові новини -> прогноз по активах -> повідомлення; через 4 год — перевірка."""
    changed = []
    known = {it["id"] for it in NEWS["items"]}
    for c in newsflash.pick(newsflash.scan(NEWS)):
        if newsflash.extras.h(c["title"])[:10] in known:
            continue
        item = newsflash.forecast(c)
        if not item:
            continue
        NEWS["items"].append(item)
        known.add(item["id"])
        changed.append("прогноз: " + item["title"][:60])
        for cid, u, today, n in news_targets():
            try:
                send(cid, newsflash.message(item, lang_of(cid), my_syms(cid)), parse_html=True)
                u["nw"] = [today, n + 1]
                u["nf"] = ((u.get("nf") or []) + [item["id"]])[-20:]
                store.touch()
            except Exception as e:  # noqa: BLE001
                if "blocked" in str(e) or "deactivated" in str(e):
                    u["off"] = True
                    store.touch()
                design.log(f"[poller] news send: {str(e)[:100]}")
    for item in newsflash.evaluate(NEWS):
        changed.append("перевірка: " + item["title"][:60])
        targets = {str(cid) for cid, *_ in news_targets()}
        for cid, u in list(store.data.items()):
            if item["id"] in (u.get("nf") or []) and str(cid) in targets:
                try:
                    send(cid, newsflash.result_message(item, lang_of(cid)), parse_html=True)
                except Exception as e:  # noqa: BLE001
                    design.log(f"[poller] news result: {str(e)[:100]}")
    if changed:
        newsflash.save(NEWS, "; ".join(changed)[:180])


# ---------------------------------------------------------------- решта
def do_start(cid, *_, first=False):
    u = store.user(cid)
    if first or (not u.get("watch") and not u.get("onb")):
        u["onb"] = 1
        store.touch()
        kb = {"inline_keyboard": [
            [{"text": t(cid, "pack_crypto"), "callback_data": "pack:crypto"}, {"text": t(cid, "pack_stocks"), "callback_data": "pack:stocks"}],
            [{"text": t(cid, "pack_safe"), "callback_data": "pack:safe"}, {"text": t(cid, "pack_mix"), "callback_data": "pack:mix"}],
            [{"text": t(cid, "all_cmds"), "callback_data": "help"}],
        ]}
        send(cid, t(cid, "welcome"), kb)
        return
    send(cid, t(cid, "help"), site_kb(cid))


def do_help(cid, *_):
    send(cid, t(cid, "help"), site_kb(cid))


def do_site(cid, *_):
    send(cid, t(cid, "site"), site_kb(cid))


def do_lang(cid, args):
    u = store.user(cid)
    u["lang"] = args[0].lower()[:2] if args and args[0].lower()[:2] in ("uk", "en", "ua") else ("en" if u.get("lang", "uk") == "uk" else "uk")
    if u["lang"] == "ua":
        u["lang"] = "uk"
    store.touch()
    send(cid, t(cid, "lang"), site_kb(cid))


COMMANDS = {
    "start": do_start, "help": do_help, "prices": do_prices, "price": do_prices, "list": do_list,
    "add": do_add, "remove": do_remove, "rm": do_remove, "alert": do_alert, "alerts": do_alerts,
    "hold": do_hold, "portfolio": do_portfolio, "pf": do_portfolio, "site": do_site, "app": do_site,
    "lang": do_lang, "report": do_site, "forecast": do_site, "ai": do_site, "fear": do_site,
    "why": do_why, "events": do_events, "risk": do_risk, "regime": do_regime, "digest": do_digest, "moves": do_moves,
    "ask": lambda cid, args: do_ask(cid, " ".join(args)),
    "admin": lambda cid, args: do_admin(cid, args), "weekly": lambda cid, args: do_weekly(cid, args),
    "news": lambda cid, args: toggle(cid, args, "news", "news_on", "news_off"),
}


def on_message(msg):
    cid = msg["chat"]["id"]
    if store.user(cid).pop("off", None):  # знову пише — значить розблокував
        store.touch()
    today = f"{datetime.now(BERLIN):%Y-%m-%d}"
    if store.user(cid).get("seen") != today:
        store.user(cid)["seen"] = today
        store.touch()
    if "lang" not in store.user(cid):  # перша взаємодія — мова з налаштувань Telegram
        code = ((msg.get("from") or {}).get("language_code") or "uk")[:2]
        store.user(cid)["lang"] = "uk" if code in ("uk", "ru", "be") else "en"
        store.touch()
    text = (msg.get("text") or "").strip()
    if not text:
        do_start(cid)
        return
    if not text.startswith("/"):  # звичайне питання — відповідає ШІ
        do_ask(cid, text)
        return
    parts = text[1:].split()
    cmd = parts[0].split("@")[0].lower()
    COMMANDS.get(cmd, do_start)(cid, parts[1:])


def on_callback(cq):
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    cid = msg.get("chat", {}).get("id")
    mid = msg.get("message_id")
    try:
        tg("answerCallbackQuery", callback_query_id=cq["id"], text="…" if "refresh" in data else "")
    except Exception:  # noqa: BLE001
        pass
    if cid is None:
        return
    if data == "refresh":  # кнопка на закріпленій загальній панелі
        _cache.clear()
        bot.update_panel([str(cid)])
    elif data in ("card:refresh",) or data.startswith("cat:"):
        png, cap, kb = personal_card(cid)
        tg("editMessageMedia", files={"card": ("pulse.png", png, "image/png")}, chat_id=cid, message_id=mid,
           media={"type": "photo", "media": "attach://card", "caption": cap}, reply_markup=kb)
    elif data.startswith("rm:"):
        name = remove_sym(cid, data[3:])
        if name:
            send(cid, t(cid, "removed", name))
        do_list(cid)
    elif data == "reset":
        store.user(cid).pop("watch", None)
        store.touch()
        send(cid, t(cid, "reset_done"))
    elif data.startswith("delal:"):
        u = store.user(cid)
        u["alerts"] = [a for a in u.get("alerts", []) if str(a["id"]) != data[6:]]
        store.touch()
        send(cid, t(cid, "deleted"))
    elif data == "pf":
        do_portfolio(cid)
    elif data.startswith("pack:") and data[5:] in PACKS:
        u = store.user(cid)
        u["watch"] = list(PACKS[data[5:]])
        store.touch()
        send(cid, t(cid, "pack_set", ", ".join(quotes.label(x, lang_of(cid)) for x in u["watch"])),
             {"inline_keyboard": [[{"text": t(cid, "prices"), "callback_data": "prices"}], [design.app_button(t(cid, "open"))]]})
    elif data in COMMANDS:
        COMMANDS[data](cid, [])


def deadline_ts() -> float:
    """Завершитися о найближчій :28 за Берліном (але не раніше ніж за 10 хв)."""
    if os.environ.get("POLL_SECONDS"):
        return time.time() + int(os.environ["POLL_SECONDS"])
    now = datetime.now(BERLIN)
    end = now.replace(minute=28, second=0, microsecond=0)
    if end <= now + timedelta(minutes=10):
        end += timedelta(hours=1)
    return end.timestamp()


def main():
    store.load()
    try:
        NEWS.update(newsflash.load())
        print(f"Журнал новин: {len(NEWS['items'])} прогнозів")
    except Exception as e:  # noqa: BLE001
        design.log(f"[poller] news load: {str(e)[:120]}")
    deadline = deadline_ts()
    offset, handled, last_check = None, 0, 0.0
    print(f"Поллер працює до {datetime.fromtimestamp(deadline, BERLIN):%H:%M} (Берлін)")
    while time.time() < deadline:
        if time.time() - last_check > ALERT_EVERY:
            last_check = time.time()
            for fn in (check_alerts, check_moves, check_digest, check_weekly, check_news):
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    design.log(f"[poller] {fn.__name__}: {str(e)[:120]}")
        try:
            params = {"timeout": int(max(1, min(50, deadline - time.time()))),
                      "allowed_updates": ["message", "callback_query"]}
            if offset:
                params["offset"] = offset
            updates = tg("getUpdates", **params)
        except Exception as e:  # noqa: BLE001
            design.log(f"[poller] getUpdates: {str(e)[:120]}")
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "message" in u:
                    on_message(u["message"])
                elif "callback_query" in u:
                    on_callback(u["callback_query"])
                handled += 1
            except Exception as e:  # noqa: BLE001
                design.log(f"[poller] помилка обробки: {str(e)[:200]}")
        store.save()
    if offset:
        try:
            tg("getUpdates", offset=offset, timeout=0)
        except Exception:  # noqa: BLE001
            pass
    store.save(force=True)
    try:
        newsflash.save(NEWS, "переглянуті заголовки")
    except Exception as e:  # noqa: BLE001
        design.log(f"[poller] news save: {str(e)[:120]}")
    print(f"Поллер завершив роботу, оброблено подій: {handled}")


if __name__ == "__main__":
    main()
