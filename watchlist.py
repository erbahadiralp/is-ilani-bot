"""Markdown radar listesi: sirketler, programlar ve kapsam raporu."""
from pathlib import Path
from datetime import date, datetime, timedelta
import json
import re
import unicodedata
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent

def normalize(value):
    value = value.replace("ı", "i").replace("İ", "i").casefold()
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))

def matches(text, keyword):
    return bool(re.search(r"(?<!\w)" + re.escape(normalize(keyword)) + r"(?!\w)", normalize(text)))

EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u23E9-\u23FF\u2139\u21A9\u21AA][\uFE0F\u200D]*")


def without_emoji(text):
    return " ".join(EMOJI.sub(" ", text).split()) if EMOJI.search(text) else text


def deadline_day(value):
    """Kaynaklarin farkli bicimdeki son basvuru tarihini YYYY-MM-DD yapar; okunamayan deger icin bos metin."""
    text = str(value or "").strip()
    try:
        local = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", text)
        if local:
            return date(int(local[3]), int(local[2]), int(local[1])).isoformat()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return date.fromisoformat(text).isoformat()
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (moment.astimezone(ZoneInfo("Europe/Istanbul")) if moment.tzinfo else moment).date().isoformat()
    except ValueError:
        return ""

def waits_for_digest(job, today=None):
    """Ilan gunluk ozeti bekleyebilir mi? Suresi iki gun icinde dolan ilan etiketi ne olursa olsun beklemez."""
    if job.get("experience") not in DIGEST_LABELS:
        return False
    today = today or datetime.now(ZoneInfo("Europe/Istanbul")).date()
    day = deadline_day(job.get("application_deadline"))
    return not day or day > (today + timedelta(days=2)).isoformat()

def read_radar():
    companies, programs = [], []
    mode, sector = "companies", ""
    for line in (ROOT / "turkiye_yeni_mezun_sirket_takip_listesi.md").read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("# Bilinen Program"):
            mode = "programs"
        elif line.startswith("# Global"):
            break
        elif line.startswith("## ") and mode == "companies":
            sector = line[3:].strip()
        elif line.startswith("- "):
            value = line[2:].strip()
            if mode == "companies":
                if not any(normalize(c["name"]) == normalize(value) for c in companies):
                    companies.append({"name": value, "sector": sector})
            else:
                programs.append(value)
    return companies, programs

PROGRAMS = read_radar()[1] + ["Yetenek Kuşağı", "Road to Tech", "SAP Young Professionals Program", "SAP Academy for Customer Success"]
# Adinda teknoloji terimi gecmese de bildirilen yeni mezun programlari. "sap" tek basina alan kaniti
# degildir: SAP ilanlarinin cogu modul danismanligidir. Gelistirme ilanlari "abap" veya "developer" ile gecer.
ALWAYS_PROGRAMS = ["SAP Young Professionals Program"]
EARLY = ["yeni mezun", "new graduate", "new grad", "graduate", "management trainee",
         "genç yetenek", "young talent", "yönetici adayı", "yetiştirilmek üzere",
         "bootcamp", "trainee", "entry level", "entry-level",
         "uzman yardımcısı", "uzman yard.", "junior", "jr", "fresher", "fresh graduate"]
TECH = ["monitoring specialist", "system engineer", "systems engineer", "network engineer", "sistem mühendisi", "ağ mühendisi", "java", "python", "abap", "data", "veri", "software", "yazılım",
        "backend", "frontend", ".net", "cloud", "bulut", "devops", "machine learning",
        "yapay zeka", "siber", "cyber", "bilgi teknolojileri", "technology consulting",
        "spring", "spring boot", "full stack", "full-stack", "fullstack", "front-end", "back-end",
        "computer engineer", "bilgisayar mühendisi", "developer", "geliştirici", "development",
        "qa", "test engineer", "test mühendisi", "quality assurance", "sdet",
        "android", "ios", "mobile", "mobil", "embedded", "gömülü", "artificial intelligence"]
# Program ve uzman yardimcisi basliklarinda alan kaniti olarak kabul edilen terimler.
TECH_TITLE = TECH + ["bt", "it", "bilişim", "bilgi işlem", "tech", "technology", "teknoloji"]
SENIOR = ["senior", "lead", "manager", "müdür", "müdürü", "direktör", "direktörü", "principal", "experienced",
          "mid-level", "mid level", "staff engineer", "kıdemli"]

