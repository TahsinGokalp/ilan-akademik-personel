#!/usr/bin/env python
"""ilanlar.icerik_html icindeki kadro tablolarini ayristirip `kadrolar` tablosuna yazar.

Her tablo satiri bir kadro (pozisyon) olur: birim, bolum, anabilim dali, unvan, kadro sayisi,
derece, ALES / yabanci dil puanlari, ilan sartlari.

    python parse_kadro.py [--db ilanlar.db] [--rapor]

`kadrolar` turetilmis veridir: her calistirmada ilanlar tablosundan bastan uretilir
(ilanlar tablosuna dokunulmaz).
"""
import argparse
import json
import re
import sys

from bs4 import BeautifulSoup

from veritabani import baglan

SCHEMA = """
CREATE TABLE IF NOT EXISTS kadrolar (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    ilan_id            INTEGER NOT NULL REFERENCES ilanlar(id),
    tablo_no           INTEGER,
    satir_no           INTEGER,
    pozisyon_no        TEXT,
    birim              TEXT,
    bolum              TEXT,
    anabilim_dali      TEXT,
    uzmanlik           TEXT,
    unvan              TEXT,
    unvan_grup         TEXT,
    kadro_sayisi       INTEGER,
    derece             TEXT,
    ales_puani         TEXT,
    ales_puan_turu     TEXT,
    yabanci_dil_puani  TEXT,
    ales_min           REAL,
    dil_min            REAL,
    sartlar            TEXT,
    aciklama           TEXT,
    ham_json           TEXT,
    ara                TEXT,   -- aranabilir alan (kurum/il/birim/bolum/abd/unvan), Turkce harfleri sadelestirilmis
    ara_sart           TEXT,   -- sartlar + aciklama + uzmanlik, sadelestirilmis
    bolum_ad           TEXT,   -- secim listesinde gorunen bolum adi (bolum > abd > birim)
    bolum_key          TEXT,   -- normallestirilmis bolum anahtari (gruplama)
    anahtar            TEXT,   -- "ilan:tablo:satir:sira"; ilan metni degismedikce ayni kalir
    durum              TEXT NOT NULL DEFAULT ''  -- '' gecerli | iptal | duzeltildi | iptal_ilani
);
CREATE INDEX IF NOT EXISTS ix_kadro_ilan ON kadrolar(ilan_id);
CREATE INDEX IF NOT EXISTS ix_kadro_unvan ON kadrolar(unvan_grup);
CREATE INDEX IF NOT EXISTS ix_kadro_bolum ON kadrolar(bolum_key);
CREATE TABLE IF NOT EXISTS ilan_iliskileri (
    ilan_id  INTEGER NOT NULL REFERENCES ilanlar(id),  -- iptal / duzeltme ilani
    hedef_id INTEGER NOT NULL REFERENCES ilanlar(id),  -- atif yapilan asil ilan
    tur      TEXT NOT NULL,                            -- iptal | duzeltme
    PRIMARY KEY (ilan_id, hedef_id)
);
"""

_TR = str.maketrans({"İ": "i", "I": "i", "ı": "i", "Ş": "s", "ş": "s", "Ç": "c", "ç": "c",
                     "Ğ": "g", "ğ": "g", "Ö": "o", "ö": "o", "Ü": "u", "ü": "u",
                     "Â": "a", "â": "a", "Î": "i", "î": "i", "Û": "u", "û": "u"})


def bolum_adi(r):
    """Secim listesi icin bolum adi: bolum, yoksa anabilim dali, yoksa birim."""
    name = clean(r["bolum"] or r["anabilim_dali"] or r["birim"])
    return re.sub(r"[*]+", "", name).strip(" -/,")


def bolum_anahtar(name):
    """'Pazarlama Bolumu', 'PAZARLAMA*' gibi yazim farklarini ayni anahtarda toplar."""
    k = fold(re.sub(r"\(.*?\)", " ", name))
    k = re.sub(r"[^a-z0-9 ]+", " ", k)
    k = re.sub(r"(bolumu|bolum|lisans programi|programi|program|ana bilim dali|anabilim dali)", " ", k)
    return re.sub(r"\s+", " ", k).strip()


