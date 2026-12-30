"""Відповідає на команди й кнопки за кілька секунд (long polling) і перевіряє особисті алерти.

Особисте: /list /add /remove — свій список у картці; /alert — алерт на ціну; /hold /portfolio — портфель;
/lang — мова (uk/en). Дані зберігаються зашифрованими (userdata.py).
Запускається з кожним щогодинним тіком і сам завершується о :28 за Берліном, зберігши дані,
тож наступний запуск (о :30) підхоплює все без втрат. Логи не містять chat id чи імен.
"""

import html
import json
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
DIGEST_FROM, DIGEST_TO = (7, 40), (8, 25)  # вікно ранкового зведення (Берлін)
WEEKLY_DAY, WEEKLY_FROM, WEEKLY_TO = 6, (18, 40), (19, 25)  # неділя — підсумок тижня
NEWS_PER_DAY = 6  # не більше прогнозів на новини на день на людину
QUIET = (0, 7)  # з 00:00 до 07:00 (Берлін) новини не надсилаємо — лише записуємо прогноз
NEWS = {"items": [], "seen": []}  # журнал прогнозів на новини (завантажується з гілки data)
CHANNEL = os.environ.get("CHANNEL_ID", "@fguide_channel")  # канал для автопостингу ("" — вимкнено)
CH_NEWS_PER_DAY = 4  # прогнозів на новини в канал на день
MOVES_PER_DAY = 3  # не більше пояснень різких рухів на день на людину
FB_FROM, FB_TO = (21, 0), (21, 55)  # вікно вечірнього звіту про відгуки для власника (Берлін)
FB_PER_DAY = 5  # відгуків на день від однієї людини
NLIM_STEPS = (2, 4, 6)
# пресети під мету користувача (онбординг)
GOALS = {
    "learn": {"news": True, "nlim": 4, "moves": True, "digest": True, "weekly": True},
    "invest": {"news": True, "nlim": 2, "moves": True, "digest": True, "weekly": True},
    "trade": {"news": True, "nlim": 6, "moves": True, "digest": True, "weekly": False},
    "curious": {"news": True, "nlim": 2, "moves": False, "digest": True, "weekly": True},
}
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
        "help": ("FGUIDE\n\n"
                 "Усе головне — під кнопкою «Меню» внизу екрана.\n\n"
                 "Ціни\n/prices — картка з твоїм списком\n/list — твій список\n"
                 "/add NVDA ETH — додати (до 8)\n/remove NVDA — прибрати\n\n"
                 "Алерти\n/alert BTC < 50000 — повідомити, коли ціна перетне рівень\n"
                 "/alert fear < 10 — коли індекс страху крипти нижче 10\n/alerts — твої алерти\n\n"
                 "Портфель\n/hold BTC 0.05 60000 — кількість і середня ціна купівлі (необов'язково)\n"
                 "/hold BTC 0 — прибрати\n/portfolio — вартість і прибуток\n\n"
                 "Аналітика\n"
                 "/why NVDA — чому актив рухається\n/events — події тижня і як на них зазвичай реагують твої активи\n"
                 "/risk — перевірка ризику портфеля\n\n"
                 "/settings — які сповіщення отримувати\n/feedback — пропозиція чи скарга\n"
                 "/site — огляди, прогнози, календар\n/lang — мова: українська / English\n\nКанал: t.me/fguide_channel\n\nНе фінпорада."),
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
        "ev_head": "ПОДІЇ ТИЖНЯ (Берлін)", "ev_none": "Цього тижня важливих подій США немає.",
        "ev_note": "«±» — середній рух у день останніх таких подій; поруч — звичайний день. Це статистика, не прогноз.",
        "risk_head": "ПЕРЕВІРКА РИЗИКУ", "risk_watch": "Портфель порожній, тож рахую для списку з рівними частками. Додай свої: /hold BTC 0.05",
        "regime_head": "РЕЖИМ РИНКУ · що рухається разом", "nodata": "Даних поки немає, спробуй пізніше.",
        "welcome": ("FGuide — твій фінансовий провідник. Ринок простою мовою.\n\n"
                    "Пояснюю, чому рухаються ціни, даю прогнози на важливі новини і чесно показую, "
                    "як часто вони збуваються — разом із помилками.\n\n"
                    "Щоб налаштувати бота під тебе, дай відповідь на два питання.\n\n"
                    "1/2. З якою метою ти тут?"),
        "g_learn": "Хочу розібратися в ринку", "g_invest": "Інвестую надовго",
        "g_trade": "Активно торгую", "g_curious": "Просто цікаво, що відбувається",
        "q2": "2/2. Що тебе цікавить найбільше?",
        "rec_head": "Готово, бот налаштований під тебе.", "rec_list": "Твій список: {}.",
        "rec_on": "Увімкнув тобі:", "rec_off": "Вимкнув, щоб не заважало:",
        "rec_tips": {
            "learn": "Під кожною новиною є кнопка «Поясни простіше» — розкажу без термінів, що сталося і чому це важливо.",
            "invest": "Додай свої активи в портфель (/hold BTC 0.05) — тоді «Ризик портфеля» покаже, наскільки він вразливий до подій тижня.",
            "trade": "Постав алерти на рівні ціни (/alert BTC < 50000) і заглядай у «Події тижня» — там видно, як твої активи зазвичай реагують на звіти.",
            "curious": "Щоранку отримаєш коротке зведення, а під новинами є кнопка «Поясни простіше».",
        },
        "rec_foot": "Усе можна змінити будь-коли кнопкою «Меню» внизу екрана.",
        "try_now": "Спробуй зараз:",
        "kb_new": "Тепер усе головне — під кнопкою «Меню» внизу екрана. Там же налаштування сповіщень і відгук.",
        "menu_btn": "Меню", "fb_btn": "Відгук",
        "menu_head": "МЕНЮ\nОбери, що потрібно. Сповіщення вмикаються й вимикаються в «Налаштуваннях».",
        "m_prices": "Ціни", "m_list": "Мій список", "m_why": "Чому рухається?", "m_events": "Події тижня",
        "m_risk": "Ризик портфеля", "m_pf": "Портфель", "m_alerts": "Алерти на ціну",
        "m_settings": "Налаштування сповіщень", "m_fb": "Відгук / пропозиція", "m_lang": "English", "m_help": "Усі команди", "m_channel": "Канал FGuide", "m_derivs": "Крипта: плече і фандинг", "m_levels": "📐 Рівні й ліквідність",
        "why_pick": "Про який актив пояснити?",
        "set_head": "НАЛАШТУВАННЯ СПОВІЩЕНЬ\nНатисни на пункт, щоб увімкнути чи вимкнути.",
        "s_news": "Прогнози на новини", "s_moves": "Пояснення різких рухів", "s_digest": "Ранкове зведення (08:00)",
        "s_weekly": "Підсумок тижня (неділя)", "s_nlim": "Новин на день: до {}", "s_nlim_short": "до {} на день", "on": "увімк.", "off": "вимк.",
        "back": "Назад до меню",
        "fb_ask": "Напиши одним повідомленням пропозицію, ідею чи скаргу — я передам її автору бота (анонімно).",
        "fb_ok": "Дякую! Передав автору бота.", "fb_limit": "На сьогодні вже досить відгуків, дякую! Спробуй завтра.",
        "free": "Я не відповідаю на питання в чаті — усе, що я вмію, є під кнопкою «Меню».\n\nЦе пропозиція чи скарга? Можу передати автору бота.",
        "fb_send": "Так, надіслати як відгук",
        "nx_btn": "Поясни простіше", "nx_head": "ПРОСТИМИ СЛОВАМИ",
        "nx_none": "Ця новина вже стара, пояснення недоступне.", "nx_err": "Не вдалося пояснити, спробуй трохи пізніше.",
        "pack_crypto": "Крипта", "pack_stocks": "Акції США", "pack_safe": "Золото, нафта, долар", "pack_mix": "Всього потроху",
        "pack_set": "Готово, твій список: {}.\n\nСпробуй:\n— /why BTC — чому зараз рухається біткоїн\n"
                    "— /events — події тижня і як на них реагують твої активи\n— /help — усе, що я вмію",
        "all_cmds": "Усі можливості",
        "news_on": "Прогнози на термінові новини увімкнено: коли вийде новина, що може рухнути ринок, напишу, що сталося і куди ймовірніше підуть активи.",
        "news_off": "Прогнози на термінові новини вимкнено. Увімкнути: /news on",
    },
    "en": {
        "help": ("FGUIDE\n\n"
                 "Everything important is under the “Menu” button at the bottom.\n\n"
                 "Prices\n/prices — card with your list\n/list — your list\n"
                 "/add NVDA ETH — add (up to 8)\n/remove NVDA — remove\n\n"
                 "Alerts\n/alert BTC < 50000 — notify when price crosses a level\n"
                 "/alert fear < 10 — when crypto fear index drops below 10\n/alerts — your alerts\n\n"
                 "Portfolio\n/hold BTC 0.05 60000 — amount and average buy price (optional)\n"
                 "/hold BTC 0 — remove\n/portfolio — value and profit\n\n"
                 "Insights\n"
                 "/why NVDA — why an asset is moving\n/events — this week's events and how your assets usually react\n"
                 "/risk — portfolio risk check\n\n"
                 "/settings — which notifications to get\n/feedback — suggestion or complaint\n"
                 "/site — reviews, forecasts, calendar\n/lang — language: українська / English\n\nChannel: t.me/fguide_channel\n\nNot financial advice."),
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
        "ev_head": "THIS WEEK'S EVENTS (Berlin)", "ev_none": "No major US events this week.",
        "ev_note": "“±” is the average move on the day of recent such events; next to it — a normal day. Statistics, not a forecast.",
        "risk_head": "RISK CHECK", "risk_watch": "Portfolio is empty, so I use your list with equal weights. Add yours: /hold BTC 0.05",
        "regime_head": "MARKET REGIME · what moves together", "nodata": "No data yet, try later.",
        "welcome": ("FGuide — your financial guide. The market in plain words.\n\n"
                    "I explain why prices move, forecast the impact of important news, "
                    "and honestly show how often I'm right — misses included.\n\n"
                    "Answer two questions so I can set things up for you.\n\n"
                    "1/2. What brings you here?"),
        "g_learn": "I want to understand markets", "g_invest": "I invest long-term",
        "g_trade": "I trade actively", "g_curious": "Just curious what's going on",
        "q2": "2/2. What interests you most?",
        "rec_head": "Done, the bot is set up for you.", "rec_list": "Your list: {}.",
        "rec_on": "Turned on for you:", "rec_off": "Turned off so it doesn't bother you:",
        "rec_tips": {
            "learn": "Every news alert has an “Explain simply” button — I'll tell you without jargon what happened and why it matters.",
            "invest": "Add your assets to the portfolio (/hold BTC 0.05) — then “Portfolio risk” shows how exposed it is to this week's events.",
            "trade": "Set price alerts (/alert BTC < 50000) and check “This week's events” — it shows how your assets usually react to reports.",
            "curious": "You'll get a short briefing every morning, and news alerts have an “Explain simply” button.",
        },
        "rec_foot": "You can change everything any time with the “Menu” button at the bottom.",
        "try_now": "Try now:",
        "kb_new": "Everything important is now under the “Menu” button at the bottom, including notification settings and feedback.",
        "menu_btn": "Menu", "fb_btn": "Feedback",
        "menu_head": "MENU\nPick what you need. Notifications are turned on and off in “Settings”.",
        "m_prices": "Prices", "m_list": "My list", "m_why": "Why is it moving?", "m_events": "This week's events",
        "m_risk": "Portfolio risk", "m_pf": "Portfolio", "m_alerts": "Price alerts",
        "m_settings": "Notification settings", "m_fb": "Feedback / suggestion", "m_lang": "Українська", "m_help": "All commands", "m_channel": "FGuide channel", "m_derivs": "Crypto: leverage & funding", "m_levels": "📐 Levels & liquidity",
        "why_pick": "Which asset should I explain?",
        "set_head": "NOTIFICATION SETTINGS\nTap an item to turn it on or off.",
        "s_news": "News forecasts", "s_moves": "Sharp-move explanations", "s_digest": "Morning briefing (08:00)",
        "s_weekly": "Weekly recap (Sunday)", "s_nlim": "News per day: up to {}", "s_nlim_short": "up to {} a day", "on": "on", "off": "off",
        "back": "Back to menu",
        "fb_ask": "Write your suggestion, idea or complaint in one message — I'll pass it to the bot's author (anonymously).",
        "fb_ok": "Thanks! Passed it on to the author.", "fb_limit": "That's enough feedback for today, thanks! Try tomorrow.",
        "free": "I don't answer questions in chat — everything I can do is under the “Menu” button.\n\nIs this a suggestion or complaint? I can pass it to the bot's author.",
        "fb_send": "Yes, send as feedback",
        "nx_btn": "Explain simply", "nx_head": "IN PLAIN WORDS",
        "nx_none": "This news is too old, no explanation available.", "nx_err": "Couldn't explain, try a bit later.",
        "pack_crypto": "Crypto", "pack_stocks": "US stocks", "pack_safe": "Gold, oil, dollar", "pack_mix": "A bit of everything",
        "pack_set": "Done, your list: {}.\n\nTry:\n— /why BTC — why bitcoin is moving now\n"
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


def do_panel(cid, args):
    """Закріплена панель цін з оновленням щогодини — для будь-якого акаунта (у власника вона є завжди)."""
    u = store.user(cid)
    off = bool(args) and args[0].lower() in ("off", "викл", "0", "ні", "no")
    u["panel"] = not off
    store.touch()
    if off:
        send(cid, "Щогодинне оновлення панелі вимкнено. Увімкнути знову: /panel" if lang_of(cid) != "en"
             else "Hourly panel updates are off. Turn on again: /panel")
        return
    _cache.clear()
    bot.update_panel([str(cid)])
    send(cid, "Готово: закріпив панель цін — вона оновлюватиметься щогодини, а нижче з'являтиметься коротке «Оновлено … — бот працює». Вимкнути: /panel off"
         if lang_of(cid) != "en" else "Done: the price panel is pinned and refreshes every hour. Turn off: /panel off")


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
    rg = insights.site_data().get("regime") or []
    if rg:
        body += ("\n\nЩо зараз рухається разом: " if lang == "uk" else "\n\nMoving together now: ") + rg[0][lang]
    send(cid, f"<b>{t(cid, 'risk_head')}</b>\n\n{html.escape(pre + body)}", parse_html=True)


def do_derivs(cid, *_):
    import derivs

    typing(cid)
    send(cid, derivs.report(lang_of(cid)), parse_html=True)


def do_regime(cid, *_):
    lang = lang_of(cid)
    rg = insights.site_data().get("regime") or []
    if not rg:
        send(cid, t(cid, "nodata"))
        return
    send(cid, t(cid, "regime_head") + "\n\n" + "\n".join("— " + r[lang] for r in rg) + "\n\n" + insights.REGIME_NOTE[lang])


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
            nd, nn = u.get("mvn") or ["", 0]
            if nd == today and nn >= MOVES_PER_DAY:
                break
            lang = lang_of(cid)
            why = insights.explain_move(sym, chg, lang)
            try:
                send(cid, t(cid, "mv_alert", quotes.label(sym, lang), chg) + ("\n\n" + why if why else ""),
                     {"inline_keyboard": [[{"text": t(cid, "prices"), "callback_data": "prices"}]]})
                mv[sym] = [today, b]
                u["mvn"] = [today, (nn if nd == today else 0) + 1]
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
    ch = ch_state()
    if CHANNEL and ch.get("dg") != today:
        ch["dg"] = today
        store.touch()
        try:
            ch_post(body_only(insights.digest(list(quotes.DEFAULT), "uk")) + "\n\n#зведення" + ch_footer())
        except Exception as e:  # noqa: BLE001
            design.log(f"[channel] digest: {str(e)[:120]}")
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
    ch = ch_state()
    if CHANNEL and ch.get("wk") != today:
        ch["wk"] = today
        store.touch()
        try:
            ch_post(body_only(insights.weekly(list(quotes.DEFAULT), "uk")) + "\n\n#підсумок" + ch_footer())
        except Exception as e:  # noqa: BLE001
            design.log(f"[channel] weekly: {str(e)[:120]}")
    for cid, u in list(store.data.items()):
        if not u.get("weekly", u.get("digest", True)) or not u.get("lang") or u.get("wk") == today or u.get("off"):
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
    top = {}
    for u in users:
        for sym in u.get("watch") or []:
            top[sym] = top.get(sym, 0) + 1
    lines = [
        "АДМІН · FGUIDE",
        f"Користувачів: {len(users)} · активних сьогодні: {sum(days_ago(u) == 0 for u in users)} · за 7 днів: {sum(days_ago(u) < 7 for u in users)}",
        f"Заблокували бота: {sum(1 for u in users if u.get('off'))}",
        f"Ранкове зведення увімкнено: {sum(1 for u in users if u.get('digest', True))} · сповіщення про рухи: {sum(1 for u in users if u.get('moves', True))}",
        f"Алертів на ціну: {sum(len(u.get('alerts') or []) for u in users)} · портфелів: {sum(1 for u in users if u.get('pf'))}",
        "Мета: " + ", ".join(f"{g} {sum(1 for u in users if u.get('goal') == g)}" for g in GOALS)
        + f" · відгуків усього: {sum(len(u.get('fb') or []) for u in users)}",
        "Звідки прийшли: " + (", ".join(f"{k} {v}" for k, v in sorted(
            {s: sum(1 for u in users if u.get("src") == s) for s in {u.get("src") for u in users if u.get("src")}}.items(),
            key=lambda x: -x[1])) or "—") + " · /links — посилання",
        "Найпопулярніші активи: " + (", ".join(f"{quotes.label(k, 'uk')} {v}" for k, v in sorted(top.items(), key=lambda x: -x[1])[:6]) or "—"),
    ]
    acc = (insights.site_data().get("accuracy") or {})
    m, b = acc.get("month") or {}, (acc.get("base") or {})
    if m.get("total"):
        lines.append(f"Точність прогнозів за 30 днів: {m['hits']}/{m['total']}"
                     + (f" · проста стратегія: {b['simple']['hits']}/{b['simple']['total']}" if (b.get("simple") or {}).get("total") else ""))
    if CHANNEL:
        try:
            lines.append(f"Канал {CHANNEL}: {tg('getChatMemberCount', chat_id=CHANNEL)} підписників · /post — новий пост")
        except Exception:  # noqa: BLE001
            pass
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
        if day == today and n >= int(u.get("nlim", NEWS_PER_DAY)):
            continue
        out.append((cid, u, today, n if day == today else 0))
    return out


def is_repeat_story(title: str, hours: float = 6) -> bool:
    """Та сама подія з оновленим заголовком (напр. CNBC тричі за 15 хв) — не робимо новий прогноз."""
    import difflib
    cutoff = time.time() - hours * 3600
    t = title.lower()
    for it in NEWS["items"]:
        if float(it.get("ts", 0)) < cutoff:
            continue
        a = it.get("title", "").lower()
        if difflib.SequenceMatcher(None, a[:60], t[:60]).ratio() > 0.6:
            return True
    return False


def check_news():
    """Термінові новини -> прогноз по активах -> повідомлення; через 4 год — перевірка."""
    changed = []
    known = {it["id"] for it in NEWS["items"]}
    for c in newsflash.pick(newsflash.scan(NEWS)):
        if newsflash.extras.h(c["title"])[:10] in known or is_repeat_story(c["title"]):
            continue
        item = newsflash.forecast(c, NEWS)
        if not item:
            continue
        NEWS["items"].append(item)
        known.add(item["id"])
        changed.append("прогноз: " + item["title"][:60])
        ch_news(item)
        for cid, u, today, n in news_targets():
            try:
                send(cid, newsflash.message(item, lang_of(cid), my_syms(cid)),
                     {"inline_keyboard": [[{"text": t(cid, "nx_btn"), "callback_data": "nx:" + item["id"]}]]}, parse_html=True)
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
        ch_result(item)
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
def do_start(cid, args=None, first=False):
    u = store.user(cid)
    payload = (args or [""])[0] if isinstance(args, list) else ""
    if payload.startswith("src_") and not u.get("src"):
        u["src"] = re.sub(r"[^a-z0-9_]", "", payload[4:].lower())[:24] or "other"
        store.touch()
    if payload.startswith("lv_"):  # запит аналізу рівнів із сайту
        if not u.get("src"):
            u["src"] = "site"
            store.touch()
        do_levels(cid, [payload[3:]])
        if u.get("watch") or u.get("onb"):
            return
    if payload.startswith("nx_"):
        if not u.get("src"):
            u["src"] = "channel"
            store.touch()
        do_explain(cid, payload[3:])
        if u.get("watch") or u.get("onb"):
            return
    if first or (not u.get("watch") and not u.get("onb")):
        u["onb"] = 1
        store.touch()
        kb = {"inline_keyboard": [[{"text": t(cid, "g_" + g), "callback_data": "goal:" + g}] for g in GOALS]}
        send(cid, t(cid, "welcome"), kb)
        return
    ensure_kb(cid)
    do_menu(cid)


def ask_pack(cid):
    kb = {"inline_keyboard": [
        [{"text": t(cid, "pack_crypto"), "callback_data": "pack:crypto"}, {"text": t(cid, "pack_stocks"), "callback_data": "pack:stocks"}],
        [{"text": t(cid, "pack_safe"), "callback_data": "pack:safe"}, {"text": t(cid, "pack_mix"), "callback_data": "pack:mix"}],
    ]}
    send(cid, t(cid, "q2"), kb)


def recommend(cid):
    """Після онбордингу: що увімкнено під мету, порада і кнопки «спробуй зараз»."""
    u = store.user(cid)
    lang = lang_of(cid)
    goal = u.get("goal") or "curious"
    on, off = [], []
    for k in ("news", "moves", "digest", "weekly"):
        (on if u.get(k, True) else off).append(t(cid, "s_" + k) + (f" ({t(cid, 's_nlim_short', u.get('nlim', NEWS_PER_DAY))})"
                                                                   if k == "news" else ""))
    lines = [t(cid, "rec_head"), "", t(cid, "rec_list", ", ".join(quotes.label(x, lang) for x in watch(cid))), "",
             t(cid, "rec_on")] + ["— " + x for x in on]
    if off:
        lines += ["", t(cid, "rec_off")] + ["— " + x for x in off]
    lines += ["", T[lang]["rec_tips"][goal], "", t(cid, "rec_foot")]
    send(cid, "\n".join(lines), reply_kb(cid))
    u["kb"] = 1
    store.touch()
    first = watch(cid)[0]
    tries = {
        "learn": [("m_why", "why:" + first), ("m_events", "events")],
        "invest": [("m_risk", "risk"), ("m_events", "events")],
        "trade": [("m_events", "events"), ("m_alerts", "alerts")],
        "curious": [("m_prices", "prices"), ("m_why", "why:" + first)],
    }[goal]
    kb = [[{"text": t(cid, a) + (f" ({quotes.label(first, lang)})" if d.startswith("why:") else ""), "callback_data": d}]
          for a, d in tries]
    kb.append([design.app_button(t(cid, "open"))])
    send(cid, t(cid, "try_now"), {"inline_keyboard": kb})


# ---------------------------------------------------------------- меню, налаштування, відгуки
def reply_kb(cid) -> dict:
    """Постійна клавіатура внизу екрана: «Меню» і «Відгук»."""
    return {"keyboard": [[{"text": t(cid, "menu_btn")}, {"text": t(cid, "fb_btn")}]],
            "resize_keyboard": True, "is_persistent": True}


def ensure_kb(cid):
    u = store.user(cid)
    if u.get("kb") != 1:
        send(cid, t(cid, "kb_new"), reply_kb(cid))
        u["kb"] = 1
        store.touch()


def menu_kb(cid) -> dict:
    b = lambda k, d: {"text": t(cid, k), "callback_data": d}  # noqa: E731
    return {"inline_keyboard": [
        [b("m_prices", "prices"), b("m_list", "list")],
        [b("m_why", "m:why"), b("m_events", "events")],
        [b("m_risk", "risk"), b("m_pf", "pf")],
        [b("m_levels", "lv:"), b("m_derivs", "derivs")],
        [b("m_alerts", "alerts")],
        [b("m_settings", "settings")],
        [design.app_button(t(cid, "site_btn")), b("m_fb", "fb")],
        [{"text": t(cid, "m_channel"), "url": "https://t.me/fguide_channel"}],
        [b("m_lang", "lang"), b("m_help", "help")],
    ]}


def do_menu(cid, *_):
    send(cid, t(cid, "menu_head"), menu_kb(cid))


def why_pick(cid):
    lang = lang_of(cid)
    syms = my_syms(cid)[:10]
    kb = [[{"text": quotes.label(s, lang), "callback_data": "why:" + s} for s in syms[i:i + 2]] for i in range(0, len(syms), 2)]
    kb.append([{"text": t(cid, "back"), "callback_data": "menu"}])
    send(cid, t(cid, "why_pick"), {"inline_keyboard": kb})


def settings_kb(cid) -> dict:
    u = store.user(cid)
    row = lambda k: [{"text": f"{t(cid, 's_' + k)}: {t(cid, 'on' if u.get(k, u.get('digest', True) if k == 'weekly' else True) else 'off')}",  # noqa: E731
                      "callback_data": "set:" + k}]
    kb = [row("news"), [{"text": t(cid, "s_nlim", u.get("nlim", NEWS_PER_DAY)), "callback_data": "set:nlim"}],
          row("moves"), row("digest"), row("weekly"), [{"text": t(cid, "back"), "callback_data": "menu"}]]
    return {"inline_keyboard": kb}


def do_settings(cid, *_):
    send(cid, t(cid, "set_head"), settings_kb(cid))


def flip_setting(cid, key, mid):
    u = store.user(cid)
    if key == "nlim":
        cur = int(u.get("nlim", NEWS_PER_DAY))
        u["nlim"] = NLIM_STEPS[(NLIM_STEPS.index(cur) + 1) % len(NLIM_STEPS)] if cur in NLIM_STEPS else NLIM_STEPS[0]
    elif key == "weekly":
        u["weekly"] = not u.get("weekly", u.get("digest", True))
    elif key in ("news", "moves", "digest"):
        u[key] = not u.get(key, True)
    store.touch()
    try:
        tg("editMessageReplyMarkup", chat_id=cid, message_id=mid, reply_markup=settings_kb(cid))
    except Exception:  # noqa: BLE001
        do_settings(cid)


def do_feedback(cid, args=None):
    if args:
        save_feedback(cid, " ".join(args))
        return
    store.user(cid)["fbw"] = int(time.time())
    store.touch()
    send(cid, t(cid, "fb_ask"))


def save_feedback(cid, text: str):
    u = store.user(cid)
    u.pop("fbw", None)
    u.pop("fbd", None)
    today = f"{datetime.now(BERLIN):%Y-%m-%d}"
    day, n = u.get("fbn") or ["", 0]
    n = n if day == today else 0
    if n >= FB_PER_DAY:
        send(cid, t(cid, "fb_limit"))
        return
    u["fb"] = ((u.get("fb") or []) + [[int(time.time()), text.strip()[:1000]]])[-20:]
    u["fbn"] = [today, n + 1]
    store.touch()
    send(cid, t(cid, "fb_ok"), reply_kb(cid))


# ---------------------------------------------------------------- канал: автопостинг
_me: dict = {}


def bot_name() -> str:
    if "u" not in _me:
        try:
            _me["u"] = tg("getMe")["username"]
        except Exception:  # noqa: BLE001
            return "f_guide_bot"
    return _me["u"]


def deep(payload: str) -> str:
    return f"https://t.me/{bot_name()}?start={payload}"


def ch_state() -> dict:
    """Стан каналу в тому ж зашифрованому сховищі (без «lang» — у розсилках користувачам не бере участі)."""
    return store.user(CHANNEL)


def ch_kb(extra=None) -> dict:
    return {"inline_keyboard": (extra or []) + [[{"text": "Відкрити бота FGuide", "url": deep("src_channel")}]]}


def ch_footer() -> str:
    return f'\n\n<a href="{deep("src_channel")}">Особисті сповіщення — в боті FGuide</a> · Не фінпорада'


# англомовне дзеркало каналу (працює, якщо бот — адмін). Номер каналу, а не адреса: адреса може змінитись
CHANNEL_EN = os.environ.get("CHANNEL_EN_ID", "-1005978178231")
_en_ok: list = []


def en_setup():
    """Раз: якщо в англійського каналу немає аватарки — копіюємо аватарку основного каналу."""
    import io
    import requests
    ch = ch_state()
    if ch.get("en_photo") or not en_enabled():
        return
    try:
        if tg("getChat", chat_id=CHANNEL_EN).get("photo"):
            ch["en_photo"] = 1
            store.touch()
            return
        ph = tg("getChat", chat_id=CHANNEL).get("photo")
        if not ph:
            return
        f = tg("getFile", file_id=ph["big_file_id"])
        img = requests.get(f"https://api.telegram.org/file/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{f['file_path']}", timeout=30).content
        design.tg("setChatPhoto", files={"photo": ("avatar.jpg", io.BytesIO(img), "image/jpeg")}, chat_id=CHANNEL_EN)
        ch["en_photo"] = 1
        store.touch()
        design.log("[channel-en] аватарку встановлено")
    except Exception as e:  # noqa: BLE001
        design.log(f"[channel-en] аватарка: {str(e)[:120]}")


def en_enabled() -> bool:
    if not CHANNEL_EN:
        return False
    if not _en_ok:
        try:
            m = tg("getChatMember", chat_id=CHANNEL_EN, user_id=int(os.environ["TELEGRAM_BOT_TOKEN"].split(":")[0]))
            _en_ok.append(m.get("status") in ("administrator", "creator"))
        except Exception as e:  # noqa: BLE001
            design.log(f"[channel-en] недоступний: {str(e)[:100]}")
            _en_ok.append(False)
    return _en_ok[0]


def translate_post(text: str) -> str:
    prompt = ("Translate this Telegram channel post from Ukrainian to natural, concise English for an international "
              "audience of traders and investors. Keep ALL HTML tags (<b>, <i>, <pre>, <a href>, <blockquote>) and "
              "numbers exactly; keep emojis; translate hashtags to English (#forecast, #news, #event, #released, "
              "#analysis, #accuracy, #earnings, #crypto, #insiders...). Keep '+1 Kyiv' time notes out: write times as "
              "Berlin time (CET). Output ONLY the translated post.\n\n" + text)
    return insights.claude(prompt, insights.FAST, 4000).strip()


def _ch_send(chat, text, kb, reply_to):
    p = {"chat_id": chat, "text": text[:4090], "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": kb}
    if reply_to:
        p["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    return tg("sendMessage", **p).get("message_id")


def ch_post(text: str, kb=None, reply_to=None):
    if not CHANNEL:
        return None
    try:
        mid = _ch_send(CHANNEL, text, kb or ch_kb(), reply_to)
    except Exception as e:  # noqa: BLE001
        design.log(f"[channel] {str(e)[:150]}")
        return None
    if mid and en_enabled():
        try:
            ch = ch_state()
            emap = ch.setdefault("enm", {})
            en = translate_post(text)
            kb_en = {"inline_keyboard": [[{"text": "Open FGuide bot", "url": deep("src_channel_en")}]]}
            emid = _ch_send(CHANNEL_EN, en, kb_en, emap.get(str(reply_to)) if reply_to else None)
            if emid:
                emap[str(mid)] = emid
                ch["enm"] = dict(list(emap.items())[-60:])
                store.touch()
        except Exception as e:  # noqa: BLE001
            design.log(f"[channel-en] {str(e)[:150]}")
    return mid


def body_only(text: str) -> str:
    """Прибирає останній абзац (підказки з командами бота) — у каналі вони не потрібні."""
    return text.rsplit("\n\n", 1)[0]


def ch_filter(item: dict) -> dict | None:
    """У канал — лише прогнози, яким можна вірити: прибираємо рівні впевненості/активи з поганою історією (<40%, від 8 спроб)."""
    c = newsflash.calibration(NEWS)
    keep = []
    for p in item["preds"]:
        bad = False
        for k, v in (("conf", p["conf"]), ("sym", p["sym"])):
            h, n = c[k].get(v, [0, 0])
            if n >= 8 and h / n < 0.4:
                bad = True
        if not bad:
            keep.append(p)
    return {**item, "preds": keep} if keep else None


def ch_news(item: dict):
    item = ch_filter(item)
    if not item:
        return
    now = datetime.now(BERLIN)
    if not CHANNEL or QUIET[0] <= now.hour < QUIET[1]:
        return
    ch, today = ch_state(), f"{now:%Y-%m-%d}"
    day, n = ch.get("nw") or ["", 0]
    n = n if day == today else 0
    if n >= CH_NEWS_PER_DAY:
        return
    mid = ch_post(newsflash.message(item, "uk", [], channel=True) + ch_footer(),
                  ch_kb([[{"text": "Поясни простіше", "url": deep("nx_" + item["id"])}]]))
    if mid:
        ch["nw"] = [today, n + 1]
        ch["nfm"] = dict(list((ch.get("nfm") or {}).items())[-30:] + [(item["id"], mid)])
        store.touch()


def ch_result(item: dict):
    mid = (ch_state().get("nfm") or {}).get(item["id"])
    if mid:
        ch_post(newsflash.result_message(item, "uk") + "\n\n#перевірка" + ch_footer(), reply_to=mid)


# ---------------------------------------------------------------- канал: анонс події → «вийшло» → аналіз ринку
EV_PREVIEW_H = 3          # анонс за стільки годин до події (але не раніше 07:30 Берлін)
EV_RELEASE_MIN = 12       # пост «вийшло» через стільки хвилин після події
EV_ASSETS = ["NQ=F", "ES=F", "BTC-USD", "GC=F", "DX-Y.NYB"]
ANALYSIS_AT = (22, 20)    # вечірній аналіз ринку (Берлін), будні


def _scen(sym: str, x: dict) -> str:
    """«Nasdaq-100: частіше падав (5 з 7), середній рух дня −0.4%»."""
    down = x["n"] - x["up"]
    if x["up"] == down:
        how = f"то ріс, то падав ({x['up']} з {x['n']} вгору)"
    else:
        how = f"частіше {'ріс' if x['up'] > down else 'падав'} ({max(x['up'], down)} з {x['n']})"
    return f"{quotes.label(sym, 'uk')}: {how}, середній рух дня {x['avg']:+.1f}%"


def _ev_key(e: dict) -> str:
    return f"{e['ts']}:{e.get('group') or e.get('title_en', '')[:20]}"


def _pct(sym: str, p0: float | None) -> float | None:
    if not p0:
        return None
    try:
        return (quotes.quote(sym, ttl=30)[0] / p0 - 1) * 100
    except Exception:  # noqa: BLE001
        return None


def _upcoming_groups() -> list[dict]:
    """Майбутні важливі події США, згруповані за часом+групою (CPI m/m, y/y, core — один пост)."""
    out: dict = {}
    for e in insights.week_events("uk"):
        if not e.get("group"):
            continue
        k = _ev_key(e)
        if k not in out:
            out[k] = {**e, "key": k, "items": []}
        out[k]["items"].append(e)
    return sorted(out.values(), key=lambda x: x["ts"])


def ev_preview_text(g: dict) -> str:
    site = insights.site_data()
    grp = g["group"]
    when = datetime.fromtimestamp(g["ts"], BERLIN)
    name = insights.GROUP_NAME["uk"].get(grp, g["title"])
    day = "СЬОГОДНІ" if when.date() == datetime.now(BERLIN).date() else f"{when:%d.%m}"
    parts = [f"⏳ <b>{day} О {when:%H:%M} — {html.escape(name.upper())}</b> (час Берлін, Київ +1)"]
    rows = []
    for e in g["items"]:
        fc, pv = e.get("forecast") or "—", e.get("previous") or "—"
        rows.append(f"{html.escape(e['title'] or '')}: прогноз {html.escape(fc)}, минулого разу {html.escape(pv)}")
    parts.append("\n".join(rows))
    why = g["items"][0].get("why_uk")
    if why:
        parts.append(html.escape(why))
    rs = (site.get("reactions") or {}).get(grp) or {}
    if rs:
        lines = []
        for s in EV_ASSETS:
            r = rs.get(s)
            if not r:
                continue
            ratio = r["avg_abs"] / r["normal"] if r.get("normal") else 1
            lines.append(f"{quotes.label(s, 'uk')}: ±{r['avg_abs']:.1f}% "
                         f"(звичайний день ±{r['normal']:.1f}%{', сильніше в ' + format(ratio, '.1f') + '×' if ratio >= 1.3 else ''})")
        if lines:
            n = max(r["n"] for r in rs.values())
            parts.append(f"<b>Очікуваний рух за день</b> (середнє за {n} останніх випусків):\n" + "\n".join(lines))
    sp = (site.get("surprise") or {}).get(grp) or {}
    if sp:
        sc = []
        for side, word in (("above", "Вийде ВИЩЕ прогнозу"), ("below", "Вийде НИЖЧЕ прогнозу")):
            bits = []
            for s in ("NQ=F", "BTC-USD", "GC=F"):
                x = (sp.get(s) or {}).get(side)
                if x:
                    bits.append(_scen(s, x))
            if bits:
                sc.append(f"• <b>{word}</b>:\n   " + "\n   ".join(bits))
        if sc:
            since = any(isinstance(v, dict) and (v.get("above") or {}).get("since") for v in sp.values())
            parts.append("<b>Сценарії</b> (" + ("пам'ять бота: усі випуски з 2015 року, факт проти прогнозу" if since else "як ринок реагував раніше")
                         + "):\n" + "\n".join(sc))
    if grp in ("CPI", "PPI", "PCE", "NFP", "FOMC"):
        try:
            import macro
            fl = macro.fed_line()
            if fl:
                parts.append("<b>Що ринок закладає</b>: " + html.escape(fl))
        except Exception as e:  # noqa: BLE001
            design.log(f"[channel] kalshi: {str(e)[:100]}")
    if grp in ("CPI", "PPI", "PCE"):
        parts.append("Логіка: вища інфляція → ФРС довше тримає високі ставки → тиск на акції й крипту, долар міцнішає.")
    elif grp == "NFP":
        parts.append("Логіка: дуже сильний ринок праці → менше шансів на зниження ставок; дуже слабкий → страх рецесії.")
    elif grp in ("FOMC", "MINUTES"):
        parts.append("Логіка: важливе не саме рішення (його зазвичай чекають), а тон і прогноз ставок на наступні місяці.")
    return "\n\n".join(parts) + "\n\n#подія #календар"


def ev_actual(g: dict) -> dict:
    """Факт проти прогнозу — коротким пошуком (Haiku + 1-2 веб-пошуки). Порожньо, якщо не знайшли."""
    if g["group"] in ("FOMC", "MINUTES"):
        return {}
    try:
        import macro
        b = macro.bls_release(g["group"], g["items"], g["ts"])
        if b:
            return b
    except Exception as e:  # noqa: BLE001
        design.log(f"[channel] BLS: {str(e)[:120]}")
    items = "; ".join(f"{e['title_en']} (forecast {e.get('forecast') or 'n/a'}, previous {e.get('previous') or 'n/a'})"
                      for e in g["items"])
    when = datetime.fromtimestamp(g["ts"], insights.NY)
    prompt = (f"US data released today {when:%Y-%m-%d} at {when:%H:%M} New York time: {items}. "
              "Find the ACTUAL released figures. Answer ONLY JSON: "
              '{"actual": "<main headline figure as published, e.g. 0.4%>", "forecast": "<consensus>", '
              '"verdict": "above"|"below"|"inline", "note_uk": "<одне речення українською: що вийшло і чому це важливо>"}. '
              'If not yet published or unsure, answer {}.')
    try:
        st = ch_state()
        day = f"{datetime.now(BERLIN):%Y-%m-%d}"
        used = st.get("evws") or ["", 0]
        if used[0] == day and used[1] >= 4:  # не більше 4 пошуків на добу
            return {}
        st["evws"] = [day, (used[1] if used[0] == day else 0) + 1]
        store.touch()
        text = insights.claude(prompt, insights.FAST, 1200,
                               tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}])
        m = re.search(r"\{[\s\S]*\}", text or "")
        d = json.loads(m.group(0)) if m else {}
        return d if d.get("actual") else {}
    except Exception as e:  # noqa: BLE001
        design.log(f"[channel] actual: {str(e)[:120]}")
        return {}


