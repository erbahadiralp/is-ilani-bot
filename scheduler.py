"""
scheduler.py — APScheduler görev yöneticisi

Zaman dilimine göre akıllı tarama aralığı:
  ☀️  08:00 – 18:59  →  Her 15 dakikada bir  (aktif mesai)
  🌆  19:00 – 23:59  →  Her 45 dakikada bir  (akşam saatleri)
  🌙  00:00 – 07:59  →  Tarama yok           (gece sessiz saati)

/tara komutu her zaman çalışır — zaman dilimini atlar.
"""

import logging
import threading
from datetime import datetime

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

import config
import database
import notifier
from scrapers.program_scraper import ProgramScraper
from scrapers.kariyer_mail import KariyerMailScraper
from scrapers import KariyerScraper, JobSpyScraper, CompanyScraper

logger = logging.getLogger("scheduler")

_delivery_lock = threading.Lock()
_company_lock = threading.Lock()
_cycle_lock = threading.Lock()

TZ = pytz.timezone("Europe/Istanbul")

# ─── Zaman Dilimi Tanımları ──────────────────────────────────────────────────
#
#  DAY   : 08:00 – 18:59  → aktif mesai, 15 dk
#  EVE   : 19:00 – 23:59  → akşam, 45 dk
#  NIGHT : 00:00 – 07:59  → gece, tarama yok
#
INTERVAL_DAY   = 15   # dakika — mesai saati
INTERVAL_EVE   = 45   # dakika — akşam saati
NIGHT_START_H  = 0    # gece başlangıcı
NIGHT_END_H    = 8    # gece bitişi (08:00 = gündüz başlar)
EVE_START_H    = 19   # akşam başlangıcı


def _get_window() -> str:
    """
    Şu anki zaman dilimine göre 'day' | 'eve' | 'night' döner.
    Tüm saatler Europe/Istanbul (TR) saat dilimine göredir.
    """
    hour = datetime.now(TZ).hour
    if NIGHT_START_H <= hour < NIGHT_END_H:   # 00–07
        return "night"
    elif EVE_START_H <= hour <= 23:            # 19–23
        return "eve"
    else:                                      # 08–18
        return "day"


def _is_quiet_hours() -> bool:
    """Gece saati mi? (bot.py sessiz saat gösterimi için kullanır)"""
    return _get_window() == "night"


# Sessiz saat aralığı gösterimi için (bot.py /durum komutu)
QUIET_START = (NIGHT_START_H, 0)
QUIET_END   = (NIGHT_END_H,   0)


# ─── Scraping Döngüsü ────────────────────────────────────────────────────────
def run_scraping_cycle(force: bool = False) -> dict:
    if not _cycle_lock.acquire(blocking=False):
        return {"total_new": 0, "by_source": {}, "skipped": True}
    try:
        return _run_scraping_cycle(force)
    finally:
        _cycle_lock.release()


def _run_scraping_cycle(force: bool = False) -> dict:
    """
    Tüm kaynakları tarar, yeni ilanları DB'ye kaydeder, Telegram'a bildirir.

    force=True → zaman dilimi kontrolünü atla (/tara komutu kullanır)
    """
    window = _get_window()

    # ── Gece Kontrolü ────────────────────────────────────────────────────────
    if not force and window == "night":
        now_str = datetime.now(TZ).strftime("%H:%M")
        logger.info(
            "🌙 Gece sessiz saati (%s). Tarama 08:00'e ertelendi.", now_str
        )
        return {"total_new": 0, "by_source": {}, "skipped": True, "window": "night"}

    window_label = {
        "day": f"☀️ Mesai ({INTERVAL_DAY} dk aralık)",
        "eve": f"🌆 Akşam ({INTERVAL_EVE} dk aralık)",
    }.get(window, window)

    logger.info("=" * 55)
    logger.info("Tarama döngüsü başlıyor... | %s", window_label)
    logger.info("=" * 55)

    scrapers = [
        JobSpyScraper(),    # LinkedIn + Indeed — python-jobspy
    ]

    if config.KARIYER_ENABLED:
        scrapers.append(KariyerScraper())

    total_new = 0
    stats_per_source: dict[str, int] = {}

    for scraper in scrapers:
        source = scraper.SOURCE_NAME
        logger.info("▶ %s taranıyor...", source)
        jobs = scraper.safe_scrape()

        new_count = 0
        for job in jobs:
            if database.save_job(job):
                new_count += 1

        if hasattr(scraper, "source_results"):
            report_source_health(scraper)
        stats_per_source[source] = new_count
        total_new += new_count
        logger.info("✓ %s: %d yeni ilan", source, new_count)

    logger.info("=" * 55)
    logger.info("Döngü tamamlandı. Toplam yeni ilan: %d", total_new)
    logger.info("=" * 55)

    deliver_pending()
    if force:
        company_result = run_company_cycle()
        total_new += company_result["total_new"]
        stats_per_source.update(company_result["by_source"])
    return {
        "total_new": total_new,
        "by_source": stats_per_source,
        "skipped": False,
        "window": window,
    }


