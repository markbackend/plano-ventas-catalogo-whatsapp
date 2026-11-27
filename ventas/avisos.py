"""Avisos al dueño (pedido pagado, pase a una persona, algo raro con un pago) y al cliente (cambios de estado).

WhatsApp solo deja mandar texto libre dentro de las 24 h desde el último mensaje de esa persona. Fuera de esa ventana
Meta responde el error 131047 y hay que usar una plantilla aprobada (si está configurada). Por eso el dueño puede
recibir los avisos también por un webhook (n8n, Make, Zapier, Slack) y siempre los ve en el panel.
"""

import logging
from collections import deque
from datetime import datetime

import httpx

from .tiempo import a_texto
from .whatsapp import ErrorWhatsApp, Plantilla, Texto

log = logging.getLogger("ventas.avisos")


class Avisos:
    def __init__(self, cliente, dueno_telefono: str = "", webhook_url: str = "", plantilla_dueno: str = "",
                 plantilla_estado: str = "", idioma: str = "es_AR", http: httpx.Client | None = None):
        self.cliente = cliente
        self.dueno_telefono, self.webhook_url = dueno_telefono, webhook_url
        self.plantilla_dueno, self.plantilla_estado, self.idioma = plantilla_dueno, plantilla_estado, idioma
        self._http = http
        # Los últimos avisos por webhook, para la demo y las pruebas (con tope: el servidor queda prendido meses).
        self.enviados_webhook: deque[dict] = deque(maxlen=100)

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=httpx.Timeout(10, connect=5))
        return self._http

    def _whatsapp(self, telefono: str, texto: str, plantilla: str, parametros: tuple[str, ...]) -> str:
        """'texto', 'plantilla', 'sin_aviso' (ventana cerrada y sin plantilla) o 'error'. Nunca lanza."""
        try:
            self.cliente.enviar(Texto(telefono, texto))
            return "texto"
        except ErrorWhatsApp as e:
            if not e.fuera_de_ventana:
                log.error("No se pudo avisar a %s: %s", telefono, e)
                return "error"
        except ValueError as e:
            log.error("Aviso inválido para %s: %s", telefono, e)
            return "error"
        if not plantilla:
            log.warning("Ventana de 24 h cerrada con %s y sin plantilla configurada: no se avisó", telefono)
            return "sin_aviso"
        try:
            self.cliente.enviar(Plantilla(telefono, plantilla, self.idioma, parametros))
            return "plantilla"
        except (ErrorWhatsApp, ValueError) as e:
            log.error("Falló también la plantilla %s para %s: %s", plantilla, telefono, e)
            return "error"

    def al_dueno(self, evento: str, texto: str, ahora: datetime, pedido: dict | None = None) -> dict:
        resultado = {"whatsapp": "no_configurado", "webhook": "no_configurado"}
        if self.dueno_telefono:
            # Plantilla del dueño: un parámetro con el texto en una sola línea (Meta no acepta saltos de línea).
            resultado["whatsapp"] = self._whatsapp(self.dueno_telefono, texto, self.plantilla_dueno,
                                                   (" ".join(texto.split())[:900],))
        if self.webhook_url:
            carga = {"evento": evento, "texto": texto, "fecha": a_texto(ahora)}
            if pedido:
                carga["pedido"] = {k: pedido.get(k) for k in ("id", "estado", "telefono", "nombre_cliente", "entrega",
                                                               "direccion", "total_centavos", "moneda", "falta_stock",
                                                               "revisar")}
                carga["pedido"]["items"] = [{k: i[k] for k in ("sku", "descripcion", "cantidad",
                                                              "precio_unitario_centavos")}
                                            for i in pedido.get("items", [])]
            try:
                r = self.http.post(self.webhook_url, json=carga)
                resultado["webhook"] = "ok" if r.status_code < 400 else f"error {r.status_code}"
            except httpx.HTTPError as e:
                log.error("No se pudo llamar al webhook de avisos: %s", e)
                resultado["webhook"] = "error"
            self.enviados_webhook.append(carga)
        if resultado["whatsapp"] in ("error", "sin_aviso"):
            log.warning("El dueño no recibió por WhatsApp el aviso '%s' (%s): queda en el panel", evento,
                        resultado["whatsapp"])
        return resultado

    def al_cliente(self, telefono: str, texto: str, parametros_plantilla: tuple[str, ...]) -> str:
        return self._whatsapp(telefono, texto, self.plantilla_estado, parametros_plantilla)