def ev_release_text(g: dict, rec: dict) -> str:
    site = insights.site_data()
    grp = g["group"]
    name = insights.GROUP_NAME["uk"].get(grp, g["title"])
    parts = [f"🔔 <b>ВИЙШЛО: {html.escape(name.upper())}</b>"]
    act = ev_actual(g)
    verdict = act.get("verdict")
    if act:
        word = {"above": "вище прогнозу", "below": "нижче прогнозу", "inline": "на рівні прогнозу"}.get(verdict, "")
        line = f"Факт: <b>{html.escape(str(act['actual']))}</b>"
        if act.get("forecast"):
            line += f" (прогноз {html.escape(str(act['forecast']))})"
        if word:
            line += f" → <b>{word}</b>"
        parts.append(line)
        words = {"above": "вище прогнозу", "below": "нижче прогнозу", "inline": "як очікували"}
        extra = [f"{html.escape(x['title_uk'])}: <b>{html.escape(x['actual'])}</b>"
                 + (f" (прогноз {html.escape(x['forecast'])}, {words[x['verdict']]})" if x.get("verdict") else "")
                 for x in (act.get("lines") or [])[1:]]
        if extra:
            parts.append("\n".join(extra))
        if act.get("source") == "BLS":
            parts.append("Джерело: офіційні дані BLS (Бюро статистики праці США).")
        if act.get("note_uk"):
            parts.append(html.escape(act["note_uk"]))
    sp = (site.get("surprise") or {}).get(grp) or {}
    if verdict in ("above", "below") and sp:
        bits = []
        for s in ("NQ=F", "BTC-USD", "GC=F"):
            x = (sp.get(s) or {}).get(verdict)
            if x:
                bits.append(_scen(s, x))
        if bits:
            parts.append("<b>Що зазвичай буває далі</b>:\n" + "\n".join(bits))
    first = []
    for s, p0 in (rec.get("p0") or {}).items():
        c = _pct(s, p0)
        if c is not None:
            first.append(f"{quotes.label(s, 'uk')} {c:+.2f}%")
    if first:
        parts.append(f"<b>Перша реакція</b> (за {EV_RELEASE_MIN} хв): " + " · ".join(first))
    rs = (site.get("reactions") or {}).get(grp) or {}
    if rs.get("NQ=F"):
        parts.append(f"Звичайний розмах дня після такої події: Nasdaq ±{rs['NQ=F']['avg_abs']:.1f}%"
                     + (f", BTC ±{rs['BTC-USD']['avg_abs']:.1f}%" if rs.get("BTC-USD") else "") + ".")
    return "\n\n".join(parts) + "\n\n#вийшло"


