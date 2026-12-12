"""Alt agent (subagent) tanımları.

Şef agent bu uzmanlara Agent/Task aracıyla iş devreder. Her alt agent yalnızca
işi için gereken araçları görür (en az yetki ilkesi).
"""

from __future__ import annotations

from importlib import resources

from claude_agent_sdk import AgentDefinition

from .config import Settings
from .mcp_servers import tool_name

AGENT_NAMES = (
    "goruntu",
    "vision",
    "eslestirme",
    "dogrulama",
    "fiyat",
    "ilan",
    "yayin",
    "iletisim",
)

# Her agent için: açıklama (şefin ne zaman çağıracağını belirler), araçlar, maxTurns
_SPECS: dict[str, dict] = {
    "goruntu": {
        "description": (
            "Görüntü Agent: raf fotoğrafına bakar, kitap sırtlarını soldan sağa kutular ve "
            "kırpar. Girdi: fotoğrafın mutlak yolu. Çıktı: crop_path dolu SpineBox listesi (JSON)."
        ),
        "tools": ["Read", tool_name("goruntu", "image_info"), tool_name("goruntu", "crop_spines")],
        "maxTurns": 15,
    },
    "vision": {
        "description": (
            "OCR/Vision Agent: kırpılmış sırt görsellerini okuyup ham metin, başlık, yazar, "
            "yayınevi ve güven değeri çıkarır. Girdi: index ve crop_path çiftleri. "
            "Çıktı: SpineReading listesi (JSON)."
        ),
        "tools": ["Read"],
        "maxTurns": 25,
    },
    "eslestirme": {
        "description": (
            "Eşleştirme Agent: okunan başlık/yazar ile katalogda arama yapıp ISBN, yayınevi ve "
            "yılı tamamlar, en iyi adayı gerekçesiyle seçer. Girdi: SpineReading listesi."
        ),
        "tools": [tool_name("katalog", "search_books"), tool_name("katalog", "lookup_isbn")],
        "maxTurns": 30,
    },
    "dogrulama": {
        "description": (
            "Doğrulama Agent: okuma ve eşleşme güvenini birleştirir, mükerrer kontrolü yapar, "
            "durumu (ready, needs_review, duplicate) ve Türkçe issues notlarını belirler."
        ),
        "tools": [tool_name("envanter", "find_duplicate")],
        "maxTurns": 30,
    },
    "fiyat": {
        "description": (
            "Fiyat Agent: kitaplar için PriceSuggestion (amount_try, low_try, high_try, rationale) üretir."
        ),
        "tools": [tool_name("piyasa", "suggest_price")],
        "maxTurns": 20,
    },
    "ilan": {
        "description": (
            "İlan Agent: kitabı envantere kaydedip SKU alır, kırpılmış görseli saklar ve "
            "nadirkitap ilanını hazırlar."
        ),
        "tools": [
            tool_name("envanter", "add_book"),
            tool_name("medya", "store_image"),
            tool_name("nadirkitap", "build_listing"),
        ],
        "maxTurns": 40,
    },
    "yayin": {
        "description": (
            "Yayın Agent: yalnızca sahafın onayladığı SKU'ların ilanlarını yayına alır "
            "(şu an JSON/CSV dışa aktarım)."
        ),
        "tools": [
            tool_name("nadirkitap", "build_listing"),
            tool_name("nadirkitap", "publish_listings"),
        ],
        "maxTurns": 15,
    },
    "iletisim": {
        "description": (
            "İletişim Agent: sahafa kısa ve samimi Türkçe WhatsApp mesajı yazar ve gönderir."
        ),
        "tools": [tool_name("whatsapp", "send_message")],
        "maxTurns": 8,
    },
}


def load_prompt(name: str) -> str:
    """`sahaf_ai/prompts/<name>.md` dosyasını okur."""
    return (
        resources.files("sahaf_ai")
        .joinpath("prompts", f"{name}.md")
        .read_text(encoding="utf-8")
    )


def build_agents(settings: Settings) -> dict[str, AgentDefinition]:
    """8 uzman alt agentı oluşturur."""
    agents: dict[str, AgentDefinition] = {}
    for name in AGENT_NAMES:
        spec = _SPECS[name]
        prompt = load_prompt(name)
        if name == "dogrulama":
            prompt += (
                f"\n\nVarsayılan güven eşiği: {settings.confidence_threshold:.2f} "
                "(görev metninde başka bir değer verilmezse bunu kullan)."
            )
        agents[name] = AgentDefinition(
            description=spec["description"],
            prompt=prompt,
            tools=list(spec["tools"]),
            model=settings.worker_model,
            maxTurns=spec["maxTurns"],
        )
    return agents
