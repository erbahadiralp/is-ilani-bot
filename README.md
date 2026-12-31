# İş İlanı Bulucu 

Şirketlerin kariyer sayfalarını, LinkedIn'i, Indeed'i ve Kariyer.net'i tarayıp yeni mezun / junior yazılım ilanlarını Telegram'dan gönderen bot.

- 94 şirket kaynağını tarar: çoğunu 15 dakikada, sık sorguya izin vermeyenleri 2 saatte bir.
- Senior ilanları ve 1 yıldan fazla deneyim isteyenleri eler, aynı ilanı iki kez göndermez.
- Yeni mezun ve staj ilanlarını hemen, deneyim şartı belirsiz olanları günlük özette gönderir.
- **Başvurdum / Geç** düğmeleriyle başvuruları takip eder, son başvuru tarihini hatırlatır.
- Bir kaynak bozulursa haber verir.

## Kurulum

Python 3.10+ gerekir.

```bash
git clone https://github.com/erbahadiralp/is-ilani-bot.git
cd is-ilani-bot
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env            # TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID doldur
python main.py
```

## Komutlar

| Komut | Açıklama |
|---|---|
| `/durum` | Bot durumu |
| `/tara` | Hemen tara |
| `/basvurular` | Başvurular ve dönüşler |

## Test

```bash
python -m unittest discover -s tests
```

Mimari ve filtre ayrıntıları: [PROJE_DOKUMANTASYONU.md](PROJE_DOKUMANTASYONU.md)

Lisans: [MIT](LICENSE)