def fold(s):
    """Kucuk harf + Turkce karakterleri ASCII'ye indirger (arama icin)."""
    return re.sub(r"\s+", " ", (s or "").translate(_TR).lower()).strip()


def clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


# ---------- baslik eslemesi ----------
KADRO = "kadro:"         # "kadro:Doçent"  -> o unvandaki kadro adedi
KADRO_DERECE = "derece:"  # "derece:Doçent" -> o unvandaki kadronun derecesi


def map_header(h):
    f = fold(h)
    if not f:
        return None
    ug = unvan_grup(h) if len(f) < 45 and "unvan" not in f else ""
    if ug and "," not in ug:
        return KADRO + ug  # unvan basina ayri sutun: hucrede o unvandan kac kadro oldugu yazar
    if "ales" in f:
        return "ales_turu" if "tur" in f else "ales"
    if "yabanci dil" in f or "yds" in f or "yokdil" in f or "yab.dil" in f or "yab dil" in f \
            or re.match(r"(asgari )?(y\.? ?|yab\.? ?)?dil( ?puan.*)?$", f):
        return "dil"
    if "uzmanlik" in f and not re.search(r"sart|kosul", f):
        return "uzmanlik"
    if "unvan" in f:
        return "unvan"
    if re.search(r"\b(adet|adedi|adt|sayi|sayisi|ad)\b", f) or "kadro sayi" in f or "adet" in f or f.replace(" ", "") == "adedi":
        return "adet"
    if re.search(r"derece|\bdrc\b|\bder\b|k/d|kadro der|^kd$", f):
        return "derece"
    if re.fullmatch(r"(ilan |ilan sira |sira |kadro |s\.?n\.?|s\.? ?|)(no|kodu|numarasi|sira no|sira numarasi)[.:]*", f) \
            or re.fullmatch(r"(ilan )?(s\.? ?n\.?|nm\.?|sira)", f):
        return "no"
    has_bolum = "bolum" in f or "program" in f
    has_abd = "anabilim" in f or re.search(r"\babd\b|a\.b\.d|\basd\b|bilim dali|sanat dali", f)
    has_birim = re.search(r"fakulte|birim|yuksekokul|enstitu|meslek|^kurulus$", f)
    if has_birim and (has_bolum or has_abd):
        return "birim"  # birlesik: birim/bolum/abd tek hucrede
    if has_bolum and has_abd:
        return "bolum"
    if has_abd and not has_bolum:
        return "abd"
    if has_bolum:
        return "bolum"
    if has_birim:
        return "birim"
    if "aciklama" in f:
        return "aciklama"
    if re.search(r"sart|kosul|aranan|niteli[kg]|kriter|^ilan son hali$", f):
        return "sart"
    if re.fullmatch(r"alani?:?", f):
        return "alan"
    if f == "kadro":
        return "kadro"
    return None


def expand_table(table):
    """rowspan/colspan'i acip duz bir hucre izgarasi (list[list[str]]) dondurur."""
    grid, pending = [], {}
    for tr in table.find_all("tr"):
        row, col = [], 0
        cells = tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"])
        it = iter(cells)
        while True:
            while col in pending:
                text, left = pending[col]
                row.append(text)
                if left <= 1:
                    del pending[col]
                else:
                    pending[col] = (text, left - 1)
                col += 1
            c = next(it, None)
            if c is None:
                break
            text = clean(c.get_text(" "))
            cs = int(re.sub(r"\D", "", c.get("colspan", "1")) or 1)
            rs = int(re.sub(r"\D", "", c.get("rowspan", "1")) or 1)
            for k in range(cs):
                row.append(text)
                if rs > 1:
                    pending[col + k] = (text, rs - 1)
            col += cs
        while col in pending:  # satir sonunda kalan rowspan hucreleri
            text, left = pending[col]
            row.append(text)
            if left <= 1:
                del pending[col]
            else:
                pending[col] = (text, left - 1)
            col += 1
        if row:
            grid.append(row)
    return grid


