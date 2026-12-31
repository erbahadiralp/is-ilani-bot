"""Basvuru takibi, son basvuru tarihi ve gunluk ozet testleri. Ag ve gercek Telegram kullanilmaz."""
import ast
import asyncio
from datetime import date, datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import watchlist

TODAY = datetime.now(ZoneInfo("Europe/Istanbul")).date()
OPEN, EXPECTS, EARLY, STUDENT = (watchlist.LABELS[k] for k in ("open", "expects", "early", "student"))


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = types.ModuleType("config")
        config.DB_PATH = str(Path(self.tmp.name) / "jobs.db")
        config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = "test", "42"
        config.DIGEST_HOUR, config.DEADLINE_REMINDER_DAYS, config.APPLICATION_REMINDER_DAYS = 19, 3, 14
        modules = patch.dict(sys.modules, {"config": config})
        modules.start()
        self.addCleanup(modules.stop)
        self.config = config
        self.db = self.load("database")
        self.db.init_db()
        self.notifier = self.load("notifier")
        self.notifier.time = Mock()
        self.sent = []
        self.telegram_ok = True
        def post(url, json, timeout):
            if self.telegram_ok:
                self.sent.append(json)
            return Mock(status_code=200 if self.telegram_ok else 500, text="")
        self.notifier.requests = types.SimpleNamespace(post=post, RequestException=OSError)

    def load(self, name):
        spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # patch.dict test sonunda geri alir.
        spec.loader.exec_module(module)
        return module

    def scheduler(self, name):
        tree = ast.parse((ROOT / "scheduler.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
        scope = {"database": self.db, "notifier": self.notifier, "config": self.config, "datetime": datetime,
                 "TZ": ZoneInfo("Europe/Istanbul"), "_delivery_lock": threading.Lock()}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "scheduler.py", "exec"), scope)
        return scope[name]

    def summary(self, hour=19, days=0):
        self.scheduler("run_daily_summary")(datetime(TODAY.year, TODAY.month, TODAY.day, hour, 5) + timedelta(days=days))

    def add(self, key, label=EARLY, deadline="", sent=False, **extra):
        job = {"title": f"İlan {key}", "company": "Test & Co", "source": "company", "location": "İstanbul",
               "url": f"https://example.com/{key}?a=1&b=2", "experience": label, "application_deadline": deadline, **extra}
        self.assertTrue(self.db.save_job(job))
        job_id = self.db._job_id(job["url"])
        if sent:
            with self.db._get_conn() as conn:
                conn.execute("UPDATE jobs SET notified=1, found_at=? WHERE id=?", ((datetime.now() - timedelta(days=5)).isoformat(), job_id))
        return job_id

    def press(self, data, chat=42):
        if not hasattr(self, "bot"):
            self.bot = self.load("bot")
        query = types.SimpleNamespace(data=data, answer=AsyncMock(), edit_message_reply_markup=AsyncMock())
        update = types.SimpleNamespace(callback_query=query, effective_chat=types.SimpleNamespace(id=chat, username=None))
        asyncio.run(self.bot.on_button(update, types.SimpleNamespace(bot=None)))
        return query

    @staticmethod
    def actions(markup):
        rows = markup["inline_keyboard"] if isinstance(markup, dict) else markup.to_dict()["inline_keyboard"]
        return [b["callback_data"].split(":")[0] for row in rows for b in row]

    def test_deadline_formats(self):
        for value, expected in (("2027-01-27", "2027-01-27"), ("15.01.2027", "2027-01-15"), ("5/1/2027", "2027-01-05"),
                                ("2027-01-26T22:30:00+00:00", "2027-01-27"), ("2027-01-26T22:30:00Z", "2027-01-27"),
                                ("2027-01-27T00:00:00", "2027-01-27"), ("", ""), (None, ""), ("yakında", ""), ("31.02.2027", "")):
            self.assertEqual(watchlist.deadline_day(value), expected, value)

    def test_only_open_and_expects_wait_for_digest(self):
        waiting = {k for k, label in watchlist.LABELS.items() if watchlist.waits_for_digest({"experience": label})}
        self.assertEqual(waiting, {"open", "expects"})
        self.assertFalse(watchlist.waits_for_digest({"source": "program"}))
        for days, waits in ((1, False), (2, False), (3, True)):  # Suresi dolmak uzere olan ilan ozeti beklemez.
            job = {"experience": OPEN, "application_deadline": (date(2027, 1, 1) + timedelta(days=days)).isoformat()}
            self.assertEqual(watchlist.waits_for_digest(job, date(2027, 1, 1)), waits)

    def test_alert_has_deadline_and_buttons(self):
        job_id = self.add("a", deadline="2099-01-15")
        self.scheduler("deliver_pending")()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Son başvuru: <b>15.01.2099</b>", self.sent[0]["text"])
        self.assertEqual(self.actions(self.sent[0]["reply_markup"]), ["applied", "skipped"])
        for action in self.db.STATUS_CHANGES:  # Telegram siniri 64 bayt.
            self.assertLessEqual(len(f"{action}:{job_id}".encode()), 64)

    def test_every_button_has_a_handler(self):
        for status, choices in self.notifier._CHOICES.items():
            for _, action in choices:
                self.assertEqual(self.db.STATUS_CHANGES[action][0], status or None, action)

    def test_application_lifecycle_and_undo(self):
        job_id = self.add("a", sent=True)
        for action, status, replied in (("skipped", "skipped", False), ("undo_skipped", "", False), ("applied", "applied", False),
                                        ("reply", "reply", True), ("reply_rejected", "rejected", True), ("undo_rejected", "reply", True),
                                        ("undo_reply", "applied", False), ("rejected", "rejected", False), ("undo_rejected", "applied", False),
                                        ("undo_applied", "", False)):
            query = self.press(f"{action}:{job_id}")
            job = self.db.get_job(job_id)
            self.assertEqual((job["status"], job["replied"]), (status, replied), action)
            shown = self.actions(query.edit_message_reply_markup.call_args.args[0])
            self.assertEqual(shown, self.actions(self.notifier.job_buttons(job_id, status)), action)
        self.assertEqual(job["applied_at"], "")

    def test_stale_button_cannot_overwrite_and_foreign_chat_is_ignored(self):
        job_id = self.add("a", sent=True)
        self.press(f"applied:{job_id}", chat=7)
        self.assertEqual(self.db.get_job(job_id)["status"], "")
        self.press(f"applied:{job_id}")
        self.press(f"reply:{job_id}")
        applied_at = self.db.get_job(job_id)["applied_at"]
        for action in ("applied", "skipped", "undo_applied"):
            query = self.press(f"{action}:{job_id}")
            self.assertIn("başka bir mesajdan", query.answer.call_args.args[0])
        job = self.db.get_job(job_id)
        self.assertEqual((job["status"], job["applied_at"]), ("reply", applied_at))
        self.assertIn("bulunamadı", self.press("applied:yok").answer.call_args.args[0])

    def test_mark_survives_failed_telegram_answer(self):
        from telegram.error import BadRequest
        job_id = self.add("a", sent=True)
        self.bot = self.load("bot")
        query = types.SimpleNamespace(data=f"applied:{job_id}", answer=AsyncMock(side_effect=BadRequest("Query is too old")),
                                      edit_message_reply_markup=AsyncMock(side_effect=BadRequest("Message is not modified")))
        update = types.SimpleNamespace(callback_query=query, effective_chat=types.SimpleNamespace(id=42, username=None))
        asyncio.run(self.bot.on_button(update, types.SimpleNamespace(bot=None)))
        self.assertEqual(self.db.get_job(job_id)["status"], "applied")

    def test_digest_is_sent_once_a_day_with_numbers_that_open_the_ad(self):
        ids = [self.add(f"d{n}", OPEN if n % 2 else EXPECTS, title="Ç" * 200 + "<b>") for n in range(23)]
        self.add("acil")
        self.scheduler("deliver_pending")()
        self.assertEqual(len(self.sent), 1)  # Yalniz yeni mezun ilani hemen gider.
        self.summary(hour=18)
        self.assertEqual(len(self.sent), 1)
        self.summary()
        digests = self.sent[1:]
        self.assertEqual([len(self.actions(m["reply_markup"])) for m in digests], [10, 10, 3])
        self.assertEqual([b["callback_data"] for m in digests for row in m["reply_markup"]["inline_keyboard"] for b in row], ["open:" + i for i in ids])
        for message in digests:
            self.assertLess(len(re.sub(r"<[^>]+>", "", message["text"])), 4096)
            self.assertNotIn("<b><b>", message["text"])
        self.add("sonradan", OPEN)
        self.summary(hour=23)
        self.assertEqual(len(self.sent), 4)
        self.summary(days=1)
        self.assertEqual(len(self.sent), 5)
        self.press("open:" + ids[0])
        for part in ("Kayıtlı ilan", "Test &amp; Co · İstanbul", "https://example.com/d0?a=1&amp;b=2"):
            self.assertIn(part, self.sent[-1]["text"])
        self.assertEqual(self.actions(self.sent[-1]["reply_markup"]), ["applied", "skipped"])

    def test_failed_digest_is_retried_without_repeating_sent_part(self):
        for n in range(12):
            self.add(f"d{n}", OPEN)
        self.telegram_ok = False
        self.summary()
        self.assertEqual(len(self.db.pending_digest()), 12)
        self.telegram_ok = True
        self.db.mark_jobs("notified", [j["id"] for j in self.db.pending_digest()[:10]])
        self.summary()
        self.assertEqual([len(self.actions(m["reply_markup"])) for m in self.sent], [2])
        self.assertEqual(self.db.pending_digest(), [])

    def test_waiting_digest_does_not_block_urgent_alerts(self):
        for n in range(105):
            self.add(f"d{n}", OPEN)
        urgent = self.add("acil")
        self.assertEqual([i for i, _ in self.db.pending_alerts()], [urgent])

    def test_deadline_reminder_once_and_only_for_undecided_ads(self):
        day = lambda n: (TODAY + timedelta(days=n)).isoformat()
        due = self.add("yakin", deadline=day(3), sent=True)
        self.add("uzak", deadline=day(4), sent=True)
        self.add("gecmis", deadline=day(-1), sent=True)
        self.add("ogrenci", STUDENT, deadline=day(1), sent=True)
        self.add("yeni", deadline=day(2))
        for key, action in (("basvurdu", "applied"), ("gecti", "skipped")):
            self.db.change_status(self.add(key, deadline=day(1), sent=True), action)
        self.summary()
        self.summary(hour=20)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("SON BAŞVURU YAKLAŞIYOR", self.sent[0]["text"])
        self.assertEqual(self.sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "open:" + due)
        self.assertEqual(len(self.actions(self.sent[0]["reply_markup"])), 1)
        self.assertEqual(self.db.closing_jobs(TODAY, 3), [])

    def test_known_ad_gets_new_or_extended_deadline(self):
        job_id = self.add("a", sent=True)
        job = {"title": "İlan a", "source": "company", "url": "https://example.com/a?a=1&b=2", "experience": EARLY}
        for days in (1, 2):
            deadline = (TODAY + timedelta(days=days)).isoformat()
            self.assertFalse(self.db.save_job({**job, "application_deadline": deadline}))
            self.assertEqual([j["deadline"] for j in self.db.closing_jobs(TODAY, 3)], [deadline])
            self.db.mark_jobs("reminded", [job_id])
            self.assertFalse(self.db.save_job({**job, "application_deadline": deadline}))
            self.assertEqual(self.db.closing_jobs(TODAY, 3), [])
        self.assertFalse(self.db.save_job(job))  # Tarih bir tarama okunamazsa eldeki tarih silinmez.
        self.assertEqual(self.db.get_job(job_id)["deadline"], deadline)

    def test_silent_application_is_reminded_once(self):
        ids = [self.add(k, sent=True) for k in ("eski", "yeni", "donus")]
        for job_id in ids:
            self.db.change_status(job_id, "applied")
        self.db.change_status(ids[2], "reply")
        with self.db._get_conn() as conn:
            conn.execute("UPDATE jobs SET applied_at=? WHERE id IN (?,?)", ((datetime.now() - timedelta(days=15)).isoformat(), ids[0], ids[2]))
        self.summary()
        self.summary(days=1)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("14 GÜNDÜR DÖNÜŞ GELMEYEN", self.sent[0]["text"])
        self.assertIn("İlan eski", self.sent[0]["text"])
        self.assertEqual(len(self.actions(self.sent[0]["reply_markup"])), 1)

    def test_applications_command_shows_replies_by_kind(self):
        self.bot = self.load("bot")
        def run(chat=42):
            message = types.SimpleNamespace(reply_text=AsyncMock())
            update = types.SimpleNamespace(message=message, effective_chat=types.SimpleNamespace(id=chat, username=None))
            asyncio.run(self.bot.cmd_basvurular(update, types.SimpleNamespace(bot=None)))
            return message.reply_text
        self.assertIn("Henüz", run().call_args.args[0])
        run(chat=7).assert_not_called()
        for key, label, actions in (("a", EARLY, ["applied", "reply", "reply_rejected"]), ("b", EARLY, ["applied"]), ("c", OPEN, ["applied", "rejected"])):
            job_id = self.add(key, label, sent=True)
            for action in actions:
                self.assertTrue(self.db.change_status(job_id, action))
        text = run().call_args.args[0]
        self.assertIn("3 başvuru, 1 dönüş, 2 olumsuz, 1 ses yok", text)
        self.assertIn(EARLY + ": 2 başvuru, 1 dönüş, 1 olumsuz, 1 ses yok", text)
        self.assertIn("Test &amp; Co", text)

    def test_old_command_is_ignored_after_restart(self):
        self.bot = self.load("bot")
        sys.modules["scheduler"] = types.SimpleNamespace(_get_window=lambda: "day", INTERVAL_DAY=15, INTERVAL_EVE=45,
                                                         run_scraping_cycle=lambda force: {"total_new": 0, "by_source": {}})
        for minutes, replies in ((30, 0), (0, 1)):
            message = types.SimpleNamespace(date=datetime.now(timezone.utc) - timedelta(minutes=minutes), reply_text=AsyncMock())
            with patch.object(self.bot.threading, "Thread") as thread:
                asyncio.run(self.bot.cmd_tara(types.SimpleNamespace(message=message), None))
            self.assertEqual((message.reply_text.call_count, thread.call_count), (replies, replies))

    def test_old_database_and_applied_ads_are_kept(self):
        with self.db._get_conn() as conn:
            conn.execute("DROP TABLE jobs")
            conn.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY,title TEXT,company TEXT,location TEXT,source TEXT,url TEXT,found_at TEXT)")
            conn.executemany("INSERT INTO jobs VALUES(?,?,'x','y','company','https://old','2010-01-01')", [("a", "eski a"), ("b", "eski b")])
        self.db.init_db()
        self.db.init_db()
        self.assertEqual((self.db.pending_alerts(), self.db.pending_digest()), ([], []))
        self.press("applied:a")
        self.db.cleanup_old_jobs(30)
        self.assertIsNone(self.db.get_job("b"))
        self.assertEqual([(j["title"], j["status"]) for j in self.db.applications()], [("eski a", "applied")])

    def kariyer(self, slugs, get=None, pad=1000):
        """Verilen adresleri iceren sahte listeyi okutur; (ilanlar, okuyucu, istek) doner."""
        self.config.KARIYER_LIST_HOURS, self.config.PROXY_URL = 6, None
        for name in [n for n in sys.modules if n.split(".")[0] == "scrapers"]:
            del sys.modules[name]
        from scrapers import kariyer
        rows = slugs + [f"firma-a-s-kasiyer-{n}" for n in range(pad)]
        text = "".join(f"<url><loc>https://www.kariyer.net/is-ilani/{s}</loc><lastmod>2026-12-30</lastmod></url>" for s in rows)
        request = get or Mock(return_value=Mock(text=text))
        with patch.object(kariyer.requests, "get", request):
            scraper = kariyer.KariyerScraper()
            return scraper.scrape(), scraper, request, kariyer

    def test_kariyer_list_uses_title_without_company_name(self):
        jobs, scraper, request, _ = self.kariyer([
            "samet-kalip-ve-madeni-esya-san-ve-tic-a-s-junior-back-end-gelistirici-4515767",
            "enpara-bank-anonim-sirketi-veri-yonetisimi-stajyeri-4619786",
            "english-home-it-uygulama-destek-ve-iyilestirme-uzman-yardimcisi-1",
            "essav-teknoloji-anonim-sirketi-giris-kalite-kontrol-uzman-yardimcisi-2",  # Alan yalniz sirket adinda.
            "oksid-bilisim-teknoloji-sanayi-ve-ticaret-anonim-s-musteri-deneyimi-uzman-yardimcisi-3",
            "gelecek-varlik-yonetimi-a-s-yazilim-gelistirme-cozum-lideri-4", "omuz-java-developer-5"])
        self.assertEqual([(j["title"], j["company"]) for j in jobs], [
            ("Junior Back End Geliştirici", "Samet Kalıp ve Madeni Eşya"),
            ("Veri Yönetişimi Stajyeri", "Enpara Bank"),
            ("English Home IT Uygulama Destek ve İyileştirme Uzman Yardımcısı", "")])
        self.assertEqual(scraper.source_results, [{"name": "Kariyer.net", "status": "ok"}])
        self.assertEqual(request.call_count, 1)  # Ilan sayfalari acilmaz.
        self.assertTrue(self.db.save_job(jobs[0]))
        renamed = {**jobs[0], "url": jobs[0]["url"].replace("junior", "jr")}
        self.assertFalse(self.db.save_job(renamed))  # Adresi degisen ayni ilan tekrar bildirilmez.
        self.scheduler("deliver_pending")()
        self.assertIn("Şartları okunmadı", self.sent[0]["text"])
        self.assertIn("</b>\n" + jobs[0]["company"] + "\n", self.sent[0]["text"])  # Bilinmeyen alan mesajda yer kaplamaz.
        self.assertNotIn("Kariyer.net", self.sent[0]["text"].split("<a href")[0])

    def test_messages_have_no_emoji_even_for_old_records(self):
        old = {"title": "🚀 Junior Dev", "company": "A", "location": "İzmir", "source": "company", "url": "https://example.com/🚀",
               "experience": "🎓 Staj / öğrenci programı: öğrencilere yönelik", "note": "ℹ️ Başvuru açılmadı", "application_deadline": "2099-01-15"}
        self.assertTrue(self.db.save_job(old))
        self.assertEqual(self.db.pending_alerts()[0][1]["experience"], STUDENT)
        self.scheduler("deliver_pending")()
        sent = self.sent[0]
        self.assertIn("<b>Junior Dev</b>\nA · İzmir\n", sent["text"])
        self.assertIn("https://example.com/🚀", sent["text"])
        self.assertIsNone(watchlist.EMOJI.search(sent["text"].replace("com/🚀", "") + str(sent["reply_markup"])))
        for name in ("notifier.py", "bot.py", "scheduler.py"):
            self.assertIsNone(watchlist.EMOJI.search((ROOT / name).read_text(encoding="utf-8")), name)

    def test_kariyer_list_is_read_rarely_even_after_failure(self):
        self.assertEqual(self.kariyer([])[1].source_results, [{"name": "Kariyer.net", "status": "ok"}])
        _, scraper, request, _ = self.kariyer([])  # Yeniden baslayan bot da bekler.
        self.assertEqual((request.call_count, scraper.source_results), (0, []))
        for broken in (Mock(side_effect=requests.HTTPError("403")), Mock(return_value=Mock(text="<html>captcha</html>"))):
            self.db.set_state("kariyer_checked", (datetime.now() - timedelta(hours=7)).isoformat())
            jobs, scraper, _, _ = self.kariyer([], broken)
            self.assertEqual((jobs, scraper.source_results[0]["status"]), ([], "error"))
            self.assertEqual(self.kariyer([])[2].call_count, 0)

    def test_token_is_never_written_to_the_log(self):
        token = "1234567890:" + "Aa-_" * 9
        code = ("import logging, config\n"
                f"url = 'https://api.telegram.org/bot{token}/getMe'\n"
                "logging.getLogger('x').error('istek %s', url)\n"
                "try:\n    raise OSError(url)\nexcept OSError:\n    logging.getLogger('x').exception('hata')\n"
                "logging.getLogger('httpx').info('istek %s', url)\n")
        log = Path(self.tmp.name) / "bot.log"
        run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, "LOG_PATH": str(log)}, capture_output=True, check=True)
        for text in (log.read_text(encoding="utf-8"), run.stderr.decode("utf-8", "replace")):
            self.assertNotIn(token, text)
            self.assertEqual(text.count("TOKEN_GIZLI"), 2)  # httpx satiri hic yazilmaz.

    def test_buttons_work_during_first_scan(self):
        """Polling dugme olaylarini ister, kapaliyken basilanlari atmaz ve ilk taramayi beklemez."""
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        source = ast.unparse(main)
        self.assertIn("allowed_updates=['message', 'callback_query']", source)
        self.assertIn("drop_pending_updates=False", source)
        self.assertIn("scheduler.add_job(first_scan", source)
        self.assertNotIn("run_scraping_cycle", source)


if __name__ == "__main__":
    unittest.main()
