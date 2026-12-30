"""Ilan-kisi analizi ve arsiv testleri (ag ve yapay zeka kullanilmaz).

    python -m unittest
"""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import akademisyen
import analiz
import arsiv_cek
import yapay_zeka
from parse_kadro import parse_all
from veritabani import baglan

TABLO = """<table><tr><td>İlan No</td><td>Birim</td><td>Bölüm</td><td>Unvan</td><td>Adet</td><td>Şartlar</td></tr>
<tr><td>1</td><td>Fen Fakültesi</td><td>Fizik</td><td>Doçent</td><td>1</td><td>Kuantum noktaları konusunda çalışmış olmak</td></tr>
<tr><td>2</td><td>Fen Fakültesi</td><td>Kimya</td><td>Profesör</td><td>1</td><td>Kimya alanında doçent olmak</td></tr>
<tr><td>3</td><td>Fen Fakültesi</td><td>Kimya</td><td>Araştırma Görevlisi</td><td>1</td><td>Kimya lisans mezunu olmak</td></tr></table>"""


def yanit(duzey=2, sonuc="sahipli", dar=True, alinti="Kuantum noktalarında ışıma", kod="A1"):
    return {"ozellestirme": duzey, "ozellestirme_gerekcesi": "g", "gerekce": "g", "sonuc": sonuc,
            "kosullar": [{"kosul": "k", "tur": "dar" if dar else "genel"}],
            "adaylar": [{"kod": kod, "uyum": 90, "kanitlar": [{"kosul": "k", "alinti": alinti}], "karsi": ""}]}, "model", 0.1


