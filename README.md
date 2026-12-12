# Sahaf AI

Sahaflar (ikinci el kitapçılar) WhatsApp'tan, kitap sırtlarının göründüğü bir raf fotoğrafı gönderir. Sistem her kitap için başlık, yazar, yayınevi, yıl, ISBN, SKU ve fiyatı çıkarır, nadirkitap.com ilanlarını hazırlar. Güveni düşük kitaplar sahafa onay için geri sorulur.

Sistem, Claude Agent SDK ile çalışan çok agentlı bir yapıdır: bir şef agent (orchestrator) sekiz uzman alt agente iş devreder.

## Mimari (Miro katmanları -> kod)

| Miro katmanı | Kod |
|---|---|
| Kanal (WhatsApp / CLI) | `sahaf_ai/channels/whatsapp_webhook.py`, `sahaf_ai/channels/cli.py`, `sahaf_ai/tools/whatsapp.py` |
| Şef Agent | `sahaf_ai/orchestrator.py`, `sahaf_ai/prompts/orchestrator.md` |
| Görüntü Agent | `agents.py` (`goruntu`), MCP: `goruntu` (`image_info`, `crop_spines`) |
| OCR/Vision Agent | `agents.py` (`vision`), yerleşik `Read` aracı ile kırpımları okur |
| Eşleştirme Agent | `agents.py` (`eslestirme`), MCP: `katalog` (Google Books, Open Library) |
| Doğrulama Agent | `agents.py` (`dogrulama`), MCP: `envanter.find_duplicate` |
| Fiyat Agent | `agents.py` (`fiyat`), MCP: `piyasa.suggest_price` |
| İlan Agent | `agents.py` (`ilan`), MCP: `envanter.add_book`, `medya.store_image`, `nadirkitap.build_listing` |
| Yayın Agent | `agents.py` (`yayin`), MCP: `nadirkitap.publish_listings` (şimdilik JSON/CSV dışa aktarım) |
| İletişim Agent | `agents.py` (`iletisim`), MCP: `whatsapp.send_message` |
| MCP sunucuları | `sahaf_ai/mcp_servers.py` |
| Veri | `data/sahaf.db` (SQLite envanter), `data/media`, `data/exports`; modeller: `sahaf_ai/models.py` |

Akış: Aşama 1 (analiz): goruntu -> vision -> eslestirme -> dogrulama -> fiyat -> ilan; sonuç `BatchResult` JSON'udur. Aşama 2 (yayın): sahaf onaylayınca yayin -> iletisim.

Alt agentlar yalnızca işleri için gereken araçlara erişir. Yerleşik `Read` aracı şefte değil, yalnızca goruntu ve vision alt agentlarında vardır ve izin kuralları yalnızca izinli klasörlere (`data/` ve fotoğrafların klasörü) kapsamlıdır (`Read(//mutlak/yol/**)`); yol alan MCP araçları da (`image_info`, `crop_spines`, `store_image`) bu klasörlerin dışını reddeder.