def veri_satiri(row):
    """Baslik olamayacak satir: tek basina sayi, cok uzun metin ya da sart cumlesi iceriyor."""
    return any(c.strip().isdigit() or len(c) > 150 or re.search(r"(olmak|bulunmak|olmasi)\.?$", fold(c))
               for c in row)


def header_score(row):
    """Satir bir baslik satiri ise (eslesen farkli alan sayisi), degilse 0 dondurur."""
    if veri_satiri(row):
        return 0, None
    m = [map_header(c) for c in row]
    known = {"unvan" if x.startswith(KADRO) else x for x in m if x}
    yer = known & {"unvan", "adet", "birim", "bolum", "abd"}
    if len(known) >= 3 and len(known & {"unvan", "adet", "sart", "birim", "bolum", "abd"}) >= 2 and yer:
        return len(known), m
    return 0, None


def birlestir(ust, alt):
    """Iki satirli basligin ayni sutundaki iki anahtarini tek anahtara indirir."""
    for a, b in ((ust, alt), (alt, ust)):
        if a and a.startswith(KADRO):
            return KADRO_DERECE + a[len(KADRO):] if b == "derece" else a
    return alt or ust


def tamamla(mapping, rows):
    """Tek basina anlami belirsiz basliklari ("KADRO", "ALAN") tablonun geri kalanina bakarak cozer."""
    out = list(mapping)
    for i, key in enumerate(mapping):
        if key == "kadro":
            hucreler = [r[i] for r in rows if i < len(r) and r[i]]
            if "unvan" not in mapping and any(unvan_grup(c) for c in hucreler):
                out[i] = "unvan"
            elif "adet" not in mapping and any(c.isdigit() for c in hucreler):
                out[i] = "adet"
            else:
                out[i] = None
        elif key == "alan":
            out[i] = None if {"sart", "aciklama"} & set(mapping) else "sart"
    return out


def baslik_oku(grid, i):
    """grid[i] baslik ise (anahtarlar, baslik metinleri, basligin satir sayisi), degilse None."""
    sc, m = header_score(grid[i])
    if not sc:
        return None
    basliklar, n = grid[i], 1
    if i + 1 < len(grid) and len(grid[i + 1]) == len(m):
        sc2, m2 = header_score(grid[i + 1])
        # ikinci baslik satiri: rowspan'li hucreler ilk satirla ayni kalir
        if sc2 and any(a and a == b for a, b in zip(grid[i], grid[i + 1])):
            m, n = [birlestir(a, b) for a, b in zip(m, m2)], 2
            basliklar = grid[i + 1]
    return tamamla(m, grid[i + n:]), basliklar, n


def tekrarsiz(mapping, basliklar):
    """colspan yuzunden yan yana tekrar eden sutunlari atar."""
    return [k for i, k in enumerate(mapping) if not i or fold(basliklar[i]) != fold(basliklar[i - 1])]


def devam_eslemesi(grid, onceki):
    """Basliksiz tablo onceki tablonun devami mi? Oyleyse onun sutun eslemesini dondurur."""
    if not onceki:
        return None
    for mapping in (onceki[0], tekrarsiz(*onceki)):
        rows = [r for r in grid if len(r) == len(mapping) and len({c for c in r if c}) > 1]
        if len(mapping) < 4 or not rows:
            continue
        def uygun(row):
            v = dict(zip(mapping, row))
            if "unvan" in v:
                return bool(unvan_grup(v["unvan"]))
            if any(k and k.startswith(KADRO) for k in v):
                return any(k and k.startswith(KADRO) and c.strip().isdigit() for k, c in zip(mapping, row))
            return v.get("adet", "").strip().isdigit()
        if sum(map(uygun, rows)) > len(rows) / 2:
            return mapping
    return None


_BIRIM = re.compile(r"fakulte|yuksekokul|yuksek okul|enstitu|rektorlu|konservatuvar|\bmyo\b|merkezi|mudurlu|koordinatorlu")


