"""
scrapers/jobspy_scraper.py — LinkedIn + Indeed scraper

python-jobspy kullanır: Playwright yok, proxy yok, kurulum basit.
JobSpy, LinkedIn'in iç /voyager/api/ endpoint'lerini kullandığı için
normal web scraping'den çok daha az bot tespitine maruz kalır.
"""

import logging
import random
import re
import time
from typing import Optional

import config
from .base import BaseScraper
from watchlist import LABELS, assess, program_name

logger = logging.getLogger("scraper.jobspy")

SITES = ("linkedin", "indeed")
SITE_NAMES = {"linkedin": "LinkedIn", "indeed": "Indeed TR"}
# Indeed'de ilan az oldugundan aralik genis tutulur; aciklama aramayla birlikte gelir, ek istek gerekmez.
HOURS_OLD = {"linkedin": 24 * 7, "indeed": 24 * 30}
RESULTS_WANTED = {"linkedin": 15, "indeed": 150}   # Sorgu basina en fazla ilan
MAX_REFUSALS = 3        # Site ust uste bu kadar aramayi reddederse o taramada daha fazla zorlanmaz.
MAX_DETAIL_MISSES = 5   # Ust uste bu kadar ilan metni gelmezse o taramada yenisi istenmez.
MAX_CACHED_DETAILS = 1000

_search_failures: list[str] = []      # Son scrape_jobs cagrisinda reddedilen arama istekleri
_unread_details: set[str] = set()     # Bu taramada metni alinamayan LinkedIn ilanlari
_scan = {"read": 0, "misses": 0}      # Bu taramada indirilen metin ve ust uste kacan metin sayisi
_details: dict[str, dict] = {}        # Okunmus LinkedIn ilanlari; ayni ilan yeniden indirilmez


def plain_text(markdown) -> str:
    """JobSpy'in Markdown aciklamasini filtrenin okuyabilecegi duz metne cevirir.

    Kutuphane "3+ years" yerine "3\\+ years" yazar ve kalin yaziyi ayri satira boler
    ("en az\\n **3-5 yıl** \\n deneyimli"). Ikisi de deneyim yilinin okunmasini engeller.
    Madde ve paragraf sinirlari satir sonu olarak korunur.
    """
    if not isinstance(markdown, str):
        return ""  # Aciklama yoksa pandas NaN dondurur.
    text = re.sub(r"\n\s*[*+-]\s+|\n\s*\n| {2,}\n", "\0", "\n" + markdown)
    text = re.sub(r"(?<!\\)(?:\*+|__+)", "", text)
    text = re.sub(r"\\([^\w\s]|_)", r"\1", text)
    lines = (" ".join(part.split()) for part in text.split("\0"))
    return "\n".join(line for line in lines if line)


def _failure_reason(error) -> str:
    return "çok fazla istek (429)" if "429" in str(error) else f"{type(error).__name__}"