Güvenlik kapıları kodda uygulanır (prompt'a güvenilmez): yayın aşamasında MCP sunucuları onaylı SKU kümesi ve izinli alıcı ile kurulur; `publish_listings` onaysız ya da `ready` olmayan SKU'ları, `send_message` izinli alıcı dışındaki numaraları reddeder. Envanter sahaf (`shop_id`) bazında ayrıdır ve SKU'yu LLM değil araç üretir.

## Kurulum

```bash
python3 -m venv .venv   # Python >= 3.10 gerekir
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env   # isteğe bağlı
```

## Kimlik doğrulama

Yerel demo için API anahtarı gerekmez. Agent SDK, bilgisayarınızda kurulu ve giriş yapılmış Claude Code'u (`claude` komutu ile giriş, Pro/Max aboneliğiniz) kullanır. Üretimde `.env` dosyasına `ANTHROPIC_API_KEY` yazın; anahtar varsa SDK'ya iletilir, yoksa hiçbir anahtar ayarlanmaz ve yerel oturum kullanılır.

Önemli politika notu:

> Anthropic, üçüncü taraf ürünlerin son kullanıcılarına claude.ai girişini veya abonelik limitlerini sunmasına izin vermez.

Bu yüzden abonelik modu yalnızca ekibin kendi yerel geliştirme ve demo kullanımı içindir. Sahaflara sunulacak ürün mutlaka API anahtarı ile çalışmalıdır.

## Demo

```bash
# Örnek raf görseli üret (samples/raf.jpg)
python3 -m sahaf_ai.channels.cli --make-sample

# Analiz et, tabloyu ve WhatsApp özetini gör, onayla
python3 -m sahaf_ai.channels.cli samples/raf.jpg --shop demo --shelf A1 -v

# Onay sormadan, bilgi mesajı numarası ile
python3 -m sahaf_ai.channels.cli samples/raf.jpg --shop demo --phone 905551112233 --yes
```

Gerçek Claude çağrıları yapılır. Maliyet sınırı `SAHAF_MAX_BUDGET_USD` ile ayarlanır; tanımlı değilse varsayılan 5.0 USD uygulanır (0, negatif ve sonsuz değerler geçersizdir).

Not: `.env` ve `data/` (`SAHAF_DATA_DIR`) çalışma dizinine göre çözülür; komutları her zaman proje klasöründen çalıştırın ya da `SAHAF_DATA_DIR` için mutlak yol verin.

## WhatsApp webhook

```bash
uvicorn sahaf_ai.channels.whatsapp_webhook:app --port 8000
```

`GET /webhook` Meta doğrulamasını (`WHATSAPP_VERIFY_TOKEN`), `POST /webhook` mesajları karşılar. İmza doğrulaması zorunludur: `WHATSAPP_APP_SECRET` tanımsızsa `POST /webhook` 503 döner; yalnızca yerel geliştirmede `SAHAF_DEV_INSECURE_WEBHOOK=1` ile atlanabilir. `SAHAF_ALLOWED_SENDERS` (virgülle ayrılmış numaralar) doluysa yalnızca bu numaralar işlenir. Bekleyen partiler bellekte tutulur; üretimde kalıcı depo gerekir.

## Hızlı yol: Twilio WhatsApp sandbox + demo mağaza

Demo için çok agentlı akış yerine tek vision çağrısı kullanan hızlı yol (`sahaf_ai/fastpath/`, `sahaf_ai/channels/twilio_app.py`):

1. Sahaf WhatsApp sandbox numarasına raf fotoğrafı atar.
2. Tek bir Claude vision çağrısı sırtlardaki kitapları okur.
3. Her kitap Google Books / Open Library'de aranır. Birden fazla baskı çıkarsa (farklı yayınevi/yıl) sahafa numaralı seçenekle sorulur.
4. Sahafa özet + CSV gönderilir: *evet* / *hayır* / *çıkar 3*.
5. *evet* denince kitaplar demo mağazaya (`/magaza`) eklenir; mağazada zaten olanlar atlanır. Sayfa 3 sn'de bir kendini yeniler.

```bash
uvicorn sahaf_ai.channels.twilio_app:app --port 8000
```

Twilio Console > Messaging > Try it out > WhatsApp sandbox ayarlarında "When a message comes in" adresi: `POST {PUBLIC_BASE_URL}/twilio/whatsapp`. Ortam değişkenleri `.env.example` içinde. İmza doğrulaması `TWILIO_AUTH_TOKEN` + `PUBLIC_BASE_URL` ile yapılır.

## Testler

```bash
.venv/bin/python -m pytest -q
```

Testler Claude'a çağrı yapmaz.

## Yapılacaklar / kapsam dışı

- nadirkitap'a gerçek yükleme: resmî API yok; ileride Playwright ile tarayıcı otomasyonu (şimdilik JSON/CSV dışa aktarım).
- nadirkitap fiyat taraması: kullanım şartları (ToS) kontrol edilmeli.
- Sırt tespiti için YOLO/SAM tabanlı model (şimdilik Claude görsel kutu önerir).
- Milli Kütüphane kataloğu entegrasyonu.
- WhatsApp Business hesabı kurulumu ve şablon mesajlar.
- Kalıcı kuyruk ve durum deposu; "hayır" sonrası düzeltme diyaloğu.
