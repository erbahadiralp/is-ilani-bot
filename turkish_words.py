"""Ilan adresinden gelen harfsiz basligi ('yazilim gelistirme uzman yardimcisi') okunur Turkceye cevirir."""

_WORDS = """
satış uzmanı danışmanı şirketi mühendisi mühendislik mühendisliği mühendis müdürü müdür müdürlüğü elemanı elemanları mağaza mağazacılık inşaat gıda
yöneticisi yönetici yönetimi yönetim yönetişimi yönetmeni sağlık sağlığı üretim üretimi operatörü dış iç içi dışı görevlisi yardımcısı yardımcı bakım
türkiye türk türkçe müşteri şefi şef şube yapı bölge bölgesi ürün ürünler ürünleri eğitim eğitimi eğitmeni ilaç danışmanlık danışmanlığı danışman geliştirme
geliştirici geliştiricisi geliştirmeci kaynakları asistanı özel kıdemli güvenliği güvenlik yatırım satınalma çağrı iş işi işe işler işleri işlem işlemleri
işleme işletme işletmeleri işletmeciliği yazılım yazılımı yazılımcı tasarım tasarımı tasarımcı tasarımcısı öğretmeni öğretim öğrenci öğrencisi öğrenme
üniversite üniversitesi tıbbi tıp iletişim tarım uluslararası dağıtım çelik endüstri endüstriyel şirket şirketler şirketleri taahhüt çevre öncü güvence
bilişim hız onarım ilişkileri portföy şantiye havacılık bankası bankacılık bankacılığı tanıtım içecek mimarlık soğutma alüminyum araç araçları araçlar
dönemsel dönem dönüşüm dönüşümü parça parçaları özlük araştırma taşımacılık görsel yerleştirme bürosu büro hazır müşavirlik müşavirliği üyesi içerik
operasyonları gümrük bütçe yurtiçi yurtdışı sürücü düzey üst yetiştirilmek üzere güzellik tüketim alışveriş tecrübeli değerleme ekipmanları aydınlatma
eşya büyük yayıncılık süreç süreçleri çözümleri çözümler çözüm varlık güven değerler kültür laboratuvarı ilişkiler düzenleme uçak telekomünikasyon zamanlı
genç gelişim yangın tüm yardım kuruluşu çalışanı çalışan programı programcı programcısı altyapı giriş ölçüm süreli kayıt bağlantı ağ ağır yabancı arıza
yaşam sektörün sektörü dokümantasyon sağ ulaşım hazırlama hazırlık güç rüzgar yüksek taşıma donanım donanımı değerlendirme güneş yayın fiyatlandırma adayı
doğal küçük ihtiyaç girişimci dünya arşiv topluluğu modül çizim coğrafi sürdürülebilirlik sözleşme analitiği dijitalleşme kılıç modüler bölümü çağdaş erişim
kişisel sipariş başarı alanı kısmi görüntüleme elektroniği yıl departmanı ambalaj kalıp kağıt kimyevi asansör koordinatörü direktörü danışma işletmesi
gözetim denetçi denetçisi denetçileri ısıtma radyoloji sanayi ticaret bilgi bilgisayar teknolojileri destek desteği uygulama uygulamaları uygulamalı
iyileştirme doğrulama veritabanı veritabanları yapay zekâ analisti mimarı mimari yetkilisi memuru sorumlusu sistemleri sistemi otomasyonu entegrasyonu
mezunu mezun stajyeri stajı öncesi sonrası siber ağları akıllı çoklu başlangıç kariyer yetiştirme planlama raporlama projeleri ödeme sigortacılık dijital
müzik oyunu oyunları ayakkabı çikolata tekstil lojistiği döküm metalürji sıhhi kırtasiye perakendecilik gayrimenkul bağımsız şti öz koç doğuş yıldız
acıbadem beşiktaş kadıköy ümraniye şişli ataşehir istanbul izmir eskişehir tekirdağ diyarbakır balıkesir muğla çorlu çerkezköy üsküdar sarıyer kağıthane
başakşehir çankaya beylikdüzü maslak gebze ülker arçelik sabancı eczacıbaşı ihtisas ileri insan tabanı gereçleri yatırımlar yatırımları mobilyaları özdilek ipekyol başvuru patlayıcı ithalat ihracat ihale imalat idari istatistik inovasyon
"""
_ASCII = str.maketrans("çğıöşüâ", "cgiosua")
_SPELLING = {word.translate(_ASCII): word for word in _WORDS.split()}
_FIXED = {"it": "IT", "bt": "BT", "ik": "İK", "ai": "AI", "erp": "ERP", "crm": "CRM", "sql": "SQL", "sap": "SAP", "qa": "QA", "ui": "UI", "ux": "UX",
          "hr": "HR", "iot": "IoT", "ios": "iOS", "api": "API", "bi": "BI", "aws": "AWS", "php": "PHP", "cnc": "CNC", "rpa": "RPA", "arge": "Ar-Ge",
          "devops": "DevOps", "gncytnk": "GNÇYTNK", "javascript": "JavaScript", "net": ".NET", "ve": "ve", "ile": "ile", "veya": "veya", "icin": "için"}


def readable(text):
    words = []
    for word in text.split():
        if word in _FIXED:
            words.append(_FIXED[word])
            continue
        spelled = _SPELLING.get(word, word)
        # Listede olmayan 'i' ile baslayan sozcuk Ingilizce sayilir: Intern, Integration.
        first = "İ" if spelled[0] == "i" and word in _SPELLING else spelled[0].upper()
        words.append(first + spelled[1:])
    result = " ".join(words).replace("Ar Ge", "Ar-Ge")
    return result[:1].upper() + result[1:] if result[:3] in ("ve ", "ile") else result
