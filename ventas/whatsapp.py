"""WhatsApp Cloud API (Meta): leer avisos del webhook, validar la firma y enviar textos, imágenes, botones, listas y
plantillas.

Copiado de plano-turnos-whatsapp y ampliado con imágenes (foto del producto) y mensajes `order` (carrito armado con
el catálogo nativo de WhatsApp). `ClienteWhatsApp` habla con Meta; `ClienteFalso` tiene la misma interfaz y guarda
lo que habría enviado (demo, pruebas y uso sin cuenta de Meta).
"""

import hashlib
import hmac
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

log = logging.getLogger("ventas.whatsapp")

# Límites de la documentación oficial (ver APRENDIZAJE.md)
MAX_BOTONES, MAX_TITULO_BOTON = 3, 20
MAX_FILAS_LISTA, MAX_TITULO_FILA, MAX_DESC_FILA, MAX_TITULO_SECCION, MAX_BOTON_LISTA = 10, 24, 72, 24, 20
MAX_CUERPO_INTERACTIVO, MAX_TEXTO, MAX_CAPTION = 1024, 4096, 1024
MAX_ITEMS_ORDEN = 100


# ---------------------------------------------------------------------- entrantes
@dataclass(frozen=True)
class ItemOrden:
    """Un renglón de un mensaje `order`. El precio que manda WhatsApp NO se usa (se toma el del catálogo propio)."""
    sku: str
    cantidad: int


@dataclass(frozen=True)
class Entrante:
    id: str
    telefono: str
    texto: str
    opcion_id: str | None = None      # id de la fila o botón elegido
    tipo: str = "text"                # text, interactive, button, order, audio, image...
    nombre: str | None = None
    contexto_id: str | None = None
    fecha: datetime | None = None
    orden: tuple[ItemOrden, ...] = ()


def firma_valida(cuerpo: bytes, firma: str | None, app_secret: str) -> bool:
    """X-Hub-Signature-256 = 'sha256=' + HMAC-SHA256(cuerpo crudo, app secret). Se comparan bytes."""
    if not app_secret or not firma:
        return False
    esperada = ("sha256=" + hmac.new(app_secret.encode(), cuerpo, hashlib.sha256).hexdigest()).encode()
    return hmac.compare_digest(firma.strip().encode("utf-8", "replace"), esperada)


def _leer_orden(m: dict) -> tuple[str, tuple[ItemOrden, ...]]:
    orden = m.get("order") or {}
    items = []
    for p in (orden.get("product_items") or [])[:MAX_ITEMS_ORDEN]:
        if not isinstance(p, dict):
            continue
        sku = str(p.get("product_retailer_id") or "").strip()[:64]
        try:
            cantidad = int(p.get("quantity") or 0)
        except (TypeError, ValueError):
            continue
        if sku and cantidad > 0:
            items.append(ItemOrden(sku, cantidad))
    return str(orden.get("text") or ""), tuple(items)


def leer_mensajes(aviso: dict) -> list[Entrante]:
    """Saca los mensajes de un aviso del webhook. Ignora los estados (sent, delivered, read) y lo que no entiende."""
    mensajes: list[Entrante] = []
    if not isinstance(aviso, dict):
        return mensajes
    for entrada in aviso.get("entry") or []:
        for cambio in (entrada or {}).get("changes") or []:
            valor = (cambio or {}).get("value") or {}
            nombres = {c.get("wa_id"): (c.get("profile") or {}).get("name")
                       for c in valor.get("contacts") or [] if isinstance(c, dict)}
            for m in valor.get("messages") or []:
                if not isinstance(m, dict) or not m.get("id"):
                    continue
                telefono = m.get("from")
                if not telefono:
                    log.warning("Mensaje %s sin teléfono (from_user_id=%s): no se puede responder", m.get("id"),
                                m.get("from_user_id"))
                    continue
                tipo = str(m.get("type") or "desconocido")
                texto, opcion, orden = "", None, ()
                if tipo == "text":
                    texto = str((m.get("text") or {}).get("body") or "")
                elif tipo == "interactive":
                    inter = m.get("interactive") or {}
                    respuesta = inter.get("button_reply") or inter.get("list_reply") or {}
                    texto, opcion = str(respuesta.get("title") or ""), respuesta.get("id")
                elif tipo == "button":
                    boton = m.get("button") or {}
                    texto, opcion = str(boton.get("text") or ""), boton.get("payload") or boton.get("text")
                elif tipo == "order":
                    texto, orden = _leer_orden(m)
                try:
                    fecha = datetime.fromtimestamp(int(m.get("timestamp") or 0), tz=timezone.utc)
                except (TypeError, ValueError, OverflowError):
                    fecha = None
                mensajes.append(Entrante(
                    id=str(m["id"]), telefono=str(telefono), texto=texto[:MAX_TEXTO],
                    opcion_id=str(opcion)[:256] if opcion else None, tipo=tipo, nombre=nombres.get(telefono),
                    contexto_id=(m.get("context") or {}).get("id"), fecha=fecha, orden=orden))
    return mensajes


