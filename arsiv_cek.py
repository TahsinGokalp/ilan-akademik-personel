#!/usr/bin/env python
"""Resmî Gazete'nin ilan arsivinden gecmis akademik personel ilanlarini ekler.

ilan.gov.tr'de yayindan kalkan ilanlara ulasilamaz; ayni ilanlar Resmî Gazete'nin "Cesitli Ilanlar"
bolumunde kurum basina bir PDF olarak durur. Goruntu ve supheli PDF'ler `yapay_zeka.py oku` ile okunur;
sonuclari `arsiv_cek.py --okunanlar` ilanlara ekler.

    python arsiv_cek.py --bas 2026-01-01 --son 2026-11-30

Kesilirse ayni komutla kaldigi yerden surer. Her PDF'in sonucu `arsiv_dosyalari` tablosuna yazilir:
  eklendi  kadro tablosu okundu       tablosuz  akademik ilan, tablo cikarilamadi (metni eklenir)
  goruntu  PDF taranmis goruntu       mukerrer  ayni ilan ilan.gov.tr'den zaten var
  supheli  tablo bozuk okundu         okundu    goruntu/supheli PDF yapay zekayla okunup eklendi
  ilgisiz  akademik ilan degil        hata      indirilemedi / acilamadi (yeniden denenir)
"""
import argparse
import html
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urljoin

from ilan_cek import html_to_text, kilitle
from parse_kadro import clean, fold, ilan_turu, parse_all, parse_ilan
from veritabani import baglan, now

KOK = "https://www.resmigazete.gov.tr/ilanlar/eskiilanlar"
_BUYUK = str.maketrans({"i": "İ", "ı": "I"})
_AKADEMIK = re.compile(r"ogretim (uye|eleman|gorevli)|arastirma gorevli|akademik (personel|kadro)")
_KADRO = re.compile(r"alim|alinacak|kadro|iptal|duzeltme|basvur")


# Iki kaynakta farkli yazilan adlar (kurum_anahtari ciktisi -> ortak anahtar)
_ESAD = {"kirsehir ahi": "kirsehir ahi evran", "izmir ege": "ege", "msb milli savunma": "milli savunma"}


def kurum_anahtari(ad):
    """'MSB MİLLÎ SAVUNMA ÜNİVERSİTESİ (MSÜ) REKTÖRLÜĞÜ' -> 'milli savunma'; ayni kurumu iki kaynakta eslestirir."""
    f = re.sub(r"[^a-z0-9 ]+", " ", fold(re.sub(r"\(.*?\)", " ", ad or "")))
    f = " ".join(re.sub(r"\b(universitesi|rektorlugu(nden)?)\b", " ", f).split())
    return _ESAD.get(f, f)


def esitle(db):
    """Arsiv kayitlarinda kurum adini ilan.gov.tr'deki yazimla esitler, sonradan mukerrer oldugu anlasilanlari cikarir.
    Analize alinmis ilana dokunmaz."""
    adlar, gunluk = {}, set()
    for kurum, tarih in db.execute("SELECT kurum, resmi_gazete_tarihi FROM ilanlar WHERE id > 0 ORDER BY id"):
        adlar[kurum_anahtari(kurum)] = kurum
        gunluk.add((kurum_anahtari(kurum), tarih))
    cikan = 0
    for url, gun, kurum, durum, ilan_id in db.execute(
            "SELECT url, gun, kurum, durum, ilan_id FROM arsiv_dosyalari WHERE durum NOT IN ('gun', 'mukerrer', 'ilgisiz')").fetchall():
        k = kurum_anahtari(kurum)
        if (k, f"{date.fromisoformat(gun):%d.%m.%Y}") in gunluk:
            if not db.execute("SELECT 1 FROM analizler WHERE ilan_id=?", (ilan_id,)).fetchone():
                db.execute("DELETE FROM ilan_surumleri WHERE ilan_id=?", (ilan_id,))
                db.execute("DELETE FROM ilanlar WHERE id=? AND id < 0", (ilan_id,))
                db.execute("UPDATE arsiv_dosyalari SET durum='mukerrer', kadro=0 WHERE url=?", (url,))
                cikan += 1
        elif adlar.get(k, kurum) != kurum:
            db.execute("UPDATE arsiv_dosyalari SET kurum=? WHERE url=?", (adlar[k], url))
            db.execute("UPDATE ilanlar SET kurum=?, baslik=replace(baslik, ?, ?) WHERE id=? AND id < 0", (adlar[k], kurum, adlar[k], ilan_id))
    db.commit()
    return cikan