def deliver_pending():
    with _delivery_lock:
        for job_id, job in database.pending_alerts():
            if notifier.send_job_alert(job, job_id):
                database.mark_notified(job_id)
            else:
                break


def run_daily_summary(now=None):
    """Günde bir kez hatırlatmaları ve günlük özeti gönderir.

    Sık çağrılır: bot o saatte kapalıysa ya da Telegram'a ulaşılamadıysa kalan bölüm sonraki çağrıda gider.
    """
    now = now or datetime.now(TZ)
    today = now.date()
    if now.hour < config.DIGEST_HOUR or database.get_state("daily_summary") == today.isoformat():
        return
    with _delivery_lock:
        sections = (
            # Hatirlatmalar once okunur; ozette ilk kez bildirilecek ilan ayni gun bir de hatirlatilmaz.
            ("reminded", database.closing_jobs(today, config.DEADLINE_REMINDER_DAYS), "⏳ <b>SON BAŞVURU YAKLAŞIYOR</b>",
             "İşaretlemek için numarasına bas: Başvurdum veya Geç."),
            ("followed_up", database.silent_applications(config.APPLICATION_REMINDER_DAYS),
             f"⏰ <b>{config.APPLICATION_REMINDER_DAYS} GÜNDÜR DÖNÜŞ GELMEYEN BAŞVURULAR</b>",
             "Dönüş geldiyse ya da olumsuz sonuçlandıysa numarasına basıp işaretle."),
            ("notified", database.pending_digest(), "🗞 <b>GÜNLÜK ÖZET</b>",
             "İşaretlemek için numarasına bas: Başvurdum veya Geç."),
        )
        for column, jobs, heading, footer in sections:
            for start in range(0, len(jobs), 10):
                chunk = jobs[start:start + 10]
                count = f" ({start + 1}-{start + len(chunk)} / {len(jobs)})" if len(jobs) > 10 else f" ({len(jobs)})"
                if not notifier.send_job_list(heading + count, footer, chunk):
                    return
                database.mark_jobs(column, [job["id"] for job in chunk])
        database.set_state("daily_summary", today.isoformat())


def report_source_health(scraper):
    """Üst üste SOURCE_ALERT_AFTER taramada okunamayan kaynaklar için bir kez alarm gönderir."""
    results = scraper.source_results
    if not results:
        return  # Tarama hic baslamadi; safe_scrape kendi alarmini gonderir.
    kind = scraper.SOURCE_NAME
    try:
        named = [{**r, "name": f"{r['company']} / {r['name']}" if r.get("company") else r["name"]} for r in results]
        broken, recovered = database.update_source_health(kind, named, config.SOURCE_ALERT_AFTER)
        if (broken or recovered) and notifier.send_source_alert(broken, recovered):
            database.mark_source_alerts(kind, broken, recovered)
    except Exception as exc:
        # Alarm hatasi ilan bildirimini engellememeli.
        logger.error("Kaynak alarmi islenemedi: %s", exc, exc_info=True)