# ---------------------------------------------------------------------- salientes
@dataclass(frozen=True)
class Texto:
    para: str
    texto: str


@dataclass(frozen=True)
class Imagen:
    para: str
    url: str
    texto: str = ""


@dataclass(frozen=True)
class Botones:
    para: str
    texto: str
    botones: tuple[tuple[str, str], ...]   # (id, título)


@dataclass(frozen=True)
class Fila:
    id: str
    titulo: str
    descripcion: str = ""


@dataclass(frozen=True)
class Lista:
    para: str
    texto: str
    boton: str
    filas: tuple[Fila, ...]
    titulo_seccion: str = "Opciones"


@dataclass(frozen=True)
class Plantilla:
    para: str
    nombre: str
    idioma: str
    parametros: tuple[str, ...] = field(default_factory=tuple)


Salida = Texto | Imagen | Botones | Lista | Plantilla


def _cortar(texto: str, maximo: int) -> str:
    texto = " ".join(str(texto).split()) if maximo <= 72 else str(texto)
    return texto if len(texto) <= maximo else texto[: maximo - 1].rstrip() + "…"


def cuerpo_de(salida: Salida) -> dict:
    """Arma el JSON exacto que pide la Cloud API, respetando los límites de caracteres."""
    base = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": salida.para}
    if isinstance(salida, Texto):
        return {**base, "type": "text", "text": {"preview_url": False, "body": _cortar(salida.texto, MAX_TEXTO)}}
    if isinstance(salida, Imagen):
        if not salida.url.startswith("https://"):
            raise ValueError("La foto tiene que ser una URL https pública")
        imagen = {"link": salida.url}
        if salida.texto:
            imagen["caption"] = _cortar(salida.texto, MAX_CAPTION)
        return {**base, "type": "image", "image": imagen}
    if isinstance(salida, Botones):
        if not 1 <= len(salida.botones) <= MAX_BOTONES:
            raise ValueError(f"Un mensaje con botones lleva entre 1 y {MAX_BOTONES} botones")
        return {**base, "type": "interactive", "interactive": {
            "type": "button",
            "body": {"text": _cortar(salida.texto, MAX_CUERPO_INTERACTIVO)},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i[:256], "title": _cortar(t, MAX_TITULO_BOTON)}}
                                   for i, t in salida.botones]}}}
    if isinstance(salida, Lista):
        if not 1 <= len(salida.filas) <= MAX_FILAS_LISTA:
            raise ValueError(f"Una lista lleva entre 1 y {MAX_FILAS_LISTA} filas")
        filas = []
        for f in salida.filas:
            fila = {"id": f.id[:200], "title": _cortar(f.titulo, MAX_TITULO_FILA)}
            if f.descripcion:
                fila["description"] = _cortar(f.descripcion, MAX_DESC_FILA)
            filas.append(fila)
        return {**base, "type": "interactive", "interactive": {
            "type": "list",
            "body": {"text": _cortar(salida.texto, MAX_TEXTO)},
            "action": {"button": _cortar(salida.boton, MAX_BOTON_LISTA),
                       "sections": [{"title": _cortar(salida.titulo_seccion, MAX_TITULO_SECCION), "rows": filas}]}}}
    if isinstance(salida, Plantilla):
        plantilla: dict = {"name": salida.nombre, "language": {"code": salida.idioma}}
        if salida.parametros:
            # Meta rechaza parámetros vacíos o con saltos de línea / tabs / más de 4 espacios seguidos.
            plantilla["components"] = [{"type": "body", "parameters": [
                {"type": "text", "text": " ".join(str(p).split()) or "-"} for p in salida.parametros]}]
        return {**base, "type": "template", "template": plantilla}
    raise TypeError(f"Tipo de salida desconocido: {type(salida).__name__}")


