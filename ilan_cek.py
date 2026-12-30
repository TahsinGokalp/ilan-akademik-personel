#!/usr/bin/env python
"""ilan.gov.tr - Akademik Personel Alimlari (kategori 73) ilanlarini ve detaylarini
Playwright (gercek tarayici) ile cekip SQLite'a yazar.

Kurulum:
    pip install playwright beautifulsoup4
    python -m playwright install chromium

Kullanim:
    python ilan_cek.py                    # yeni ilanlari ekler, yayindakilerin metnini 3 gunde bir kontrol eder
    python ilan_cek.py --refresh          # yayindaki butun ilanlarin metnini simdi kontrol eder
    python ilan_cek.py --headed           # tarayiciyi gorunur ac
    python ilan_cek.py --db baska.db --delay 1.0

Metni degisen ilanin eski hali silinmez (ilan_surumleri). Cekme eksik kalirsa cikis kodu 1 olur.
"""
import argparse
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

from veritabani import aylik_kopya, baglan, now

BASE = "https://www.ilan.gov.tr"
LIST_URL = BASE + "/ilan/kategori/73/akademik-personel-alimlari?currentPage={page}"
TIMEOUT = 45_000

def html_to_text(html):
    """HTML'i duz metne cevirir; tablolari satir satir, hucreleri ' | ' ile ayirarak korur."""
    if not html:
        return ""
    try:
        from bs4 import BeautifulSoup
    except ImportError:  # bs4 yoksa basit temizlik
        text = re.sub(r"<br\s*/?>|</(p|div|tr|li)>", "\n", html, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        text = text.replace("&nbsp;", " ").replace("&amp;", "&")
        return re.sub(r"\n\s*\n+", "\n\n", text.replace("\xa0", " ")).strip()
    soup = BeautifulSoup(html, "html.parser")
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [re.sub(r"\s+", " ", c.get_text(" ").replace("\xa0", " ")).strip()
                     for c in tr.find_all(["td", "th"])]
            if any(cells):
                rows.append(" | ".join(cells))
        table.replace_with("\n" + "\n".join(rows) + "\n")
    text = soup.get_text("\n").replace("\xa0", " ")
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def liste_sayfasi(page, n, deneme=3):
    for i in range(1, deneme + 1):
        try:
            with page.expect_response(
                lambda r: "Ad/AdsByFilter" in r.url and r.request.method == "POST",
                timeout=TIMEOUT,
            ) as info:
                page.goto(LIST_URL.format(page=n), wait_until="domcontentloaded")
            return info.value.json()["result"]
        except Exception as e:  # noqa: BLE001 - zaman asimi, bozuk yanit, ag hatasi
            print(f"  ! sayfa {n}, deneme {i}/{deneme}: {str(e).splitlines()[0]}", file=sys.stderr)
            if i < deneme:
                time.sleep(5 * i)
    return None


def fetch_listing(page):
    """Liste sayfalarini gezer; (ilanlar, tam_mi) dondurur.

    Liste ancak sitenin bildirdigi toplam sayiya ulasildiysa tam sayilir."""
    ads, total = {}, None
    for tur in (1, 2):  # gezerken yeni ilan eklenirse sayfalar kayar; eksik kalirsa bir kez daha gezilir
        n = 1  # site 0 ve 1 icin ayni (ilk) sayfayi doner
        while n <= 500:
            res = liste_sayfasi(page, n)
            if res is None:
                return list(ads.values()), False
            batch = res.get("ads") or []
            total = res.get("numFound") or total
            for a in batch:
                ads[a["id"]] = a
            print(f"  sayfa {n}: {len(batch)} ilan (toplam {len(ads)}/{total or '?'})")
            if not batch or (total and len(ads) >= total):
                break
            n += 1
            time.sleep(0.5)
        if total and len(ads) >= total:
            return list(ads.values()), True
        print(f"  ! liste eksik: {len(ads)}/{total or '?'} ilan", file=sys.stderr)
    return list(ads.values()), False


def fetch_detail(page, ad):
    url = BASE + ad["urlStr"]
    with page.expect_response(
        lambda r: "AdDetail/GetAdDetail" in r.url, timeout=TIMEOUT
    ) as info:
        page.goto(url, wait_until="domcontentloaded")
    return info.value.json()["result"]


def kv(items, key_part):
    for it in items or []:
        if key_part.lower() in (it.get("key") or "").lower():
            return it.get("value")
    return None


def upsert_list(db, ad):
    t = now()
    db.execute(
        """INSERT INTO ilanlar (id, ilan_no, baslik, kurum, kaynak, il, ilce, yayin_tarihi,
               resmi_gazete_tarihi, alt_kategori, arsivlendi, url, liste_json,
               ilk_gorulme, son_gorulme)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
               baslik=excluded.baslik, kurum=excluded.kurum, il=excluded.il,
               ilce=excluded.ilce, yayin_tarihi=excluded.yayin_tarihi,
               resmi_gazete_tarihi=excluded.resmi_gazete_tarihi,
               alt_kategori=excluded.alt_kategori, arsivlendi=excluded.arsivlendi,
               url=excluded.url, liste_json=excluded.liste_json,
               son_gorulme=excluded.son_gorulme""",
        (
            int(ad["id"]), ad.get("adNo"), ad.get("title"), ad.get("advertiserName"),
            ad.get("adSourceName"), ad.get("addressCityName"), ad.get("addressCountyName"),
            ad.get("publishStartDate"), kv(ad.get("adTypeFilters"), "Gazete"),
            kv(ad.get("values"), "Kategori"), int(bool(ad.get("isArchived"))),
            BASE + ad["urlStr"], json.dumps(ad, ensure_ascii=False), t, t,
        ),
    )


def save_detail(db, ad_id, d):
    """Detayi kaydeder; metin onceki halinden farkliysa yeni surum ekler. (ilk_mi, degisti_mi) dondurur."""
    if int(d["id"]) != int(ad_id):
        raise ValueError(f"beklenen ilan {ad_id}, gelen {d['id']}")
    cats = " > ".join(c["name"] for c in d.get("categories") or [])
    html = d.get("content") or ""
    if not html.strip():
        raise ValueError("ilan metni bos geldi")
    metin, ham, t = html_to_text(html), json.dumps(d, ensure_ascii=False), now()
    son = db.execute("SELECT baslik, icerik_html FROM ilan_surumleri WHERE ilan_id=? ORDER BY id DESC LIMIT 1",
                     (int(ad_id),)).fetchone()
    # Yalniz bicimlendirme farki yeni surum sayilmaz
    sade = lambda baslik, m: re.sub(r"\s+", " ", f"{baslik} {m}").strip()
    degisti = son is not None and sade(son[0], html_to_text(son[1])) != sade(d.get("title"), metin)
    if son is None or degisti:
        db.execute("""INSERT INTO ilan_surumleri (ilan_id, cekildi, baslik, icerik_html, icerik_metin, detay_json)
                      VALUES (?,?,?,?,?,?)""", (int(ad_id), t, d.get("title"), html, metin, ham))
    db.execute(
        """UPDATE ilanlar SET ilan_no=?, baslik=?, kurum=?, kurum_kodu=?, kaynak=?, il=?, ilce=?,
               kategori=?, goruntulenme=?, arsivlendi=?, icerik_html=?, icerik_metin=?,
               detay_json=?, detay_cekildi=?, son_kontrol=? WHERE id=?""",
        (
            d.get("adNo"), d.get("title"), d.get("advertiserName"), d.get("advertiserCode"),
            d.get("adSourceName"), d.get("addressCityName"), d.get("addressCountyName"),
            cats, d.get("hitCount"), int(bool(d.get("isArchived"))), html, metin, ham, t, t, int(ad_id),
        ),
    )
    return son is None, degisti


def kalkanlari_isaretle(db, gorulen):
    """Tam listede olmayan ilanlari siteden kalkti diye isaretler, geri donenlerin isaretini kaldirir."""
    gorulen = {int(i) for i in gorulen}
    yayinda = {r[0] for r in db.execute("SELECT id FROM ilanlar WHERE siteden_kalkma IS NULL")}
    kalkan = yayinda - gorulen
    t = now()
    db.executemany("UPDATE ilanlar SET siteden_kalkma=? WHERE id=?", [(t, i) for i in kalkan])
    db.executemany("UPDATE ilanlar SET siteden_kalkma=NULL WHERE id=?", [(i,) for i in gorulen])
    return len(kalkan)


def cekilecekler(db, ads, refresh, kontrol_gun):
    """Detayi olmayanlar ve son kontrolu kontrol_gun gunden eski olanlar."""
    if refresh:
        return ads
    son = dict(db.execute("SELECT id, COALESCE(son_kontrol, detay_cekildi) FROM ilanlar "
                          "WHERE detay_cekildi IS NOT NULL"))
    # 2 saatlik pay: her gun ayni saatte calisan cekme gun atlamasin
    sinir = (datetime.now(timezone.utc) - timedelta(days=kontrol_gun, hours=-2)).isoformat(timespec="seconds")
    return [a for a in ads if int(a["id"]) not in son or (kontrol_gun and son[int(a["id"])] <= sinir)]


def cek(db, args, kayit):
    """Butun cekme isini yapar, sayilari `kayit` sozlugune yazar; sorunlarin listesini dondurur."""
    from playwright.sync_api import sync_playwright

    sorunlar = []
    onceki = db.execute("SELECT liste_sayisi FROM calismalar WHERE liste_sayisi > 0 ORDER BY id DESC LIMIT 1").fetchone()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_context(locale="tr-TR", viewport={"width": 1280, "height": 900}).new_page()
        page.set_default_timeout(TIMEOUT)

        print("Liste cekiliyor...")
        ads, tam = fetch_listing(page)
        kayit["liste_sayisi"] = len(ads)
        var = {r[0] for r in db.execute("SELECT id FROM ilanlar")}
        kayit["yeni"] = sum(int(a["id"]) not in var for a in ads)
        for ad in ads:
            upsert_list(db, ad)
        if not tam:
            sorunlar.append(f"liste eksik cekildi ({len(ads)} ilan)")
        elif onceki and len(ads) < onceki[0] / 2:
            sorunlar.append(f"ilan sayisi aniden dustu ({onceki[0]} -> {len(ads)})")
        else:
            kayit["kalkan"] = kalkanlari_isaretle(db, [a["id"] for a in ads])
        db.commit()
        print(f"{len(ads)} ilan listeden alindi ({kayit['yeni']} yeni, {kayit['kalkan']} siteden kalkmis).")

        todo = cekilecekler(db, ads, args.refresh, args.kontrol_gun)
        print(f"{len(todo)} ilanin detayi cekilecek.")
        failed = []
        for i, ad in enumerate(todo, 1):
            try:
                _, degisti = save_detail(db, ad["id"], fetch_detail(page, ad))
                db.commit()
                kayit["degisen"] += degisti
                print(f"  [{i}/{len(todo)}] {ad['id']} {ad['title'][:70]}{'  (METIN DEGISMIS)' if degisti else ''}")
            except Exception as e:  # noqa: BLE001
                db.rollback()
                failed.append(ad["id"])
                print(f"  [{i}/{len(todo)}] {ad['id']} HATA: {e}", file=sys.stderr)
            time.sleep(args.delay)
        browser.close()
    kayit["hatali"] = len(failed)
    if failed:
        print("Basarisiz id'ler (sonraki calistirmada denenir):", ", ".join(failed))
    if len(failed) > max(3, len(todo) // 10):
        sorunlar.append(f"{len(failed)}/{len(todo)} ilanin detayi cekilemedi")
    return sorunlar


def kilitle(db_path):
    """Ayni veritabaninda ikinci bir cekmeyi engeller; kilit alinamazsa None. (Windows'ta kilit yok.)"""
    f = open(str(db_path) + ".kilit", "w")
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        pass
    except OSError:
        f.close()
        return None
    return f


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="ilanlar.db")
    ap.add_argument("--refresh", action="store_true", help="sitedeki butun ilanlarin metnini simdi kontrol et")
    ap.add_argument("--kontrol-gun", type=int, default=os.environ.get("ILAN_KONTROL_GUN") or 3,
                    help="yayindaki ilanin metni kac gunde bir yeniden kontrol edilsin (0: kapali, varsayilan 3)")
    ap.add_argument("--kopya-dizini", default=os.environ.get("ILAN_KOPYA") or None,
                    help="basarili cekmeden sonra ayda bir tarihli kopya bu klasore yazilir")
    ap.add_argument("--headed", action="store_true", help="tarayiciyi gorunur ac")
    ap.add_argument("--delay", type=float, default=0.7, help="detay istekleri arasi bekleme (sn)")
    args = ap.parse_args()

    kilit = kilitle(args.db)
    if kilit is None:
        print("Baska bir cekme zaten calisiyor.", file=sys.stderr)
        return 3
    db = baglan(args.db)
    db.execute("UPDATE calismalar SET durum='yarim' WHERE durum='calisiyor'")
    no = db.execute("INSERT INTO calismalar (baslangic, durum) VALUES (?, 'calisiyor')", (now(),)).lastrowid
    db.commit()
    kayit = {"liste_sayisi": 0, "yeni": 0, "degisen": 0, "kalkan": 0, "hatali": 0}
    try:
        sorunlar = cek(db, args, kayit)
    except Exception as e:  # noqa: BLE001 - calisma kaydina yazilsin
        db.rollback()
        sorunlar = [f"beklenmeyen hata: {str(e).splitlines()[0] if str(e) else type(e).__name__}"]
        traceback.print_exc()
    try:
        import parse_kadro
        print(f"Kadro tablolari ayristiriliyor... {parse_kadro.parse_all(db)} kadro satiri.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        sorunlar.append(f"ayristirma hatasi: {e}")
        traceback.print_exc()
    db.execute("""UPDATE calismalar SET bitis=:bitis, durum=:durum, mesaj=:mesaj, liste_sayisi=:liste_sayisi,
                  yeni=:yeni, degisen=:degisen, kalkan=:kalkan, hatali=:hatali WHERE id=:no""",
               {**kayit, "bitis": now(), "durum": "hata" if sorunlar else "tamam",
                "mesaj": "; ".join(sorunlar), "no": no})
    db.commit()
    if args.kopya_dizini and not sorunlar:
        try:
            yol = aylik_kopya(db, args.kopya_dizini)
            if yol:
                print(f"Aylik kopya: {yol}")
        except OSError as e:
            sorunlar.append(f"aylik kopya yazilamadi: {e}")
    n = db.execute("SELECT COUNT(*), COUNT(detay_cekildi) FROM ilanlar").fetchone()
    db.close()
    print(f"Bitti. Veritabaninda {n[0]} ilan, {n[1]} tanesinin detayi var. Yeni: {kayit['yeni']}, "
          f"metni degisen: {kayit['degisen']}, siteden kalkan: {kayit['kalkan']}, basarisiz: {kayit['hatali']}")
    if sorunlar:
        print("SORUN: " + "; ".join(sorunlar), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
