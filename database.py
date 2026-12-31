"""
database.py — SQLite veritabanı işlemleri
- İlan kaydetme ve mükerrer tespiti
- 30 günlük otomatik temizlik
- İstatistik sorguları
"""

from contextlib import contextmanager
import json
import hashlib
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Optional

import config
from source_errors import explain
from watchlist import LABELS, deadline_day, waits_for_digest, without_emoji

logger = logging.getLogger("database")

# ─── Tip Tanımı ─────────────────────────────────────────────────────────────
Job = dict  # title, company, location, source, url


# ─── Yardımcı ───────────────────────────────────────────────────────────────
@contextmanager
def _get_conn():
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _job_id(url: str) -> str:
    """URL'nin MD5 hash'ini benzersiz ID olarak kullan."""
    return hashlib.md5(url.encode()).hexdigest()


# ─── Başlatma ───────────────────────────────────────────────────────────────
def init_db() -> None:
    """Veritabanı tablolarını oluştur (yoksa)."""
    with _get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id        TEXT PRIMARY KEY,
                title     TEXT NOT NULL,
                company   TEXT,
                location  TEXT,
                source    TEXT NOT NULL,
                url       TEXT NOT NULL,
                found_at  DATETIME NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_found_at ON jobs(found_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_source ON jobs(source)"
        )
        columns = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "notified" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN notified INTEGER NOT NULL DEFAULT 1")
        if "payload" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN payload TEXT")
        for name, kind in (("digest", "INTEGER NOT NULL DEFAULT 0"), ("deadline", "TEXT"), ("status", "TEXT"), ("applied_at", "TEXT"),
                           ("replied", "INTEGER NOT NULL DEFAULT 0"), ("reminded", "INTEGER NOT NULL DEFAULT 0"),
                           ("followed_up", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
        conn.execute("CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS program_state (url TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS source_health (kind TEXT NOT NULL, name TEXT NOT NULL, failures INTEGER NOT NULL, "
                     "error TEXT NOT NULL, since TEXT NOT NULL, alerted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (kind, name))")
        conn.commit()
    logger.info("Veritabanı hazır: %s", config.DB_PATH)


# ─── CRUD ───────────────────────────────────────────────────────────────────
def is_seen(url: str) -> bool:
    """Bu ilan daha önce görüldü mü?"""
    job_id = _job_id(url)
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
    return row is not None


def save_job(job: Job) -> bool:
    """
    Yeni ilanı kaydet.
    Başarıyla kaydedildiyse True, zaten varsa False döner.
    """
    job_id = _job_id(job.get("dedup_key") or job["url"])
    deadline = deadline_day(job.get("application_deadline")) or None
    with _get_conn() as conn:
        try:
            conn.execute(
                """
                INSERT INTO jobs (id, title, company, location, source, url, found_at, notified, payload, digest, deadline)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    job_id,
                    job.get("title", ""),
                    job.get("company", ""),
                    job.get("location", ""),
                    job.get("source", ""),
                    job.get("url", ""),
                    datetime.now().isoformat(),
                    json.dumps(job, ensure_ascii=False),
                    int(waits_for_digest(job)),
                    deadline,
                ),
            )
            conn.commit()
            logger.info("Yeni ilan kaydedildi: [%s] %s", job.get("source"), job.get("title"))
            return True
        except sqlite3.IntegrityError:
            if deadline:  # Tarih sonradan yayimlandiysa ya da uzatildiysa hatirlatma yeni tarihe gore yapilir.
                conn.execute("UPDATE jobs SET deadline=?, payload=?, reminded=0 WHERE id=? AND deadline IS NOT ?",
                             (deadline, json.dumps(job, ensure_ascii=False), job_id, deadline))
            return False


# ─── Bakım ──────────────────────────────────────────────────────────────────
def cleanup_old_jobs(days: int = 30) -> int:
    """30 günden eski ilanları sil. Silinen kayıt sayısını döner."""
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    with _get_conn() as conn:
        cursor = conn.execute(
            "DELETE FROM jobs WHERE found_at < ? AND notified = 1 AND status IS NULL", (cutoff,)
        )
        conn.commit()
        deleted = cursor.rowcount
    logger.info("Eski ilan temizliği: %d kayıt silindi (>%d gün)", deleted, days)
    return deleted


# ─── İstatistik ─────────────────────────────────────────────────────────────
def get_stats() -> dict:
    """Veritabanı istatistiklerini döner."""
    with _get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        by_source = conn.execute(
            "SELECT source, COUNT(*) as cnt FROM jobs GROUP BY source"
        ).fetchall()
        last_job = conn.execute(
            "SELECT found_at FROM jobs ORDER BY found_at DESC LIMIT 1"
        ).fetchone()

    return {
        "total": total,
        "by_source": {row["source"]: row["cnt"] for row in by_source},
        "last_found_at": last_job["found_at"] if last_job else None,
    }


def get_recent_jobs(limit: int = 5) -> list[dict]:
    """Son eklenen N ilanı döner."""
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT title, company, location, source, url, found_at
            FROM jobs
            ORDER BY found_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def pending_alerts(limit=100):
    """Hemen gonderilecek ilanlar; gunluk ozeti bekleyenler pending_digest ile okunur."""
    with _get_conn() as conn:
        rows = conn.execute("SELECT id, payload FROM jobs WHERE notified = 0 AND digest = 0 ORDER BY found_at LIMIT ?", (limit,)).fetchall()
    return [(row["id"], _payload(row["payload"])) for row in rows]


def _payload(text):
    """Kayitli ilan. Eski etiketlerdeki ve ilan basligindaki emojiler ayiklanir; adres oldugu gibi kalir."""
    return {k: without_emoji(v) if isinstance(v, str) and k != "url" else v for k, v in json.loads(text).items()}


def _job_row(row):
    """Kayitli ilan + takip alanlari. Cok eski kayitlarda payload bulunmaz; sutunlar kullanilir."""
    job = _payload(row["payload"]) if row["payload"] else {k: row[k] for k in ("title", "company", "location", "source", "url")}
    return {**job, "id": row["id"], "deadline": row["deadline"] or "", "status": row["status"] or "",
            "applied_at": row["applied_at"] or "", "replied": bool(row["replied"])}


def _jobs_where(where, values=()):
    with _get_conn() as conn:
        return [_job_row(r) for r in conn.execute("SELECT * FROM jobs WHERE " + where, values)]


def get_job(job_id):
    return next(iter(_jobs_where("id = ?", (job_id,))), None)


def pending_digest():
    return _jobs_where("notified = 0 AND digest = 1 ORDER BY found_at")


def closing_jobs(today, days):
    """Suresi dolmak uzere olan, henuz isaretlenmemis ilanlar. Yeni bildirilen ve yalniz ogrencilere acik ilanlar haric."""
    recent = (datetime.now() - timedelta(hours=20)).isoformat()
    rows = _jobs_where("notified = 1 AND status IS NULL AND reminded = 0 AND deadline BETWEEN ? AND ? AND found_at < ? ORDER BY deadline, found_at",
                       (today.isoformat(), (today + timedelta(days=days)).isoformat(), recent))
    return [job for job in rows if job.get("experience") != LABELS["student"]]


def silent_applications(days):
    """Uzerinden bu kadar gun gecen, donus gelmemis ve henuz hatirlatilmamis basvurular."""
    return _jobs_where("status = 'applied' AND followed_up = 0 AND applied_at <= ? ORDER BY applied_at",
                       ((datetime.now() - timedelta(days=days)).isoformat(),))


def applications():
    return _jobs_where("status IN ('applied', 'reply', 'rejected') ORDER BY applied_at DESC")


def mark_jobs(column, job_ids):
    if column not in ("notified", "reminded", "followed_up"):
        raise ValueError(column)
    with _get_conn() as conn:
        conn.executemany(f"UPDATE jobs SET {column} = 1 WHERE id = ?", [(i,) for i in job_ids])


# Dugme -> (gecerli oldugu durum, degisiklik). Ayni ilanin eski bir mesajindaki dugme guncel kaydi bozamaz.
STATUS_CHANGES = {
    "applied": (None, "status='applied', applied_at=:now, replied=0, followed_up=0"),
    "skipped": (None, "status='skipped'"),
    "reply": ("applied", "status='reply', replied=1"),
    "rejected": ("applied", "status='rejected'"),
    "reply_rejected": ("reply", "status='rejected'"),
    "undo_applied": ("applied", "status=NULL, applied_at=NULL, followed_up=0"),
    "undo_skipped": ("skipped", "status=NULL"),
    "undo_reply": ("reply", "status='applied', replied=0"),
    "undo_rejected": ("rejected", "status=CASE replied WHEN 1 THEN 'reply' ELSE 'applied' END"),
}


def change_status(job_id, action):
    """Dugmenin istedigi degisikligi yapar; dugme guncel duruma uymuyorsa hicbir sey degismez ve False doner."""
    expected, change = STATUS_CHANGES[action]
    with _get_conn() as conn:
        return conn.execute(f"UPDATE jobs SET {change} WHERE id=:id AND status IS :expected",
                            {"now": datetime.now().isoformat(), "id": job_id, "expected": expected}).rowcount == 1


def get_state(key):
    with _get_conn() as conn:
        row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else ""


def set_state(key, value):
    with _get_conn() as conn:
        conn.execute("INSERT INTO bot_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def mark_notified(job_id):
    with _get_conn() as conn:
        conn.execute("UPDATE jobs SET notified = 1 WHERE id = ?", (job_id,))


def update_source_health(kind, results, threshold):
    """Tarama sonucunu isler; (alarmi bekleyen bozuk kaynaklar, duzelen kaynaklar) doner.

    Tabloda yalniz bozuk kaynaklar durur. Alarm verilmis kaydin duzelmesi, mesaj gonderilip
    mark_source_alerts cagrilana kadar silinmez; boylece basarisiz Telegram gonderimi yinelenir.
    """
    errors = {r["name"]: r.get("error", "") for r in results if r["status"] == "error"}
    skipped = {r["name"] for r in results if r["status"] == "skipped"}  # Bu taramada sirasi gelmedi.
    names = {r["name"] for r in results}
    now = datetime.now().isoformat()
    day_ago = (datetime.now() - timedelta(days=1)).isoformat()
    with _get_conn() as conn:
        for name, error in errors.items():
            conn.execute("INSERT INTO source_health(kind,name,failures,error,since) VALUES(?,?,1,?,?) "
                         "ON CONFLICT(kind,name) DO UPDATE SET failures=failures+1, error=excluded.error", (kind, name, error, now))
        recovered = []
        for row in conn.execute("SELECT name, alerted FROM source_health WHERE kind=?", (kind,)).fetchall():
            if row["name"] in errors or row["name"] in skipped:
                continue
            if row["name"] in names and row["alerted"]:
                recovered.append(row["name"])
            else:  # Alarm verilmeden duzeldi ya da kaynak artik taranmiyor.
                conn.execute("DELETE FROM source_health WHERE kind=? AND name=?", (kind, row["name"]))
        broken = [dict(r) for r in conn.execute("SELECT name, error, since FROM source_health "
                  "WHERE kind=? AND alerted=0 AND failures>=? ORDER BY name", (kind, threshold))]
    if kind != "jobspy":  # Bir gorunup bir kaybolan 429 ve baglanti hatasi, ancak bir gun hic okunamazsa haber verilir.
        broken = [r for r in broken if r["since"] <= day_ago or not explain(r["error"])[1]]
    return broken, sorted(recovered)


def mark_source_alerts(kind, broken, recovered):
    """Telegram'a iletilen alarm ve duzelme haberlerini kaydeder."""
    with _get_conn() as conn:
        conn.executemany("UPDATE source_health SET alerted=1 WHERE kind=? AND name=?", [(kind, r["name"]) for r in broken])
        conn.executemany("DELETE FROM source_health WHERE kind=? AND name=?", [(kind, name) for name in recovered])


def broken_sources(threshold):
    """Su an ust uste en az threshold taramada okunamayan kaynaklarin adlari."""
    with _get_conn() as conn:
        return [r["name"] for r in conn.execute("SELECT name FROM source_health WHERE failures>=? ORDER BY name", (threshold,))]


def program_event(url, fingerprint, job):
    """Ilk okumayi temel al; degisikligi ve bildirim kuyrugunu atomik kaydet."""
    with _get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT fingerprint FROM program_state WHERE url = ?", (url,)).fetchone()
        if old and old[0] != fingerprint:
            # A->B->A gecisinde de yeni olay uretmek icin onceki degeri dahil et.
            key = _job_id(url + old[0] + fingerprint + datetime.now().isoformat())
            conn.execute("INSERT INTO jobs(id,title,company,location,source,url,found_at,notified,payload) VALUES(?,?,?,?,?,?,?,0,?)",
                         (key, job["title"], job["company"], job["location"], job["source"], url,
                          datetime.now().isoformat(), json.dumps(job, ensure_ascii=False)))
        conn.execute("INSERT INTO program_state VALUES(?,?) ON CONFLICT(url) DO UPDATE SET fingerprint=excluded.fingerprint", (url, fingerprint))
        return bool(old and old[0] != fingerprint)
