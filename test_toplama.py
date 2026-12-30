"""Veri toplama kurallari: surum saklama, siteden kalkma, iptal/duzeltme bagi, yukseltme, kopya.

    python -m unittest
"""
import gzip
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ilan_cek
from parse_kadro import gazete_tarihleri, ilan_turu, parse_all
from veritabani import aylik_kopya, baglan


def ilan(i, baslik="Öğretim Üyesi Alım İlanı", kurum="X ÜNİVERSİTESİ", tarih="03.12.2026"):
    return {"id": str(i), "adNo": f"N{i}", "title": baslik, "advertiserName": kurum, "urlStr": f"/ilan/{i}",
            "publishStartDate": "2026-12-02T21:00:01Z", "adTypeFilters": [{"key": "Resmî Gazete Yayım Tarihi", "value": tarih}]}


def detay(i, html, baslik="Öğretim Üyesi Alım İlanı", kurum="X ÜNİVERSİTESİ"):
    return {"id": str(i), "title": baslik, "advertiserName": kurum, "content": html}


def tablo(*satirlar):
    bas = ["İlan No", "Birim", "Unvan", "Adet", "Şartlar"]
    return "<table>" + "".join("<tr>" + "".join(f"<td>{h}</td>" for h in s) + "</tr>" for s in (bas, *satirlar)) + "</table>"