def birim_basligi(h):
    """Baslikta 'BIRIM' yerine dogrudan birimin adi mi yaziyor? (or. 'UYGULAMALI BILIMLER FAKULTESI')"""
    f = fold(h)
    m = re.fullmatch(r"([^/]+) (fakultesi|yuksekokulu|enstitusu|konservatuvari)", f)
    return bool(m) and m.group(1) != "meslek"


# ---------- unvan / puan ----------
def unvan_grup(*texts):
    f = fold(" ".join(t for t in texts if t))
    found = []
    if re.search(r"dr\.? ?ogr(?:etim)?\.? ?uy|doktor ogretim uye", f):
        found.append("Dr. Öğr. Üyesi")
    if re.search(r"d(?:o|ci)cent|\bdoc\b|\bdoc\.", f):
        found.append("Doçent")
    if re.search(r"profesor|\bprof\b|\bprof\.", f):
        found.append("Profesör")
    if re.search(r"ogretim gorevlisi|ogr\.? ?gor", f):
        found.append("Öğretim Görevlisi")
    if re.search(r"arastirma gorevlisi|\bar(?:as|s)?\.? ?gor|\barg\b", f):
        found.append("Araştırma Görevlisi")
    if "okutman" in f:
        found.append("Okutman")
    if re.search(r"\buzman\b", f) and "uzmanlik" not in f.replace("uzman ", "uzman"):
        found.append("Uzman")
    if not found and re.search(r"ogretim uye", f):
        found.append("Öğretim Üyesi")
    return ", ".join(found)


def to_int(s):
    m = re.search(r"\d+", s or "")
    return int(m.group()) if m else None


def num(s, lo=20, hi=100):
    for m in re.finditer(r"\d{2,3}(?:[.,]\d+)?", s or ""):
        v = float(m.group().replace(",", "."))
        if lo <= v <= hi:
            return v
    return None


def ales_from_text(f):
    m = re.search(r"ales.{0,150}?en az\s*(\d{2,3})", f) or re.search(r"ales.{0,80}?(\d{2,3})\s*(?:\(|ve ustu|puan)", f)
    v = float(m.group(1)) if m else None
    return v if v and 20 <= v <= 100 else None


def dil_from_text(f):
    m = re.search(r"(?:yds|yokdil|yabanci dil|e-?tep).{0,150}?(?:en az\s*)?(\d{2,3})\s*(?:puan|ve ustu|ve uzeri)", f)
    v = float(m.group(1)) if m else None
    return v if v and 20 <= v <= 100 else None


