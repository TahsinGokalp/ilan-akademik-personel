"""Ilan-kisi iliskisi analizinin kurallari: siraya alma, ayarlar, sonuclar, dis aktarma. (Yalniz standart kutuphane.)"""
import hashlib
import json
import random
import secrets

from veritabani import now

VARSAYILAN = {
    "otomatik": False,          # yeni cekilen ilanlarin secilen kadrolari kendiliginden siraya alinsin mi
    "unvanlar": ["Profesör", "Doçent", "Dr. Öğr. Üyesi"],
    "kurumlar": [],             # bos: hepsi
    "gunluk_sinir": 20,         # bir gunde en cok kac kadro degerlendirilsin
    "aday_siniri": 12,          # kadro basina profili okunacak en cok kisi
    "arsiv_sinir": 20,          # bir gunde yapay zekaya okutulacak en cok taranmis arsiv PDF'i
}
# Kadroya genelde bir alt unvandan basvurulur
ADAY_UNVANLARI = {
    "Profesör": ("docent",),
    "Doçent": ("doktor ogretim uyesi", "dr. ogr. uyesi", "arastirma gorevlisi", "ogretim gorevlisi"),
    "Dr. Öğr. Üyesi": ("arastirma gorevlisi", "ogretim gorevlisi"),
}
SONUCLAR = ("sahipli", "sahipsiz", "belirsiz")
KADRO_ALANLARI = ("anahtar", "ilan_id", "pozisyon_no", "birim", "bolum", "anabilim_dali", "uzmanlik", "unvan", "unvan_grup",
                  "kadro_sayisi", "derece", "sartlar", "aciklama")


def ayarlar(db):
    out = dict(VARSAYILAN)
    out.update({k: json.loads(v) for k, v in db.execute("SELECT anahtar, deger FROM ayarlar") if k in VARSAYILAN})
    return out


def ayar(db, ad):
    return ayarlar(db)[ad]


def ayar_yaz(db, yeni):
    for k, v in yeni.items():
        if k not in VARSAYILAN:
            continue
        tip = type(VARSAYILAN[k])
        if type(v) is not tip or (tip is int and not 1 <= v <= 500) or (tip is list and not all(isinstance(x, str) for x in v)):
            raise ValueError(f"geçersiz ayar: {k}")
        db.execute("INSERT OR REPLACE INTO ayarlar VALUES (?,?)", (k, json.dumps(v, ensure_ascii=False)))
    db.commit()


def _secim(secim):
    where, args = ["k.durum = ''", "k.unvan_grup != ''"], []
    if secim.get("anahtarlar"):
        return ["k.anahtar IN (%s)" % ",".join("?" * len(secim["anahtarlar"]))], list(secim["anahtarlar"])
    if secim.get("ilan_id"):
        where.append("k.ilan_id = ?")
        args.append(int(secim["ilan_id"]))
    if secim.get("unvanlar"):
        where.append("(" + " OR ".join("k.unvan_grup = ?" for _ in secim["unvanlar"]) + ")")
        args += secim["unvanlar"]
    if secim.get("kurumlar"):
        where.append("i.kurum IN (%s)" % ",".join("?" * len(secim["kurumlar"])))
        args += secim["kurumlar"]
    for alan, op in (("bas", ">="), ("son", "<=")):
        if secim.get(alan):
            where.append(f"substr(i.yayin_tarihi, 1, 10) {op} ?")
            args.append(secim[alan])
    if secim.get("ilk_gorulme"):
        where.append("i.ilk_gorulme >= ? AND i.id > 0")  # arsivden eklenen eski ilanlar yeni sayilmaz
        args.append(secim["ilk_gorulme"])
    return where, args


def secilenler(db, secim):
    """Secime uyan, daha once siraya alinmamis kadrolar."""
    where, args = _secim(secim)
    imlec = db.execute(
        f"SELECT {', '.join('k.' + a for a in KADRO_ALANLARI)}, i.kurum, i.il, i.baslik, i.yayin_tarihi, i.url "
        "FROM kadrolar k JOIN ilanlar i ON i.id = k.ilan_id WHERE " + " AND ".join(where) +
        " AND NOT EXISTS (SELECT 1 FROM analizler a WHERE a.kadro_anahtar = k.anahtar) ORDER BY k.id", args)
    adlar = [c[0] for c in imlec.description]
    return [dict(zip(adlar, map(lambda v: "" if v is None else v, r))) for r in imlec]


