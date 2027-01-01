"""
main.py — Job Hunter Telegram Bot — Ana Giriş Noktası

Başlatma sırası:
1. Veritabanını başlat
2. APScheduler'ı başlat
3. İlk taramayı arka planda başlat
4. Telegram bot'u polling modunda çalıştır (asenkron)
"""

import logging
import os
import sys

import config  # logging setup burada yapılır

logger = logging.getLogger("main")


def first_scan():
    """Açılış taraması. Arka planda çalışır; dakikalar sürerken komutlar ve düğmeler yanıtsız kalmaz."""
    from scheduler import run_company_cycle, run_scraping_cycle
    try:
        run_scraping_cycle()
        run_company_cycle()
    except Exception as e:
        logger.error("İlk tarama hatası: %s", e, exc_info=True)


def close_now():
    """Süren taramayı beklemeden kapanır.

    Python normalde bütün iş parçacıklarının bitmesini bekler: kapanış dakikalar sürer, yarım kalan tarama da
    yeni iş açamadığı için sahte çökme alarmı gönderir. Yalnız o an gönderilen ilanın kaydedilmesi beklenir.
    """
    from scheduler import _delivery_lock
    _delivery_lock.acquire(timeout=20)
    logging.shutdown()
    os._exit(0)


def main():
    logger.info("╔══════════════════════════════════════╗")
    logger.info("║     Job Hunter Telegram Bot v1.0     ║")
    logger.info("╚══════════════════════════════════════╝")

    # ── 1. Ön Kontrol ──────────────────────────────────────────────────────
    if not config.TELEGRAM_BOT_TOKEN:
        logger.critical("TELEGRAM_BOT_TOKEN tanımlı değil! .env dosyasını kontrol edin.")
        sys.exit(1)
    if not config.TELEGRAM_CHAT_ID:
        logger.critical("TELEGRAM_CHAT_ID tanımlı değil! .env dosyasını kontrol edin.")
        sys.exit(1)

    # ── 2. Veritabanı ──────────────────────────────────────────────────────
    import database
    database.init_db()

    # ── 3. Scheduler ───────────────────────────────────────────────────────
    from scheduler import create_scheduler
    scheduler = create_scheduler()
    scheduler.start()
    logger.info("Scheduler başlatıldı.")

    # ── 4. Başlangıç Bildirimi ─────────────────────────────────────────────
    import notifier
    from scheduler import INTERVAL_DAY
    stats = database.get_stats()
    notifier.send_status_message(stats, INTERVAL_DAY)

    # ── 5. İlk Taramayı Hemen Çalıştır ────────────────────────────────────
    logger.info("İlk tarama başlıyor (bekleme olmadan)...")
    scheduler.add_job(first_scan, id="first_scan")

    # ── 6. Telegram Bot (Polling) ──────────────────────────────────────────
    from bot import create_application
    app = create_application()

    logger.info("Telegram bot polling başlatılıyor...")
    logger.info("Durdurmak için Ctrl+C.")

    try:
        app.run_polling(
            allowed_updates=["message", "callback_query"],
            drop_pending_updates=False,  # Bot kapalıyken basılan düğmeler işlensin
        )
    except KeyboardInterrupt:
        logger.info("Bot durduruldu (Ctrl+C).")
    finally:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler kapatıldı.")
        logger.info("Bot temiz şekilde sonlandırıldı.")
    close_now()  # Beklenmeyen hatada buraya gelinmez; hata loga yazılır.


if __name__ == "__main__":
    main()