# ---------- ana ayristirma ----------
def parse_ilan(html, baslik):
    soup = BeautifulSoup(html or "", "html.parser")
    out = []
    # Tablo disindaki genel ilan metninden puan: yalnizca metinde tek bir deger geciyorsa kullanilir
    doc = fold(soup.get_text(" "))
    ales_vals = {float(m) for m in re.findall(r"ales.{0,150}?en az\s*(\d{2,3})", doc) if 20 <= float(m) <= 100}
    dil_vals = {float(m) for m in re.findall(
        r"(?:yds|yokdil|yabanci dil).{0,150}?en az\s*(\d{2,3})", doc) if 20 <= float(m) <= 100}
    doc_ales = next(iter(ales_vals)) if len(ales_vals) == 1 else None
    doc_dil = next(iter(dil_vals)) if len(dil_vals) == 1 else None
    onceki = None  # bir onceki kadro tablosunun (anahtarlar, basliklar) ikilisi
    ctx_birim = ""
    for tno, table in enumerate(soup.find_all("table"), 1):
        grid = expand_table(table)
        ilk = next((i for i in range(min(6, len(grid))) if header_score(grid[i])[0]), None)
        mapping = devam_eslemesi(grid[:ilk], onceki)
        if ilk is None and mapping is None:
            continue
        if mapping is None:
            ctx_birim = ""  # yeni tablo; devam tablosunda birim onceki tablodan surer
        ctx_unvan = ""
        hdr_fold = []
        atla = 0
        for sno, row in enumerate(grid):
            if atla:
                atla -= 1
                continue
            distinct = {c for c in row if c}
            if not distinct:
                continue
            baslik_mi = baslik_oku(grid, sno)
            if baslik_mi:
                mapping, basliklar, n = baslik_mi
                atla = n - 1
                hdr_fold = [fold(c) for c in basliklar]
                onceki = (mapping, basliklar)
                for i, key in enumerate(mapping):
                    if key == "birim" and birim_basligi(basliklar[i]):
                        ctx_birim = basliklar[i]
                        if "bolum" not in mapping:
                            mapping[i] = "bolum"
                continue
            if len(distinct) == 1 and (mapping is None or len(row) > 2):
                metin = next(iter(distinct))
                if not metin.strip().isdigit():
                    if unvan_grup(metin) and len(metin) < 60 and not _BIRIM.search(fold(metin)):
                        ctx_unvan = metin  # "DOKTOR OGRETIM UYESI" gibi ara baslik
                    elif mapping is not None or len(metin) < 80:
                        ctx_birim = metin  # "TIP FAKULTESI" gibi ara baslik
                    continue
            if mapping is None:
                continue
            row = [("" if re.fullmatch(r"[-–—\s]+", c) else c) for c in row]
            row = (row + [""] * len(mapping))[: len(mapping)]
            vals = {}
            for key, cell in zip(mapping, row):
                if key:
                    onceki_deger = vals.get(key, "")
                    if not onceki_deger:
                        vals[key] = cell
                    elif cell and not onceki_deger.endswith(cell):  # colspan tekrarini ekleme
                        vals[key] = onceki_deger + " " + cell
            if sum(1 for a, b in zip(row, hdr_fold) if b and fold(a) == b) >= 3:
                continue  # tekrar eden baslik satiri
            if any(re.fullmatch(r"(genel )?toplam( kadro.*)?[ :\d]*", fold(c)) for c in row if c):
                continue  # TOPLAM satiri
            # unvan basina sutun varsa dolu her sutun ayri bir kadrodur
            kadrolar = [(k[len(KADRO):], to_int(v) or 1, vals.get(KADRO_DERECE + k[len(KADRO):]) or vals.get("derece", ""))
                        for k, v in vals.items() if k.startswith(KADRO) and v]
            if not (kadrolar or vals.get("unvan") or vals.get("adet") or vals.get("bolum") or vals.get("abd")):
                continue
            birim, bolum = vals.get("birim", ""), vals.get("bolum", "")
            if not birim:
                birim = ctx_birim
            elif _BIRIM.search(fold(ctx_birim)) and not (bolum or vals.get("abd")) and not _BIRIM.search(fold(birim)):
                birim, bolum = ctx_birim, birim  # birim ara baslikta, hucrede yalniz bolum/program var
            sartlar = vals.get("sart", "")
            aciklama = vals.get("aciklama", "")
            if not kadrolar:
                unvan = vals.get("unvan") or ctx_unvan
                kadrolar = [(unvan, to_int(vals.get("adet")) or (1 if unvan else None), vals.get("derece", ""))]
            ftxt = fold(sartlar + " " + aciklama)
            ales_min = num(vals.get("ales")) if vals.get("ales") else (ales_from_text(ftxt) or doc_ales)
            dil_min = num(vals.get("dil")) if vals.get("dil") else (dil_from_text(ftxt) or doc_dil)
            ham = {}
            for i, (key, cell) in enumerate(zip(mapping, row)):
                ham[key if key and key not in ham else f"kolon{i}"] = cell
            for unvan, adet, derece in kadrolar:
                out.append({
                    "tablo_no": tno, "satir_no": sno, "pozisyon_no": vals.get("no", ""),
                    "birim": birim, "bolum": bolum, "anabilim_dali": vals.get("abd", ""),
                    "uzmanlik": vals.get("uzmanlik", ""), "unvan": unvan,
                    "unvan_grup": unvan_grup(unvan) or ("" if vals.get("unvan") else unvan_grup(baslik)),
                    "kadro_sayisi": adet, "derece": derece, "ales_puani": vals.get("ales", ""),
                    "ales_puan_turu": vals.get("ales_turu", ""), "yabanci_dil_puani": vals.get("dil", ""),
                    "ales_min": ales_min, "dil_min": dil_min, "sartlar": sartlar, "aciklama": aciklama,
                    "ham": ham,
                })
    return out