def program_name(title):
    return next((p for p in PROGRAMS if matches(title, p)), "")

# ─── Junior yazmayan ilanlar ve stajlar icin kurallar (normalize edilmis metinde calisir) ───
MAX_YEARS = 1  # Bundan fazla deneyimi sart kosan ilan elenir; "1-3 yil" gibi araliklarda alt sinir sayilir.
LABELS = {
    "early": "Yeni mezun / junior",
    "low_years": "1 yıl deneyim istiyor",
    "open": "Deneyim şartı yazmıyor",
    "expects": "Yıl yazmıyor ama deneyim bekliyor",
    "intern": "Staj",
    "intern_grad": "Staj: mezunlar da başvurabilir",
    "student": "Staj / öğrenci programı: öğrencilere yönelik",
}
# Bu etiketli ilanlar aninda degil, gunluk ozette bildirilir.
DIGEST_LABELS = {LABELS["open"], LABELS["expects"]}
# Tek basina yazilim alani gostermeyen TECH terimleri: "Business Development", "Akustik Test Muhendisi",
# "Mobile Hydraulic", "Motor Sistem Muhendisi". Junior kaniti yoksa bunlar alan kaniti sayilmaz.
WEAK_TECH = {"development", "mobile", "mobil", "test engineer", "test mühendisi", "system engineer",
             "systems engineer", "sistem mühendisi", "monitoring specialist"}
CORE_TECH = [k for k in TECH if k not in WEAK_TECH]
INTERN_TECH = CORE_TECH + ["bt", "it", "bilişim", "bilgi işlem", "tech", "technology", "teknoloji", "web",
                           "yazılımı", "yazılımları", "doğal dil işleme"]
INTERN = re.compile(r"\b(?:interns?|internships?|staj|staji|stajyer\w*|working student|aday muhendis\w*|ogrenci)\b")
OTHER_ROLE = re.compile(r"\b(?:sales|satis|business development|is gelistirme|artist|recruit\w*|account|technician|teknisyen\w*"
                        r"|legal|hukuk|audit\w*|denetci\w*|data entry|veri giris\w*|veri etiketleme|operator\w*|data protection|data privacy|veri koruma)\b")
PLAIN_SENIOR = re.compile(r"\b(?:sr|architect|mimar\w*|staff|head|director|expert|leader|lider\w*|yonetici\w*|chief|ii|iii|iv)\b")
# Yil yazmasa da kidem isteyen metinler.
SEASONED = re.compile(r"\bexperienced (?:\w+ ){0,4}(?:engineer|developer|analyst|scientist|specialist|professional)|\bmid[- ]level\b"
                      r"|\bproven (?:\w+ ){0,3}(?:experience|track record)|\b(?:extensive|significant|solid|strong|deep) (?:\w+ ){0,2}experience"
                      r"|\bseveral years\b|\bowned products end-to-end|\bmanaged live incidents")
STUDENT_YEAR = re.compile(r"\b[34](?:rd|th)(?: or 4th)?[- ]year\b|\b[34]\.? ?(?:(?:ve|veya|-|/) ?4\.? ?)?sinif")
STUDENT = re.compile(r"\bstudents?\b|\bogrenci\w*|\benrolled\b|\bundergraduate\b|\bfinal[- ]year\b|\bpursuing (?:\w+ ){0,3}degree"
                     r"|\bogrenim(?:i|ini|ine)? (?:gor|devam)\w*|\begitim(?:i|ini|ine)? (?:gor|devam)\w*")
# Ogrencilerle birlikte mezunlari da kabul eden stajlar; "mezun olmamis", "mezun olana kadar" sayilmaz.
GRADUATE = re.compile(r"\bmezun(?:lar\w*)?\b(?! ol(?:mam|duk|ana|unca))|\b(?:recent|new|fresh) graduates?\b")
NEW_GRAD_TEXT = re.compile(r"\b(?:new|fresh|recent) grad(?:uate)?s? (?:are |is )?(?:highly |also )?(?:welcome|encouraged)"
                           r"|\bno (?:prior )?experience (?:is )?required|\byeni mezun aday|\byeni mezunlar(?:in)? (?:da )?basvur"
                           r"|\bdeneyim (?:sarti )?aranmamaktadir|\byetistirilmek uzere\b")