def check_events():
    if not CHANNEL:
        return
    now = time.time()
    hm = datetime.now(BERLIN)
    ch = ch_state()
    evs = ch.setdefault("ev", {})
    for g in _upcoming_groups():
        k, ts = g["key"], g["ts"]
        rec = evs.get(k)
        # 1) анонс
        if not rec and 15 * 60 < ts - now <= EV_PREVIEW_H * 3600 and (hm.hour, hm.minute) >= (7, 30):
            mid = ch_post(ev_preview_text(g) + ch_footer())
            evs[k] = {"mid": mid, "t": now}
            store.touch()
            continue
        if not rec:
            continue
        # 2) ціни за кілька хвилин до виходу — точка відліку для «першої реакції»
        if not rec.get("p0") and 0 < ts - now <= 12 * 60:
            p0 = {}
            for s in ("NQ=F", "BTC-USD", "GC=F", "DX-Y.NYB"):
                try:
                    p0[s] = quotes.quote(s, ttl=0)[0]
                except Exception:  # noqa: BLE001
                    pass
            rec["p0"] = p0
            store.touch()
    # 3) «вийшло» — події, що вже відбулися (їх вже немає в майбутніх, тож беремо зі стану)
    groups = {x["key"]: x for x in _all_groups_recent()}
    for k, rec in list(evs.items()):
        ts = int(k.split(":")[0])
        if rec.get("done") or now < ts + EV_RELEASE_MIN * 60:
            continue
        if now > ts + 3 * 3600:
            rec["done"] = True
            store.touch()
            continue
        g = groups.get(k)
        rec["done"] = True
        store.touch()
        if g:
            ch_post(ev_release_text(g, rec) + ch_footer(), reply_to=rec.get("mid"))
    # прибирання старих записів
    for k in [k for k in evs if int(k.split(":")[0]) < now - 3 * 86400]:
        evs.pop(k, None)