def watch_jobspy():
    """python-jobspy'in sessizce yuttugu hatalari gorunur yapar.

    Kutuphane reddedilen aramada bos liste, okunamayan ilanda bos aciklama dondurur; ikisi de
    "ilan yok" gibi gorunur. Istekler burada izlenir. Okunmus ilan metinleri de saklanir: ayni ilan
    bircok sorguda ve her taramada yeniden geldigi icin asil istek yukunu bunlar olusturur.
    """
    try:
        import jobspy.indeed as indeed
        import jobspy.linkedin as linkedin
    except ImportError:
        return
    if getattr(linkedin, "_isapp_watched", False):
        return

    def watched(create_session):
        def create(*args, **kwargs):
            session = create_session(*args, **kwargs)
            send = session.request

            def request(method, url, **kw):
                is_search = "/jobs/view/" not in url
                try:
                    response = send(method, url, **kw)
                except Exception as exc:
                    if is_search:
                        _search_failures.append(_failure_reason(exc))
                    raise
                if is_search:
                    if response.status_code >= 400:
                        _search_failures.append("çok fazla istek (429)" if response.status_code == 429
                                                else f"HTTP {response.status_code}")
                    elif re.search(r"/(?:authwall|signup|login|checkpoint)", response.url):
                        _search_failures.append("giriş sayfasına yönlendirildi")
                return response

            session.request = request
            return session
        return create

    for module in (linkedin, indeed):
        module.create_session = watched(module.create_session)
    read = linkedin.LinkedIn._get_job_details

    def cached_details(self, job_id):
        if job_id in _details:
            return _details[job_id]
        if job_id in _unread_details or _scan["misses"] >= MAX_DETAIL_MISSES:
            _unread_details.add(job_id)
            return {}  # Saklanmaz; sonraki taramada yeniden denenir.
        time.sleep(random.uniform(1, 2))
        details = read(self, job_id)
        if not details.get("description"):
            _unread_details.add(job_id)
            _scan["misses"] += 1
            return details
        _scan["read"] += 1
        _scan["misses"] = 0
        while len(_details) >= MAX_CACHED_DETAILS:
            _details.pop(next(iter(_details)))
        _details[job_id] = details
        return details

    linkedin.LinkedIn._get_job_details = cached_details
    linkedin._isapp_watched = True


def patch_linkedin_job_level():
    """python-jobspy 1.1.80 hatasini onler.

    LinkedIn ilan detayinda "Seniority level" alani yoksa parse_job_level None dondurur;
    kutuphane ardindan job_details.get("job_level", "").lower() cagirir. Anahtar var fakat
    degeri None oldugu icin varsayilan kullanilmaz ve tek ilan butun sorguyu dusurur.
    Bos metin dondurmek kutuphanenin geri kalan davranisini degistirmez.
    """
    try:
        import jobspy.linkedin as linkedin
    except ImportError:
        return
    original = getattr(linkedin, "parse_job_level", None)
    if original is None or getattr(original, "_none_safe", False):
        return

    def none_safe(soup):
        return original(soup) or ""

    none_safe._none_safe = True
    linkedin.parse_job_level = none_safe


