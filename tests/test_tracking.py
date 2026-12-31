"""Harici servis/canli Telegram kullanmadan regresyon testleri."""
import ast
from datetime import datetime, timedelta
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import watchlist

class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = types.ModuleType("config")
        cfg.DB_PATH = str(Path(self.tmp.name) / "jobs.db")
        self.old_config = sys.modules.get("config")
        sys.modules["config"] = cfg
        spec = importlib.util.spec_from_file_location("test_database", ROOT / "database.py")
        self.db = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.db)
        self.db.init_db()
        self.job = {"title": "Java Developer", "company": "Test & Co", "source": "company", "url": "https://example.com/jobs/1", "location": "Türkiye"}

    def tearDown(self):
        if self.old_config is None:
            sys.modules.pop("config", None)
        else:
            sys.modules["config"] = self.old_config
        self.tmp.cleanup()

    def test_program_and_technology_filters(self):
        for title in ["GNÇYTNK Yazılım", "Data MT", "Technology Management Trainee", "Yeni Mezun Programı - Bilgi Teknolojileri",
                      "SAP Young Professionals Program Turkiye 2026", "Road to Tech", "Junior .NET Developer", "Junior Software Engineer"]:
            self.assertTrue(watchlist.relevant(title), title)
        # Program adi tek basina alan kaniti degildir; teknoloji disi programlar bildirilmez.
        for title in ["GNÇYTNK", "NestLéaders", "Management Trainee", "Yeni Mezun Programı",
                      "Management Trainee for People & Culture (Fresh Grad)", "Sales Graduate Program",
                      "Senior Java Developer", "Data Manager", "Leadership", "Sales Manager", "SAP Senior Consultant"]:
            self.assertFalse(watchlist.relevant(title), title)
        self.assertEqual(watchlist.program_name("HTML Developer"), "")

    def test_new_grad_technology_scope(self):
        for title in ["Junior Java Backend Developer", "Junior Spring Boot Developer",
                      "Junior Python Developer", "Junior Data Scientist", "Junior Data Engineer",
                      "Yeni Mezun Yazılım Mühendisi", "Junior QA Engineer", "Junior Android Developer",
                      "Junior Cloud Engineer", "Junior Embedded Software Engineer"]:
            self.assertTrue(watchlist.relevant(title), title)
        for title in ["Java Developer", "Software Engineer", "Data Engineer", "Junior Sales Representative",
                      "Senior Graduate Program Manager", "Senior GNÇYTNK", "Java Developer 3+ years"]:
            self.assertFalse(watchlist.relevant(title), title)
        self.assertTrue(watchlist.relevant("Java Developer", "New graduates are welcome"))
        self.assertTrue(watchlist.relevant("Data Engineer", "0-2 years of experience"))
        self.assertFalse(watchlist.relevant("Java Developer", "Mentor junior developers"))
        self.assertFalse(watchlist.relevant("Junior Java Developer", "Minimum 3 years experience"))

    def test_assistant_specialist_titles(self):
        for title in ["Bilgi Teknolojileri Uzman Yardımcısı", "Yazılım Geliştirme Uzman Yardımcısı",
                      "BT — Uzman Yardımcısı", "Veri Analitiği Uzm. Yrd.", "Siber Güvenlik Uzman Yard."]:
            self.assertTrue(watchlist.relevant(title), title)
        # Teknoloji alani belirtmeyen uzman yardimcisi ilanlari bildirilmez.
        for title in ["Uzman Yardımcısı", "Teslimat Uzman Yardımcısı", "Yurt İçi Operasyon Uzman Yardımcısı",
                      "Müşteri Memnuniyeti Uzman Yardımcısı - Engelli", "Finans Uzman Yardımcısı",
                      "Uzman", "Uzman Yardımcılığına Hazırlık", "Kıdemli Uzman Yardımcısı"]:
            self.assertFalse(watchlist.relevant(title), title)

    def test_sap_module_roles_are_excluded_but_abap_development_is_kept(self):
        for title in ["Junior ABAP Developer", "Junior SAP ABAP Developer", "Junior SAP Developer",
                      "SAP Young Professionals Program Turkiye 2026"]:
            self.assertTrue(watchlist.relevant(title), title)
        for title in ["Junior SAP Consultant", "Junior SAP MM Consultant", "SAP FICO Uzman Yardımcısı",
                      "Senior SAP Young Professionals Program Manager"]:
            self.assertFalse(watchlist.relevant(title), title)
        self.assertFalse(watchlist.relevant("SAP Process Expert", "New graduates are welcome"))

    def test_plain_titles_are_labelled_from_requirements(self):
        pad = "Bilgisayar Mühendisliği bölümlerinden mezun, algoritma ve veri yapıları konusunda bilgi sahibi, takım çalışmasına yatkın. "
        cases = [
            ("open", "Yapay Zeka Mühendisi", ""),
            # Tercih nedeni bolumu zorunlu sart degildir.
            ("open", "Yazılım Mühendisi", "Tercih Nedeni Olabilecek Ek Nitelikler: PyTorch konusunda deneyim sahibi olmak"),
            ("open", "Software Engineer", "Experience in developing playable ads is a strong plus."),
            ("open", "Software Engineer", "A seamless user experience for 25 years. Degree or equivalent practical experience."),
            ("open", "Yazılım Mühendisi", "Askerlikle en az 2 yıl ilişiği olmayan."),
            ("expects", "Full Stack Yazılım Mühendisi", "Docker konusunda deneyim sahibi."),
            ("expects", "Game Developer", "Experience with C# and Unity. Experience in playable ads is a plus."),
            ("expects", "Yazılım Geliştirici", "Tercihen en az 1-2 yıl tecrübeli, REST API konusunda deneyim sahibi."),
            ("low_years", "Backend Developer", "1-2 years of relevant work experience."),
            ("", "Backend Developer", "2+ years of relevant work experience."),
            ("", "Junior Backend Developer", "En az 2 yıl deneyimli."),
            ("open", "Backend Developer", "Tercihen 2 yıl çalışmış, takım çalışmasına yatkın."),
            ("open", "Yazılım Test Uzmanı", "En az iki yıllık ön lisans mezunu olmak."),
            ("low_years", "Yazılım Test Uzmanı", "Yazılım test alanında 1–3 yıl deneyimli."),
            ("low_years", "Frontend Developer", "At least one year of professional work experience."),
            ("low_years", "Junior Java Developer", "En az 1 yıl deneyimli."),
            ("early", "Data Engineer", "0-2 years of experience."),
            ("early", "Data Engineer", "New graduates are highly encouraged."),
            ("student", "Data Analytics Engineer", "3rd or 4th-year undergraduate student."),
            ("", "Backend Developer", "3-5 years of experience."),
            ("", "Backend Developer", "At least 1 year with Go. Minimum 5 years of experience in software."),
            ("", "Backend Developer", "En az üç yıl deneyimli."),
            ("", "Robotik Yazılım Mühendisi", "Tercih nedeni: yazılım alanında en az 4 yıl mesleki deneyime sahip olmak"),
            ("", "Software Engineer", "We are looking for an experienced Software Engineer."),
            ("", "Data Engineer", "We need a mid-level engineer."),
            ("", "Data Scientist", "Solid experience developing LLM systems."),
            ("", "Software Architect", ""), ("", "Sr. Software Engineer", ""), ("", "Software Engineer II", ""),
            ("", "Sales Development Representative", "New graduates are highly encouraged."),
            ("", "Titreşim ve Akustik Test Mühendisi", ""), ("", "Motor Sistem Mühendisi", ""),
            ("", "Business Development Specialist", ""), ("", "SAP Process Expert", ""), ("", "Muhasebe Uzmanı", ""),
        ]
        for expected, title, text in cases:
            self.assertEqual(watchlist.assess(title, pad + text), expected, (title, text))
        # Sartlari okunamayan ilan tahminle bildirilmez.
        self.assertEqual(watchlist.assess("Software Engineer", "Apply now"), "")

    def test_internships_need_a_technical_title(self):
        for title in ["Software Engineering Intern", "Yazılım Stajyeri (C# Backend)", "DevOps Internship", "IT Intern", "Veri Bilimi Stajı"]:
            self.assertEqual(watchlist.assess(title), "intern", title)
        for text in ["Pursuing a degree in Computer Engineering", "Üniversitelerin 4. sınıf öğrencisi"]:
            self.assertEqual(watchlist.assess("Software Intern", text), "student", text)
        for title in ["Legal Intern", "Business Development Intern", "İnsan Kaynakları Stajyeri", "Internal Communications Specialist",
                      "Software Sales Intern", "Internship Program Manager"]:
            self.assertEqual(watchlist.assess(title), "", title)

    def test_radar_does_not_treat_keywords_as_companies(self):
        companies, programs = watchlist.read_radar()
        names = [c["name"] for c in companies]
        self.assertIn("Akbank", names)
        self.assertNotIn("GNÇYTNK", names)
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("GNÇYTNK", programs)

    def test_duplicate_and_pending_delivery(self):
        self.assertTrue(self.db.save_job(self.job))
        self.assertFalse(self.db.save_job(self.job))
        pending = self.db.pending_alerts()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0][1]["company"], "Test & Co")
        self.db.mark_notified(pending[0][0])
        self.assertEqual(self.db.pending_alerts(), [])

    def test_failed_telegram_is_retried(self):
        tree = ast.parse((ROOT / "scheduler.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "deliver_pending")
        notifier = types.SimpleNamespace(send_job_alert=Mock(side_effect=[False, True]))
        scope = {"database": self.db, "notifier": notifier, "_delivery_lock": threading.Lock()}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "scheduler.py", "exec"), scope)
        self.db.save_job(self.job)
        scope["deliver_pending"]()
        self.assertEqual(len(self.db.pending_alerts()), 1)
        scope["deliver_pending"]()
        self.assertEqual(len(self.db.pending_alerts()), 0)
        self.assertEqual(notifier.send_job_alert.call_count, 2)

    def test_program_baseline_and_change_are_atomic(self):
        url = self.job["url"]
        self.assertFalse(self.db.program_event(url, "closed", self.job))
        self.assertEqual(self.db.pending_alerts(), [])
        self.assertFalse(self.db.program_event(url, "closed", self.job))
        self.assertTrue(self.db.program_event(url, "open", self.job))
        self.assertFalse(self.db.program_event(url, "open", self.job))
        self.assertEqual(len(self.db.pending_alerts()), 1)
        self.assertTrue(self.db.program_event(url, "closed", self.job))
        self.assertTrue(self.db.program_event(url, "open", self.job))
        self.assertEqual(len(self.db.pending_alerts()), 3)

    def test_existing_database_migrates_without_old_alerts(self):
        with self.db._get_conn() as conn:
            conn.execute("DROP TABLE jobs")
            conn.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY,title TEXT,company TEXT,location TEXT,source TEXT,url TEXT,found_at TEXT)")
            conn.execute("INSERT INTO jobs VALUES('old','old','x','x','company','https://old','2020-01-01')")
        self.db.init_db()
        self.assertEqual(self.db.pending_alerts(), [])
        self.assertTrue(self.db.save_job(self.job))
        self.assertEqual(len(self.db.pending_alerts()), 1)

    def health_cycle(self, results, sent=True):
        """Bir taramanin saglik islemini gercek scheduler fonksiyonuyla calistirir, gonderilen alarmi doner."""
        tree = ast.parse((ROOT / "scheduler.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "report_source_health")
        notifier = types.SimpleNamespace(send_source_alert=Mock(return_value=sent))
        scope = {"database": self.db, "notifier": notifier, "logger": Mock(), "config": types.SimpleNamespace(SOURCE_ALERT_AFTER=3)}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "scheduler.py", "exec"), scope)
        scope["report_source_health"](types.SimpleNamespace(SOURCE_NAME="company", source_results=results))
        scope["logger"].error.assert_not_called()
        if not notifier.send_source_alert.called:
            return None
        broken, recovered = notifier.send_source_alert.call_args.args
        return [r["name"] for r in broken], recovered

    def test_source_alert_after_repeated_failures_once_then_recovery(self):
        bad = [{"name": "A", "status": "error", "error": "404"}, {"name": "B", "status": "ok"}]
        good = [{"name": "A", "status": "ok"}, {"name": "B", "status": "ok"}]
        self.assertIsNone(self.health_cycle(bad))
        self.assertIsNone(self.health_cycle(bad))
        self.assertEqual(self.health_cycle(bad), (["A"], []))
        self.assertIsNone(self.health_cycle(bad))  # Ayni ariza icin tekrar mesaj gitmez.
        self.assertEqual(self.db.broken_sources(3), ["A"])
        self.assertEqual(self.health_cycle(good), ([], ["A"]))
        self.assertIsNone(self.health_cycle(good))
        self.assertEqual(self.db.broken_sources(1), [])

    def test_temporary_errors_alarm_only_after_a_day(self):
        bad = [{"name": "A", "status": "error", "error": "429 Client Error: Too Many Requests for url: https://x"}]
        for _ in range(5):
            self.assertIsNone(self.health_cycle(bad))
        self.assertIsNone(self.health_cycle([{"name": "A", "status": "skipped"}]))  # Sirasi gelmeyen kaynak duzelmis sayilmaz.
        self.assertEqual(self.db.broken_sources(3), ["A"])
        with self.db._get_conn() as conn:
            conn.execute("UPDATE source_health SET since=?", ((datetime.now() - timedelta(hours=25)).isoformat(),))
        self.assertEqual(self.health_cycle(bad), (["A"], []))
        self.assertIsNone(self.health_cycle([{"name": "A", "status": "skipped"}]))
        self.assertEqual(self.health_cycle([{"name": "A", "status": "ok"}]), ([], ["A"]))

    def test_errors_are_explained_in_plain_turkish(self):
        from source_errors import explain
        for error, words, temporary in [
            ("429 Client Error: Too Many Requests for url: https://a/503", "geri çeviriyor", True),
            ("HTTPSConnectionPool(host='a', port=443): Read timed out. (read timeout=25)", "yanıt vermiyor", True),
            ("HTTPSConnectionPool(host='a', port=443): Max retries exceeded with url: /x", "bağlanılamıyor", True),
            ("404 Client Error: Not Found for url: https://a", "kaldırılmış", False),
            ("Workday list schema changed", "yapısı değişmiş", False)]:
            text, is_temporary = explain(error)
            self.assertIn(words, text)
            self.assertEqual(is_temporary, temporary)

    def test_single_failure_resets_and_removed_source_is_forgotten(self):
        bad, good = [{"name": "A", "status": "error", "error": "429"}], [{"name": "A", "status": "ok"}]
        for results in (bad, bad, good, bad, bad):
            self.assertIsNone(self.health_cycle(results))
        self.assertIsNone(self.health_cycle([{"name": "B", "status": "ok"}]))
        self.assertEqual(self.db.broken_sources(1), [])

    def test_unsent_source_alert_and_recovery_are_retried(self):
        bad, good = [{"name": "A", "status": "error", "error": "404"}], [{"name": "A", "status": "ok"}]
        for _ in range(2):
            self.health_cycle(bad)
        self.assertEqual(self.health_cycle(bad, sent=False), (["A"], []))
        self.assertEqual(self.health_cycle(bad), (["A"], []))
        self.assertEqual(self.health_cycle(good, sent=False), ([], ["A"]))
        self.assertEqual(self.health_cycle(good), ([], ["A"]))

    def test_internship_label_shows_whether_graduates_may_apply(self):
        for text, label in (("Mühendislik bölümlerinde 4. Sınıf öğrencisi olan veya bu bölümlerden mezun olan", "intern_grad"),
                            ("3. veya 4. sınıf öğrencisi ya da yeni mezun olan", "intern_grad"),
                            ("Open to students and recent graduates", "intern_grad"),
                            ("İlgili mühendislik bölümlerinde öğrenim görmek", "student"),
                            ("Son sınıf öğrencisi olmak ve mezun olana kadar çalışabilmek", "student"),
                            ("Henüz mezun olmamış, öğrenimine devam eden", "student"),
                            ("Temel düzeyde Python bilen", "intern")):
            self.assertEqual(watchlist.assess("Yaz Dönemi Staj | Gömülü Yazılım", text), label, text)
        self.assertEqual(watchlist.assess("Yaz Dönemi Staj | Merkezi Kontrol Yazılımları", "4. sınıf öğrencisi"), "student")

    def test_scraping_cycle_reports_linkedin_health(self):
        """LinkedIn/Indeed dongusu de okunamayan kaynaklari ortak alarma iletir."""
        tree = ast.parse((ROOT / "scheduler.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_scraping_cycle")
        scraper = types.SimpleNamespace(SOURCE_NAME="jobspy", safe_scrape=lambda: [self.job], source_results=[{"name": "LinkedIn", "status": "error"}])
        scope = {"_get_window": lambda: "day", "INTERVAL_DAY": 15, "INTERVAL_EVE": 45, "logger": Mock(), "database": self.db,
                 "JobSpyScraper": lambda: scraper, "config": types.SimpleNamespace(),
                 "deliver_pending": Mock(), "report_source_health": Mock()}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "scheduler.py", "exec"), scope)
        self.assertEqual(scope["_run_scraping_cycle"]()["total_new"], 1)
        scope["report_source_health"].assert_called_once_with(scraper)

    def test_cleanup_preserves_unsent_jobs(self):
        self.db.save_job(self.job)
        with self.db._get_conn() as conn:
            conn.execute("UPDATE jobs SET found_at='2000-01-01'")
        self.db.cleanup_old_jobs(30)
        self.assertEqual(len(self.db.pending_alerts()), 1)

if __name__ == "__main__":
    unittest.main()