def ilan_turu(baslik, metin=""):
    """'iptal', 'duzeltme' ya da 'ilan'. Baslikta yoksa metnin basindaki 'IPTAL ILANI' satirina bakar."""
    f = fold(baslik)
    m = re.search(r"\b(iptal|duzeltme)\b", f) or re.search(r"\b(iptal|duzeltme) ilani\b", fold((metin or "")[:250]))
    return m.group(1) if m else "ilan"


def gazete_tarihleri(metin):
    """'03.12.2026 tarihli ... Resmi Gazete' atiflarindaki tarihler (GG.AA.YYYY)."""
    f = fold(metin)
    return {f"{int(g):02}.{int(a):02}.{y}" for g, a, y in re.findall(
        r"(\d{1,2})[./](\d{1,2})[./](\d{4}) tarih(?:li)?\b.{0,60}?resmi gazete", f)}


def iliskilendir(db):
    """Iptal/duzeltme ilanlarini ayni kurumun atif yapilan tarihteki ilanina baglar.

    Kadro numarasi ve unvani tutan asil kadrolar 'iptal' ya da 'duzeltildi' olur; boylece ayni kadro
    iki kez sayilmaz. Asil ilan veritabaninda yoksa bag kurulmaz."""
    ilanlar = db.execute("SELECT id, baslik, kurum, resmi_gazete_tarihi, icerik_metin FROM ilanlar").fetchall()
    db.executemany("UPDATE ilanlar SET tur=? WHERE id=?", [(ilan_turu(b, m), i) for i, b, _, _, m in ilanlar])
    asil = {}
    for i, b, kurum, tarih, m in ilanlar:
        if ilan_turu(b, m) == "ilan":
            asil.setdefault((kurum, tarih), []).append(i)
    no = lambda s: re.sub(r"[^a-z0-9]", "", fold(s))
    def kadrolar(i):
        return {(no(p), u): k for k, p, u in db.execute(
            "SELECT id, pozisyon_no, unvan_grup FROM kadrolar WHERE ilan_id=?", (i,)) if no(p)}
    for i, b, kurum, _, m in ilanlar:
        tur = ilan_turu(b, m)
        if tur == "ilan":
            continue
        if tur == "iptal":
            db.execute("UPDATE kadrolar SET durum='iptal_ilani' WHERE ilan_id=?", (i,))
        adaylar = [h for t in gazete_tarihleri(m) for h in asil.get((kurum, t), [])]
        kendi = kadrolar(i)
        eslesen = {h: [k for anahtar, k in kadrolar(h).items() if anahtar in kendi] for h in adaylar}
        # Ayni gun birden cok ilan varsa kadro numarasi tutan(lar) secilir
        hedefler = [h for h in adaylar if eslesen[h]] or adaylar
        for h in hedefler:
            db.execute("INSERT OR IGNORE INTO ilan_iliskileri VALUES (?,?,?)", (i, h, tur))
            db.executemany("UPDATE kadrolar SET durum=? WHERE id=? AND durum != 'iptal'",
                           [("iptal" if tur == "iptal" else "duzeltildi", k) for k in eslesen[h]])


def parse_all(db):
    """Turetilmis tablolari (kadrolar, ilan_iliskileri) tek islemde bastan kurar; okuyanlar yarim veri gormez."""
    if db.in_transaction:
        db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        n = _parse_all(db)
        iliskilendir(db)
        db.commit()
        return n
    except BaseException:
        db.rollback()
        raise