def resumen(salida: Salida) -> str:
    """Texto legible de una salida (para el log, la demo y el simulador)."""
    if isinstance(salida, Texto):
        return salida.texto
    if isinstance(salida, Imagen):
        return f"[foto {salida.url}]" + (f"\n{salida.texto}" if salida.texto else "")
    if isinstance(salida, Botones):
        return f"{salida.texto}\n" + "  ".join(f"[{t}]" for _, t in salida.botones)
    if isinstance(salida, Lista):
        filas = "\n".join(f"   - {f.titulo}" + (f" ({f.descripcion})" if f.descripcion else "") for f in salida.filas)
        return f"{salida.texto}\n  <{salida.boton}>\n{filas}"
    return f"[plantilla {salida.nombre}] " + " | ".join(salida.parametros)


class ErrorWhatsApp(Exception):
    def __init__(self, mensaje: str, status: int | None = None, codigo: int | None = None):
        super().__init__(mensaje)
        self.status, self.codigo = status, codigo

    @property
    def fuera_de_ventana(self) -> bool:
        # 131047: pasaron más de 24 h desde el último mensaje del cliente (se compara el número, no el texto).
        return self.codigo == 131047


REINTENTABLES = {429, 500, 502, 503, 504}


class ClienteWhatsApp:
    """Envía por la Cloud API con timeout, un solo cliente HTTP reutilizado y reintentos con backoff + jitter."""

    def __init__(self, token: str, phone_number_id: str, api_version: str = "v27.0",
                 graph_url: str = "https://graph.facebook.com", http: httpx.Client | None = None,
                 intentos: int = 3, dormir=time.sleep):
        self.url = f"{graph_url.rstrip('/')}/{api_version}/{phone_number_id}/messages"
        self.http = http or httpx.Client(timeout=httpx.Timeout(15, connect=5))
        self.encabezados = {"Authorization": f"Bearer {token}"}
        self.intentos, self.dormir = intentos, dormir

    def enviar(self, salida: Salida) -> str | None:
        cuerpo = cuerpo_de(salida)
        for intento in range(self.intentos):
            ultimo = intento == self.intentos - 1
            try:
                r = self.http.post(self.url, json=cuerpo, headers=self.encabezados)
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                log.warning("Error de red enviando a %s (intento %d): %s", salida.para, intento + 1, e)
                if ultimo:
                    raise ErrorWhatsApp(f"Sin conexión con WhatsApp: {e}") from e
                self.dormir(random.uniform(0, min(8.0, 0.5 * 2 ** intento)))
                continue
            if r.status_code < 400:
                try:
                    return ((r.json().get("messages") or [{}])[0]).get("id")
                except ValueError:
                    return None
            codigo, detalle = None, r.text[:300]
            try:
                error = r.json().get("error") or {}
                codigo, detalle = error.get("code"), error.get("message") or detalle
            except ValueError:
                pass
            log.warning("WhatsApp respondió %s (código %s) al enviar a %s: %s", r.status_code, codigo, salida.para, detalle)
            if r.status_code not in REINTENTABLES or ultimo:
                raise ErrorWhatsApp(f"WhatsApp rechazó el mensaje ({r.status_code}): {detalle}", r.status_code, codigo)
            espera = r.headers.get("Retry-After", "")
            self.dormir(min(float(espera), 30.0) if espera.isdigit() else random.uniform(0, min(8.0, 0.5 * 2 ** intento)))
        return None


class ClienteFalso:
    """Misma interfaz que ClienteWhatsApp: no envía nada, guarda las salidas. `fallar` simula errores de Meta."""

    def __init__(self):
        self.enviados: list[tuple[str, Salida]] = []
        self.fallar: ErrorWhatsApp | None = None
        self.fallar_solo_texto = False  # True: falla el texto pero no la plantilla (simula la ventana cerrada)

    def enviar(self, salida: Salida) -> str:
        cuerpo_de(salida)  # valida límites igual que el real
        if self.fallar and not (self.fallar_solo_texto and isinstance(salida, Plantilla)):
            raise self.fallar
        wamid = f"wamid.falso.{len(self.enviados) + 1}"
        self.enviados.append((wamid, salida))
        log.info("[sin enviar] a %s: %s", salida.para, resumen(salida).replace("\n", " / ")[:200])
        return wamid

    def para(self, telefono: str) -> list[Salida]:
        return [s for _, s in self.enviados if s.para == telefono]