def siraya_al(db, secim, kaynak="elle", rastgele=0, en_cok=2000):
    """Kadrolari siraya ekler; rastgele > 0 ise uyanlar arasindan o kadarini rastgele secer."""
    uyan = secilenler(db, secim)
    tohum = None
    if rastgele:
        tohum = secrets.randbits(32)
        uyan_sayisi, uyan = len(uyan), random.Random(tohum).sample(uyan, min(rastgele, len(uyan)))
        kaynak = "orneklem"
        db.execute("INSERT INTO orneklemler (zaman, secim_json, evren, secilen, tohum) VALUES (?,?,?,?,?)",
                   (now(), json.dumps(secim, ensure_ascii=False), uyan_sayisi, len(uyan), tohum))
    for k in uyan[:en_cok]:
        db.execute("INSERT OR IGNORE INTO analizler (ilan_id, kadro_anahtar, kadro_json, eklendi, kaynak) VALUES (?,?,?,?,?)",
                   (k["ilan_id"], k["anahtar"], json.dumps(k, ensure_ascii=False), now(), kaynak))
    db.commit()
    return len(uyan[:en_cok])


def otomatik_sirala(db):
    """Ayar aciksa son bir gunde ilk kez gorulen ilanlarin uyan kadrolarini siraya alir."""
    a = ayarlar(db)
    if not a["otomatik"]:
        return 0
    sinir = db.execute("SELECT strftime('%Y-%m-%dT%H:%M:%S', 'now', '-1 day')").fetchone()[0]
    return siraya_al(db, {"unvanlar": a["unvanlar"], "kurumlar": a["kurumlar"], "ilk_gorulme": sinir}, kaynak="kural")


def kalan_hak(db):
    """Bugun daha kac kadro degerlendirilebilir."""
    bugun = db.execute("SELECT COUNT(*) FROM analizler WHERE date(bitti, 'localtime') = date('now', 'localtime')").fetchone()[0]
    return max(0, ayar(db, "gunluk_sinir") - bugun)


def kisi_kodu(db, kisi_id):
    """Disa aktarmada adin yerine gecen, tuzlu ve geri cevrilemez kod."""
    r = db.execute("SELECT deger FROM ayarlar WHERE anahtar='_tuz'").fetchone()
    if not r:
        r = (secrets.token_hex(16),)
        db.execute("INSERT INTO ayarlar VALUES ('_tuz', ?)", r)
        db.commit()
    return "K" + hashlib.sha256(f"{r[0]}:{kisi_id}".encode()).hexdigest()[:10]


# ---------- inceleme ----------
def _sozluk(imlec):
    adlar = [c[0] for c in imlec.description]
    return [dict(zip(adlar, r)) for r in imlec]


def _json(s, bos):
    return json.loads(s) if s else bos


DURUM_KOSULU = {
    "incele": "a.durum = 'tamam' AND a.elle_sonuc IS NULL",
    "bekleyen": "a.durum IN ('sirada', 'toplandi')",
    "biten": "a.elle_sonuc IS NOT NULL",
    "hata": "a.durum = 'hata'",
}


def liste(db, q, boyut=30):
    where, args = ["1=1"], []
    if q.get("durum") in DURUM_KOSULU:
        where.append(DURUM_KOSULU[q["durum"]])
    if q.get("sonuc") in SONUCLAR:
        where.append("a.sonuc = ?")
        args.append(q["sonuc"])
    if q.get("unvan"):
        where.append("json_extract(a.kadro_json, '$.unvan_grup') = ?")
        args.append(q["unvan"])
    for kelime in (q.get("q") or "").split():
        where.append("tr_sade(a.kadro_json) LIKE ?")
        args.append(f"%{sade(kelime)}%")
    w = " AND ".join(where)
    try:
        sayfa = max(1, int(q.get("sayfa", 1)))
    except ValueError:
        sayfa = 1
    toplam = db.execute(f"SELECT COUNT(*) FROM analizler a WHERE {w}", args).fetchone()[0]
    satirlar = _sozluk(db.execute(
        "SELECT a.id, a.ilan_id, a.durum, a.ozellestirme, a.sonuc, a.elle_sonuc, a.hata, a.kadro_json, "
        f"(SELECT MAX(uyum) FROM adaylar WHERE analiz_id=a.id) uyum FROM analizler a WHERE {w} "
        "ORDER BY a.ozellestirme DESC, uyum DESC, a.id LIMIT ? OFFSET ?", args + [boyut, (sayfa - 1) * boyut]))
    for s in satirlar:
        k = json.loads(s.pop("kadro_json"))
        s.update({a: k[a] for a in ("kurum", "birim", "bolum", "anabilim_dali", "unvan_grup")})
    sayilar = {ad: db.execute(f"SELECT COUNT(*) FROM analizler a WHERE {k}").fetchone()[0] for ad, k in DURUM_KOSULU.items()}
    return {"toplam": toplam, "sayfa": sayfa, "sayfa_boyutu": boyut, "analizler": satirlar, "sayilar": sayilar}