# "Tercih nedeni" bolumu zorunlu sart degildir; bir sonraki bolum basligina kadar cikarilir.
OPTIONAL = re.compile(r"\b(?:tercih (?:neden|sebep|sebeb|edilen nitelik)\w*|nice to have|preferred (?:qualifications|skills)|bonus points)"
                      r".*?(?=\b(?:requirements|responsibilities|minimum qualifications|genel nitelikler|is tanimi|what you)\b|$)", re.S)
OPTIONAL_CLAUSE = re.compile(r"\btercihen\b|\btercih (?:neden|sebe)|\bpreferabl[ey]\b|\bpreferred\b|\bplus\b|\badvantage\b|\bnice to have\b|\bnot required\b")
EXPERIENCE = re.compile(r"\bdeneyim\w*|\btecrube\w*|\bexperience\b")
# Deneyim kelimesinin sart olmadigi kullanimlar.
NOT_EXPERIENCE = re.compile(r"\b(?:user|player|customer|gameplay|product|seamless|employee|kullanici|musteri|internship|amazing|best|your|our) experiences?"
                            r"|\b(?:equivalent|esdeger) (?:practical |pratik )?(?:experience|deneyim\w*)"
                            r"|\b(?:kullanici|musteri|aday) deneyim\w*|\btecrube edebil\w*|\bshare experiences?|\bexperiences?(?= (?:don.t|doesn.t) matter)")
NUMBERS = {w: n for n, pair in enumerate(["one bir", "two iki", "three uc", "four dort", "five bes"], 1) for w in pair.split()}
_NUM = r"(\d{1,2}|" + "|".join(NUMBERS) + r")"
YEARS = re.compile(r"(?<![\w.,/])" + _NUM + r"\s*\+?(?:\s*(?:-|–|—|to|ila)\s*" + _NUM + r")?\s*(\+?)(?:\s*|-)(?:years?|yrs?|yil(?:lik|dan)?)\b"
                   r"(?![- ](?:(?:university|college|bachelor\S*|undergraduate|engineering|meslek) )?(?:degree|program|diploma|(?:on ?)?lisans|yuksekokul|universite|fakulte))")


def internship(title):
    return bool(INTERN.search(normalize(title)))


def required_years(text, optional=False):
    """Normalize metindeki zorunlu en dusuk deneyim yili; yil sarti yoksa None.

    Birden fazla sart varsa en yuksegi doner. Tercih edilen, "en fazla" ve askerlik sureleri sayilmaz;
    optional=True tercih edilen sureleri de sayar.
    """
    found = []
    for m in YEARS.finditer(text):
        before = re.split(r"[.;\n]", text[max(0, m.start() - 60):m.start()])[-1]
        after = re.split(r"[.;\n]", text[m.end():m.end() + 70])[0]
        value = lambda x: NUMBERS[x] if x in NUMBERS else int(x)
        low = min(value(x) for x in m.group(1, 2) if x)
        minimum = "+" in m.group() or text[m.start() - 1:m.start()] == "+" or re.search(r"(?:at least|minimum|min\.?|en az)\s*$", text[:m.start()][-20:])
        if not (minimum or EXPERIENCE.search(before + " " + after)):
            continue
        if low >= 20 or re.search(r"askerlik|erteleme|tecil|ilisig", before[-40:] + after[:40]):
            continue  # Sirketin gecmisi veya askerlik durumu.
        if not optional and (OPTIONAL_CLAUSE.search(before.split(",")[-1]) or re.search(r"\b(?:is |are )?(?:a |an )?(?:strong )?(?:plus|preferred|advantage)\b|tercih (?:neden|sebe)", after.split(",")[0])):
            continue
        if re.search(r"(?:up to|max(?:imum)?\.?|en fazla)\s*$", before):
            low = 0
        found.append(low)
    return max(found) if found else None


def expects_experience(text):
    """Yil yazmadan deneyim isteyen zorunlu bir madde var mi?"""
    for clause in re.split(r"[.,;:•\n]|\s-\s", NOT_EXPERIENCE.sub(" ", text)):
        # Her deneyim ifadesi kendi cevresiyle okunur; yandaki "is a plus" onu istege bagli yapmaz.
        marks = [m.span() for m in EXPERIENCE.finditer(clause)]
        edges = [0, *(end for _, end in marks)], [*(start for start, _ in marks), len(clause)]
        for i in range(len(marks)):
            if not OPTIONAL_CLAUSE.search(clause[edges[0][i]:marks[i][0]] + " | " + clause[marks[i][1]:edges[1][i + 1]]):
                return True
    return False