class Toplama(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.addCleanup(self.dizin.cleanup)
        self.yol = str(Path(self.dizin.name) / "t.db")
        self.db = baglan(self.yol)
        self.addCleanup(self.db.close)

    def ekle(self, i, html, **k):
        ilan_cek.upsert_list(self.db, ilan(i, **k))
        k.pop("tarih", None)
        return ilan_cek.save_detail(self.db, i, detay(i, html, **k))

    def bir(self, sql, *a):
        return self.db.execute(sql, a).fetchone()[0]

    def test_degisen_metnin_eski_hali_saklanir(self):
        self.assertEqual(self.ekle(1, "<p>ilk metin</p>"), (True, False))
        self.assertEqual(self.ekle(1, "<div> ilk   metin </div>"), (False, False))  # yalniz bicim
        self.assertEqual(self.ekle(1, "<p>yeni metin</p>"), (False, True))
        self.assertEqual([r[0] for r in self.db.execute("SELECT icerik_metin FROM ilan_surumleri ORDER BY id")],
                         ["ilk metin", "yeni metin"])
        self.assertEqual(self.bir("SELECT icerik_metin FROM ilanlar"), "yeni metin")

    def test_bos_ya_da_yanlis_yanit_metni_ezmez(self):
        self.ekle(1, "<p>metin</p>")
        for d in (detay(1, " "), detay(2, "<p>baska ilan</p>")):
            with self.assertRaises(ValueError):
                ilan_cek.save_detail(self.db, 1, d)
        self.assertEqual(self.bir("SELECT icerik_metin FROM ilanlar WHERE id=1"), "metin")

    def test_siteden_kalkma_ve_geri_donme(self):
        self.ekle(1, "a"), self.ekle(2, "b")
        self.assertEqual(ilan_cek.kalkanlari_isaretle(self.db, ["1"]), 1)
        self.assertIsNotNone(self.bir("SELECT siteden_kalkma FROM ilanlar WHERE id=2"))
        ilk = self.bir("SELECT siteden_kalkma FROM ilanlar WHERE id=2")
        self.assertEqual(ilan_cek.kalkanlari_isaretle(self.db, ["1"]), 0)  # ilk tarih korunur
        self.assertEqual(self.bir("SELECT siteden_kalkma FROM ilanlar WHERE id=2"), ilk)
        ilan_cek.kalkanlari_isaretle(self.db, ["1", "2"])
        self.assertIsNone(self.bir("SELECT siteden_kalkma FROM ilanlar WHERE id=2"))
        self.assertEqual(self.bir("SELECT COUNT(*) FROM ilanlar"), 2)

    def test_kontrol_suresi(self):
        self.ekle(1, "a"), self.ekle(2, "b")
        self.db.execute("UPDATE ilanlar SET son_kontrol='2020-01-01T00:00:00+00:00' WHERE id=2")
        ads = [ilan(1), ilan(2), ilan(3)]
        ids = lambda refresh, gun: [a["id"] for a in ilan_cek.cekilecekler(self.db, ads, refresh, gun)]
        self.assertEqual(ids(False, 3), ["2", "3"])
        self.assertEqual(ids(False, 0), ["3"])
        self.assertEqual(ids(True, 3), ["1", "2", "3"])

    def test_iptal_ve_duzeltme(self):
        self.ekle(1, tablo(["2026-1", "Fen Fakültesi", "Doçent", "1", "a"], ["2026-2", "Fen Fakültesi", "Profesör", "1", "b"],
                           ["2026-3", "Fen Fakültesi", "Doçent", "1", "c"]))
        self.ekle(2, tablo(["2026-9", "Tıp Fakültesi", "Doçent", "1", "ayni gun baska ilan"]))
        self.ekle(3, "<p>03.12.2026 tarihli ve 33449 sayılı Resmî Gazete’de yayımlanan</p>"
                  + tablo(["2026- 1", "Fen Fakültesi", "Doçent", "1", "a"]), baslik="X Üniversitesi (İptal İlanı)", tarih="20.12.2026")
        self.ekle(4, "<p>3/12/2026 tarih ve 33449 sayılı Resmî Gazete'de</p>"
                  + tablo(["2026-2", "Fen Fakültesi", "Profesör", "1", "yeni"]), baslik="Düzeltme İlanı", tarih="21.12.2026")
        parse_all(self.db)
        self.assertEqual(self.db.execute("SELECT ilan_id, hedef_id, tur FROM ilan_iliskileri ORDER BY 1").fetchall(),
                         [(3, 1, "iptal"), (4, 1, "duzeltme")])
        self.assertEqual(self.db.execute("SELECT ilan_id, pozisyon_no, durum FROM kadrolar ORDER BY id").fetchall(), [
            (1, "2026-1", "iptal"), (1, "2026-2", "duzeltildi"), (1, "2026-3", ""), (2, "2026-9", ""),
            (3, "2026- 1", "iptal_ilani"), (4, "2026-2", "")])

    def test_kadro_anahtari_yeniden_ayristirmada_ayni_kalir(self):
        self.ekle(1, tablo(["1", "Fen", "Doçent", "1", "a"], ["2", "Fen", "Profesör", "1", "b"]))
        oku = lambda: self.db.execute("SELECT anahtar, unvan FROM kadrolar ORDER BY 1").fetchall()
        parse_all(self.db); once = oku()
        self.ekle(5, tablo(["1", "Tıp", "Doçent", "1", "a"]))
        parse_all(self.db)
        self.assertEqual(oku()[:2], once)
        self.assertEqual(len({a for a, _ in oku()}), 3)

    def test_ayristirma_hatasi_eski_kadrolari_silmez(self):
        self.ekle(1, tablo(["1", "Fen", "Doçent", "1", "a"]))
        parse_all(self.db)
        with mock.patch("parse_kadro.parse_ilan", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            parse_all(self.db)
        self.assertEqual(self.bir("SELECT COUNT(*) FROM kadrolar"), 1)

    def test_metin_atiflari(self):
        self.assertEqual(ilan_turu("İptal İlanı (X Üniversitesi)"), "iptal")
        self.assertEqual(ilan_turu("X Üniversitesi", "Rektörlükten\n\nDÜZELTME İLANI\n\n"), "duzeltme")
        self.assertEqual(ilan_turu("Öğretim Üyesi Alım İlanı", "Başvurusu iptal edilenler"), "ilan")
        self.assertEqual(gazete_tarihleri("10/12/2026 tarihli ve 33456 sayılı Resmî  Gazete’de"), {"10.12.2026"})

    def test_aylik_kopya_bir_kez_yazilir(self):
        self.ekle(1, "a"); self.db.commit()
        kopya = aylik_kopya(self.db, self.dizin.name + "/k")
        self.assertIsNone(aylik_kopya(self.db, self.dizin.name + "/k"))
        ac = Path(self.dizin.name) / "ac.db"
        ac.write_bytes(gzip.decompress(kopya.read_bytes()))
        c = sqlite3.connect(ac); self.addCleanup(c.close)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM ilanlar").fetchone()[0], 1)
        self.assertEqual(len(list(kopya.parent.iterdir())), 2)  # kopya + sha256, gecici dosya yok

    def test_eski_veritabani_yukseltilir(self):
        yol = self.dizin.name + "/eski.db"
        e = sqlite3.connect(yol)
        e.execute("CREATE TABLE ilanlar (id INTEGER PRIMARY KEY, baslik, kurum, il, yayin_tarihi, icerik_html, "
                  "icerik_metin, detay_json, detay_cekildi, ilk_gorulme)")
        e.execute("INSERT INTO ilanlar (id, baslik, icerik_html, detay_cekildi) VALUES (1,'b','<p>m</p>','2026-01-01')")
        e.commit(); e.close()
        for _ in range(2):  # ikinci acilis bir sey eklemez
            d = baglan(yol)
            self.assertEqual(d.execute("SELECT ilan_id, cekildi FROM ilan_surumleri").fetchall(), [(1, "2026-01-01")])
            d.close()


class Liste(unittest.TestCase):
    def gez(self, sayfalar):
        with mock.patch.object(ilan_cek, "liste_sayfasi", side_effect=sayfalar), mock.patch("time.sleep"):
            ads, tam = ilan_cek.fetch_listing(None)
            return len(ads), tam

    def test_tam_eksik_ve_kayan_liste(self):
        s = lambda ids, n: {"ads": [ilan(i) for i in ids], "numFound": n}
        self.assertEqual(self.gez([s([1, 2], 3), s([3], 3)]), (3, True))
        self.assertEqual(self.gez([s([1, 2], 3), None]), (2, False))
        self.assertEqual(self.gez([s([], 0), s([], 0)]), (0, False))
        # sayfa kaymasi: 3 ilk turda kacar, ikinci turda gelir
        self.assertEqual(self.gez([s([1, 2], 3), s([2], 3), s([], 3), s([1, 2], 3), s([3], 3)]), (3, True))


if __name__ == "__main__":
    unittest.main()