class JobSpyScraper(BaseScraper):
    """
    LinkedIn ve Indeed TR'yi python-jobspy ile tara.
    Tek çağrıyla her iki kaynaktan da sonuç döner.
    """
    SOURCE_NAME = "jobspy"

    # Onceki taramada okunamayan sorgular; her taramada yeni nesne kuruldugu icin sinifta durur.
    _unread: dict[str, set] = {}

    def __init__(self):
        super().__init__()
        self.source_results = []

    # JobSpy'ın döndürdüğü DataFrame sütun adları
    COLUMN_MAP = {
        "title":        "title",
        "company":      "company",
        "location":     "location",
        "job_url":      "url",
        "site":         "source",
    }

    def scrape(self) -> list[dict]:
        """LinkedIn ve Indeed'i kendi sorgularıyla tara."""
        try:
            from jobspy import scrape_jobs
        except ImportError:
            raise ImportError(
                "python-jobspy kurulu değil. Çalıştırın: pip install python-jobspy"
            )

        patch_linkedin_job_level()
        watch_jobspy()
        self.source_results = []
        _unread_details.clear()
        _scan.update(read=0, misses=0)
        previous = {site: self._unread.get(site, set()) for site in SITES}
        failed: dict[str, dict[str, str]] = {site: {} for site in SITES}
        refusals = dict.fromkeys(SITES, 0)
        all_jobs: list[dict] = []
        seen_urls: set[str] = set()

        queries = {"linkedin": config.SEARCH_QUERIES, "indeed": config.INDEED_QUERIES}
        # Siteler ayri cagrilir: tek cagride bir sitenin hatasi digerinin sonuclarini da siliyordu.
        for site in SITES:
            # Gecen taramada okunamayan sorgular one alinir; boylece hep ayni sorgular disarida kalmaz.
            for query in sorted(queries[site], key=lambda q: q not in previous[site]):
                if refusals[site] >= MAX_REFUSALS:
                    failed[site][query] = "site reddettiği için denenmedi"
                    continue
                self.logger.info("JobSpy sorgu (%s): '%s'", site, query)
                _search_failures.clear()
                jobs = []
                try:
                    jobs = self._scrape_query(scrape_jobs, query, site)
                    reason = _search_failures[0] if _search_failures else ""
                except Exception as e:
                    reason = _search_failures[0] if _search_failures else f"{type(e).__name__}: {e}"
                refusals[site] = refusals[site] + 1 if reason else 0
                if reason:  # Ilk sayfa okunduysa o ilanlar yine kullanilir.
                    failed[site][query] = reason
                    self.logger.error("JobSpy okunamadi (%s, query='%s'): %s", site, query, reason)
                for job in jobs:
                    url = job.get("url", "")
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        all_jobs.append(job)
                # Sorgular arası bekleme (rate limit)
                self.random_sleep(2, 5)

        for site in SITES:
            self._report_site(site, len(queries[site]), failed[site], previous[site])
        self.logger.info("JobSpy toplam: %d benzersiz ilan", len(all_jobs))
        return all_jobs

    def _report_site(self, site: str, total: int, failed: dict[str, str], previous: set):
        """Sitenin tarama sonucunu ortak kaynak alarmina hazirlar.

        Tek tuk kacan arama sonraki taramada ilk sirada okunur ve alarm sayilmaz. Aramalarin en az
        yarisi okunamadiysa, ayni arama ust uste kactiysa veya ilan metinlerinin cogu gelmediyse hatadir.
        """
        type(self)._unread[site] = set(failed)
        problems = []
        if failed and (len(failed) * 2 >= total or previous & set(failed)):
            problems.append(f"{len(failed)}/{total} arama okunamadı: {next(iter(failed.values()))}")
        if site == "linkedin" and _unread_details:
            self.logger.warning("LinkedIn: %d ilanin metni okunamadi, sonraki taramada yeniden denenecek", len(_unread_details))
            if len(_unread_details) >= 5 and len(_unread_details) >= _scan["read"]:
                problems.append(f"{len(_unread_details)} ilanın metni okunamadı")
        self.source_results.append({"name": SITE_NAMES[site], "status": "error" if problems else "ok",
                                    "error": "; ".join(problems)})

    def _scrape_query(self, scrape_jobs_fn, query: str, site: str) -> list[dict]:
        """Tek bir sorgu ve site için JobSpy çalıştır."""
        df = scrape_jobs_fn(
            site_name=[site],
            search_term=query,
            location=config.SEARCH_LOCATION,
            results_wanted=RESULTS_WANTED[site],
            hours_old=HOURS_OLD[site],
            country_indeed="Turkey",
            linkedin_fetch_description=True,   # Yeni mezun/deneyim kosullarini da kontrol et
            verbose=0,                  # Log sessiz
        )

        if df is None or df.empty:
            return []

        jobs = []
        for _, row in df.iterrows():
            try:
                job = self._row_to_job(row)
                label = assess(job["title"], job.get("description", "")) if job else ""
                if label:
                    jobs.append({**job, "experience": LABELS[label]})
            except Exception as e:
                self.logger.debug("Satır parse hatası: %s", e)

        return jobs

    def _row_to_job(self, row) -> Optional[dict]:
        """DataFrame satırını job dict'ine çevir."""
        title   = str(row.get("title",   "") or "").strip()
        company = str(row.get("company", "") or "").strip()
        location= str(row.get("location","") or "").strip()
        url     = str(row.get("job_url", "") or "").strip()
        site    = str(row.get("site",    "") or "").strip().lower()

        if not title or not url:
            return None

        # Kaynak adını normalize et
        source_map = {
            "linkedin": "linkedin",
            "indeed":   "indeed",
        }
        source = source_map.get(site, site)

        return {
            "title":    title,
            "description": plain_text(row.get("description")),
            "program": program_name(title),
            "company":  company or "Belirtilmemiş",
            "location": location or config.SEARCH_LOCATION,
            "source":   source,
            "url":      url,
        }