def _all_groups_recent() -> list[dict]:
    """Як _upcoming_groups, але й події за останні 3 год (для поста «вийшло»)."""
    now = time.time()
    out: dict = {}
    for e in (insights.site_data().get("calendar") or {}).get("events", []):
        if not (now - 3 * 3600 <= e.get("ts", 0) <= now + 86400):
            continue
        grp = insights.EVENT_GROUP.get(e.get("title_en", ""))
        if not grp:
            continue
        e = {**e, "group": grp, "title": e.get("title_uk")}
        k = _ev_key(e)
        out.setdefault(k, {**e, "key": k, "items": []})["items"].append(e)
    return list(out.values())


def _day_verdict(moves: dict) -> str:
    st = [moves[s] for s in ("ES=F", "NQ=F") if s in moves]
    cr = [moves[s] for s in ("BTC-USD", "ETH-USD") if s in moves]
    a = sum(st) / len(st) if st else 0
    b = sum(cr) / len(cr) if cr else 0
    def w(x, big, mid):
        return "сильний ріст" if x >= big else "ріст" if x >= mid else "сильне падіння" if x <= -big else "падіння" if x <= -mid else "майже без змін"
    return f"Акції: {w(a, 1.5, 0.3)} ({a:+.1f}%), крипта: {w(b, 4, 1)} ({b:+.1f}%)."