def run_company_cycle():
    if not _company_lock.acquire(blocking=False):
        return {"total_new": 0, "by_source": {}, "skipped": True}
    try:
        counts = {}
        for scraper in (CompanyScraper(), ProgramScraper(), KariyerMailScraper()):
            counts[scraper.SOURCE_NAME] = sum(database.save_job(job) for job in scraper.safe_scrape())
            if hasattr(scraper, "source_results"):
                report_source_health(scraper)
        deliver_pending()
        return {"total_new": sum(counts.values()), "by_source": counts, "skipped": False}
    finally:
        _company_lock.release()


# ─── DB Bakımı ───────────────────────────────────────────────────────────────
def run_db_cleanup():
    """30 günden eski ilanları sil."""
    deleted = database.cleanup_old_jobs(days=3650)
    logger.info("Haftalık DB temizliği: %d eski kayıt silindi", deleted)


# ─── Scheduler Başlatma ──────────────────────────────────────────────────────
def create_scheduler() -> BackgroundScheduler:
    """
    APScheduler'ı 3 zaman dilimine göre yapılandırır.

    Mesai (08:00–18:59)  → CronTrigger: her 15 dakikada
    Akşam (19:00–23:59)  → CronTrigger: her 45 dakikada
    Gece  (00:00–07:59)  → Görev yok (hiç tetiklenmez)
    """
    scheduler = BackgroundScheduler(
        timezone="Europe/Istanbul",
        job_defaults={
            "coalesce": True,           # Gecikmiş çalışmaları birleştir
            "max_instances": 1,         # Aynı anda tek instance
            "misfire_grace_time": 300,  # 5 dk gecikmeye tolerans
        },
    )

    scheduler.add_job(run_company_cycle, "interval", minutes=config.COMPANY_INTERVAL_MINUTES,
                      id="company_watch", name="Sirket ve program takibi (24 saat)", replace_existing=True)
    scheduler.add_job(deliver_pending, "interval", minutes=2,
                      id="notification_retry", replace_existing=True)
    scheduler.add_job(run_daily_summary, "interval", minutes=5,
                      id="daily_summary", name="Gunluk ozet ve hatirlatmalar", replace_existing=True)

    # ── Görev 1: Mesai Taraması (08:00 – 18:59, her 15 dk) ──────────────────
    # minute='0,15,30,45' → 08:00, 08:15, 08:30, 08:45, 09:00 ... 18:45
    scheduler.add_job(
        run_scraping_cycle,
        trigger=CronTrigger(
            hour="8-18",
            minute="0,15,30,45",
            timezone=TZ,
        ),
        id="scraping_day",
        name=f"Mesai Tarama (her {INTERVAL_DAY} dk)",
        replace_existing=True,
    )

    # ── Görev 2: Akşam Taraması (19:00 – 23:59, her 45 dk) ─────────────────
    # 19:00, 19:45, 20:30, 21:15, 22:00, 22:45, 23:30
    scheduler.add_job(
        run_scraping_cycle,
        trigger=CronTrigger(
            hour="19-23",
            minute="0,45",
            timezone=TZ,
        ),
        id="scraping_eve",
        name=f"Akşam Tarama (her {INTERVAL_EVE} dk)",
        replace_existing=True,
    )

    # ── Görev 3: Haftalık DB Bakımı (Pazartesi 08:00) ────────────────────────
    scheduler.add_job(
        run_db_cleanup,
        trigger=CronTrigger(day_of_week="mon", hour=8, minute=5, timezone=TZ),
        id="db_cleanup",
        name="Haftalık DB Temizliği",
        replace_existing=True,
    )

    logger.info(
        "Scheduler hazır:\n"
        "  ☀️  08:00–18:59 → her %d dakika\n"
        "  🌆  19:00–23:59 → her %d dakika\n"
        "  🌙  00:00–07:59 → tarama yok",
        INTERVAL_DAY,
        INTERVAL_EVE,
    )
    return scheduler
