"""Universitelerin kullandigi farkli tablo duzenleri icin ayristirma testleri.

    python -m unittest
"""
import unittest

from parse_kadro import ayristirma_sorunu, parse_ilan


def tablo(*satirlar):
    """Hucre metin ya da (metin, colspan[, rowspan]) olabilir."""
    out = []
    for satir in satirlar:
        td = ""
        for h in satir:
            metin, cs, rs = (h + (1,))[:3] if isinstance(h, tuple) else (h, 1, 1)
            td += f'<td colspan="{cs}" rowspan="{rs}">{metin}</td>'
        out.append(f"<tr>{td}</tr>")
    return "<table>" + "".join(out) + "</table>"


def ozet(html, *alanlar, baslik="Öğretim Üyesi Alım İlanı"):
    return [tuple(r[a] for a in alanlar) for r in parse_ilan(html, baslik)]


class TabloDuzenleri(unittest.TestCase):
    def test_basliksiz_devam_tablosu(self):
        # Ilk tabloda sutunlar colspan'li, ikinci parca basliksiz ve daha dar
        html = tablo(
            ["S.No", "Derece", "Adedi", ("Ünvanı", 2), ("Birimi", 2), ("Bölümü", 2), "Anabilim Dalı", ("Açıklama", 2)],
            ["1", "1", "1", ("Profesör", 2), ("Tıp Fakültesi", 2), ("Cerrahi Tıp Bilimleri", 2), "Göz", ("Göz uzmanı olmak.", 2)],
        ) + tablo(
            ["2", "3", "1", "Doçent", "Tıp Fakültesi", "Dahili Tıp Bilimleri", "Kardiyoloji", "Kardiyoloji uzmanı olmak."],
            ["3", "4", "1", "Dr.Öğretim Üyesi", "Tıp Fakültesi", "Cerrahi Tıp Bilimleri", "Çocuk Cerrahisi",
             "Çocuk Cerrahisi uzmanı olup; bilimsel çalışmaları bulunmak."],
        )
        self.assertEqual(ozet(html, "pozisyon_no", "unvan_grup", "derece", "anabilim_dali", "aciklama"), [
            ("1", "Profesör", "1", "Göz", "Göz uzmanı olmak."),
            ("2", "Doçent", "3", "Kardiyoloji", "Kardiyoloji uzmanı olmak."),
            ("3", "Dr. Öğr. Üyesi", "4", "Çocuk Cerrahisi", "Çocuk Cerrahisi uzmanı olup; bilimsel çalışmaları bulunmak."),
        ])

    def test_ilgisiz_basliksiz_tablo_devam_sayilmaz(self):
        html = tablo(["Bölüm", "Unvan", "Adet", "Şartlar"], ["Tarih", "Doçent", "1", "Tarih alanında."]) \
            + tablo(["İlan Tarihi", "30.12.2026", "Sınav Tarihi", "26.01.2027"])
        self.assertEqual(ozet(html, "bolum"), [("Tarih",)])

    def test_unvan_basina_sutun(self):
        html = tablo(
            ["BÖLÜM / A.B.D.", "PROF.", "DOÇ.", "DR.ÖĞR.ÜY.", "AÇIKLAMALAR"],
            [("FEN FAKÜLTESİ", 5)],
            ["Fizik", "1", "", "", "Fizik alanında."],
            ["Kimya", "-", "2", "1", "Kimya alanında."],
            ["TOPLAM", "1", "2", "1", ""],
        )
        self.assertEqual(ozet(html, "birim", "bolum", "unvan_grup", "kadro_sayisi"), [
            ("FEN FAKÜLTESİ", "Fizik", "Profesör", 1),
            ("FEN FAKÜLTESİ", "Kimya", "Doçent", 2),
            ("FEN FAKÜLTESİ", "Kimya", "Dr. Öğr. Üyesi", 1),
        ])

    def test_iki_satirli_baslik(self):
        html = tablo(
            [("İLAN NO", 1, 2), ("BİRİM", 1, 2), ("BÖLÜM", 1, 2), ("KADRO DERECE", 1, 2), ("KADRO ÜNVANI VE ADEDİ", 2), ("ŞARTLAR", 1, 2)],
            ["PROFESÖR", "DOÇENT"],
            ["01", "Fen Fakültesi", "Fizik", "3", "", "1", "Fizik alanında."],
        )
        self.assertEqual(ozet(html, "unvan_grup", "kadro_sayisi", "derece"), [("Doçent", 1, "3")])

    def test_unvan_altinda_derece_ve_adet(self):
        html = tablo(
            [("FAKÜLTE Bölüm / Anabilim Dalı", 1, 2), ("Profesör", 2), ("Doçent", 2), ("İlan Şartları", 1, 2)],
            ["Der.", "Adet", "Der.", "Adet"],
            [("Ziraat Fakültesi", 6)],
            ["Tarım Ekonomisi", "", "", "2", "1", "Tarım Ekonomisi alanında."],
        )
        self.assertEqual(ozet(html, "birim", "bolum", "unvan_grup", "kadro_sayisi", "derece"),
                         [("Ziraat Fakültesi", "Tarım Ekonomisi", "Doçent", 1, "2")])

    def test_baslikta_fakulte_adi(self):
        html = tablo(
            ["İLAN NO", "SAĞLIK BİLİMLERİ FAKÜLTESİ", "ARANAN NİTELİK", "Doçent", "Doktor Öğretim Üyesi"],
            ["1", "Hemşirelik", "Hemşirelik alanında.", "-", "2"],
        )
        self.assertEqual(ozet(html, "birim", "bolum", "unvan_grup", "kadro_sayisi"),
                         [("SAĞLIK BİLİMLERİ FAKÜLTESİ", "Hemşirelik", "Dr. Öğr. Üyesi", 2)])

    def test_farkli_baslik_adlari(self):
        html = tablo(
            ["S.No", "Fakülte", "Anabilim Dalı", "KADRO", "Adedi", "YAB. DİL", "Niteliği"],
            ["1", "Fen Fakültesi", "Fizik", "Arş. Gör.", "1", "65", "Fizik lisans mezunu olmak."],
        )
        self.assertEqual(ozet(html, "pozisyon_no", "unvan_grup", "dil_min", "sartlar"),
                         [("1", "Araştırma Görevlisi", 65.0, "Fizik lisans mezunu olmak.")])

    def test_birlesik_ya_da_bilinmeyen_birim_basligi(self):
        for baslik in ("BİRİMİ-BÖLÜM-AD./AS./PR.", "İLANA ÇIKILAN KADRO", "Görev Yeri"):
            html = tablo(["SIRA NO", baslik, "ÜNVAN", "ADET", "Başvuru yeri", "İLAN ŞARTI"],
                         ["1", "Fen Fakültesi Fizik Atom Fiziği", "Doçent", "2", "Fen Fakültesi Dekanlığı", "Fizik alanında çalışmış olmak"])
            self.assertEqual(ozet(html, "birim", "kadro_sayisi"), [("Fen Fakültesi Fizik Atom Fiziği", 2)], baslik)

    def test_ad_kisaltmasi_adet_degil_anabilim_dali(self):
        for baslik in ("AD. / ASD. / PR.", "AD."):
            html = tablo(["NO", "BİRİMİ", "BÖLÜMÜ", baslik, "ÜNVANI", "ADET", "ÖZEL ŞART"],
                         ["1", "Edebiyat Fakültesi", "Tarih", "Ortaçağ Tarihi", "Profesör", "1", "Tarih alanında."])
            self.assertEqual(ozet(html, "anabilim_dali", "kadro_sayisi"), [("Ortaçağ Tarihi", 1)], baslik)

    def test_baslikla_hucreler_kaymis(self):
        html = tablo(["Unvan", "Birim", "Bölüm", "Derece", "Adet", "Açıklama"],
                     ["Tıp Fakültesi", "Dahili Tıp", "Doçent", "1", "1", "Nükleer tıp uzmanı olmak."])
        self.assertEqual(ozet(html, "birim", "bolum", "unvan_grup"), [("Tıp Fakültesi", "Dahili Tıp", "Doçent")])

    def test_tablo_ortasinda_degisen_hucre_genisligi(self):
        html = tablo(["No", "Adet", ("Ünvan", 2), ("Birim", 2), "Bölüm", "Açıklama"],
                     ["1", "1", ("Profesör", 2), ("Fen Fakültesi", 2), "Fizik", "Fizik alanında."],
                     [("2", 2), "1", ("Doçent", 2), "Tıp Fakültesi", "Kimya", "Kimya alanında."])
        self.assertEqual(ozet(html, "birim", "bolum", "unvan_grup"),
                         [("Fen Fakültesi", "Fizik", "Profesör"), ("Tıp Fakültesi", "Kimya", "Doçent")])

    def test_sart_alt_satirda(self):
        html = tablo(["İlan No", "Birim", "Ünvan", "Adet"], ["1", "Fen Fakültesi", "Doçent", "1"],
                     ["1", ("İlan Şartı: Kuantum konusunda çalışmış olmak", 3)], ["2", "Fen Fakültesi", "Profesör", "1"])
        self.assertEqual(ozet(html, "pozisyon_no", "aciklama"), [("1", "Kuantum konusunda çalışmış olmak"), ("2", "")])

    def test_sart_dipnotta(self):
        harf = tablo(["No", "Birim", "Ünvan", "Adet", "Şartlar"], ["1", "Fen", "Doçent", "1", "(a)"], ["2", "Fen", "Profesör", "1", "(b)"]) \
            + "<p>a) Fizik alanında doçent olmak.</p><p>b) Kimya alanında doçent olmak.</p>"
        self.assertEqual(ozet(harf, "sartlar"), [("Fizik alanında doçent olmak.",), ("Kimya alanında doçent olmak.",)])
        sayi = tablo(["Birim", "Ünvan", "Adet", "Derece"], ["Fen", "Doç.Dr.1", "1", "1"], ["Fen", "Dr.Öğr.Üyesi2", "1", "1"]) \
            + "<p>AÇIKLAMALAR</p><p><sup>1</sup>Fizik alanında doçent olmak.</p><p>2 Kimya alanında doktora yapmak.</p>"
        self.assertEqual(ozet(sayi, "unvan", "sartlar"),
                         [("Doç.Dr.", "Fizik alanında doçent olmak."), ("Dr.Öğr.Üyesi", "Kimya alanında doktora yapmak.")])

    def test_ilgisiz_numarali_liste_dipnot_sayilmaz(self):
        html = tablo(["No", "Birim", "Ünvan", "Adet"], ["1", "Fen", "Doçent", "1"]) + "<p>1- Devlet memurları kanunundaki şartları taşımak.</p>"
        self.assertEqual(ozet(html, "sartlar"), [("",)])

    def test_bos_birim_ustten_surer_takvim_atlanir(self):
        html = tablo(["Birim", "Bölüm", "Ünvan", "Adet", "Şart"], ["Fen Fakültesi", "Fizik", "Doçent", "1", "Fizik alanında."],
                     ["", "Kimya", "Doçent", "1", "Kimya alanında."], [("İLAN TAKVİMİ", 5)], ["İlan Tarihi", "31.12.2026", "Başvuru", "Sınav", "x"])
        self.assertEqual(ozet(html, "birim", "bolum"), [("Fen Fakültesi", "Fizik"), ("Fen Fakültesi", "Kimya")])

    def test_eksik_okunan_ilan_isaretlenir(self):
        k = parse_ilan(tablo(["No", "Bölüm", "Ünvan", "Adet"], ["1", "Fizik", "Doçent", "1"]), "")
        self.assertEqual(ayristirma_sorunu(k, True), "1/1 kadronun şartı yok")
        self.assertEqual(ayristirma_sorunu([], True), "tablodan kadro çıkarılamadı")

    def test_tire_bos_sayilir(self):
        html = tablo(["Birim", "Bölüm", "Unvan", "Adet", "Şartlar"],
                     ["Rektörlük", "-", "Öğretim Görevlisi", "1", "Lisans mezunu olmak."])
        self.assertEqual(ozet(html, "birim", "bolum"), [("Rektörlük", "")])


if __name__ == "__main__":
    unittest.main()
