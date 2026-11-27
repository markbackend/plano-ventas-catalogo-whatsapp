"""Arma todas las piezas a partir de la configuración (un solo lugar para el servidor, el simulador, la demo y las
pruebas)."""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import negocio as negocio_mod
from .almacen import Almacen
from .avisos import Avisos
from .chat import Chat
from .config import RAIZ, Config
from .negocio import Negocio
from .pagos import PagosMercadoPago, PagosSimulados
from .tienda import Tienda
from .tiempo import ahora_utc
from .whatsapp import ClienteFalso, ClienteWhatsApp

log = logging.getLogger("ventas")


@dataclass
class Servicios:
    config: Config
    zona: ZoneInfo
    negocio: Negocio
    almacen: Almacen
    tienda: Tienda
    chat: Chat
    cliente: object
    pagos: object
    reloj: Callable[[], datetime]


def armar(config: Config | None = None, cliente=None, reloj: Callable[[], datetime] | None = None,
          pagos=None, http_avisos=None, http_catalogo=None, sincronizar: bool = True) -> Servicios:
    config = config or Config.desde_entorno()
    try:
        zona = ZoneInfo(config.zona_horaria)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"ZONA_HORARIA desconocida: {config.zona_horaria!r} (ej. America/Argentina/Buenos_Aires)") from None
    reloj = reloj or ahora_utc
    negocio = negocio_mod.cargar(config.negocio)
    almacen = Almacen(config.base_datos)
    if cliente is None:
        if config.token and config.phone_number_id:
            cliente = ClienteWhatsApp(config.token, config.phone_number_id, config.api_version, config.graph_url)
        else:
            log.warning("Sin WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID: los mensajes NO se envían (se ven en el log)")
            cliente = ClienteFalso()
    if pagos is None:
        if config.pagos_modo == "mercadopago":
            pagos = PagosMercadoPago(config.mp_access_token, config.url_publica, zona, config.mp_api_url)
        else:
            pagos = PagosSimulados(almacen, config.url_publica)
    avisos = Avisos(cliente, config.dueno_telefono, config.aviso_webhook_url, config.plantilla_dueno,
                    config.plantilla_estado, config.idioma_plantillas, http_avisos)
    tienda = Tienda(almacen, negocio, zona, pagos, avisos, config.catalogo_origen, RAIZ, config.pago_vence_horas,
                    config.max_unidades_item, http_catalogo)
    chat = Chat(tienda, config.max_mensajes_minuto, config.horas_pausa_humano)
    if sincronizar:
        tienda.sincronizar_catalogo(reloj())
    return Servicios(config, zona, negocio, almacen, tienda, chat, cliente, pagos, reloj)