class Analiz(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.db = baglan(str(Path(d.name) / "t.db")); self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO ilanlar (id, ilan_no, baslik, kurum, icerik_html, yayin_tarihi, ilk_gorulme, url) "
                        "VALUES (1,'N1','İlan','X ÜNİVERSİTESİ REKTÖRLÜĞÜ',?,'2026-12-01T00:00:00Z','2020-01-01','https://ilan')", (TABLO,))
        parse_all(self.db)
        self.db.create_function("tr_sade", 1, analiz.sade)

    def hazirla(self, aday=True, yer="X / Fen"):
        analiz.siraya_al(self.db, {"unvanlar": ["Doçent"]})
        if aday:
            k = akademisyen.kisi_kaydet(self.db, {"guid": "G", "ad": "GİZLİ KİŞİ", "unvan": "DOKTOR ÖĞRETİM ÜYESİ", "yer": "X/Fen/Fizik", "alan": ["Fizik"]})
            self.db.execute("UPDATE kisiler SET profil_json=?", (json.dumps({"Yayınlar": ["2020 Kuantum noktalarında ışıma"]}),))
            self.db.execute("INSERT INTO adaylar (analiz_id, kisi_id) VALUES (1,?)", (k,))
        self.db.execute("UPDATE analizler SET durum='toplandi', birim_yeri=?", (yer,))
        self.db.commit()

    def satir(self):
        self.db.row_factory = None
        return self.db.execute("SELECT durum, ozellestirme, sonuc FROM analizler").fetchone()

    def test_siraya_alma_tekrarlamaz_ve_orneklem_kaydedilir(self):
        self.assertEqual(analiz.siraya_al(self.db, {"unvanlar": ["Doçent"]}), 1)
        self.assertEqual(analiz.siraya_al(self.db, {}), 2)
        self.assertEqual(analiz.siraya_al(self.db, {}), 0)
        self.db.execute("DELETE FROM analizler")
        self.assertEqual(analiz.siraya_al(self.db, {}, rastgele=2), 2)
        self.assertEqual(self.db.execute("SELECT evren, secilen FROM orneklemler").fetchone(), (3, 2))

    def test_otomatik_yalniz_yeni_ilanlar(self):
        analiz.ayar_yaz(self.db, {"otomatik": True})
        self.assertEqual(analiz.otomatik_sirala(self.db), 0)
        self.db.execute("UPDATE ilanlar SET ilk_gorulme=strftime('%Y-%m-%dT%H:%M:%S+00:00','now')")
        self.db.execute("INSERT INTO ilanlar (id, baslik, kurum, icerik_html, yayin_tarihi, ilk_gorulme) SELECT -5, 'Arşiv', kurum, "
                        "icerik_html, yayin_tarihi, ilk_gorulme FROM ilanlar WHERE id=1")
        parse_all(self.db)
        self.assertEqual(analiz.otomatik_sirala(self.db), 2)  # arastirma gorevlisi varsayilan secimde yok

    def test_gecersiz_ayar(self):
        for v in ({"gunluk_sinir": 0}, {"gunluk_sinir": "5"}, {"unvanlar": "x"}, {"otomatik": 1}):
            with self.assertRaises(ValueError):
                analiz.ayar_yaz(self.db, v)

    def test_degerlendirme_adsiz_gider_kanit_dogrulanir(self):
        self.hazirla()
        with mock.patch.object(yapay_zeka, "sor", return_value=yanit()) as sor:
            self.assertEqual(yapay_zeka.eslestir(self.db, None), 0)
        self.assertNotIn("GİZLİ", sor.call_args[0][0])
        self.assertIn('kod="A1"', sor.call_args[0][0])
        self.assertEqual(self.satir(), ("tamam", 2, "sahipli"))
        self.assertTrue(json.loads(self.db.execute("SELECT kanit_json FROM adaylar").fetchone()[0])[0]["dogrulandi"])

    def test_uydurma_alinti_isaretlenir(self):
        self.hazirla()
        with mock.patch.object(yapay_zeka, "sor", return_value=yanit(alinti="Nötron yıldızları üzerine")):
            yapay_zeka.eslestir(self.db, None)
        self.assertFalse(json.loads(self.db.execute("SELECT kanit_json FROM adaylar").fetchone()[0])[0]["dogrulandi"])

    def test_tutarsiz_yanit_kaydedilmez(self):
        self.hazirla()
        with mock.patch.object(yapay_zeka, "sor", return_value=yanit(duzey=1, dar=False)):
            self.assertEqual(yapay_zeka.eslestir(self.db, None), 1)
        self.assertEqual(self.satir(), ("toplandi", None, None))
        self.assertEqual(self.db.execute("SELECT uyum FROM adaylar").fetchone(), (None,))

    def test_aday_gorulmeden_sahipli_denmez(self):
        self.hazirla(aday=False, yer=None)
        with mock.patch.object(yapay_zeka, "sor", return_value=yanit()):
            yapay_zeka.eslestir(self.db, None)
        self.assertEqual(self.satir(), ("tamam", 2, "belirsiz"))

    def test_gunluk_sinir(self):
        analiz.siraya_al(self.db, {})
        analiz.ayar_yaz(self.db, {"gunluk_sinir": 1})
        self.db.execute("UPDATE analizler SET durum='toplandi', birim_yeri='X'")
        with mock.patch.object(yapay_zeka, "sor", return_value=yanit(duzey=0, sonuc="sahipsiz", dar=False)) as sor:
            yapay_zeka.eslestir(self.db, None); yapay_zeka.eslestir(self.db, None)
        self.assertEqual(sor.call_count, 1)

    def test_adsiz_aktarimda_kimlik_yok_ve_karar_ayri(self):
        import sqlite3
        self.hazirla()
        with mock.patch.object(yapay_zeka, "sor", return_value=yanit()):
            yapay_zeka.eslestir(self.db, None)
        self.db.row_factory = sqlite3.Row
        analiz.karar_yaz(self.db, 1, {"sonuc": "sahipsiz", "ozellestirme": 1, "adaylar": {"1": "iliskisiz"}})
        adsiz, adli = str(analiz.disa_aktar(self.db)), str(analiz.disa_aktar(self.db, adsiz=False))
        for gizli in ("GİZLİ", "authorGuidId", "ışıma"):
            self.assertNotIn(gizli, adsiz)
            self.assertIn(gizli, adli)
        i = analiz.istatistik(self.db)
        self.assertEqual((i["genel"]["yz"]["sahipli"], i["genel"]["elle"]["sahipsiz"], i["uyusma"]["ayni"]), (1, 1, 0))
        with self.assertRaises(ValueError):
            analiz.karar_yaz(self.db, 1, {"sonuc": "kesin"})
        with self.assertRaises(ValueError):
            analiz.kisi_ekle(self.db, 1, "Ad", "javascript:alert(1)")

    def test_kappa(self):
        self.assertEqual(analiz.kappa([("sahipli", "sahipli"), ("sahipsiz", "sahipsiz")]), 1.0)
        self.assertEqual(analiz.kappa([("sahipli", "sahipli"), ("sahipli", "sahipsiz"), ("sahipsiz", "sahipli"), ("sahipsiz", "sahipsiz")]), 0.0)


class Eslesme(unittest.TestCase):
    def test_birim_adlari(self):
        s = ["FEN FAKÜLTESİ", "FEN BİLİMLERİ ENSTİTÜSÜ", "SAĞLIK HİZMETLERİ MESLEK YÜKSEKOKULU", "SAĞLIK BİLİMLERİ FAKÜLTESİ"]
        self.assertEqual(akademisyen.en_yakin("Fen Fakültesi", s), s[0])
        self.assertEqual(akademisyen.en_yakin("Sağlık Hizmetleri Meslek Yüksekokulu", s), s[2])
        self.assertIsNone(akademisyen.en_yakin("Hukuk Fakültesi", s))

    def test_tek_hucredeki_yer(self):
        k = {"birim": "Hukuk Fakültesi Kamu Hukuku Bölümü Ceza Hukuku Anabilim Dalı", "bolum": "", "anabilim_dali": ""}
        self.assertEqual(akademisyen.kadro_yeri(k), ("Hukuk Fakültesi", "Kamu Hukuku Bölümü Ceza Hukuku Anabilim Dalı"))

    def test_ayni_dal_varsa_yalniz_onlar(self):
        kart = lambda g, dal, u="DOÇENT": {"guid": g, "ad": g, "unvan": u, "yer": f"X/TIP FAKÜLTESİ/CERRAHİ/{dal} ANABİLİM DALI", "alan": []}
        kadro = {"unvan_grup": "Profesör", "sartlar": "", "aciklama": "", "uzmanlik": ""}
        secilen, n = akademisyen.aday_sec([kart("a", "GÖZ HASTALIKLARI"), kart("b", "ORTOPEDİ"), kart("c", "GÖZ HASTALIKLARI", "PROFESÖR")],
                                          kadro, "Cerrahi Göz Hastalıkları", 10)
        self.assertEqual(([k["guid"] for k in secilen], n), (["a"], 1))


