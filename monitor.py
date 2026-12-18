#!/usr/bin/env python3
"""Внешний сторож сайтов: работает в GitHub Actions, не зависит от нашего сервера.

Каждые 15 минут проверяет публичные адреса. Если адрес не отвечает
два раза подряд — пишет в Telegram. Когда поднялся — пишет, что всё снова работает.
Состояние хранится в state.json в этом же репозитории.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

URLS = [
    ("Магазин «Диантус»", "https://diantus.mooo.com/", (200,)),
    ("Калейд", "https://diantus.mooo.com/caleido/", (200,)),
    ("Свадьба", "https://diantus.mooo.com/svadba/", (200,)),
    ("Свадьба · форма ответов", "https://diantus.mooo.com/svadba/api/stats", (200,)),
    ("Наш день", "https://diantus.mooo.com/den/", (200,)),
    ("Обучение", "https://diantus.mooo.com/learn/", (200,)),
    ("Калькулятор", "https://diantus.mooo.com/calc/", (200,)),
    ("Портфолио", "https://tfportfolio.mooo.com/", (200,)),
    ("Лимиты (панель)", "https://diantus.mooo.com/limits/", (401,)),
    ("Триаж (панель)", "https://diantus.mooo.com/triage/", (401,)),
]

STATE_FILE = "state.json"
ALERT_AFTER = 2          # сколько неудач подряд до тревоги
TIMEOUT = 25
HEARTBEAT_DAYS = 7       # коммит-«пульс», чтобы GitHub не отключил расписание


def tg_send(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        print("WARN: нет TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID")
        return False
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            ok = json.loads(r.read() or b"{}").get("ok", False)
            if not ok:
                print("WARN: Telegram вернул не ok")
            return bool(ok)
    except Exception as exc:
        print(f"WARN: Telegram error: {type(exc).__name__}: {str(exc)[:120]}")
        return False


def check(url: str, allowed: tuple[int, ...]) -> tuple[bool, str, float]:
    t0 = time.time()
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (compatible; UptimeWatch/1.0)"}
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            code = r.status
        elapsed = time.time() - t0
        if code in allowed:
            return True, str(code), elapsed
        return False, f"код {code}", elapsed
    except urllib.error.HTTPError as exc:
        elapsed = time.time() - t0
        if exc.code in allowed:
            return True, str(exc.code), elapsed
        return False, f"код {exc.code}", elapsed
    except Exception as exc:
        return False, type(exc).__name__, time.time() - t0


def main() -> int:
    now = datetime.now(timezone.utc)
    test_message = os.environ.get("TEST_MESSAGE", "").lower() in ("1", "true", "yes")

    if test_message:
        ok = tg_send(
            "✅ Внешний мониторинг сайтов подключён.\n"
            "Теперь, если сервер упадёт, тревога придёт сюда даже без него. "
            "Проверка идёт каждые 15 минут; тревога — после двух неудач подряд."
        )
        print("test message sent:", ok)
        return 0 if ok else 1

    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    checks = state.setdefault("checks", {})

    alerts: list[str] = []
    recovered: list[str] = []
    newly_alerted: list[str] = []
    changed = False

    for title, url, allowed in URLS:
        ok, detail, elapsed = check(url, allowed)
        st = checks.setdefault(url, {"fails": 0, "alerted": False})
        old = (st.get("fails", 0), bool(st.get("alerted")), st.get("last_detail"))
        if ok:
            if st.get("alerted"):
                recovered.append(title)
            st["fails"] = 0
            st["alerted"] = False
            st["last_detail"] = detail
        else:
            st["fails"] = int(st.get("fails", 0)) + 1
            st["last_detail"] = detail
            if st["fails"] >= ALERT_AFTER and not st.get("alerted"):
                alerts.append(f"• {title} — {detail}")
                newly_alerted.append(url)
                st["alerted"] = True
        st["last_ms"] = int(elapsed * 1000)
        new = (st.get("fails", 0), bool(st.get("alerted")), st.get("last_detail"))
        if new != old:
            changed = True

    sent_any = False
    if alerts:
        text = "🔴 САЙТ НЕ ОТВЕЧАЕТ (проверено извне, 2 раза подряд):\n" + "\n".join(alerts)
        if tg_send(text):
            sent_any = True
        else:
            # не смогли отправить — снимем отметку, чтобы повторить на следующем запуске
            for url in newly_alerted:
                checks[url]["alerted"] = False
            changed = True
    if recovered:
        text = "✅ СНОВА РАБОТАЕТ:\n" + "\n".join(f"• {t}" for t in recovered)
        if tg_send(text):
            sent_any = True

    # раз в неделю обновляем метку, чтобы GitHub не усыпил расписание
    hb = state.get("heartbeat")
    try:
        hb_dt = datetime.fromisoformat(hb) if hb else None
    except Exception:
        hb_dt = None
    if hb_dt is None or (now - hb_dt).days >= HEARTBEAT_DAYS:
        state["heartbeat"] = now.isoformat(timespec="seconds")
        changed = True

    status = "OK" if not alerts and not recovered else f"alerts={len(alerts)} recovered={len(recovered)}"
    print(f"{now.isoformat(timespec='seconds')} {status} sent={sent_any}")
    if changed:
        state["updated"] = now.isoformat(timespec="seconds")
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