def sade(s):
    return (s or "").translate(str.maketrans("İIıŞşÇçĞğÖöÜü", "iiissccggoouu")).lower()


def ayrinti(db, a_id):
    r = _sozluk(db.execute("SELECT * FROM analizler WHERE id=?", (a_id,)))
    if not r:
        return None
    a = r[0]
    a["kadro"], a["kosullar"] = json.loads(a.pop("kadro_json")), _json(a.pop("kosullar_json"), [])
    a["adaylar"] = _sozluk(db.execute(
        "SELECT d.id, d.kaynak, d.uyum, d.kanit_json, d.karsi, d.elle_karar, k.ad, k.unvan, k.kadro_yeri, k.alanlar, "
        "k.profil_url, k.profil_cekildi FROM adaylar d JOIN kisiler k ON k.id = d.kisi_id WHERE d.analiz_id=? "
        "ORDER BY d.uyum IS NULL, d.uyum DESC, d.id", (a_id,)))
    for d in a["adaylar"]:
        d["kanitlar"] = _json(d.pop("kanit_json"), [])
    return a


def karar_yaz(db, a_id, v):
    """Arastirmacinin karari; yapay zekanin sonucu degistirilmez, yanina yazilir."""
    sonuc, duzey = v.get("sonuc"), v.get("ozellestirme")
    if sonuc is not None and sonuc not in SONUCLAR or duzey is not None and duzey not in (0, 1, 2, 3):
        raise ValueError("geçersiz karar")
    kararlar = v.get("adaylar") or {}
    if any(k not in ("iliskili", "iliskisiz", "belirsiz", None) for k in kararlar.values()):
        raise ValueError("geçersiz aday kararı")
    db.execute("UPDATE analizler SET elle_sonuc=?, elle_ozellestirme=?, elle_not=?, elle_tarih=? WHERE id=?",
               (sonuc, duzey, str(v.get("not") or "")[:5000], now() if sonuc else None, a_id))
    for d_id, karar in kararlar.items():
        db.execute("UPDATE adaylar SET elle_karar=? WHERE id=? AND analiz_id=?", (karar, int(d_id), a_id))
    db.commit()


def kisi_ekle(db, a_id, ad, url):
    ad, url = " ".join(str(ad or "").split())[:200], str(url or "").strip()[:500]
    if not ad or url and not url.startswith(("https://", "http://")):
        raise ValueError("ad gerekli; bağlantı http(s):// ile başlamalı")
    k = db.execute("INSERT INTO kisiler (ad, profil_url, kaynak, guncellendi) VALUES (?,?,'elle',?)", (ad, url, now())).lastrowid
    db.execute("INSERT INTO adaylar (analiz_id, kisi_id, kaynak, elle_karar) VALUES (?,?,'elle','iliskili')", (a_id, k))
    db.commit()


def yeniden(db, a_id):
    """Analizi bastan yaptirir; arastirmacinin karari korunur."""
    db.execute("UPDATE analizler SET durum='sirada', deneme=0, hata=NULL, bitti=NULL WHERE id=?", (a_id,))
    db.commit()


def cikar(db, a_id):
    """Henuz degerlendirilmemis kadroyu siradan cikarir."""
    if not db.execute("SELECT 1 FROM analizler WHERE id=? AND durum IN ('sirada','hata') AND elle_sonuc IS NULL", (a_id,)).fetchone():
        raise ValueError("yalnız sıradaki kadro çıkarılabilir")
    db.execute("DELETE FROM adaylar WHERE analiz_id=?", (a_id,))
    db.execute("DELETE FROM analizler WHERE id=?", (a_id,))
    db.commit()


# ---------- sonuclar ----------
def kappa(ciftler):
    """Cohen kappa: iki kodlayicinin rastlantinin otesindeki uyumu."""
    n = len(ciftler)
    if not n:
        return None
    po = sum(a == b for a, b in ciftler) / n
    pe = sum(sum(a == s for a, _ in ciftler) * sum(b == s for _, b in ciftler) for s in SONUCLAR) / n ** 2
    return round((po - pe) / (1 - pe), 3) if pe < 1 else None


