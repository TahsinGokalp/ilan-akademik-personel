"""Veritabani semasi, eski veritabanlarini yukseltme ve tarihli kopya."""
import gzip
import hashlib
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ilanlar (
    id                  INTEGER PRIMARY KEY,
    ilan_no             TEXT,
    baslik              TEXT,
    kurum               TEXT,
    kurum_kodu          TEXT,
    kaynak              TEXT,
    il                  TEXT,
    ilce                TEXT,
    yayin_tarihi        TEXT,   -- listeden (UTC ISO)
    resmi_gazete_tarihi TEXT,
    kategori            TEXT,   -- "A > B > C"
    alt_kategori        TEXT,   -- listedeki 'Kategori' degeri
    goruntulenme        INTEGER,
    arsivlendi          INTEGER,
    url                 TEXT,
    icerik_html         TEXT,
    icerik_metin        TEXT,
    liste_json          TEXT,
    detay_json          TEXT,
    detay_cekildi       TEXT,   -- detayin cekildigi zaman (UTC)
    ilk_gorulme         TEXT,
    son_gorulme         TEXT
);
CREATE INDEX IF NOT EXISTS ix_ilanlar_kurum ON ilanlar(kurum);
CREATE INDEX IF NOT EXISTS ix_ilanlar_il ON ilanlar(il);
CREATE INDEX IF NOT EXISTS ix_ilanlar_yayin ON ilanlar(yayin_tarihi);

-- Ilan metninin her farkli hali; satirlar degistirilmez ve silinmez
CREATE TABLE IF NOT EXISTS ilan_surumleri (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ilan_id      INTEGER NOT NULL REFERENCES ilanlar(id),
    cekildi      TEXT NOT NULL,   -- bu halin ilk goruldugu zaman (UTC)
    baslik       TEXT,
    icerik_html  TEXT,
    icerik_metin TEXT,
    detay_json   TEXT
);
CREATE INDEX IF NOT EXISTS ix_surum_ilan ON ilan_surumleri(ilan_id);

-- Her cekme calismasinin kaydi
CREATE TABLE IF NOT EXISTS calismalar (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    baslangic    TEXT NOT NULL,
    bitis        TEXT,
    durum        TEXT NOT NULL,   -- calisiyor | tamam | hata | yarim
    liste_sayisi INTEGER,         -- sitede gorulen ilan
    yeni         INTEGER,
    degisen      INTEGER,         -- metni degisen ilan
    kalkan       INTEGER,         -- siteden kalktigi anlasilan ilan
    hatali       INTEGER,         -- detayi cekilemeyen ilan
    mesaj        TEXT
);
"""

EK_SUTUNLAR = {
    "siteden_kalkma": "TEXT",  # listede ilk kez gorulmedigi cekmenin zamani (UTC); yayindaysa NULL
    "son_kontrol": "TEXT",     # metnin siteyle son karsilastirildigi zaman (UTC)
    "tur": "TEXT",             # ilan | iptal | duzeltme
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def baglan(path):
    """Veritabanini acar; yoksa olusturur, eskiyse eksik sutun ve tablolari ekler."""
    db = sqlite3.connect(path, timeout=60)
    db.executescript(SCHEMA)
    var = {r[1] for r in db.execute("PRAGMA table_info(ilanlar)")}
    for ad, tip in EK_SUTUNLAR.items():
        if ad not in var:
            db.execute(f"ALTER TABLE ilanlar ADD COLUMN {ad} {tip}")
    # Surum kaydi olmayan ilanlarin eldeki metni ilk surum sayilir
    db.execute("""INSERT INTO ilan_surumleri (ilan_id, cekildi, baslik, icerik_html, icerik_metin, detay_json)
                  SELECT id, COALESCE(detay_cekildi, ilk_gorulme), baslik, icerik_html, icerik_metin, detay_json
                  FROM ilanlar WHERE icerik_html IS NOT NULL
                  AND id NOT IN (SELECT ilan_id FROM ilan_surumleri)""")
    db.commit()
    return db


def aylik_kopya(db, dizin):
    """Bu ayin sikistirilmis kopyasi yoksa olusturur; var olan kopyaya dokunmaz."""
    dizin = Path(dizin)
    dizin.mkdir(parents=True, exist_ok=True)
    hedef = dizin / f"ilanlar-{datetime.now():%Y-%m}.db.gz"
    if hedef.exists():
        return None
    ham, gecici = hedef.with_suffix(".ham"), hedef.with_suffix(".yeni")
    try:
        kopya = sqlite3.connect(ham)
        try:
            db.backup(kopya)
        finally:
            kopya.close()
        with open(ham, "rb") as f, gzip.open(gecici, "wb") as g:
            shutil.copyfileobj(f, g)
        ozet = hashlib.sha256(gecici.read_bytes()).hexdigest()
        Path(str(hedef) + ".sha256").write_text(f"{ozet}  {hedef.name}\n", encoding="utf-8")
        os.replace(gecici, hedef)
    finally:
        ham.unlink(missing_ok=True)
        gecici.unlink(missing_ok=True)
    return hedef