def assess(title, description=""):
    """Uygun ilanin LABELS anahtarini, uygun degilse bos metin doner."""
    if any(matches(title, k) for k in SENIOR):
        return ""
    name = normalize(title)
    text = OPTIONAL.sub(" ", normalize(description))
    years = required_years(name + " . " + text)
    if years is not None and years > MAX_YEARS:
        return ""
    if internship(title):
        if OTHER_ROLE.search(name) or not any(matches(title, k) for k in INTERN_TECH):
            return ""
        if GRADUATE.search(text):
            return "intern_grad"
        return "student" if STUDENT.search(name + " " + text) or STUDENT_YEAR.search(name + " " + text) else "intern"
    early = "low_years" if years else "early"
    # Kullanici yalniz yazilim/bilgisayar muhendisligi alanindaki ilanlari istiyor. Program,
    # management trainee ve uzman yardimcisi basliklari deneyim kaniti sayilir fakat alan kaniti
    # sayilmaz; basligin kendisi teknoloji alanini gostermelidir. Aciklama kullanilmaz: genel MT
    # ilanlarinin kabul edilen bolumler listesinde "Bilgisayar Muhendisligi", KVKK metinlerinde
    # "kisisel veri" gecer ve teknoloji disi ilanlari da eslestirir.
    tech_title = any(matches(title, k) for k in TECH_TITLE)
    general_program = ["graduate program", "graduate programme", "management trainee",
                       "genç yetenek", "young talent", "yeni mezun programı", "yönetici adayı"]
    assistant = ["uzman yardımcısı", "uzman yard.", "uzm.yrd", "uzm. yrd.", "uzman yrd."]
    if any(matches(title, p) for p in ALWAYS_PROGRAMS):
        return early
    if program_name(title) or any(matches(title, k) for k in general_program + assistant):
        return early if tech_title else ""
    if not any(matches(title, k) for k in TECH):
        return ""
    if any(matches(title, k) for k in EARLY):
        return early
    if OTHER_ROLE.search(name):
        return ""
    # Aciklamada 'juniorlara mentorluk' gibi ifadeler yeterli degil.
    if NEW_GRAD_TEXT.search(text) or years == 0 and not SEASONED.search(text):
        return early
    # Baslikta ve metinde junior kaniti yok: alan, kidem ve sartlar daha siki okunur.
    if not any(matches(title, k) for k in CORE_TECH) or PLAIN_SENIOR.search(name) or SEASONED.search(text):
        return ""
    # Tercihen 3+ yil arayan ilan da yeni mezuna gore degildir; tercihen 2 yil engel sayilmaz.
    if (required_years(normalize(description), optional=True) or 0) >= 3:
        return ""
    if len(text.strip()) < 80:
        return ""  # Sartlar okunamadi; tahminle bildirim gonderilmez.
    if STUDENT_YEAR.search(text):
        return "student"
    if years:
        return "low_years"
    return "expects" if expects_experience(text) else "open"


def relevant(title, description=""):
    """Teknoloji rolu + yeni mezunun basvurabilecegi sartlar."""
    return bool(assess(title, description))


def coverage():
    sources = json.loads((ROOT / "companies.json").read_text(encoding="utf-8-sig"))
    by_name = {normalize(n): c for c in sources for n in [c["name"], *c.get("aliases", [])]}
    audit_path = ROOT / "source_audit.json"
    audits = {r["name"]: r for r in json.loads(audit_path.read_text(encoding="utf-8"))} if audit_path.exists() else {}
    result = []
    for company in read_radar()[0]:
        source = by_name.get(normalize(company["name"]))
        audit = audits.get(source["name"], {}) if source else {}
        if audit.get("url") != (source or {}).get("url"):
            audit = {}
        status = ("verified_at_last_audit" if audit.get("status") == "ok" else "last_audit_error") if audit else (source.get("verification_status", "needs_live_check") if source else "needs_source")
        result.append({**company, "status": status, "checked_at": audit.get("checked_at", ""),
                       "source_name": source["name"] if source else "",
                       "enabled": source.get("enabled", True) if source else False,
                       "url": source.get("url", "") if source else ""})
    return result

if __name__ == "__main__":
    print(json.dumps(coverage(), ensure_ascii=False, indent=2))
