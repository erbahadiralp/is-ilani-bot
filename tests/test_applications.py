"""Basvuru takibi, son basvuru tarihi ve hatirlatma testleri. Ag ve gercek Telegram kullanilmaz."""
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
import time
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

    def remind(self, hour=19, days=0):
        self.scheduler("run_reminders")(datetime(TODAY.year, TODAY.month, TODAY.day, hour, 5) + timedelta(days=days))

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
        return [b["callback_data"].split(":")[0] if "callback_data" in b else "url" for row in rows for b in row]

    def test_deadline_formats(self):
        for value, expected in (("2027-01-27", "2027-01-27"), ("15.01.2027", "2027-01-15"), ("5/1/2027", "2027-01-05"),
                                ("2027-01-26T22:30:00+00:00", "2027-01-27"), ("2027-01-26T22:30:00Z", "2027-01-27"),
                                ("2027-01-27T00:00:00", "2027-01-27"), ("", ""), (None, ""), ("yakında", ""), ("31.02.2027", "")):
            self.assertEqual(watchlist.deadline_day(value), expected, value)

    def test_every_ad_is_sent_at_once_in_its_own_message(self):
        for key, label in watchlist.LABELS.items():
            self.add(key, label)
        with self.db._get_conn() as conn:  # Eski surumde ozete ayrilmis ilan da bekletilmez.
            conn.execute("ALTER TABLE jobs ADD COLUMN digest INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE jobs SET digest=1")
        self.add("sonradan", OPEN)
        self.scheduler("deliver_pending")()
        self.assertEqual(len(self.sent), len(watchlist.LABELS) + 1)
        for message, label in zip(self.sent, [*watchlist.LABELS.values(), OPEN]):
            self.assertIn("YENİ İLAN\n<b>İlan ", message["text"])
            self.assertIn(f"\nDeneyim: {label.replace('Deneyim şartı', 'Şart').replace('yıl deneyim', 'yıl')}", message["text"])
            self.assertEqual(self.actions(message["reply_markup"]), ["url", "applied", "skipped"])
        self.remind()
        self.assertEqual(len(self.sent), len(watchlist.LABELS) + 1)
        self.assertEqual(self.db.pending_alerts(), [])

    def test_alert_has_deadline_and_buttons(self):
        job_id = self.add("a", deadline="2099-01-15")
        self.scheduler("deliver_pending")()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Son başvuru: 15.01.2099", self.sent[0]["text"])
        self.assertNotIn("<a ", self.sent[0]["text"])
        self.assertEqual(self.actions(self.sent[0]["reply_markup"]), ["url", "applied", "skipped"])
        self.assertEqual(self.sent[0]["reply_markup"]["inline_keyboard"][0][0]["url"], "https://example.com/a?a=1&b=2")
        for action in self.db.STATUS_CHANGES:  # Telegram siniri 64 bayt.
            self.assertLessEqual(len(f"{action}:{job_id}".encode()), 64)

    def test_address_that_telegram_would_reject_stays_in_the_text(self):
        for good in ("https://a.b.com/is?x=1&y=ş", "http://ik.firma.com.tr:8080/1", "https://example.com"):
            self.assertTrue(self.notifier.button_url(good), good)
        for bad in ("", None, "#", "javascript:alert(1)", "https://localhost/1", "https:///yol", "ftp://a.com", "https://a b.com/1"):
            self.assertEqual(self.notifier.button_url(bad), "", bad)
        self.notifier.send_job_alert({"title": "X", "url": "https://localhost/1"}, "id1")
        self.assertIn('<a href="https://localhost/1">İlanı aç</a>', self.sent[0]["text"])
        self.assertEqual(self.actions(self.sent[0]["reply_markup"]), ["applied", "skipped"])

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
            self.assertEqual(shown, self.actions(self.notifier.job_buttons(job_id, status, url=job["url"])), action)
            self.assertIn("url", shown)  # Isaretlenen ilanin baglantisi kaybolmaz.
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

    def test_reminders_are_sent_once_a_day_with_numbers_that_open_the_ad(self):
        soon = (TODAY + timedelta(days=2)).isoformat()
        ids = [self.add(f"d{n:02}", deadline=soon, sent=True, title="Ç" * 200 + "<b>") for n in range(23)]
        self.remind(hour=18)
        self.assertEqual(self.sent, [])
        self.remind()
        self.assertEqual([len(self.actions(m["reply_markup"])) for m in self.sent], [10, 10, 3])
        self.assertEqual([b["callback_data"] for m in self.sent for row in m["reply_markup"]["inline_keyboard"] for b in row], ["open:" + i for i in ids])
        for message in self.sent:
            self.assertLess(len(re.sub(r"<[^>]+>", "", message["text"])), 4096)
            self.assertNotIn("<b><b>", message["text"])
        self.add("sonradan", deadline=soon, sent=True)
        self.remind(hour=23)
        self.assertEqual(len(self.sent), 3)
        self.remind(days=1)
        self.assertEqual(len(self.sent), 4)
        self.press("open:" + ids[0])
        for part in ("KAYITLI İLAN", "Şirket: Test &amp; Co\nKonum: İstanbul"):
            self.assertIn(part, self.sent[-1]["text"])
        self.assertEqual(self.actions(self.sent[-1]["reply_markup"]), ["url", "applied", "skipped"])

    def test_failed_reminder_is_retried_without_repeating_sent_part(self):
        ids = [self.add(f"d{n:02}", deadline=(TODAY + timedelta(days=2)).isoformat(), sent=True) for n in range(12)]
        self.telegram_ok = False
        self.remind()
        self.assertEqual(len(self.db.closing_jobs(TODAY, 3)), 12)
        self.telegram_ok = True
        self.db.mark_jobs("reminded", ids[:10])
        self.remind()
        self.assertEqual([len(self.actions(m["reply_markup"])) for m in self.sent], [2])
        self.assertEqual(self.db.closing_jobs(TODAY, 3), [])

    def test_deadline_reminder_once_and_only_for_undecided_ads(self):
        day = lambda n: (TODAY + timedelta(days=n)).isoformat()
        due = self.add("yakin", deadline=day(3), sent=True)
        self.add("uzak", deadline=day(4), sent=True)
        self.add("gecmis", deadline=day(-1), sent=True)
        self.add("ogrenci", STUDENT, deadline=day(1), sent=True)
        self.add("yeni", deadline=day(2))
        for key, action in (("basvurdu", "applied"), ("gecti", "skipped")):
            self.db.change_status(self.add(key, deadline=day(1), sent=True), action)
        self.remind()
        self.remind(hour=20)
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
        self.remind()
        self.remind(days=1)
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
        self.assertEqual(self.db.pending_alerts(), [])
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
        self.assertNotIn("Konum", self.sent[0]["text"])  # Bilinmeyen alan mesajda yer kaplamaz.
        self.assertNotIn("Kariyer.net", self.sent[0]["text"])

    def test_messages_have_no_emoji_even_for_old_records(self):
        old = {"title": "🚀 Junior Dev", "company": "A", "location": "İzmir", "source": "company", "url": "https://example.com/🚀",
               "experience": "🎓 Staj / öğrenci programı: öğrencilere yönelik", "note": "ℹ️ Başvuru açılmadı", "application_deadline": "2099-01-15"}
        self.assertTrue(self.db.save_job(old))
        self.assertEqual(self.db.pending_alerts()[0][1]["experience"], STUDENT)
        self.scheduler("deliver_pending")()
        sent = self.sent[0]
        self.assertIn("<b>Junior Dev</b>\n\nŞirket: A\nKonum: İzmir\n", sent["text"])
        self.assertEqual(sent["reply_markup"]["inline_keyboard"][0][0]["url"], "https://example.com/%F0%9F%9A%80")
        self.assertIsNone(watchlist.EMOJI.search(sent["text"] + str(sent["reply_markup"])))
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

    def test_bot_closes_at_once_during_a_scan_without_crash_alarm(self):
        code = ("import time, types\n"
                "from concurrent.futures import ThreadPoolExecutor\n"
                "import bot, main, notifier, scheduler\n"
                "notifier.send_status_message = lambda *a: True\n"
                "notifier._send_message = lambda *a, **k: print('MESAJ', a) or True\n"
                "scheduler.run_scraping_cycle = scheduler.run_company_cycle = lambda *a, **k: None\n"
                "def scan():\n"
                "    from scrapers.base import BaseScraper\n"
                "    class Slow(BaseScraper):\n"
                "        SOURCE_NAME = 'company'\n"
                "        def scrape(self):\n"
                "            print('TARAMA', flush=True)\n"
                "            with ThreadPoolExecutor(2) as pool:\n"
                "                list(pool.map(time.sleep, [8] * 2))\n"
                "            with ThreadPoolExecutor(2) as pool:\n"
                "                return list(pool.map(str, [1]))\n"
                "    Slow().safe_scrape()\n"
                "main.first_scan = scan\n"
                "bot.create_application = lambda: types.SimpleNamespace(run_polling=lambda **k: time.sleep(2) or print('KAPAN', time.time(), flush=True))\n"
                "main.main()\n")
        env = {**os.environ, "LOG_PATH": str(Path(self.tmp.name) / "bot.log"), "DB_PATH": str(Path(self.tmp.name) / "close.db"),
               "TELEGRAM_BOT_TOKEN": "1:TEST", "TELEGRAM_CHAT_ID": "42", "PYTHONIOENCODING": "utf-8"}
        run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, timeout=60)
        ended, out = time.time(), run.stdout.decode("utf-8", "replace")
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace")[-800:])
        self.assertIn("TARAMA", out)
        self.assertNotIn("MESAJ", out)
        self.assertLess(ended - float(re.search(r"KAPAN ([\d.]+)", out)[1]), 4)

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