def _parse_all(db):
    for t in ("kadrolar", "ilan_iliskileri"):
        db.execute(f"DROP TABLE IF EXISTS {t}")
    for cumle in re.sub(r"--[^\n]*", "", SCHEMA).split(";"):
        if cumle.strip():
            db.execute(cumle)
    n = 0
    for ilan_id, baslik, kurum, il, html in db.execute(
            "SELECT id, baslik, kurum, il, icerik_html FROM ilanlar WHERE icerik_html IS NOT NULL").fetchall():
        sira = {}
        for r in parse_ilan(html, baslik):
            yer = f"{ilan_id}:{r['tablo_no']}:{r['satir_no']}"
            sira[yer] = sira.get(yer, 0) + 1
            ara = fold(" ".join([kurum or "", il or "", r["birim"], r["bolum"], r["anabilim_dali"],
                                 r["unvan"], r["unvan_grup"]]))
            bad = bolum_adi(r)
            ara_sart = fold(" ".join([r["sartlar"], r["aciklama"], r["uzmanlik"]]))
            db.execute(
                """INSERT INTO kadrolar (ilan_id, tablo_no, satir_no, pozisyon_no, birim, bolum, anabilim_dali,
                       uzmanlik, unvan, unvan_grup, kadro_sayisi, derece, ales_puani, ales_puan_turu,
                       yabanci_dil_puani, ales_min, dil_min, sartlar, aciklama, ham_json, ara, ara_sart,
                       bolum_ad, bolum_key, anahtar)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ilan_id, r["tablo_no"], r["satir_no"], r["pozisyon_no"], r["birim"], r["bolum"],
                 r["anabilim_dali"], r["uzmanlik"], r["unvan"], r["unvan_grup"], r["kadro_sayisi"],
                 r["derece"], r["ales_puani"], r["ales_puan_turu"], r["yabanci_dil_puani"], r["ales_min"],
                 r["dil_min"], r["sartlar"], r["aciklama"], json.dumps(r["ham"], ensure_ascii=False),
                 ara, ara_sart, bad, bolum_anahtar(bad), f"{yer}:{sira[yer]}"))
            n += 1
    return n


def report(db):
    q = lambda s: db.execute(s).fetchall()
    print("kadro satiri:", q("SELECT COUNT(*) FROM kadrolar")[0][0],
          "| kadro sayisi toplami:", q("SELECT SUM(kadro_sayisi) FROM kadrolar")[0][0])
    print("kadrosu cikmayan ilan:", [r[0] for r in q(
        "SELECT id FROM ilanlar WHERE id NOT IN (SELECT ilan_id FROM kadrolar)")])
    for col in ("birim", "bolum", "unvan_grup", "sartlar", "kadro_sayisi", "ales_min", "dil_min"):
        print(f"bos {col}:", q(f"SELECT COUNT(*) FROM kadrolar WHERE {col} IS NULL OR {col}=''")[0][0])
    print("unvan dagilimi:", q("SELECT unvan_grup, COUNT(*) FROM kadrolar GROUP BY 1 ORDER BY 2 DESC"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="ilanlar.db")
    ap.add_argument("--rapor", action="store_true")
    a = ap.parse_args()
    con = baglan(a.db)
    print(parse_all(con), "kadro satiri yazildi.")
    if a.rapor:
        report(con)


# ---------- sart metnini maddelere ayirma ----------
_MADDE = re.compile(r"(?:^|\s)(?:\(?\d{1,2}\s*[-–.)]\)?|[•·▪●]|[-–])\s+(?=[^\d\s])")


def sart_maddeleri(text):
    """'1- ... 2- ...', '- ...', ';' ve cumle sonlarina gore sart metnini madde listesine ayirir."""
    t = clean(text)
    if not t:
        return []
    parts = [p.strip() for p in _MADDE.split(t)]
    parts = [q.strip() for p in parts for q in p.split(";") if q.strip()]
    items = []
    for p in parts:
        # cumle sonlari: kisaltmalardan (Dr., Ogr., Prof. ...) sonraki noktada bolme
        pieces, buf = [], ""
        for sent in re.split(r"(?<=[a-zçğıöşü\)\d])\.\s+(?=[A-ZÇĞİÖŞÜ])", p):
            buf = (buf + ". " + sent) if buf else sent
            last = buf.rsplit(" ", 1)[-1]
            if len(last) > 3 or last[:1].isdigit():
                pieces.append(buf)
                buf = ""
        if buf:
            pieces.append(buf)
        items += pieces
    out = []
    for i in items:
        i = i.strip(" ;.,")
        if len(i) > 2:
            out.append(i + ".")
    return out