def analysis_text() -> str:
    """Вечірній аналіз ринку: висновок дня, що сталося і чому, індикатори з поясненням, завтра, на що дивитися."""
    rows, moves, mv_en = [], {}, []
    for s in ["ES=F", "NQ=F", "BTC-USD", "ETH-USD", "GC=F", "CL=F", "DX-Y.NYB"]:
        try:
            p, c = quotes.quote(s)
        except Exception:  # noqa: BLE001
            continue
        moves[s] = c
        rows.append(html.escape(f"{quotes.label(s, 'uk'):<10} {quotes.money(s, p):>11} {c:+6.2f}%"))
        mv_en.append(f"{quotes.label(s, 'en')} {c:+.2f}%")
    try:
        import macro
        ind, facts = macro.explained_lines(moves)
    except Exception as e:  # noqa: BLE001
        design.log(f"[channel] indicators: {str(e)[:120]}")
        ind, facts = [], []
    heads = [it["title"] for it in NEWS["items"] if float(it.get("ts", 0)) > time.time() - 20 * 3600][-8:]
    try:
        heads += [h["title"] for h in insights.news("NQ=F")[:5]]
    except Exception:  # noqa: BLE001
        pass
    tmr = datetime.now(BERLIN).date() + timedelta(days=1)
    while tmr.weekday() >= 5:
        tmr += timedelta(days=1)
    nxt = [g for g in _upcoming_groups() if datetime.fromtimestamp(g["ts"], BERLIN).date() == tmr]
    nxt_txt = ", ".join(insights.GROUP_NAME["uk"].get(g["group"], "") + " о " +
                        format(datetime.fromtimestamp(g["ts"], BERLIN), "%H:%M") for g in nxt) or "важливих даних США немає"
    ai = {}
    prompt = ("Ти аналітик Telegram-каналу FGuide для звичайних людей, не професіоналів. Поясни день на ринку "
              "українською, просто і конкретно, без жаргону і без порад купувати/продавати. Спирайся ЛИШЕ на ці дані, "
              "нічого не вигадуй; якщо причину руху не видно з новин — так і скажи.\n\n"
              f"Зміни за день: {', '.join(mv_en)}\nІндикатори: {'; '.join(facts) or '-'}\n"
              f"Заголовки новин: {' | '.join(dict.fromkeys(heads)) or '-'}\nНаступний робочий день: {nxt_txt}\n\n"
              'Відповідай ЛИШЕ JSON: {"verdict": "<одне речення-висновок дня, до 120 символів>", '
              '"story": "<3-4 короткі речення, до 600 символів: що сталося і головна причина, як це пов\'язано між ринками>", '
              '"watch": ["<на що дивитися завтра, до 110 символів>", "<ще один пункт>"]}')
    for model in (insights.SMART, insights.FAST):
        try:
            import ai
            raw, stop = ai.ask(prompt, model, 2500)
            if stop == "max_tokens":
                design.log(f"[channel] analysis ai {model}: впирається в ліміт довжини")
            m = re.search(r"\{[\s\S]*\}", raw or "")
            d = json.loads(m.group(0)) if m else {}
            if insights.looks_complete(d.get("story", ""), 80) and d.get("verdict"):
                ai = d
                break
            design.log(f"[channel] analysis ai: неповна відповідь ({(raw or '')[:60]!r})")
        except Exception as e:  # noqa: BLE001
            design.log(f"[channel] analysis ai: {str(e)[:100]}")
    parts = [f"📊 <b>АНАЛІЗ РИНКУ · {datetime.now(BERLIN):%d.%m}</b>",
             f"<b>Коротко:</b> {html.escape(ai.get('verdict') or _day_verdict(moves), quote=False)}"]
    if ai.get("story"):
        parts.append(f"📰 <b>Що сталося</b>\n{html.escape(ai['story'], quote=False)}")
    parts.append("<pre>" + "\n".join(rows) + "</pre>")
    if ind:
        parts.append("🔎 <b>Що кажуть індикатори</b>\n" + "\n\n".join(ind))
    site = insights.site_data()
    if nxt:
        lines = []
        for g in nxt:
            rs = (site.get("reactions") or {}).get(g["group"]) or {}
            exp = (f" — зазвичай Nasdaq ±{rs['NQ=F']['avg_abs']:.1f}%, BTC ±{rs['BTC-USD']['avg_abs']:.1f}%"
                   if rs.get("NQ=F") and rs.get("BTC-USD") else "")
            lines.append(f"{datetime.fromtimestamp(g['ts'], BERLIN):%H:%M} {html.escape(insights.GROUP_NAME['uk'].get(g['group'], g['title'] or ''))}{exp}")
        parts.append(f"🗓 <b>{'Завтра' if tmr == datetime.now(BERLIN).date() + timedelta(days=1) else f'{tmr:%d.%m}'}</b> (час Берлін)\n" + "\n".join(lines))
    else:
        parts.append("🗓 <b>Далі</b>: важливих даних США немає — ринок рухатимуть новини й настрій.")
    watch = [w for w in (ai.get("watch") or []) if isinstance(w, str) and w.strip()][:3]
    if watch:
        parts.append("👀 <b>На що дивитися</b>\n" + "\n".join(f"• {html.escape(w.strip(), quote=False)}" for w in watch))
    return "\n\n".join(parts) + "\n\n#аналіз"