class Arsiv(unittest.TestCase):
    def test_gun_sayfasi(self):
        h = '<a href="20261106-4-3.pdf">Boğaziçi Üniversitesi\n Rektörlüğünden: </a><a href="20261106-4-1.pdf">Adalet Bakanlığından:</a>'.encode("cp1254")
        self.assertEqual(arsiv_cek.universite_dosyalari(h, "https://x/2026/11/20261106-4.htm"),
                         [("BOĞAZİÇİ ÜNİVERSİTESİ REKTÖRLÜĞÜ", "https://x/2026/11/20261106-4-3.pdf")])

    def test_kurum_adlari_iki_kaynakta_eslesir(self):
        k = arsiv_cek.kurum_anahtari
        for a, b in (("KIRŞEHİR AHİ ÜNİVERSİTESİ REKTÖRLÜĞÜ", "KIRŞEHİR AHİ EVRAN ÜNİVERSİTESİ REKTÖRLÜĞÜ"),
                     ("EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ", "İZMİR EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ"),
                     ("MİLLÎ SAVUNMA ÜNİVERSİTESİ REKTÖRLÜĞÜ", "MSB MİLLİ SAVUNMA ÜNİVERSİTESİ (MSÜ) REKTÖRLÜĞÜ"),
                     ("MUĞLA SITKI KOÇMAN ÜNİVERSİTESİ REKTÖRLÜĞÜ", "MUĞLA SITKI KOÇMAN ÜNİVERSİTESİ")):
            self.assertEqual(k(a), k(b))
        self.assertNotEqual(k("İSTANBUL ÜNİVERSİTESİ REKTÖRLÜĞÜ"), k("İSTANBUL KÜLTÜR ÜNİVERSİTESİ REKTÖRLÜĞÜ"))

    def test_mukerrer_sonradan_cikarilir(self):
        with tempfile.TemporaryDirectory() as d:
            db = baglan(d + "/t.db")
            ekle = "INSERT INTO ilanlar (id, baslik, kurum, resmi_gazete_tarihi) VALUES (?,?,?,?)"
            db.execute(ekle, (5, "a", "İZMİR EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ", "06.11.2026"))
            for i, gun in ((-1, "2026-11-06"), (-2, "2026-11-07")):
                db.execute(ekle, (i, "EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ ilanı", "EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ", "x"))
                db.execute("INSERT INTO arsiv_dosyalari VALUES (?,?,'EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ','eklendi',?,1,'t',NULL)", (str(i), gun, i))
            self.assertEqual((arsiv_cek.esitle(db), arsiv_cek.esitle(db)), (1, 0))
            self.assertEqual(db.execute("SELECT id, kurum FROM ilanlar WHERE id<0").fetchall(), [(-2, "İZMİR EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ")])
            db.close()

    def test_okunan_pdf_ilana_donusur(self):
        with tempfile.TemporaryDirectory() as d:
            db = baglan(d + "/t.db")
            o = {"tur": "ilan", "genel_metin": "Öğretim üyesi alınacaktır <b>", "model": "m", "satirlar": [
                {"no": "1", "birim": "Fen Fakültesi", "bolum": "Fizik", "anabilim_dali": "", "unvan": "Prof.", "adet": 2, "derece": "1", "ales": "",
                 "yabanci_dil": "", "sart": "Fizik alanında doçent olmak"}]}
            db.execute("INSERT INTO arsiv_dosyalari VALUES ('u','2026-11-06','X ÜNİVERSİTESİ REKTÖRLÜĞÜ','goruntu',-20261106001,0,'t',?)", (json.dumps(o),))
            arsiv_cek.okunanlari_ekle(db); parse_all(db)
            self.assertEqual(db.execute("SELECT ilan_id, bolum, unvan_grup, kadro_sayisi FROM kadrolar").fetchall(), [(-20261106001, "Fizik", "Profesör", 2)])
            self.assertEqual(db.execute("SELECT durum FROM arsiv_dosyalari").fetchone(), ("okundu",))
            db.close()


if __name__ == "__main__":
    unittest.main()
