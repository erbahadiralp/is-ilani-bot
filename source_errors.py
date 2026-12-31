"""Kaynak hatasini kisa Turkce aciklamaya cevirir ve gecici olup olmadigini soyler."""
import re

RULES = [  # (hata kalibi, aciklama, gecici mi)
    (r"\b429 Client Error|Too Many Requests", "botu geri çeviriyor (429), ara verip yeniden deniyorum", True),
    (r"\b5\d\d Server Error", "sitenin sunucusu hata veriyor", True),
    (r"timed out|timeout", "site yanıt vermiyor", True),
    (r"Max retries exceeded|Connection ?(?:Error|aborted|reset|refused|broken)|RemoteDisconnected|net::ERR", "siteye bağlanılamıyor", True),
    (r"\b40[13] Client Error", "site bota izin vermiyor", False),
    (r"\b4(?:04|10) Client Error", "sayfa kaldırılmış ya da taşınmış", False),
]


def explain(error):
    """(aciklama, gecici mi). Taninmayan hata, okuyucunun sayfayi bekledigi gibi bulamadigi anlamina gelir."""
    for pattern, text, temporary in RULES:
        if re.search(pattern, str(error or ""), re.I):
            return text, temporary
    return "sayfanın yapısı değişmiş olabilir", False
