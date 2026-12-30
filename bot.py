"""
bot.py — Telegram Bot komut işleyicileri

Desteklenen komutlar:
  /start  — Bot durumu
  /durum  — Bot durumu (aynı)
  /tara   — Anlık manuel tarama başlat
  /basvurular — Başvurular ve dönüşler

İlan mesajlarının altındaki Başvurdum / Geç düğmeleri de burada işlenir.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from html import escape
import logging
import threading

from telegram import InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

import config
import database
import notifier

logger = logging.getLogger("bot")


# ─── /start ve /durum ────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bot durumu ve istatistikleri göster."""
    stats = database.get_stats()
    await update.message.reply_text(
        _build_status_text(stats),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def cmd_durum(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/durum — /start ile aynı."""
    await cmd_start(update, context)


# ─── /tara ──────────────────────────────────────────────────────────────────
async def cmd_tara(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Manuel anlık tarama başlat. Gece saati olsa bile çalışır."""
    from scheduler import _get_window, INTERVAL_DAY, INTERVAL_EVE

    # Bot kapaliyken yazilmis komut acilista tarama baslatmasin.
    if datetime.now(timezone.utc) - update.message.date > timedelta(minutes=10):
        return

    window = _get_window()
    window_notes = {
        "night": "\n⚠️ <i>Gece saati (00:00–07:59) aktif, ama /tara komutu yine de çalışıyor.</i>",
        "day":   f"\n☀️ <i>Mesai saati — normal tarama aralığı {INTERVAL_DAY} dk.</i>",
        "eve":   f"\n🌆 <i>Akşam saati — normal tarama aralığı {INTERVAL_EVE} dk.</i>",
    }
    note = window_notes.get(window, "")

    await update.message.reply_text(
        f"🔍 <b>Anlık tarama başlatılıyor...</b>\n"
        f"Kaynaklar taranıyor, yeni ilanlar bildirilecek.{note}",
        parse_mode="HTML",
    )

    # Taramayı ayrı thread'de çalıştır (async bot döngüsünü bloklamaz)
    def _run():
        try:
            from scheduler import run_scraping_cycle
            result = run_scraping_cycle(force=True)  # sessiz saati atla
            total_new = result.get("total_new", 0)
            by_source = result.get("by_source", {})

            lines = [f"  • {k}: {v} yeni" for k, v in by_source.items()]
            source_text = "\n".join(lines) if lines else "  • Sonuç yok"

            summary = (
                f"✅ <b>Tarama tamamlandı!</b>\n\n"
                f"📬 <b>Toplam yeni ilan:</b> {total_new}\n\n"
                f"<b>Kaynağa göre:</b>\n{source_text}"
            )
            waiting = len(database.pending_digest())
            if waiting:
                summary += f"\n\n🗞 {waiting} ilan günlük özeti bekliyor (saat {config.DIGEST_HOUR:02d}:00)."
            notifier._send_message(summary)
        except Exception as e:
            logger.error("/tara komutu hata: %s", e, exc_info=True)
            notifier._send_message(
                f"❌ <b>Tarama sırasında hata oluştu:</b>\n<code>{e}</code>"
            )

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()


# ─── Başvuru takibi ──────────────────────────────────────────────────────────
def _own_chat(update: Update) -> bool:
    """Başvuru kayıtları yalnız ayarlardaki sohbete açılır."""
    chat = update.effective_chat
    return bool(chat) and config.TELEGRAM_CHAT_ID in (str(chat.id), f"@{chat.username}")


async def cmd_basvurular(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/basvurular — başvuru sayıları, ilan türüne göre dönüşler ve son başvurular."""
    if not _own_chat(update):
        return
    jobs = database.applications()
    recent = jobs[:20]
    await update.message.reply_text(
        _build_applications_text(jobs, recent),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup.de_json(notifier.number_buttons(recent), context.bot) if recent else None,
    )


def _build_applications_text(jobs: list[dict], recent: list[dict]) -> str:
    if not jobs:
        return "📋 Henüz işaretlenmiş başvuru yok. Başvurduğun ilanın altındaki <b>✅ Başvurdum</b> düğmesine bas."

    def summary(rows):
        replies = sum(j["replied"] for j in rows)
        rejected = sum(j["status"] == "rejected" for j in rows)
        silent = sum(j["status"] == "applied" for j in rows)
        return f"{len(rows)} başvuru, {replies} dönüş, {rejected} olumsuz, {silent} ses yok"

    groups: dict[str, list[dict]] = {}
    for job in jobs:
        groups.setdefault(job.get("experience") or "Diğer", []).append(job)
    kinds = "\n".join(f"  • {escape(name)}: {summary(rows)}" for name, rows in sorted(groups.items(), key=lambda g: -len(g[1])))
    lines = "\n".join(
        f"{n}. {notifier._short(j.get('title'), 60)} — {notifier._short(j.get('company'), 30)}\n"
        f"    {notifier.STATUS_TEXT[j['status']]} · {notifier.day_text(j['applied_at'])}"
        for n, j in enumerate(recent, 1)
    )
    return (
        f"📋 <b>BAŞVURULARIM</b>\n{summary(jobs)}\n\n"
        f"<b>İlan türüne göre:</b>\n{kinds}\n\n"
        f"<b>Son başvurular:</b>\n{lines}\n\n"
        "<i>Dönüşü işaretlemek için numarasına bas.</i>"
    )


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """İlan mesajlarındaki düğmeler. Önce kayıt yapılır; Telegram yanıtı başarısız olsa da işaret kaybolmaz."""
    query = update.callback_query
    if not _own_chat(update):
        return
    action, _, job_id = (query.data or "").partition(":")
    changed = database.change_status(job_id, action) if action in database.STATUS_CHANGES else None
    job = database.get_job(job_id)
    if not job:
        reply = "Bu ilanın kaydı bulunamadı."
    elif changed is False:
        reply = "Bu ilan başka bir mesajdan işaretlenmiş; düğmeler güncellendi."
    elif action == "open":
        reply = "İlan açılıyor"
    else:
        reply = notifier.STATUS_TEXT.get(job["status"], "↩️ İşaret kaldırıldı")
    try:
        await query.answer(reply)
    except TelegramError as exc:  # Bot kapaliyken basilan dugmenin yanit suresi dolmus olabilir.
        logger.info("Düğme yanıtı gönderilemedi: %s", exc)
    if not job:
        return
    if action == "open":
        await asyncio.to_thread(notifier.send_job_alert, job, job_id, job)
        return
    try:
        markup = notifier.job_buttons(job_id, job["status"], job["applied_at"])
        await query.edit_message_reply_markup(InlineKeyboardMarkup.de_json(markup, context.bot))
    except TelegramError as exc:  # Dugmeler zaten guncelse Telegram hata doner.
        logger.info("Düğmeler güncellenmedi: %s", exc)


# ─── Yardımcı ────────────────────────────────────────────────────────────────
def _build_status_text(stats: dict) -> str:
    from scheduler import _get_window, INTERVAL_DAY, INTERVAL_EVE

    from watchlist import coverage
    radar = coverage()
    missing = sum(c["status"] == "needs_source" for c in radar)
    enabled_count = sum(c["enabled"] for c in radar)
    total = stats.get("total", 0)
    by_source = stats.get("by_source", {})
    last_found = stats.get("last_found_at", "Henüz yok")
    broken = database.broken_sources(config.SOURCE_ALERT_AFTER)
    broken_text = f"🚨 <b>Okunamayan kaynak ({len(broken)}):</b> {escape(', '.join(broken[:30]))}\n" if broken else "✅ Okunamayan kaynak yok\n"

    source_lines = "\n".join(
        f"  • {k.capitalize()}: {v} ilan" for k, v in by_source.items()
    ) or "  • Henüz ilan bulunamadı"

    window = _get_window()
    window_status = {
        "day":   f"☀️ <b>Mod:</b> Aktif mesai — her {INTERVAL_DAY} dakika",
        "eve":   f"🌆 <b>Mod:</b> Akşam saati — her {INTERVAL_EVE} dakika",
        "night": "🌙 <b>Mod:</b> Gece sessiz saati (00:00–07:59) — tarama yok",
    }.get(window, "")

    return (
        "🤖 <b>Job Hunter Bot — Aktif ✅</b>\n"
        "\n"
        f"{window_status}\n"
        f"🏢 Şirket/program: 24 saat, her {config.COMPANY_INTERVAL_MINUTES} dk\n"
        f"Radar: {len(radar)} şirket, etkin kaynağa eşleşen: {enabled_count}, adresi eksik: {missing}\n"
        f"{broken_text}"
        "\n"
        f"📊 <b>Toplam takip edilen ilan:</b> {total}\n"
        "\n"
        "<b>Kaynağa göre dağılım:</b>\n"
        f"{source_lines}\n"
        "\n"
        f"🕐 <b>Son bulunan ilan:</b> {last_found}\n"
        "\n"
        "<b>Tarama programı:</b>\n"
        f"  ☀️ 08:00–18:59 → her {INTERVAL_DAY} dk\n"
        f"  🌆 19:00–23:59 → her {INTERVAL_EVE} dk\n"
        "  🌙 00:00–07:59 → LinkedIn/Indeed taraması yok\n"
        f"  🗞 {config.DIGEST_HOUR:02d}:00 → günlük özet ve hatırlatmalar\n"
        "\n"
        "📌 <b>Komutlar:</b>\n"
        "  /tara — Anlık tarama başlat\n"
        "  /basvurular — Başvurularım ve dönüşler\n"
        "  /durum — Bu mesajı göster"
    )


# ─── Uygulama Oluşturucu ─────────────────────────────────────────────────────
def create_application() -> Application:
    """Telegram bot uygulamasını oluştur ve komutları kaydet."""
    if not config.TELEGRAM_BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN boş! .env dosyasını kontrol edin.")

    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("durum", cmd_durum))
    app.add_handler(CommandHandler("tara", cmd_tara))
    app.add_handler(CommandHandler("basvurular", cmd_basvurular))
    app.add_handler(CallbackQueryHandler(on_button))

    logger.info("Telegram bot uygulaması hazır.")
    return app