def check_analysis():
    now = datetime.now(BERLIN)
    if not CHANNEL or now.weekday() >= 5 or (now.hour, now.minute) < ANALYSIS_AT or now.hour >= 23:
        return
    ch, today = ch_state(), f"{now:%Y-%m-%d}"
    if ch.get("an") == today:
        return
    ch["an"] = today
    store.touch()
    ch_post(analysis_text() + ch_footer())


# ---------------------------------------------------------------- канал: чесна статистика точності (неділя)
ACC_AT = (18, 30)


def accuracy_text() -> str:
    now = time.time()
    week = [it for it in NEWS["items"] if now - float(it["ts"]) < 7 * 86400]
    ps = [p for it in week for p in it["preds"] if "hit" in p]
    parts = [f"🎯 <b>ТОЧНІСТЬ ПРОГНОЗІВ · ТИЖДЕНЬ ДО {datetime.now(BERLIN):%d.%m}</b>"]
    if ps:
        h = sum(p["hit"] for p in ps)
        # просте правило для порівняння: «нічого суттєвого не станеться» (↔)
        base = sum(abs(p["chg"]) < newsflash.FLAT[insights.kind(p["sym"])] for p in ps if "chg" in p)
        parts.append(f"<b>Прогнози на новини</b>: справдилось {h} з {len(ps)} ({h / len(ps):.0%}).\n"
                     f"Для порівняння, правило «ціна майже не зміниться» вгадало б {base} з {len(ps)} ({base / len(ps):.0%}).")
        by: dict = {}
        for p in ps:
            x = by.setdefault(p["sym"], [0, 0])
            x[0] += p["hit"]
            x[1] += 1
        rows = sorted(((h2 / n, s, h2, n) for s, (h2, n) in by.items() if n >= 2), reverse=True)
        if rows:
            parts.append("По активах:\n" + "\n".join(f"{quotes.label(s, 'uk')}: {h2} з {n}" for _, s, h2, n in rows[:6]))
        miss = sorted((p for p in ps if not p["hit"] and "chg" in p), key=lambda p: -abs(p["chg"]))[:1]
        if miss:
            m = miss[0]
            it = next(i for i in week if m in i["preds"])
            parts.append(f"<b>Найбільший промах</b>: «{html.escape(it['headline_uk'][:120])}» — чекали "
                         f"{newsflash.ARROW_WORD['uk'][m['dir']].replace('ймовірніше ', '')} {quotes.label(m['sym'], 'uk')}, "
                         f"а вийшло {m['chg']:+.1f}%.")
        mv = [p for p in ps if p.get("move") and p["dir"] != "↔" and "chg" in p]
        if mv:
            err = sum(abs(abs(p["chg"]) - p["move"]) for p in mv) / len(mv)
            parts.append(f"Розмір руху: у середньому помилялись на {err:.1f} п.п.")
    else:
        parts.append("Цього тижня перевірених прогнозів на новини не було.")
    acc = (insights.site_data().get("accuracy") or {})
    w, b = acc.get("week") or {}, (acc.get("base") or {})
    if w.get("total"):
        line = f"<b>Прогнози в оглядах</b> (за тиждень): справдилось {w['hits']} з {w['total']} ({w['hits'] / w['total']:.0%})"
        bot, simple = b.get("bot") or {}, b.get("simple") or {}
        if simple.get("total"):
            line += (f".\nЗа місяць: бот {bot['hits']}/{bot['total']}, просте правило {simple['hits']}/{simple['total']}")
        parts.append(line + ".")
    parts.append("Ми публікуємо і влучання, і промахи — усі прогнози записані в публічний журнал на GitHub. "
                 "Бот враховує свої помилки в наступних прогнозах.")
    return "\n\n".join(parts) + "\n\n#точність"


def check_accuracy():
    now = datetime.now(BERLIN)
    if not CHANNEL or now.weekday() != 6 or (now.hour, now.minute) < ACC_AT or now.hour >= 22:
        return
    ch, today = ch_state(), f"{now:%Y-%m-%d}"
    if ch.get("acc") == today:
        return
    ch["acc"] = today
    store.touch()
    ch_post(accuracy_text() + ch_footer())



# ---------------------------------------------------------------- канал: звіти великих компаній (будні, ~12:00)
EARN_AT = (12, 0)


def check_earnings():
    now = datetime.now(BERLIN)
    if not CHANNEL or now.weekday() >= 5 or not (EARN_AT <= (now.hour, now.minute) < (15, 0)):
        return
    ch, today = ch_state(), f"{now:%Y-%m-%d}"
    if ch.get("er") == today:
        return
    ch["er"] = today
    store.touch()
    import earnings
    done = set(ch.get("erd") or [])
    items = [x for x in earnings.upcoming() if f"{x['sym']}:{x['day']}" not in done]
    if not items:
        return
    text, info = earnings.preview(items)
    ch_post(text + ch_footer())
    ch["erd"] = (list(done) + [f"{x['sym']}:{x['day']}" for x in items])[-40:]
    pend = ch.setdefault("erres", {})
    pend.update(info)
    store.touch()


def check_earnings_results():
    """Наступного дня після звіту (≈ 16:15 Берлін, після відкриття США) — як акція зреагувала насправді."""
    now = datetime.now(BERLIN)
    if not CHANNEL or now.weekday() >= 5 or not ((16, 15) <= (now.hour, now.minute) < (19, 0)):
        return
    ch = ch_state()
    pend = ch.get("erres") or {}
    today = f"{now:%Y-%m-%d}"
    import earnings
    for sym, inf in list(pend.items()):
        if inf.get("day", "") > today:
            continue
        pend.pop(sym, None)
        store.touch()
        if inf.get("day") == today:
            t = earnings.result_text(sym, inf)
            if t:
                ch_post(t + ch_footer())


# ---------------------------------------------------------------- канал: крипто-тривоги (перекіс плеча, різкі зміни ставок, потоки ETF)
def _ddmm(day: str) -> str:
    try:
        return datetime.strptime(day, "%d %b %Y").strftime("%d.%m")
    except ValueError:
        return day


def crypto_alerts() -> list[tuple[str, str]]:
    """[(ключ, текст)] — лише справді незвичні ситуації, з поясненням простими словами."""
    import derivs
    import macro

    out = []
    for coin in ("BTC", "ETH", "SOL"):
        d = derivs.fetch(coin)
        if not d:
            continue
        f, oc = d["f"], d.get("oc")
        kind = ("hot" if f >= 0.0005 else "neg" if f <= -0.0003 else
                "oi_up" if oc is not None and oc >= 15 else "oi_down" if oc is not None and oc <= -15 else None)
        if not kind:
            continue
        pc = derivs.price_chg(coin) or 0.0
        fp = f * 100
        up = pc >= 0
        oi = f"{oc:+.1f}%" if oc is not None else "—"
        fund_word = ("звичайний, перегріву немає" if -0.01 < fp < 0.03 else
                     "високий: ставок на ріст у борг забагато" if fp >= 0.03 else "від'ємний: переважають ставки на падіння")
        if kind == "hot":
            head = f"🔥 <b>{coin}: ПЛЕЧЕ ПЕРЕГРІТЕ</b>"
            what = (f"Трейдери масово ставлять на ріст {coin} у борг: фандинг {fp:+.3f}% за 8 год — це в кілька разів вище "
                    f"норми (~0.01%). Ціна за добу {pc:+.1f}%.")
            mean = "Тим, хто ставить на ріст, доводиться доплачувати — ринок «перегрітий» оптимізмом."
            risk = ("Коли таких позицій забагато, навіть невелике падіння може запустити ланцюг примусових закриттів "
                    "(ліквідацій) і різкий відкат униз.")
        elif kind == "neg":
            head = f"🧊 <b>{coin}: ПЕРЕКІС У ШОРТИ</b>"
            what = f"Більшість ставить на падіння {coin}: фандинг {fp:+.3f}% за 8 год (від'ємний). Ціна за добу {pc:+.1f}%."
            mean = "Песимізму забагато — ті, хто ставить на падіння, доплачують тим, хто ставить на ріст."
            risk = ("Якщо ціна піде вгору, шорти почнуть примусово закриватися — це може дати різкий стрибок угору "
                    "(«шорт-сквіз»).")
        elif kind == "oi_up":
            head = f"⚡ <b>{coin}: РІЗКО ЗРОСЛИ СТАВКИ З ПЛЕЧЕМ</b>"
            what = (f"Ціна {coin} за добу {pc:+.1f}%, а кількість відкритих позицій з плечем (відкритий інтерес) {oi}. "
                    f"Фандинг {fp:+.3f}% — {fund_word}.")
            mean = (f"{'Ріст' if up else 'Падіння'} підживлюють нові ставки в борг, а не лише звичайні "
                    f"{'покупки' if up else 'продажі'}.")
            risk = (f"Такий рух нестійкий: якщо ціна {'розвернеться вниз' if up else 'відскочить угору'}, позиції з плечем "
                    "почнуть примусово закриватися, і рух у протилежний бік може бути різким.")
        else:
            head = f"💥 <b>{coin}: МАСОВЕ ЗАКРИТТЯ ПОЗИЦІЙ</b>"
            what = f"Відкритий інтерес {coin} за добу {oi}: трейдери масово закрили позиції з плечем. Ціна за добу {pc:+.1f}%."
            mean = ("Схоже на хвилю ліквідацій або фіксацію: «зайве» плече вимито з ринку.")
            risk = "Після такого очищення ринок часто стає спокійнішим — менше палива для різких рухів."
        hc = derivs.history_check(coin, d)
        hist = ""
        if hc:
            hist = (f"\n\n📊 <b>Як бувало раніше</b>\nЗа 30 днів у схожих умовах ціна наступної доби падала "
                    f"{hc['down']} з {hc['n']} разів.")
        out.append((f"{coin}:{kind}", f"{head}\n\n📍 <b>Що сталося</b>\n{html.escape(what, quote=False)}\n\n"
                                      f"💡 <b>Що це означає</b>\n{html.escape(mean, quote=False)}\n\n"
                                      f"⚠️ <b>Ризик</b>\n{html.escape(risk, quote=False)}{hist}\n\n"
                                      f"<i>Дані: {html.escape(d.get('src', ''))}. Плече — торгівля в борг; фандинг — "
                                      f"плата між тими, хто ставить на ріст і на падіння.</i>"))
    e = macro.etf_flows()
    if e and abs(e["last"]) >= 500:
        inflow = e["last"] > 0
        head = f"🏦 <b>{'У БІТКОЇН-ETF ЗАЙШЛО' if inflow else 'З БІТКОЇН-ETF ВИЙШЛО'} ${abs(e['last']):,.0f} МЛН ЗА ДЕНЬ</b>".replace(",", " ")
        what = (f"Дані за {_ddmm(e['day'])}. За останні {e['n5']} торгові дні сумарно "
                f"{'+' if e['sum5'] >= 0 else '−'}${abs(e['sum5']):,.0f} млн.").replace(",", " ")
        mean = ("Великі інвестори й фонди купують біткоїн через біржові фонди — це прямий попит на BTC." if inflow else
                "Великі інвестори й фонди забирають гроші з біткоїн-фондів — фондам доводиться продавати BTC.")
        trend = ("Потік у той самий бік кілька днів поспіль — сильніший сигнал, ніж один день."
                 if (e["sum5"] > 0) == inflow else "Але за тиждень загальний потік протилежний — це може бути разовий день.")
        out.append((f"ETF:{e['day']}", f"{head}\n\n📍 <b>Що сталося</b>\n{what}\n\n💡 <b>Що це означає</b>\n{mean}\n{trend}"))
    return out


