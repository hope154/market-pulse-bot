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
import quotes
import userdata

BERLIN = ZoneInfo("Europe/Berlin")
MAX_WATCH, MAX_ALERTS = 8, 15
ALERT_EVERY = 300  # перевірка особистих алертів, секунд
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
    },
    "en": {
        "help": ("MARKET PULSE\n\n"
                 "Prices\n/prices — card with your list\n/list — your list\n"
                 "/add NVDA ETH — add (up to 8)\n/remove NVDA — remove\n\n"
                 "Alerts\n/alert BTC < 50000 — notify when price crosses a level\n"
                 "/alert fear < 10 — when crypto fear index drops below 10\n/alerts — your alerts\n\n"
                 "Portfolio\n/hold BTC 0.05 60000 — amount and average buy price (optional)\n"
                 "/hold BTC 0 — remove\n/portfolio — value and profit\n\n"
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


# ---------------------------------------------------------------- решта
def do_start(cid, *_):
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
    "start": do_start, "help": do_start, "prices": do_prices, "price": do_prices, "list": do_list,
    "add": do_add, "remove": do_remove, "rm": do_remove, "alert": do_alert, "alerts": do_alerts,
    "hold": do_hold, "portfolio": do_portfolio, "pf": do_portfolio, "site": do_site, "app": do_site,
    "lang": do_lang, "report": do_site, "forecast": do_site, "ai": do_site, "fear": do_site,
}


def on_message(msg):
    cid = msg["chat"]["id"]
    if "lang" not in store.user(cid):  # перша взаємодія — мова з налаштувань Telegram
        code = ((msg.get("from") or {}).get("language_code") or "uk")[:2]
        store.user(cid)["lang"] = "uk" if code in ("uk", "ru", "be") else "en"
        store.touch()
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        do_start(cid)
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
    deadline = deadline_ts()
    offset, handled, last_check = None, 0, 0.0
    print(f"Поллер працює до {datetime.fromtimestamp(deadline, BERLIN):%H:%M} (Берлін)")
    while time.time() < deadline:
        if time.time() - last_check > ALERT_EVERY:
            last_check = time.time()
            try:
                check_alerts()
            except Exception as e:  # noqa: BLE001
                design.log(f"[poller] alerts: {str(e)[:120]}")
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
    print(f"Поллер завершив роботу, оброблено подій: {handled}")


if __name__ == "__main__":
    main()
