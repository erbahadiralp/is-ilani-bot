"""
notifier.py — Telegram bildirim gönderici
- Yeni ilan bildirimleri
- Hata alarmları
- Rate limit koruması (mesajlar arası bekleme)

NOT: APScheduler thread'leri ve python-telegram-bot v20 event loop'u çakışmasını
önlemek için mesaj gönderimi doğrudan Telegram HTTP API'si üzerinden requests
ile yapılır (asyncio kullanılmaz).
"""

from html import escape
import logging
import re
import time
from datetime import datetime
from urllib.parse import quote

import requests

import config
from source_errors import explain
from watchlist import deadline_day, normalize

logger = logging.getLogger("notifier")

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/sendMessage"


# ─── Mesaj Gönderici ────────────────────────────────────────────────────────
def _send_message(text: str, parse_mode: str = "HTML", retry: int = 3, reply_markup: dict | None = None) -> bool:
    """
    Telegram Bot API'sine doğrudan HTTP POST ile mesaj gönderir.
    Thread-safe — APScheduler thread'lerinden güvenle çağrılabilir.
    Rate limit durumunda bekler ve yeniden dener.
    """
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        logger.error("Telegram kimlik bilgileri eksik! .env dosyasını kontrol edin.")
        return False

    url = TELEGRAM_API_BASE.format(token=config.TELEGRAM_BOT_TOKEN)
    payload = {
        "chat_id": config.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup

    for attempt in range(retry):
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                return True
            elif resp.status_code == 429:
                # Rate limit — Retry-After başlığını oku
                retry_after = int(resp.json().get("parameters", {}).get("retry_after", 5))
                logger.warning("Telegram rate limit! %d saniye bekleniyor...", retry_after)
                time.sleep(retry_after + 1)
            else:
                logger.error(
                    "Telegram API hatası (deneme %d/%d): HTTP %d — %s",
                    attempt + 1,
                    retry,
                    resp.status_code,
                    resp.text[:200],
                )
                if attempt < retry - 1:
                    time.sleep(2)
        except requests.RequestException as e:
            logger.error(
                "Telegram bağlantı hatası (deneme %d/%d): %s",
                attempt + 1,
                retry,
                e,
            )
            if attempt < retry - 1:
                time.sleep(3)

    return False


# ─── Başvuru Düğmeleri ──────────────────────────────────────────────────────
STATUS_TEXT = {"applied": "Başvuruldu", "reply": "Dönüş geldi", "rejected": "Olumsuz", "skipped": "Geçildi"}
_CHOICES = {
    "": [("Başvurdum", "applied"), ("Geç", "skipped")],
    "applied": [("Dönüş geldi", "reply"), ("Olumsuz", "rejected"), ("Geri al", "undo_applied")],
    "reply": [("Olumsuz", "reply_rejected"), ("Geri al", "undo_reply")],
    "rejected": [("Geri al", "undo_rejected")],
    "skipped": [("Geri al", "undo_skipped")],
}


def day_text(value) -> str:
    """Tarihi GG.AA.YYYY yazar; okunamayan tarih için boş metin."""
    return ".".join(reversed(deadline_day(value).split("-"))) if deadline_day(value) else ""


def button_url(value) -> str:
    """Düğmeye konabilecek adres. Telegram bozuk adresli düğmede mesajın tamamını reddeder; öyleyse boş döner."""
    url = quote(str(value or "").strip(), safe="%/:?#[]@!$&'()*+,;=~")
    return url if re.match(r"https?://[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(:\d+)?([/?#]|$)", url, re.I) else ""


def job_buttons(job_id: str, status: str = "", applied_at: str = "", url: str = "") -> dict:
    """İlanı açan düğme ve ilanın o anki durumuna göre basılabilecek düğmeler."""
    link = [{"text": "İlanı aç", "url": button_url(url)}] if button_url(url) else []
    choices = [{"text": text, "callback_data": f"{action}:{job_id}"} for text, action in _CHOICES[status]]
    if not status:
        return {"inline_keyboard": [link + choices]}
    when = f" · {day_text(applied_at)}" if applied_at else ""
    return {"inline_keyboard": [[{"text": STATUS_TEXT[status] + when, "callback_data": f"show:{job_id}"}] + link, choices]}


def number_buttons(jobs: list[dict]) -> dict:
    """Listedeki her ilan için, ilanı düğmeleriyle açan numara."""
    numbers = [{"text": str(n), "callback_data": f"open:{job['id']}"} for n, job in enumerate(jobs, 1)]
    return {"inline_keyboard": [numbers[i:i + 5] for i in range(0, len(numbers), 5)]}


def _short(value, limit: int) -> str:
    text = str(value or "")
    return escape(text if len(text) <= limit else text[:limit - 1] + "…", quote=True)


def _known(value) -> str:
    """Kaynağın bildirmediği alan yerine konmuş sözler mesajda yer kaplamaz."""
    text = str(value or "").strip()
    return "" if text in ("Belirtilmemiş", "Başlığın başında yazıyor", "İlanda yazıyor", "E-postadaki ilan") else text


def send_job_list(heading: str, footer: str, jobs: list[dict]) -> bool:
    """En fazla 10 ilanı tek mesajda, numaralı düğmelerle gönderir."""
    lines = []
    for number, job in enumerate(jobs, 1):
        deadline = day_text(job.get("deadline"))
        details = [_short(job.get("experience"), 60), _short(_known(job.get("location")), 40)]
        if job.get("applied_at"):
            details.append("başvuru " + day_text(job["applied_at"]))
        elif deadline:
            details.append(f"son başvuru {deadline}")
        details.append(f'<a href="{escape(job.get("url") or "#", quote=True)}">ilana git</a>')
        lines.append(f"{number}. <b>{_short(job.get('title'), 90)}</b>" + (f" — {_short(job['company'], 40)}" if _known(job.get("company")) else "") + "\n"
                     + " · ".join(d for d in details if d))
    result = _send_message(f"{heading}\n\n" + "\n\n".join(lines) + f"\n\n<i>{footer}</i>", reply_markup=number_buttons(jobs))
    time.sleep(1.5)
    return result


# ─── İlan Bildirimi ─────────────────────────────────────────────────────────
def send_job_alert(job: dict, job_id: str = "", saved: dict | None = None) -> bool:
    """
    Yeni iş ilanı bildirimi gönder.

    job_id verilirse mesajın altına başvuru düğmeleri eklenir. saved, listeden açılan kayıtlı ilandır;
    başlık ve düğmeler onun durumuna göre yazılır.

    Beklenen job anahtarları:
        title, company, location, source, url
    """
    url = str(job.get("url") or "")
    markup = job_buttons(job_id, *((saved["status"], saved["applied_at"]) if saved else ("", "")), url) if job_id else None
    program = str(job.get("source", "")).lower() == "program"
    title = str(job.get("title") or "Başlıksız ilan")
    if program:
        title = title.removesuffix(" — program sayfası değişti")
    place = ", ".join({normalize(part): part.strip() for part in reversed(_known(job.get("location")).split(","))}.values())
    # "Deneyim:" satirinda ayni sozcuk yinelenmesin.
    experience = str(job.get("experience") or "").replace("Deneyim şartı yazmıyor", "Şart yazmıyor").replace("1 yıl deneyim istiyor", "1 yıl istiyor")
    rows = [
        ("Şirket", _known(job.get("company")), 80),
        ("Konum", place, 80),
        ("Deneyim", experience, 100),
        ("Program", "" if program else job.get("program"), 80),
        ("Son başvuru", day_text(job.get("application_deadline")), 20),
        ("Not", job.get("note"), 300),
    ]
    text = (f"{'KAYITLI İLAN' if saved else 'PROGRAM SAYFASI DEĞİŞTİ' if program else 'YENİ İLAN'}\n<b>{_short(title, 200)}</b>\n\n"
            + "\n".join(f"{name}: {_short(value, limit)}" for name, value, limit in rows if value))
    if not (markup and button_url(url)):  # Dugmeye konamayan adres metinde kalir.
        text += f'\n\n<a href="{escape(url or "#", quote=True)}">İlanı aç</a>'

    result = _send_message(text, reply_markup=markup)
    if result:
        logger.info("İlan bildirimi gönderildi: %s", job.get("title"))
    # Rate limit koruması: mesajlar arası 1.5 saniye bekle
    time.sleep(1.5)
    return result


# Hata bildirimlerini sınırlamak için son gönderim zamanlarını tutan dict
_last_error_times: dict[str, float] = {}


def send_error_alert(source: str, error: Exception) -> bool:
    """
    Scraper hatası durumunda Telegram'a hata alarmı gönder.
    Aynı kaynak için 6 saatte en fazla 1 kez alarm gönderilir (spam önleme).
    """
    now_ts = time.time()
    last_sent = _last_error_times.get(source, 0.0)

    # 6 saat = 21600 saniye
    if now_ts - last_sent < 21600:
        logger.info("Hata alarmı gönderilmedi (rate-limited): %s — %s", source, error)
        return False

    _last_error_times[source] = now_ts

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    text = (
        f"<b>HATA: {source} taraması çöktü!</b>\n"
        "\n"
        f"<b>Hata:</b> <code>{type(error).__name__}: {str(error)[:300]}</code>\n"
        f"<b>Zaman:</b> {now}\n"
        "\n"
        f"<i>Not: Bu kaynak için hata alarmları 6 saat boyunca susturuldu.</i>"
    )
    result = _send_message(text)
    if result:
        logger.info("Hata alarmı gönderildi: %s — %s", source, error)
    return result


def send_source_alert(broken: list[dict], recovered: list[str]) -> bool:
    """Bozulan ve düzelen kaynakları tek mesajda bildirir. Telegram sınırı için liste kısaltılır."""
    limit = 15
    parts = []
    if broken:
        reasons = {}
        for row in broken[:limit]:
            reasons.setdefault(explain(row["error"])[0] if "okunamadı" not in row["error"] else row["error"][:120], []).append(row["name"])
        lines = [f"• <b>{escape(', '.join(names))}</b>: {escape(reason)}" for reason, names in reasons.items()]
        if len(broken) > limit:
            lines.append(f"• … ve {len(broken) - limit} kaynak daha")
        parts.append(f"<b>{len(broken)} kaynak okunamıyor</b>\n" + "\n".join(lines)
                     + "\n<i>Buralardan şimdilik ilan gelmiyor. Düzelince haber veririm.</i>")
    if recovered:
        names = [escape(n) for n in recovered[:limit]]
        more = f" ve {len(recovered) - limit} kaynak daha" if len(recovered) > limit else ""
        parts.append("<b>Düzeldi:</b> " + ", ".join(names) + more)
    return _send_message("\n\n".join(parts)) if parts else True


# ─── Durum Mesajı ───────────────────────────────────────────────────────────
def send_status_message(stats: dict, interval: int) -> bool:
    """
    Bot durum mesajı gönder (/start, /durum komutları için kullanılır).
    """
    total = stats.get("total", 0)
    by_source = stats.get("by_source", {})
    last_found = stats.get("last_found_at", "Henüz yok")

    source_lines = "\n".join(
        f"  • {k}: {v} ilan" for k, v in by_source.items()
    ) or "  • Henüz ilan bulunamadı"

    text = (
        "<b>Job Hunter Bot — Aktif</b>\n"
        "\n"
        f"<b>Toplam takip edilen ilan:</b> {total}\n"
        "\n"
        "<b>Kaynağa göre dağılım:</b>\n"
        f"{source_lines}\n"
        "\n"
        f"<b>Son tarama sonucu:</b> {last_found}\n"
        f"<b>Tarama aralığı:</b> Her {interval} dakika\n"
        "\n"
        "<b>Komutlar:</b>\n"
        "  /tara — Anlık tarama başlat\n"
        "  /basvurular — Başvurularım ve dönüşler\n"
        "  /durum — Bu mesajı göster"
    )
    return _send_message(text)
