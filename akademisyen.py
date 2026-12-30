#!/usr/bin/env python
"""Siradaki analizler icin aday akademisyenleri YÖK Akademik'in herkese acik sayfalarindan toplar.

Sayfalar siradan bir ziyaretci gibi tarayicida acilir; ekrandaki metin ve sayfanin kendi yukledigi liste
okunur, sitenin servisine dogrudan istek gonderilmez. Sitenin gizli isaretledigi kisiler alinmaz. Yalnizca siraya alinan kadrolarin birimleri gezilir. E-posta gibi iletisim
bilgileri saklanmaz.

    python akademisyen.py --db ilanlar.db --en-cok 20
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone

from analiz import ADAY_UNVANLARI, ayar, kalan_hak, otomatik_sirala
from parse_kadro import clean, fold
from veritabani import baglan, now

KOK = "https://akademik.yok.gov.tr"
ARAMA = KOK + "/search-results?category=academics"
PROFIL = KOK + "/academician-details?authorGuidId="
BOLUMLER = ("Öğrenim Bilgileri", "Yönetilen Tezler", "Yayınlar", "Projeler")
TAZE_GUN = 60
_GENEL = {"bolumu", "bolum", "anabilim", "dali", "ana", "bilim", "anasanat", "sanat", "programi", "program", "pr", "abd",
          "asd", "fakultesi", "fakulte", "yuksekokulu", "meslek", "enstitusu", "ve", "ile", "veya", "a", "b", "d"}


class Bulunamadi(Exception):
    """Aranan universite ya da birim sitede yok; yeniden denemek ise yaramaz."""


def kelimeler(s):
    return set(re.findall(r"[a-z0-9]+", fold(re.sub(r"\(.*?\)", " ", s or "")))) - _GENEL


def benzerlik(a, b):
    a, b = kelimeler(a), kelimeler(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def en_yakin(aranan, secenekler, esik=0.6):
    """Ada en cok benzeyen secenek; tur sozcugu (fakulte / meslek yuksekokulu) de tutmali."""
    def puan(s):
        tur = lambda x: tuple(t in fold(x) for t in ("meslek", "enstitu", "merkezi"))
        return benzerlik(aranan, s) - (0.3 if tur(aranan) != tur(s) else 0)
    secenekler = [s for s in secenekler if kelimeler(s)]
    s = max(secenekler, key=puan, default=None)
    return s if s and puan(s) >= esik else None


def kadro_yeri(k):
    """Ilandaki birim/bolum/abd alanlarindan (fakulte, bolum metni) cikarir; tek hucrede yazilmis olabilir."""
    hepsi = " / ".join(x for x in (k["birim"], k["bolum"], k["anabilim_dali"]) if x)
    m = re.search(r"([^/()]*?(?:fakültesi|yüksekokulu|enstitüsü|konservatuvarı))\b", hepsi, re.I) \
        or re.search(r"([^/()]*?(?:FAKÜLTESİ|YÜKSEKOKULU|ENSTİTÜSÜ|KONSERVATUVARI))", hepsi)
    fakulte = clean(m.group(1)) if m else clean(k["birim"])
    kalan = clean(hepsi.replace(fakulte, " ")).strip(" /")
    return fakulte, kalan


class Yok:
    def __init__(self, page, delay):
        self.p, self.delay = page, delay
        self.liste, self.gizli = {}, set()
        page.on("response", self.yanit)

    def yanit(self, r):
        """Arama sayfasinin kendi yukledigi kisi listesini biriktirir."""
        try:
            if "/akademisyen/list" in r.url:
                for k in r.json()["data"]["data"]:
                    alan = [k.get(a) for a in ("temelAlanAd", "bilimAlanAd", "anahtarkelime1Ad", "anahtarkelime2Ad", "anahtarkelime3Ad")]
                    self.liste[k["authorGuidId"]] = {
                        "guid": k["authorGuidId"], "ad": clean(k["personelAdiSoyadi"]), "unvan": clean(k["kadroUnvanAdi"]),
                        "yer": (k["kadroYeri"] or "").strip("/"), "alan": [clean(a) for a in alan if a]}
            elif "/kimlik-gorunurluk" in r.url:
                self.gizli |= {k["authorGuidId"] for k in r.json()["data"] if k.get("gorunur") is False}
        except Exception as e:  # noqa: BLE001 - eksik liste asagida sayiyla denetlenir
            print(f"  ! liste yaniti okunamadi: {e}", file=sys.stderr)

    def bekle(self, sn=None):
        self.p.wait_for_timeout(int((sn or self.delay) * 1000))
        try:
            self.p.wait_for_load_state("networkidle", timeout=15000)
        except Exception:  # noqa: BLE001 - surekli istek varsa yine de devam
            pass

    def ac(self, url):
        r = self.p.goto(url, wait_until="domcontentloaded")
        if r and r.status in (403, 429, 503):
            raise RuntimeError(f"site istegi reddetti (HTTP {r.status}); daha sonra denenecek")
        self.bekle()

    def sec(self, sira, aranan, esik):
        """Filtre kutusundan (0 universite, 1 fakulte, 2 bolum) aranan ada en yakin secenegi secer; yoksa None."""
        kutu = self.p.locator(".filter-cell-select .p-dropdown >> visible=true").nth(sira)
        kutu.click()
        self.p.wait_for_timeout(400)
        secenekler = self.p.locator(".p-dropdown-panel li.p-dropdown-item")
        for _ in range(20):  # secenekler ust secimden sonra gelir
            if secenekler.count():
                break
            self.p.wait_for_timeout(500)
        adlar = [clean(x) for x in secenekler.all_inner_texts()]
        s = en_yakin(aranan, adlar, esik)
        if s is None:
            self.p.keyboard.press("Escape")
            self.p.wait_for_timeout(400)
            return None
        secenekler.nth(adlar.index(s)).dispatch_event("click")  # panel sabit basligin altinda kalabiliyor
        self.bekle()
        return s

    def kartlar(self, en_cok_sayfa=40):
        """Arama sonucunun butun sayfalari; sayi sitenin yazdigi toplamla tutmazsa hata verir."""
        for _ in range(en_cok_sayfa):
            ileri = self.p.locator("button.p-paginator-next:not(.p-disabled) >> visible=true")
            if not ileri.count():
                break
            ileri.first.click()
            self.bekle()
        m = re.search(r"\d+ - (\d+) / (\d+)", " ".join(self.p.locator(".p-paginator >> visible=true").all_inner_texts()))
        if m and m.group(1) == m.group(2) and len(self.liste) < int(m.group(2)):
            raise RuntimeError(f"kisi listesi eksik ({len(self.liste)}/{m.group(2)})")
        return [k for g, k in self.liste.items() if g not in self.gizli]

    def birim(self, kurum, fakulte, bolum):
        """Birimin akademisyenleri: (secilen yer, kartlar)."""
        self.ac(ARAMA)
        u = self.sec(0, re.sub(r"rektörlüğü|\(.*?\)", " ", kurum, flags=re.I).replace("REKTÖRLÜĞÜ", ""), 0.75)
        if not u:
            raise Bulunamadi(f"üniversite bulunamadı: {kurum}")
        f = self.sec(1, fakulte, 0.6) if fakulte else None
        if not f:
            raise Bulunamadi(f"birim bulunamadı: {fakulte or '(ilanda birim yok)'}")
        b = self.sec(2, bolum, 0.34) if bolum else None
        self.liste.clear()
        self.p.locator('button[aria-label="Ara"] >> visible=true').last.click()
        self.bekle()
        kartlar = self.kartlar()
        # Filtre uygulanmadiysa liste butun universitelerden gelir; yanlis kisileri kaydetme
        if any(benzerlik(u, k["yer"].split("/")[0]) < 0.75 for k in kartlar):
            raise RuntimeError("site filtreyi uygulamadi")
        return " / ".join(x for x in (u, f, b) if x), kartlar

    def profil(self, guid):
        """Profil sekmelerinde gorunen metin; ad, e-posta ve ortak yazar satirlari alinmaz."""
        self.ac(PROFIL + guid)
        out = {}
        for ad in BOLUMLER:
            sekme = self.p.locator(f'text="{ad}" >> visible=true')
            if not sekme.count():
                continue
            sekme.first.click()
            self.bekle()
            metinler = []
            for _ in range(4 if ad == "Yayınlar" else 2):
                metinler.append(self.p.inner_text("body"))
                ileri = self.p.locator("button.p-paginator-next:not(.p-disabled) >> visible=true")
                if not ileri.count():
                    break
                ileri.first.click()
                self.bekle()
            out[ad] = ayikla(ad, metinler)
        return {k: v for k, v in out.items() if v}


def ayikla(sekme, metinler):
    """Sekme metnini kisa kayit satirlarina indirir."""
    kayitlar = []
    for m in metinler:
        satirlar = [clean(s) for s in m.split("\n") if clean(s)]
        if sekme == "Yönetilen Tezler":  # yil | hazirlayan | tez adi | tur | durum | universite
            for s in m.split("\n"):
                h = [clean(x) for x in s.split("\t")]
                if len(h) >= 5 and re.fullmatch(r"\d{4}", h[0]):
                    kayitlar.append(f"{h[0]} {h[2]} ({h[3]})")
        elif sekme == "Öğrenim Bilgileri":
            for i, s in enumerate(satirlar):
                if re.match(r"(Doktora|Yüksek Lisans|Lisans|Tıpta|Sanatta|Yan Dal|Diş|Post|Doçent)", s):
                    kayitlar.append(" · ".join([s] + [x for x in satirlar[i + 1:i + 4] if not x.startswith("©")]))
        else:  # yayin ve projeler: yil satiriyla baslar, "INCELE" ile biter
            parca = []
            for s in satirlar:
                if s == "İNCELE":
                    y = max((i for i, x in enumerate(parca) if re.fullmatch(r"(19|20)\d{2}", x)), default=None)
                    if y is not None and y + 1 < len(parca):
                        alan = next((x.replace("->", " > ") for x in parca[y:] if "->" in x), "")
                        kayitlar.append(f"{parca[y]} {parca[y + 1]}" + (f" [{alan}]" if alan else ""))
                    parca = []
                else:
                    parca.append(s)
    return list(dict.fromkeys(k[:400] for k in kayitlar))[:60]


def kisi_kaydet(db, k):
    db.execute("""INSERT INTO kisiler (guid, ad, unvan, kadro_yeri, alanlar, profil_url, kaynak, guncellendi)
                  VALUES (?,?,?,?,?,?,'YÖK Akademik',?) ON CONFLICT(guid) DO UPDATE SET ad=excluded.ad,
                  unvan=excluded.unvan, kadro_yeri=excluded.kadro_yeri, alanlar=excluded.alanlar,
                  guncellendi=excluded.guncellendi""",
               (k["guid"], k["ad"], k["unvan"], k["yer"], "; ".join(k["alan"]), PROFIL + k["guid"], now()))
    return db.execute("SELECT id FROM kisiler WHERE guid=?", (k["guid"],)).fetchone()[0]


def aday_sec(kartlar, kadro, bolum, en_cok):
    """Kadroya basvurabilecek unvandakiler; ilandaki anabilim dali ve alana yakin olanlar once."""
    uygun = [k for k in kartlar if fold(k["unvan"]) in ADAY_UNVANLARI.get(kadro["unvan_grup"].split(",")[0], ())]
    hedef = kelimeler(bolum)
    sart = kelimeler(" ".join((kadro["sartlar"], kadro["aciklama"], kadro["uzmanlik"])))
    def puan(k):
        yer, alan = kelimeler(k["yer"]), kelimeler(" ".join(k["alan"]))
        return 3 * len(hedef & yer) / (len(hedef) or 1) + len(sart & alan) / (len(alan) or 1)
    # Ilandaki anabilim dalinda kimse varsa yalniz oradakiler; yoksa butun birim
    ayni_dal = [k for k in uygun if (d := kelimeler(k["yer"].split("/")[-1])) and d <= hedef]
    uygun = ayni_dal or uygun
    return sorted(uygun, key=puan, reverse=True)[:en_cok], len(uygun)


def analiz_topla(db, yok, a_id, kadro, en_cok):
    fakulte, bolum = kadro_yeri(kadro)
    anahtar = "|".join(map(fold, (kadro["kurum"], fakulte, bolum)))
    sinir = (datetime.now(timezone.utc) - timedelta(days=TAZE_GUN)).isoformat()
    kayit = db.execute("SELECT yer, kartlar_json FROM birim_onbellek WHERE anahtar=? AND cekildi>?", (anahtar, sinir)).fetchone()
    if kayit:
        yer, kartlar = kayit[0], json.loads(kayit[1])
    else:
        yer, kartlar = yok.birim(kadro["kurum"], fakulte, bolum)
        db.execute("INSERT OR REPLACE INTO birim_onbellek VALUES (?,?,?,?)",
                   (anahtar, yer, json.dumps(kartlar, ensure_ascii=False), now()))
        db.commit()
    adaylar, uygun = aday_sec(kartlar, kadro, bolum, en_cok)
    db.execute("DELETE FROM adaylar WHERE analiz_id=? AND elle_karar IS NULL AND kaynak='otomatik'", (a_id,))
    for k in adaylar:
        kid = kisi_kaydet(db, k)
        taze = db.execute("SELECT 1 FROM kisiler WHERE id=? AND profil_cekildi>?", (kid, sinir)).fetchone()
        if not taze:
            profil = yok.profil(k["guid"])
            db.execute("UPDATE kisiler SET profil_json=?, profil_cekildi=? WHERE id=?",
                       (json.dumps(profil, ensure_ascii=False), now(), kid))
        db.execute("INSERT OR IGNORE INTO adaylar (analiz_id, kisi_id) VALUES (?,?)", (a_id, kid))
        db.commit()
    db.execute("UPDATE analizler SET durum='toplandi', toplandi=?, birim_yeri=?, birim_kisi=?, uygun_kisi=?, hata=NULL WHERE id=?",
               (now(), yer, len(kartlar), uygun, a_id))
    db.commit()
    return yer, len(kartlar), uygun, len(adaylar)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="ilanlar.db")
    ap.add_argument("--en-cok", type=int, help="bu calismada en cok kac kadro (varsayilan: ayarlardaki gunluk sinir)")
    ap.add_argument("--delay", type=float, default=1.5, help="sayfa islemleri arasi bekleme (sn)")
    a = ap.parse_args()
    db = baglan(a.db)
    otomatik_sirala(db)
    bekleyen = db.execute("SELECT COUNT(*) FROM analizler WHERE durum='toplandi'").fetchone()[0]
    sirada = db.execute("SELECT id, kadro_json FROM analizler WHERE durum='sirada' ORDER BY id LIMIT ?",
                        (a.en_cok or max(0, kalan_hak(db) - bekleyen),)).fetchall()
    if not sirada:
        print("Sirada analiz yok ya da gunluk sinir doldu.")
        return 0
    from playwright.sync_api import sync_playwright
    ard_arda = 0
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_context(locale="tr-TR", viewport={"width": 1400, "height": 1200}).new_page()
        page.set_default_timeout(30_000)
        page.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "font", "media") else r.continue_())
        yok = Yok(page, a.delay)
        for a_id, kj in sirada:
            kadro = json.loads(kj)
            if kadro["unvan_grup"].split(",")[0] not in ADAY_UNVANLARI:
                # Ogretim ve arastirma gorevlisi kadrolarina disaridan basvurulur; yalniz ilan metni degerlendirilir
                db.execute("UPDATE analizler SET durum='toplandi', toplandi=?, birim_yeri='' WHERE id=?", (now(), a_id))
                db.commit()
                continue
            try:
                print(f"[{a_id}] {kadro['kurum']}: ", *analiz_topla(db, yok, a_id, kadro, ayar(db, "aday_siniri")), flush=True)
                ard_arda = 0
            except Bulunamadi as e:
                db.execute("UPDATE analizler SET durum='toplandi', toplandi=?, birim_yeri=NULL, hata=? WHERE id=?", (now(), str(e), a_id))
                db.commit()
                print(f"[{a_id}] {e}", flush=True)
            except Exception as e:  # noqa: BLE001
                db.rollback()
                ard_arda += 1
                db.execute("UPDATE analizler SET hata=?, deneme=deneme+1, durum=CASE WHEN deneme>=2 THEN 'hata' ELSE 'sirada' END WHERE id=?",
                           (str(e).splitlines()[0][:300], a_id))
                db.commit()
                print(f"[{a_id}] HATA: {str(e).splitlines()[0]}", file=sys.stderr, flush=True)
                if ard_arda >= 3:
                    print("Ust uste 3 hata; site erisilemiyor olabilir, duruluyor.", file=sys.stderr)
                    return 1
            time.sleep(a.delay)
        b.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