def istatistik(db):
    satirlar = [(json.loads(k), kaynak, o, s, eo, es) for k, kaynak, o, s, eo, es in db.execute(
        "SELECT kadro_json, kaynak, ozellestirme, sonuc, elle_ozellestirme, elle_sonuc FROM analizler WHERE durum='tamam'")]
    def tablo(anahtar):
        out = {}
        for k, _, o, s, eo, es in satirlar:
            t = out.setdefault(anahtar(k), {"n": 0, "yz": dict.fromkeys(SONUCLAR, 0), "duzey": [0] * 4, "incelenen": 0,
                                            "elle": dict.fromkeys(SONUCLAR, 0)})
            t["n"] += 1
            t["yz"][s] += 1
            t["duzey"][eo if eo is not None else o] += 1
            if es:
                t["incelenen"] += 1
                t["elle"][es] += 1
        return sorted(({"ad": a, **t} for a, t in out.items()), key=lambda t: -t["n"])
    ciftler = [(s, es) for *_, s, _, es in satirlar if es]
    return {"genel": (tablo(lambda k: "Hepsi") or [None])[0], "unvan": tablo(lambda k: k["unvan_grup"]), "kurum": tablo(lambda k: k["kurum"]),
            "uyusma": {"n": len(ciftler), "ayni": sum(a == b for a, b in ciftler), "kappa": kappa(ciftler)},
            "orneklemler": _sozluk(db.execute("SELECT zaman, secim_json, evren, secilen, tohum FROM orneklemler ORDER BY id DESC LIMIT 20")),
            "arsiv": dict(db.execute("SELECT durum, COUNT(*) FROM arsiv_dosyalari WHERE durum != 'gun' GROUP BY 1"))}


def disa_aktar(db, adsiz=True):
    """Aday basina bir satir. Adsiz surumde ad, profil baglantisi, kurum disi kimlik bilgisi ve alinti yoktur."""
    baslik = ["analiz", "ilan_no", "yayin_tarihi", "kurum", "birim", "bolum", "anabilim_dali", "unvan", "kadro_sayisi", "secim", "yz_duzey",
              "yz_sonuc", "elle_duzey", "elle_sonuc", "model", "istem_surumu", "birimdeki_kisi", "uygun_unvandaki_kisi",
              "kisi_kodu", "kisi_unvan", "uyum", "dogrulanan_kanit", "kanit", "elle_kisi_karari"]
    if not adsiz:
        baslik += ["ad", "profil", "alintilar", "karsi", "yz_gerekce", "elle_not", "ilan_url"]
    out = [baslik]
    for r in db.execute("""SELECT a.*, i.ilan_no, d.id aday_id, d.kisi_id, d.uyum, d.kanit_json, d.karsi, d.elle_karar, k.ad, k.unvan kisi_unvan,
                             k.profil_url FROM analizler a JOIN ilanlar i ON i.id=a.ilan_id LEFT JOIN adaylar d ON d.analiz_id=a.id
                             LEFT JOIN kisiler k ON k.id=d.kisi_id WHERE a.durum='tamam' OR a.elle_sonuc IS NOT NULL
                             ORDER BY a.id, d.uyum DESC""").fetchall():
        k, kanit = json.loads(r["kadro_json"]), _json(r["kanit_json"], [])
        s = [r["id"], r["ilan_no"], k["yayin_tarihi"][:10], k["kurum"], k["birim"], k["bolum"], k["anabilim_dali"], k["unvan_grup"], k["kadro_sayisi"],
             r["kaynak"], r["ozellestirme"], r["sonuc"], r["elle_ozellestirme"], r["elle_sonuc"], r["model"], r["istem_surumu"],
             r["birim_kisi"], r["uygun_kisi"], kisi_kodu(db, r["kisi_id"]) if r["kisi_id"] else None, r["kisi_unvan"], r["uyum"],
             sum(bool(x.get("dogrulandi")) for x in kanit) if r["kisi_id"] else None, len(kanit) if r["kisi_id"] else None, r["elle_karar"]]
        if not adsiz:
            s += [r["ad"], r["profil_url"], " | ".join(x["alinti"] for x in kanit), r["karsi"], r["gerekce"], r["elle_not"], k["url"]]
        out.append(s)
    return out
