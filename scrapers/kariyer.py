"""Kariyer.net: sitenin arama motorlari icin yayimladigi acik ilan listesi.

Site hizli okumada robot dogrulamasi cikarir. Bu yuzden gunde birkac kez yalniz bu tek liste okunur;
ilan sayfalari acilmaz. Baslik ilan adresinden cikarilir, sartlar bilinmez.
"""
from datetime import datetime, timedelta
import re

import requests

import config
import database
from turkish_words import readable
from watchlist import LABELS, assess
from .base import BaseScraper

LIST_URL = "https://www.kariyer.net/sitemaps/7"
MIN_ADS = 1000  # Listede normalde yaklasik 20 bin ilan var; cok azi listenin degistigini gosterir.
COMPANY_LENGTH = 50  # Adresteki sirket adi en fazla bu kadar harftir, uzunu yarida kesilir.
LEGAL = re.compile(r"-(?:a-s|as|ltd(?:-sti)?|sti|limi[a-z]*(?:-s[a-z]*)?|anonim(?:-s[a-z]*)?)(?=-)")
LEGAL_TAIL = re.compile(r"(?: (?:san|sanayi|tic|ticaret|ve|dis|ith|ihr|ithalat|ihracat|a s|as|ltd|limi[a-z]*|anonim|s|si[a-z]*|sti))+$")
CUT_COMPANY = re.compile(r"-(?:san|sanayi|tic|ticaret|hizmetleri|danismanlik|dis|ith|ihr)(?:-[a-z]+)?-?$")


def split_slug(slug):
    """'samet-kalip-a-s-junior-gelistirici' -> ('samet kalip a s', 'junior gelistirici'). Sirket ayrilamazsa bos kalir."""
    if slug.startswith("gizli-firma-"):
        return "gizli firma", slug[12:].replace("-", " ").strip()
    ends = [m.end() for m in LEGAL.finditer(slug) if m.start() < COMPANY_LENGTH]
    if ends:
        cut = ends[-1]
    else:
        cut = next((n for n in (COMPANY_LENGTH, COMPANY_LENGTH - 1) if slug[n:n + 1] == "-" and CUT_COMPANY.search(slug[:n])), 0)
    return slug[:cut].replace("-", " ").strip(), slug[cut:].replace("-", " ").strip()


class KariyerScraper(BaseScraper):
    SOURCE_NAME = "kariyer"
    _rejected: set[str] = set()  # Elenen adresler; ayni 20 bin baslik her okumada yeniden degerlendirilmez.

    def scrape(self) -> list[dict]:
        self.source_results = []
        now = datetime.now()
        last = database.get_state("kariyer_checked")
        if not config.KARIYER_LIST_HOURS or last and now - datetime.fromisoformat(last) < timedelta(hours=config.KARIYER_LIST_HOURS):
            return []
        # Basarisiz deneme de sayilir: engellenen istek 15 dakikada bir yinelenmez.
        database.set_state("kariyer_checked", now.isoformat())
        try:
            jobs = self._read()
        except (requests.RequestException, ValueError) as exc:
            self.logger.error("Kariyer.net listesi okunamadi: %s", exc)
            self.source_results.append({"name": "Kariyer.net", "status": "error", "error": str(exc)})
            return []
        self.source_results.append({"name": "Kariyer.net", "status": "ok"})
        return jobs

    def _read(self):
        response = requests.get(LIST_URL, timeout=60, headers={"User-Agent": "Mozilla/5.0 (compatible; job-alert-bot)"})
        response.raise_for_status()
        ads = re.findall(r"<loc>(https://www\.kariyer\.net/is-ilani/([^<]+)-(\d+))</loc>", response.text)
        if len(ads) < MIN_ADS:
            raise ValueError(f"Ilan listesi degisti: {len(ads)} ilan bulundu")
        jobs = []
        for url, slug, ad_id in ads:
            if slug in self._rejected:
                continue
            company, title = split_slug(slug)
            label = assess(title)
            if not label:
                self._rejected.add(slug)
            else:
                jobs.append({"title": readable(title), "company": readable(LEGAL_TAIL.sub("", company)), "location": "",
                             "source": self.SOURCE_NAME, "url": url, "dedup_key": "kariyer.net:" + ad_id, "experience": LABELS[label],
                             "note": "Şartları okunmadı, yalnız başlığına göre seçildi."})
        self.logger.info("Kariyer.net: %d ilan okundu, %d uygun", len(ads), len(jobs))
        return jobs