def check_crypto_alerts():
    now = datetime.now(BERLIN)
    if not CHANNEL or QUIET[0] <= now.hour < QUIET[1]:
        return
    ch = ch_state()
    last = ch.setdefault("ca", {})
    if time.time() - ch.get("ca_chk", 0) < 30 * 60:  # перевіряємо раз на 30 хв
        return
    ch["ca_chk"] = time.time()
    store.touch()
    for key, text in crypto_alerts():
        base = key.split(":")[0] + ":" + key.split(":")[1] if not key.startswith("ETF") else key
        if time.time() - last.get(base, 0) < 24 * 3600:
            continue
        if ch_post(text + "\n\n#крипта #плече" + ch_footer()):
            last[base] = time.time()
            store.touch()
        break  # не більше одного такого поста за перевірку



# ---------------------------------------------------------------- канал: інсайдерські купівлі (SEC Form 4)
def check_insiders():
    now = datetime.now(BERLIN)
    if not CHANNEL or QUIET[0] <= now.hour < QUIET[1]:
        return
    ch = ch_state()
    if time.time() - ch.get("ins_chk", 0) < 2 * 3600:
        return
    ch["ins_chk"] = time.time()
    store.touch()
    import insiders
    first = "ins_seen" not in ch
    seen = set(ch.get("ins_seen") or [])
    try:
        buys = insiders.new_buys(seen)
    except Exception as e:  # noqa: BLE001
        design.log(f"[channel] insiders: {str(e)[:120]}")
        return
    ch["ins_seen"] = list(seen)[-800:]
    store.touch()
    if first:
        return  # перший запуск лише запам'ятовує вже подані звіти, щоб не публікувати старе
    for b in sorted(buys, key=lambda x: -x["usd"])[:2]:
        ch_post(insiders.post_text(b) + ch_footer())



def do_testnews(cid, *_):
    """/testnews (лише власник): прогноз на найсвіжішу важливу новину — тільки в особисті, без запису в журнал."""
    if str(cid) != owner_id():
        do_help(cid)
        return
    send(cid, "🧪 Беру найсвіжіші заголовки і роблю прогноз. Це бачиш лише ти, у канал і журнал не йде…")
    try:
        keep = newsflash.FRESH_MIN
        newsflash.FRESH_MIN = 12 * 60  # для тесту — заголовки за 12 год
        try:
            cands = sorted(newsflash.scan({"seen": [], "items": []}), key=lambda c: -c["pub"])[:25]
        finally:
            newsflash.FRESH_MIN = keep
        if not cands:
            send(cid, "Зараз у стрічках немає свіжих ринкових заголовків. Спробуй пізніше.")
            return
        picked = newsflash.pick(cands) or cands[:1]
        item = newsflash.forecast(picked[0], NEWS)
        if not item:
            send(cid, "Не вдалося зробити прогноз (перевір баланс Anthropic API).")
            return
        send(cid, newsflash.message(item, "uk", my_syms(cid), channel=True), parse_html=True)
    except Exception as e:  # noqa: BLE001
        msg = "Закінчився баланс Anthropic API — поповни на console.anthropic.com." if "credit balance" in str(e) else str(e)[:200]
        send(cid, f"Не вдалося: {msg}")


def do_test(cid, *_):
    """/test (лише власник): показати нові пости каналу на реальних даних — тільки в особисті, не в канал."""
    if str(cid) != owner_id():
        do_help(cid)
        return
    send(cid, "🧪 Тест нових постів каналу. Це бачиш лише ти — у канал нічого не йде. Збираю дані…")
    gs = {}
    for e in (insights.site_data().get("calendar") or {}).get("events", []):
        grp = insights.EVENT_GROUP.get(e.get("title_en", ""))
        if not grp:
            continue
        e = {**e, "group": grp, "title": e.get("title_uk")}
        k = _ev_key(e)
        gs.setdefault(k, {**e, "key": k, "items": []})["items"].append(e)
    groups = sorted(gs.values(), key=lambda g: g["ts"])
    future = [g for g in groups if g["ts"] > time.time()]
    data_rel = [g for g in groups if g["group"] in ("CPI", "PPI", "NFP") and g["ts"] < time.time()]
    g = future[0] if future else (data_rel[-1] if data_rel else (groups[-1] if groups else None))
    try:
        if g:
            when = datetime.fromtimestamp(g["ts"], BERLIN)
            send(cid, f"<i>1) Анонс події — приклад для «{html.escape(insights.GROUP_NAME['uk'].get(g['group'], ''))}» "
                      f"{when:%d.%m %H:%M}. У канал приходить за ~3 год до виходу.</i>", parse_html=True)
            send(cid, ev_preview_text(g), parse_html=True)
            past = [x for x in groups if x["ts"] < time.time() and x["group"] in ("CPI", "PPI", "NFP")]
            r = past[-1] if past else g
            when = datetime.fromtimestamp(r["ts"], BERLIN)
            send(cid, f"<i>2) «Вийшло» — приклад для «{html.escape(insights.GROUP_NAME['uk'].get(r['group'], ''))}» "
                      f"{when:%d.%m %H:%M}, факт з офіційних даних. Приходить через 12 хв після виходу, "
                      f"з першою реакцією ринку.</i>", parse_html=True)
            send(cid, ev_release_text(r, {}), parse_html=True)
        else:
            send(cid, "Цього тижня в календарі немає важливих подій США — приклад анонсу пропускаю.")
    except Exception as e:  # noqa: BLE001
        send(cid, f"Помилка в пості події: {str(e)[:200]}")
    try:
        send(cid, "<i>3) Вечірній аналіз ринку — у будні о 22:20.</i>", parse_html=True)
        send(cid, analysis_text(), parse_html=True)
    except Exception as e:  # noqa: BLE001
        send(cid, f"Помилка в аналізі: {str(e)[:200]}")
    try:
        send(cid, "<i>4) Статистика точності — щонеділі о 18:30.</i>", parse_html=True)
        send(cid, accuracy_text(), parse_html=True)
    except Exception as e:  # noqa: BLE001
        send(cid, f"Помилка в статистиці: {str(e)[:200]}")
    try:
        import earnings
        items = earnings.upcoming()
        send(cid, "<i>5) Звіти великих компаній — у будні о 12:00 (якщо є).</i>", parse_html=True)
        send(cid, earnings.preview_text(items) if items else "Найближчим робочим днем великих звітів немає.", parse_html=True)
    except Exception as e:  # noqa: BLE001
        send(cid, f"Помилка у звітах: {str(e)[:200]}")
    try:
        al = crypto_alerts()
        send(cid, "<i>6) Крипто-тривоги — лише коли плече/потоки незвичні. Зараз: "
                  + (f"{len(al)} сигнал(и)</i>" if al else "нічого незвичного</i>"), parse_html=True)
        for _, t in al[:2]:
            send(cid, t, parse_html=True)
    except Exception as e:  # noqa: BLE001
        send(cid, f"Помилка в крипто-тривогах: {str(e)[:200]}")
    send(cid, "Англомовний канал: " + ("працює ✅" if en_enabled() else
              f"не підключений — створи канал {CHANNEL_EN} і додай бота адміністратором."))


# ---------------------------------------------------------------- редактор постів для каналу (лише власник)
def do_post(cid, *_):
    if str(cid) != owner_id():
        do_help(cid)
        return
    store.user(cid)["postw"] = int(time.time())
    store.touch()
    send(cid, f"РЕДАКТОР ПОСТІВ · канал {CHANNEL}\n\nНадішли наступним повідомленням пост: текст, фото чи відео з підписом. "
              "Форматування Telegram зберігається (жирний, курсив, цитата, спойлер, посилання). "
              "Я покажу, як він виглядатиме, і опублікую лише після твого підтвердження.\n\nСкасувати: /cancel")


def capture_post(cid, msg) -> bool:
    u = store.user(cid)
    if str(cid) != owner_id() or time.time() - u.get("postw", 0) > 1800:
        return False
    if (msg.get("text") or "").startswith("/") or msg.get("text") in (T["uk"]["menu_btn"], T["en"]["menu_btn"], T["uk"]["fb_btn"], T["en"]["fb_btn"]):
        u.pop("postw", None)
        return False
    u.pop("postw", None)
    u["postm"] = msg["message_id"]
    store.touch()
    tg("copyMessage", chat_id=cid, from_chat_id=cid, message_id=msg["message_id"], reply_markup=ch_kb())
    send(cid, "Так виглядатиме пост у каналі (з кнопкою внизу). Публікуємо?",
         {"inline_keyboard": [[{"text": "Опублікувати", "callback_data": "pub"}, {"text": "Скасувати", "callback_data": "pubx"}]]})
    return True


def links_text() -> str:
    names = [("channel", "канал"), ("threads", "Threads"), ("x", "X / Twitter"), ("tiktok", "TikTok"),
             ("instagram", "Instagram"), ("friends", "друзям"), ("chats", "чати і спільноти")]
    return ("ПОСИЛАННЯ ДЛЯ РЕКЛАМИ\nКожне веде в бота; у /admin видно, скільки людей прийшло з кожного.\n\n"
            + "\n".join(f"{n}: {deep('src_' + k)}" for k, n in names))


