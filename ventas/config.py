"""Configuración por variables de entorno (.env). Cada variable está explicada en .env.example."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent


def _entero(nombre: str, defecto: int, minimo: int = 0, maximo: int = 10**9) -> int:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        return defecto
    try:
        numero = int(valor)
    except ValueError:
        raise ValueError(f"La variable {nombre} tiene que ser un número entero (vale {valor!r})") from None
    if not minimo <= numero <= maximo:
        raise ValueError(f"La variable {nombre} tiene que estar entre {minimo} y {maximo} (vale {numero})")
    return numero


def _si(nombre: str, defecto: bool) -> bool:
    valor = os.environ.get(nombre, "").strip().lower()
    if not valor:
        return defecto
    return valor in ("1", "si", "sí", "true", "yes")


def _ruta(valor: str) -> Path:
    ruta = Path(valor)
    return ruta if ruta.is_absolute() else RAIZ / ruta


@dataclass
class Config:
    # WhatsApp Cloud API
    token: str = ""
    phone_number_id: str = ""
    app_secret: str = ""
    verify_token: str = ""
    api_version: str = "v27.0"
    graph_url: str = "https://graph.facebook.com"
    plantilla_estado: str = ""          # aviso "tu pedido fue enviado" fuera de la ventana de 24 h
    plantilla_dueno: str = ""           # aviso al dueño fuera de la ventana de 24 h
    idioma_plantillas: str = "es_AR"
    # Negocio y catálogo
    negocio: Path = RAIZ / "negocio.json"
    catalogo_origen: str = "catalogo.csv"   # ruta a un CSV o URL de Google Sheets
    catalogo_refresco_min: int = 0          # 0 = solo al arrancar y con el botón del panel
    base_datos: Path = RAIZ / "datos" / "ventas.db"
    zona_horaria: str = "America/Argentina/Buenos_Aires"
    # Avisos al dueño
    dueno_telefono: str = ""
    aviso_webhook_url: str = ""
    # Pagos
    pagos_modo: str = "simulado"            # simulado | mercadopago
    mp_access_token: str = ""
    mp_webhook_secret: str = ""
    mp_api_url: str = "https://api.mercadopago.com"
    url_publica: str = "http://127.0.0.1:8000"
    pago_vence_horas: int = 48
    # Reglas
    max_mensajes_minuto: int = 20
    horas_pausa_humano: int = 12
    max_unidades_item: int = 20
    # Panel
    admin_clave: str = ""
    modo_demo: bool = False

    @classmethod
    def desde_entorno(cls, archivo_env: str | Path | None = RAIZ / ".env") -> "Config":
        if archivo_env:
            load_dotenv(archivo_env, override=False)
        e = lambda nombre, defecto="": (os.environ.get(nombre) or "").strip() or defecto  # noqa: E731
        modo = e("PAGOS_MODO", "simulado").lower()
        if modo not in ("simulado", "mercadopago"):
            raise ValueError(f"PAGOS_MODO tiene que ser 'simulado' o 'mercadopago' (vale {modo!r})")
        return cls(
            token=e("WHATSAPP_TOKEN"),
            phone_number_id=e("WHATSAPP_PHONE_NUMBER_ID"),
            app_secret=e("WHATSAPP_APP_SECRET"),
            verify_token=e("WHATSAPP_VERIFY_TOKEN"),
            api_version=e("WHATSAPP_API_VERSION", "v27.0"),
            graph_url=e("WHATSAPP_GRAPH_URL", "https://graph.facebook.com").rstrip("/"),
            plantilla_estado=e("PLANTILLA_ESTADO_PEDIDO"),
            plantilla_dueno=e("PLANTILLA_AVISO_DUENO"),
            idioma_plantillas=e("IDIOMA_PLANTILLAS", "es_AR"),
            negocio=_ruta(e("NEGOCIO_JSON", "negocio.json")),
            catalogo_origen=e("CATALOGO_ORIGEN", "catalogo.csv"),
            catalogo_refresco_min=_entero("CATALOGO_REFRESCO_MIN", 0, 0, 1440),
            base_datos=_ruta(e("BASE_DATOS", "datos/ventas.db")),
            zona_horaria=e("ZONA_HORARIA", "America/Argentina/Buenos_Aires"),
            dueno_telefono=e("DUENO_TELEFONO").lstrip("+").replace(" ", ""),
            aviso_webhook_url=e("AVISO_WEBHOOK_URL"),
            pagos_modo=modo,
            mp_access_token=e("MP_ACCESS_TOKEN"),
            mp_webhook_secret=e("MP_WEBHOOK_SECRET"),
            mp_api_url=e("MP_API_URL", "https://api.mercadopago.com").rstrip("/"),
            url_publica=e("URL_PUBLICA", "http://127.0.0.1:8000").rstrip("/"),
            pago_vence_horas=_entero("PAGO_VENCE_HORAS", 48, 1, 24 * 30),
            max_mensajes_minuto=_entero("MAX_MENSAJES_MINUTO", 20, 1, 1000),
            horas_pausa_humano=_entero("HORAS_PAUSA_HUMANO", 12, 1, 24 * 7),
            max_unidades_item=_entero("MAX_UNIDADES_POR_PRODUCTO", 20, 1, 10000),
            admin_clave=e("ADMIN_CLAVE"),
            modo_demo=_si("MODO_DEMO", False),
        )

    def problemas(self) -> list[str]:
        """Lo que falta para usarlo de verdad (se muestra en /salud y al arrancar)."""
        faltan = []
        if not (self.token and self.phone_number_id):
            faltan.append("WHATSAPP_TOKEN y WHATSAPP_PHONE_NUMBER_ID: sin ellos no se envía nada (modo consola)")
        if not self.app_secret:
            faltan.append("WHATSAPP_APP_SECRET: sin él se rechazan todos los avisos del webhook")
        if not self.verify_token:
            faltan.append("WHATSAPP_VERIFY_TOKEN: necesario para registrar el webhook en Meta")
        if not self.admin_clave:
            faltan.append("ADMIN_CLAVE: el panel /admin queda deshabilitado")
        elif len(self.admin_clave) < 12:
            faltan.append("ADMIN_CLAVE: usar 12 caracteres o más")
        if self.pagos_modo == "simulado":
            faltan.append("PAGOS_MODO=simulado: los links de pago son de prueba (no cobran)")
        else:
            if not self.mp_access_token:
                faltan.append("MP_ACCESS_TOKEN: sin él no se pueden crear links de Mercado Pago")
            if not self.mp_webhook_secret:
                faltan.append("MP_WEBHOOK_SECRET: sin él se rechazan los avisos de pago")
            if not self.url_publica.startswith("https://"):
                faltan.append("URL_PUBLICA: Mercado Pago necesita una URL https para el webhook y las back_urls")
        if not self.dueno_telefono and not self.aviso_webhook_url:
            faltan.append("DUENO_TELEFONO o AVISO_WEBHOOK_URL: sin ninguno, los pedidos solo se ven en el panel")
        return faltan