def indir(url, deneme=3):
    """Sayfa govdesi; 404 icin None."""
    for i in range(1, deneme + 1):
        try:
            istek = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (ilan-arsiv; arastirma amacli)"})
            with urllib.request.urlopen(istek, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            hata = e
        except OSError as e:
            hata = e
        if i < deneme:
            time.sleep(5 * i)
    raise hata


def universite_dosyalari(govde, sayfa_url):
    """Gunun sayfasindaki universite PDF'leri: [(kurum, url)]."""
    from bs4 import BeautifulSoup
    out = []
    for a in BeautifulSoup(govde.decode("cp1254", "replace"), "html.parser").find_all("a", href=True):
        ad = clean(a.get_text(" "))
        f = fold(ad)
        if a["href"].lower().endswith(".pdf") and ("universite" in f or "yuksek teknoloji enstitusu" in f):
            kurum = re.sub(r"\s*rektörlüğü(nden)?\s*:?\s*$", " Rektörlüğü", ad.replace("I", "ı").replace("İ", "i").lower(), flags=re.I)
            out.append((clean(kurum).translate(_BUYUK).upper().rstrip(" :"), urljoin(sayfa_url, a["href"])))
    return out


def pdf_oku(veri):
    """(html, metin_var_mi): metin paragraflara, tablolar <table>'a cevrilir; sayfa sirasi korunur."""
    import pdfplumber
    parcalar, uzunluk, goruntu = [], 0, False
    with pdfplumber.open(io.BytesIO(veri)) as pdf:
        for sayfa in pdf.pages:
            tablolar = sayfa.find_tables()
            kutular = [t.bbox for t in tablolar]
            disari = sayfa.filter(lambda o: not any(
                b[0] <= (o.get("x0", 0) + o.get("x1", 0)) / 2 <= b[2] and b[1] <= (o.get("top", 0) + o.get("bottom", 0)) / 2 <= b[3]
                for b in kutular)) if kutular else sayfa
            metin = disari.extract_text() or ""
            uzunluk += len(metin)
            # Sayfanin yarisindan cogunu kaplayan resim: icerik goruntu olarak gomulmus
            alan = sum(max(0, r["x1"] - r["x0"]) * max(0, r["bottom"] - r["top"]) for r in sayfa.images)
            goruntu |= alan > 0.25 * sayfa.width * sayfa.height
            parcalar += [f"<p>{html.escape(s)}</p>" for s in metin.split("\n") if s.strip()]
            for t in tablolar:
                satirlar = t.extract()
                uzunluk += sum(len(h or "") for s in satirlar for h in s)
                parcalar.append("<table>" + "".join(
                    "<tr>" + "".join(f"<td>{html.escape(clean(h))}</td>" for h in s) + "</tr>" for s in satirlar) + "</table>")
    return "\n".join(parcalar), uzunluk, goruntu


def bozuk_mu(icerik, kadro):
    """PDF tablosu parcalanmis mi? (eksik unvan/birim/sart ya da kadro basina cok fazla satir)"""
    eksik = sum(not k["unvan_grup"] or not (k["birim"] or k["bolum"] or k["anabilim_dali"])
                or len(k["sartlar"] + k["aciklama"] + k["uzmanlik"]) < 10 for k in kadro)
    return eksik > 0.05 * len(kadro) or icerik.count("<tr>") > 2 * len(kadro) + 15


def ilan_ekle(db, ilan_id, gun, kurum, url, icerik, tur=None):
    metin = html_to_text(icerik)
    tur = tur or ilan_turu("", metin)
    baslik = f"{kurum} " + {"iptal": "(İptal İlanı)", "duzeltme": "(Düzeltme İlanı)"}.get(tur, "akademik personel alım ilanı")
    il = db.execute("SELECT il FROM ilanlar WHERE kurum=? AND id > 0 AND il IS NOT NULL LIMIT 1", (kurum,)).fetchone()
    t, yayin = now(), f"{gun:%Y-%m-%d}T00:00:00Z"
    db.execute("""INSERT OR REPLACE INTO ilanlar (id, ilan_no, baslik, kurum, kaynak, il, yayin_tarihi,
                    resmi_gazete_tarihi, alt_kategori, arsivlendi, url, icerik_html, icerik_metin, detay_cekildi,
                    ilk_gorulme, son_gorulme, siteden_kalkma, son_kontrol)
                  VALUES (?,?,?,?,'Resmî Gazete arşivi',?,?,?,'',1,?,?,?,?,?,?,?,?)""",
               (ilan_id, f"RG-{gun:%Y%m%d}-{-ilan_id % 1000}", baslik, kurum, il[0] if il else None, yayin, f"{gun:%d.%m.%Y}", url,
                icerik, metin, t, t, yayin, yayin, t))


def okunanlari_ekle(db):
    """Yapay zekayla okunan PDF'leri ilan olarak ekler."""
    n = Counter()
    for url, gun, kurum, ilan_id, oj in db.execute(
            "SELECT url, gun, kurum, ilan_id, okuma_json FROM arsiv_dosyalari WHERE durum IN ('goruntu','supheli') "
            "AND okuma_json IS NOT NULL").fetchall():
        o = json.loads(oj)
        durum = "ilgisiz"
        if o["tur"] != "akademik_degil":
            h = lambda s: html.escape(str(s))
            basliklar = ("İlan No", "Birim", "Bölüm", "Anabilim Dalı", "Ünvan", "Adet", "Derece", "ALES", "Yabancı Dil", "Özel Şartlar")
            alanlar = ("no", "birim", "bolum", "anabilim_dali", "unvan", "adet", "derece", "ales", "yabanci_dil", "sart")
            icerik = (f"<p><em>Taranmış PDF, yapay zekâyla ({h(o['model'])}) metne çevrildi; aslı için bağlantıya bakın.</em></p>"
                      f"<p>{h(o['genel_metin'])}</p>")
            if o["satirlar"]:
                icerik += "<table><tr>" + "".join(f"<td>{b}</td>" for b in basliklar) + "</tr>" + "".join(
                    "<tr>" + "".join(f"<td>{h(s[a])}</td>" for a in alanlar) + "</tr>" for s in o["satirlar"]) + "</table>"
            ilan_ekle(db, ilan_id, date.fromisoformat(gun), kurum, url, icerik, o["tur"])
            durum = "okundu"
        db.execute("UPDATE arsiv_dosyalari SET durum=?, kadro=? WHERE url=?", (durum, len(o["satirlar"]), url))
        n[durum] += 1
        n["kadro"] += len(o["satirlar"]) if durum == "okundu" else 0
    db.commit()
    return n


def pdf_isle(db, gun, kurum, url, sira):
    gazete = f"{gun:%d.%m.%Y}"
    ayni = [r[0] for r in db.execute(
        "SELECT kurum FROM ilanlar WHERE resmi_gazete_tarihi=? AND id > 0", (gazete,))]
    if kurum_anahtari(kurum) in {kurum_anahtari(k) for k in ayni}:
        return "mukerrer", None, 0
    icerik, uzunluk, goruntu = pdf_oku(indir(url) or b"")
    metin = html_to_text(icerik)
    f = fold(metin)
    kadro = parse_ilan(icerik, "")
    if goruntu and not kadro and uzunluk < 1500:
        return "goruntu", -int(f"{gun:%Y%m%d}{sira:03}"), 0
    if not kadro and not (_AKADEMIK.search(f) and _KADRO.search(f)):
        return "ilgisiz", None, 0
    if kadro and not any(k["unvan_grup"] for k in kadro) and not _AKADEMIK.search(f):
        return "ilgisiz", None, 0
    ilan_id = -int(f"{gun:%Y%m%d}{sira:03}")  # eksi: ilan.gov.tr numaralariyla cakismaz
    if kadro and bozuk_mu(icerik, kadro):
        return "supheli", ilan_id, 0
    ilan_ekle(db, ilan_id, gun, kurum, url, icerik)
    return ("eklendi" if kadro else "tablosuz"), ilan_id, len(kadro)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="ilanlar.db")
    ap.add_argument("--bas", type=date.fromisoformat, help="ilk gun (YYYY-AA-GG)")
    ap.add_argument("--son", type=date.fromisoformat, default=date.today() - timedelta(days=1), help="son gun")
    ap.add_argument("--delay", type=float, default=1.5, help="istekler arasi bekleme (sn)")
    ap.add_argument("--okunanlar", action="store_true", help="yapay zekayla okunan PDF'leri ekle (arsivi gezmez)")
    a = ap.parse_args()
    if not a.bas and not a.okunanlar:
        ap.error("--bas ya da --okunanlar gerekli")
    db = baglan(a.db)
    bitti = {r[0] for r in db.execute("SELECT url FROM arsiv_dosyalari WHERE durum != 'hata'")}
    gunler = {r[0] for r in db.execute("SELECT url FROM arsiv_dosyalari WHERE durum = 'gun'")}
    sayac, gun = okunanlari_ekle(db), a.son
    while a.bas and gun >= a.bas:
        sayfa = f"{KOK}/{gun:%Y/%m/%Y%m%d}-4.htm"
        if sayfa not in gunler:
            hatasiz = True
            try:
                govde = indir(sayfa)
                time.sleep(a.delay)
            except OSError as e:
                print(f"{gun}: sayfa alinamadi: {e}", file=sys.stderr)
                sayac["hata"] += 1
                gun -= timedelta(days=1)
                continue
            for sira, (kurum, url) in enumerate(universite_dosyalari(govde, sayfa) if govde else [], 1):
                if url in bitti:
                    continue
                try:
                    durum, ilan_id, n = pdf_isle(db, gun, kurum, url, sira)
                except Exception as e:  # noqa: BLE001 - bozuk PDF digerlerini durdurmasin
                    db.rollback()
                    durum, ilan_id, n, hatasiz = "hata", None, 0, False
                    print(f"  {url}: {e}", file=sys.stderr)
                db.execute("INSERT OR REPLACE INTO arsiv_dosyalari VALUES (?,?,?,?,?,?,?,NULL)",
                           (url, gun.isoformat(), kurum, durum, ilan_id, n, now()))
                db.commit()
                sayac[durum] += 1
                sayac["kadro"] += n
                print(f"{gun} {durum:9} {n:4} kadro  {kurum}", flush=True)
                if durum != "mukerrer":
                    time.sleep(a.delay)
            if hatasiz and gun < date.today():
                db.execute("INSERT OR REPLACE INTO arsiv_dosyalari VALUES (?,?,NULL,'gun',NULL,0,?,NULL)",
                           (sayfa, gun.isoformat(), now()))
                db.commit()
        gun -= timedelta(days=1)
    kilit = kilitle(a.db)  # ayristirma gunluk cekmeyle cakismasin
    while kilit is None:
        time.sleep(30)
        kilit = kilitle(a.db)
    cikan = esitle(db)
    print("Sonradan mukerrer cikan:", cikan)
    print("Toplam:", dict(sayac), "| ayristirilan kadro satiri:", parse_all(db))
    db.close()
    return 1 if sayac["hata"] else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