def check_feedback():
    """Раз на день (ввечері) — зведення нових відгуків власнику; якщо нових немає — нічого не шле."""
    now = datetime.now(BERLIN)
    oid = owner_id()
    if not oid or not (FB_FROM <= (now.hour, now.minute) < FB_TO):
        return
    owner = store.user(oid)
    if owner.get("fbday") == f"{now:%Y-%m-%d}":
        return
    since = owner.get("fbsent", 0)
    items = sorted((ts, txt, u.get("goal", "?")) for c, u in store.data.items() if isinstance(u, dict)
                   for ts, txt in (u.get("fb") or []) if ts > since)
    owner["fbday"] = f"{now:%Y-%m-%d}"
    store.touch()
    if not items:
        return
    raw = "\n".join(f"- ({g}) {txt[:400]}" for _, txt, g in items[:40])
    summary = ""
    try:
        summary = insights.claude(
            "Ось відгуки користувачів Telegram-бота про ринок (у дужках — їхня мета). Українською, без markdown і емодзі, "
            "коротко: 1) Пропозиції — згрупуй схожі, вкажи скільки людей; 2) Скарги і баги; "
            "3) Що варто зробити першим (1–3 пункти). Не вигадуй того, чого немає у відгуках.\n\n" + raw, max_tokens=700)
    except Exception as e:  # noqa: BLE001
        design.log(f"[poller] feedback summary: {str(e)[:120]}")
    text = f"ВІДГУКИ ЗА ДЕНЬ · {len(items)}\n\n" + (summary.strip() + "\n\n" if summary else "") \
        + "Дослівно:\n" + "\n".join(f"— {txt[:300]}" for _, txt, _g in items[:15])
    send(oid, text[:4000])
    owner["fbsent"] = items[-1][0]
    store.touch()


def do_explain(cid, nid, mid=None):
    item = next((it for it in NEWS["items"] if it.get("id") == nid), None)
    if not item:
        send(cid, t(cid, "nx_none"))
        return
    typing(cid)
    lang = lang_of(cid)
    text = newsflash.explain(item, lang)
    if not text:
        send(cid, t(cid, "nx_err"))
        return
    p = {"chat_id": cid, "text": f"{t(cid, 'nx_head')}\n\n{text}\n\n" + ("Не фінпорада." if lang == "uk" else "Not financial advice."),
         "disable_web_page_preview": True}
    if mid:
        p["reply_parameters"] = {"message_id": mid, "allow_sending_without_reply": True}
    tg("sendMessage", **p)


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
    send(cid, t(cid, "lang"), reply_kb(cid))
    do_menu(cid)



# ---------------------------------------------------------------- рівні й ліквідність (/levels BTC)
LEVEL_PICKS = [("BTC", "BTC"), ("ETH", "ETH"), ("SOL", "SOL"), ("Nasdaq", "NQ"), ("S&P 500", "ES"),
               ("Золото", "GOLD"), ("Нафта", "OIL"), ("EUR/USD", "EURUSD")]
LEVELS_PER_DAY = 10
_lv_cache: dict = {}


def levels_pick(cid):
    rows, row = [], []
    for name, code in LEVEL_PICKS:
        row.append({"text": name, "callback_data": f"lv:{code}"})
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    send(cid, "📐 <b>Рівні й ліквідність</b>\nОбери актив або напиши, наприклад, <code>/levels BTC</code>, "
              "<code>/levels EURUSD</code>, <code>/levels NVDA</code>.\n\nПокажу графік із зонами накопичення, "
              "де стоять стопи (ліквідність), до яких рівнів може дійти ціна, і сценарії з урахуванням новин.",
         {"inline_keyboard": rows}, parse_html=True)


def do_levels(cid, args=None, *_):
    import levels

    q = " ".join(args or []).strip() if isinstance(args, list) else (args or "").strip()
    if not q:
        levels_pick(cid)
        return
    sym = levels.resolve(q)
    if not sym:
        send(cid, "Не впізнав актив. Приклади: BTC, ETH, NQ, GOLD, EURUSD, AAPL.")
        return
    u = store.user(cid)
    today = f"{datetime.now(BERLIN):%Y-%m-%d}"
    used = u.get("lv") or ["", 0]
    if str(cid) != owner_id() and used[0] == today and used[1] >= LEVELS_PER_DAY:
        send(cid, f"Сьогодні вже {LEVELS_PER_DAY} аналізів рівнів — це денний ліміт. Завтра знову можна.")
        return
    tg("sendChatAction", chat_id=cid, action="upload_photo")
    hit = _lv_cache.get(sym)
    try:
        if hit and time.time() - hit[0] < 20 * 60:
            png, text = hit[1]
        else:
            res = levels.report(sym)
            if not res:
                send(cid, "Не вдалося знайти дані для цього активу.")
                return
            png, text = res
            _lv_cache[sym] = (time.time(), res)
    except Exception as e:  # noqa: BLE001
        design.log(f"[levels] {sym}: {str(e)[:150]}")
        send(cid, "Не вдалося отримати дані графіка — спробуй пізніше або інший актив.")
        return
    u["lv"] = [today, (used[1] if used[0] == today else 0) + 1]
    store.touch()
    tg("sendPhoto", files={"photo": ("levels.png", png, "image/png")}, chat_id=cid)
    send(cid, text, {"inline_keyboard": [[{"text": "🔄 Оновити", "callback_data": f"lvr:{q.upper()[:20]}"},
                                          {"text": "Інший актив", "callback_data": "lv:"}]]}, parse_html=True)


COMMANDS = {
    "start": do_start, "help": do_help, "prices": do_prices, "price": do_prices, "list": do_list,
    "add": do_add, "remove": do_remove, "rm": do_remove, "alert": do_alert, "alerts": do_alerts,
    "hold": do_hold, "portfolio": do_portfolio, "pf": do_portfolio, "site": do_site, "app": do_site,
    "lang": do_lang, "report": do_site, "forecast": do_site, "ai": do_site, "fear": do_site,
    "why": do_why, "events": do_events, "risk": do_risk, "regime": do_regime, "digest": do_digest, "moves": do_moves,
    "admin": lambda cid, args: do_admin(cid, args), "weekly": lambda cid, args: do_weekly(cid, args), "test": lambda cid, args: do_test(cid, args), "testnews": lambda cid, args: do_testnews(cid, args),
    "news": lambda cid, args: toggle(cid, args, "news", "news_on", "news_off"),
    "panel": do_panel, "derivs": do_derivs, "levels": do_levels, "lv": do_levels, "zones": do_levels, "menu": do_menu, "settings": do_settings, "feedback": do_feedback, "fb": lambda cid, args: do_feedback(cid),
    "post": do_post, "cancel": lambda cid, args: (store.user(cid).pop("postw", None), send(cid, "Скасовано.")),
    "links": lambda cid, args: send(cid, links_text()) if str(cid) == owner_id() else do_help(cid),
    "id": lambda cid, args: send(cid, f"Chat id: {cid}" + ("\nЦе акаунт власника бота." if str(cid) == owner_id() else "")),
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
    u = store.user(cid)
    if capture_post(cid, msg):
        return
    if not text:
        do_start(cid)
        return
    if text in (T["uk"]["menu_btn"], T["en"]["menu_btn"]):
        do_menu(cid)
        return
    if text in (T["uk"]["fb_btn"], T["en"]["fb_btn"]):
        do_feedback(cid)
        return
    if not text.startswith("/"):
        if time.time() - u.get("fbw", 0) < 1800:  # чекали відгук
            save_feedback(cid, text)
            return
        if u.get("onb") and u.get("watch"):  # вільний текст — пропонуємо надіслати як відгук
            u["fbd"] = text[:1000]
            store.touch()
            ensure_kb(cid)
            send(cid, t(cid, "free"), {"inline_keyboard": [[{"text": t(cid, "fb_send"), "callback_data": "fbsend"}],
                                                           [{"text": t(cid, "menu_btn"), "callback_data": "menu"}]]})
        else:
            do_start(cid)
        return
    u.pop("fbw", None)
    if u.get("lang") and u.get("watch") and text.split()[0].split("@")[0].lower() != "/start":
        ensure_kb(cid)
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
        store.user(cid).setdefault("panel", True)  # хто має панель — отримує й щогодинне оновлення
        store.touch()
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
    elif data.startswith("goal:") and data[5:] in GOALS:
        u = store.user(cid)
        u["goal"] = data[5:]
        u.update(GOALS[data[5:]])
        store.touch()
        ask_pack(cid)
    elif data.startswith("pack:") and data[5:] in PACKS:
        u = store.user(cid)
        u["watch"] = list(PACKS[data[5:]])
        if not u.get("goal"):  # старий онбординг без питання про мету
            u["goal"] = "curious"
        store.touch()
        recommend(cid)
    elif data.startswith("lvr:"):  # «Оновити» — без кешу
        import levels
        _lv_cache.pop(levels.resolve(data[4:]) or "", None)
        do_levels(cid, [data[4:]])
    elif data.startswith("lv:"):
        if data[3:]:
            do_levels(cid, [data[3:]])
        else:
            levels_pick(cid)
    elif data == "menu":
        do_menu(cid)
    elif data == "m:why":
        why_pick(cid)
    elif data.startswith("why:"):
        do_why(cid, [data[4:]])
    elif data == "settings":
        do_settings(cid)
    elif data.startswith("set:"):
        flip_setting(cid, data[4:], mid)
    elif data == "fb":
        do_feedback(cid)
    elif data == "fbsend":
        d = store.user(cid).get("fbd")
        if d:
            save_feedback(cid, d)
        else:
            do_feedback(cid)
    elif data == "pub" and str(cid) == owner_id():
        u = store.user(cid)
        if u.get("postm") and CHANNEL:
            try:
                tg("copyMessage", chat_id=CHANNEL, from_chat_id=cid, message_id=u.pop("postm"), reply_markup=ch_kb())
                send(cid, f"Опубліковано в {CHANNEL}.")
            except Exception as e:  # noqa: BLE001
                send(cid, f"Не вдалося опублікувати: {str(e)[:150]}")
            store.touch()
    elif data == "pubx":
        store.user(cid).pop("postm", None)
        store.touch()
        send(cid, "Скасовано, нічого не публікував.")
    elif data.startswith("nx:"):
        do_explain(cid, data[3:], mid)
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
            for fn in (check_alerts, check_moves, check_digest, check_weekly, check_news, check_events, check_analysis, check_accuracy, check_earnings, check_earnings_results, check_crypto_alerts, check_insiders, en_setup,
                       check_feedback):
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
