"""Links de pago. Dos implementaciones con la misma interfaz:

- `PagosSimulados`: no sale a internet. El link abre /pago-simulado/<referencia> en este mismo servidor, con botones
  "Aprobar" y "Rechazar". Sirve para la demo, las pruebas y para mostrarle el bot al cliente antes de tener cuenta.
- `PagosMercadoPago`: Checkout Pro real (preferencia -> init_point; confirmación por webhook + GET /v1/payments/{id}).

En los dos casos el pedido se confirma igual: con un id de pago se CONSULTA el pago al proveedor y se usa lo que él
dice (estado, referencia, monto, moneda). Nunca se confía en la URL de vuelta ni en el cuerpo del aviso.
"""

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import httpx

from .almacen import Almacen
from .tiempo import a_texto

log = logging.getLogger("ventas.pagos")


class ErrorPagos(Exception):
    """El proveedor de pagos no respondió o respondió mal. `temporal` = vale la pena reintentar."""

    def __init__(self, mensaje: str, status: int | None = None):
        super().__init__(mensaje)
        self.status = status

    @property
    def temporal(self) -> bool:
        return self.status is None or self.status == 429 or self.status >= 500


@dataclass(frozen=True)
class Link:
    preferencia_id: str
    url: str


@dataclass(frozen=True)
class PagoConsultado:
    id: str
    estado: str              # approved, pending, rejected... (los mismos nombres que Mercado Pago)
    referencia: str
    monto_centavos: int
    moneda: str


def nueva_referencia() -> str:
    """Referencia del pedido para el proveedor: 22 caracteres [A-Za-z0-9_-], imposible de adivinar."""
    return secrets.token_urlsafe(16)


class PagosSimulados:
    nombre = "simulado"

    def __init__(self, almacen: Almacen, url_publica: str):
        self.almacen, self.url_publica = almacen, url_publica.rstrip("/")

    def crear_link(self, pedido: dict, items: list[dict], vence: datetime) -> Link:
        return Link(f"sim-pref-{pedido['referencia']}", f"{self.url_publica}/pago-simulado/{pedido['referencia']}")

    def pagar(self, pedido: dict, aprobar: bool, ahora: datetime, monto: int | None = None) -> str:
        """Lo que haría el comprador en Mercado Pago. Devuelve el id del pago."""
        pago_id = f"sim-{secrets.token_hex(8)}"
        self.almacen.guardar_pago_simulado(pago_id, pedido["referencia"],
                                           pedido["total_centavos"] if monto is None else monto, pedido["moneda"],
                                           "approved" if aprobar else "rejected", a_texto(ahora))
        return pago_id

    def consultar(self, pago_id: str) -> PagoConsultado | None:
        pago = self.almacen.pago_simulado(pago_id)
        if not pago:
            return None
        return PagoConsultado(pago["id"], pago["estado"], pago["referencia"], pago["monto_centavos"], pago["moneda"])


def _centavos(valor) -> int:
    """Mercado Pago manda montos como número decimal: Decimal(str(x)) para no arrastrar errores de float."""
    try:
        return int((Decimal(str(valor)) * 100).to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        raise ErrorPagos(f"Monto inválido en la respuesta de Mercado Pago: {valor!r}", 502) from None


class PagosMercadoPago:
    nombre = "mercadopago"

    def __init__(self, access_token: str, url_publica: str, zona: ZoneInfo, api_url: str = "https://api.mercadopago.com",
                 transporte: httpx.BaseTransport | None = None, timeout: float = 15.0):
        self.url_publica, self.zona = url_publica.rstrip("/"), zona
        self.http = httpx.Client(base_url=api_url, timeout=timeout, transport=transporte,
                                 headers={"Authorization": f"Bearer {access_token}",
                                          "User-Agent": "plano-ventas-catalogo-whatsapp/1.0"})

    def _pedir(self, metodo: str, ruta: str, **kw) -> httpx.Response:
        try:
            return self.http.request(metodo, ruta, **kw)
        except httpx.HTTPError as e:
            log.error("Sin respuesta de Mercado Pago en %s %s: %s", metodo, ruta, e)
            raise ErrorPagos(f"No se pudo conectar con Mercado Pago: {e}") from e

    def crear_link(self, pedido: dict, items: list[dict], vence: datetime) -> Link:
        lineas = [{"id": i["sku"][:64], "title": i["descripcion"][:120], "quantity": i["cantidad"],
                   "currency_id": pedido["moneda"], "unit_price": float(Decimal(i["precio_unitario_centavos"]) / 100)}
                  for i in items]
        if pedido["envio_centavos"]:
            lineas.append({"id": "envio", "title": "Envío", "quantity": 1, "currency_id": pedido["moneda"],
                           "unit_price": float(Decimal(pedido["envio_centavos"]) / 100)})
        ahora_local = datetime.now(self.zona)
        cuerpo = {
            "items": lineas,
            "external_reference": pedido["referencia"],
            "notification_url": f"{self.url_publica}/pagos/webhook",
            "back_urls": {k: f"{self.url_publica}/pago/resultado" for k in ("success", "pending", "failure")},
            "auto_return": "approved",
            "expires": True,
            "expiration_date_from": (ahora_local - timedelta(minutes=5)).isoformat(timespec="milliseconds"),
            "expiration_date_to": vence.astimezone(self.zona).isoformat(timespec="milliseconds"),
        }
        r = self._pedir("POST", "/checkout/preferences", json=cuerpo,
                        headers={"X-Idempotency-Key": pedido["referencia"]})
        if r.status_code >= 400:
            log.error("Mercado Pago rechazó la preferencia (%s): %s", r.status_code, r.text[:300])
            raise ErrorPagos(f"Mercado Pago respondió {r.status_code} al crear el link", r.status_code)
        try:
            datos = r.json()
            return Link(str(datos["id"]), str(datos["init_point"]))
        except (ValueError, KeyError) as e:
            raise ErrorPagos("Respuesta inesperada de Mercado Pago al crear el link", 502) from e

    def consultar(self, pago_id: str) -> PagoConsultado | None:
        if not pago_id.isdigit():
            return None  # los ids de pago de Mercado Pago son números: evita armar rutas raras
        r = self._pedir("GET", f"/v1/payments/{pago_id}")
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise ErrorPagos(f"Mercado Pago respondió {r.status_code} al consultar el pago", r.status_code)
        try:
            d = r.json()
            return PagoConsultado(str(d["id"]), str(d.get("status") or ""), str(d.get("external_reference") or ""),
                                  _centavos(d.get("transaction_amount")), str(d.get("currency_id") or ""))
        except (ValueError, KeyError) as e:
            raise ErrorPagos("Respuesta inesperada de Mercado Pago al consultar el pago", 502) from e
