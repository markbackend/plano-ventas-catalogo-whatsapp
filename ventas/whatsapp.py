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
import re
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

# BSUID (business-scoped user ID): "US.13491208655302741918" o, con portafolio padre, "ENT.US.xxx". Doc oficial:
# developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids (consultada 12-12-2026).
_BSUID = re.compile(r"^(ENT\.)?[A-Z]{2}\.[A-Za-z0-9]{1,128}$")


def es_bsuid(identificador: str) -> bool:
    """True si es un BSUID (usuario de WhatsApp sin teléfono visible) y no un número de teléfono."""
    return bool(_BSUID.fullmatch(str(identificador or "")))


def mostrar_contacto(identificador: str) -> str:
    """'+5491111111111' para un teléfono; 'usuario de WhatsApp US.123...' para un BSUID (no tiene link wa.me)."""
    identificador = str(identificador or "")
    return f"usuario de WhatsApp {identificador}" if es_bsuid(identificador) else f"+{identificador}"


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
            nombres = {}
            for c in valor.get("contacts") or []:
                if isinstance(c, dict):
                    for clave in (c.get("wa_id"), c.get("user_id")):
                        if clave:
                            nombres[clave] = (c.get("profile") or {}).get("name")
            for m in valor.get("messages") or []:
                if not isinstance(m, dict) or not m.get("id"):
                    continue
                # Desde abril de 2026 `from` puede faltar (usuarios con nombre de usuario): se usa el BSUID
                # (from_user_id) como identificador del cliente y se le responde con "recipient" (julio de 2026).
                telefono = m.get("from") or m.get("from_user_id")
                if not telefono or (not m.get("from") and not es_bsuid(str(telefono))):
                    log.warning("Mensaje %s sin teléfono ni BSUID válido: se ignora", m.get("id"))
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
    base = {"messaging_product": "whatsapp", "recipient_type": "individual"}
    if es_bsuid(salida.para):
        base["recipient"] = salida.para   # usuario sin teléfono: se envía al BSUID y sin "to"
    else:
        base["to"] = salida.para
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


# Qué significa cada código de error de Meta y qué hacer (doc: whatsapp/support/error-codes, consultada 12-12-2026).
_PERMISOS = ("el token no tiene permiso sobre este número. Arreglo: en business.facebook.com > Configuración > "
             "Usuarios del sistema, asigná la cuenta de WhatsApp (WABA) al usuario del sistema con control total y "
             "generá un token nuevo con whatsapp_business_messaging y whatsapp_business_management")
EXPLICACIONES = {
    0: "Meta no pudo autenticar el token. Arreglo: generá un token nuevo del usuario del sistema y ponelo en "
       "WHATSAPP_TOKEN",
    3: _PERMISOS, 10: _PERMISOS, 131005: _PERMISOS,
    4: "se pasó el límite de llamadas de la app. Arreglo: esperá unos minutos; si se repite, bajá la cantidad de "
       "envíos por minuto",
    80007: "se pasó el límite de la cuenta de WhatsApp. Arreglo: esperá unos minutos y revisá que no haya un bucle "
           "de envíos",
    100: "Meta no reconoce un dato del pedido (casi siempre WHATSAPP_PHONE_NUMBER_ID mal copiado o de otra cuenta). "
         "Arreglo: copiá el 'Identificador del número de teléfono' (no el número) de developers.facebook.com > tu app "
         "> WhatsApp > Configuración de la API y ponelo en WHATSAPP_PHONE_NUMBER_ID",
    190: "el token venció o es inválido (el de 'Configuración de la API' dura 24 h). Arreglo: creá un token "
         "permanente de un usuario del sistema en business.facebook.com > Configuración > Usuarios del sistema > "
         "Generar token, y ponelo en WHATSAPP_TOKEN",
    368: "la cuenta de WhatsApp está restringida por una política de Meta. Arreglo: revisá los avisos en "
         "business.facebook.com > Seguridad de la cuenta / WhatsApp Manager y pedí revisión",
    131031: "la cuenta de WhatsApp está bloqueada o restringida (o el PIN de dos pasos no coincide). Arreglo: "
            "revisá WhatsApp Manager > Estado de la cuenta",
    130429: "se llegó al máximo de mensajes por segundo del número. Arreglo: el bot reintenta solo; si se repite, "
            "repartí los envíos masivos en el tiempo",
    131056: "demasiados mensajes seguidos al mismo cliente. Arreglo: esperá unos segundos antes de volver a escribirle",
    131026: "no se pudo entregar: ese número no tiene WhatsApp, no aceptó los términos nuevos o usa una versión vieja. "
            "Arreglo: confirmá el número con el cliente",
    131030: "el número de prueba de Meta solo manda a destinatarios autorizados. Arreglo: en developers.facebook.com "
            "> tu app > WhatsApp > Configuración de la API, agregá ese teléfono en 'Para' y confirmalo con el código "
            "que le llega",
    131047: "pasaron más de 24 h desde el último mensaje del cliente: solo se puede mandar una plantilla aprobada. "
            "Arreglo: configurá PLANTILLA_ESTADO_PEDIDO / PLANTILLA_AVISO_DUENO con plantillas aprobadas",
    131062: "ese tipo de mensaje no se puede mandar a un usuario sin teléfono (BSUID). Arreglo: mandale un texto o "
            "pedile su número",
    132000: "la cantidad de variables no coincide con la plantilla aprobada. Arreglo: PLANTILLA_ESTADO_PEDIDO lleva "
            "exactamente 2 variables ({{1}} pedido y {{2}} estado) y PLANTILLA_AVISO_DUENO exactamente 1 ({{1}})",
    132001: "la plantilla no existe en ese idioma o todavía no está aprobada. Arreglo: en WhatsApp Manager > "
            "Plantillas copiá el nombre exacto (minúsculas y guiones bajos) y el idioma (ej. es_AR) a las variables "
            "PLANTILLA_* e IDIOMA_PLANTILLAS",
    132015: "la plantilla está pausada por baja calidad. Arreglo: editala en WhatsApp Manager o creá otra y cambiá "
            "el nombre en PLANTILLA_*",
    132016: "la plantilla quedó deshabilitada para siempre por baja calidad. Arreglo: creá una plantilla nueva y "
            "poné su nombre en PLANTILLA_*",
    133010: "el número no está registrado en la API de WhatsApp. Arreglo: terminá el registro del número en "
            "WhatsApp Manager > Números de teléfono (verificación por SMS y PIN de dos pasos)",
}


def explicar_error(codigo) -> str:
    """Explicación en castellano y paso exacto para arreglar un código de error de Meta ('' si no se conoce)."""
    try:
        codigo = int(codigo)
    except (TypeError, ValueError):
        return ""
    if 200 <= codigo <= 299:
        return _PERMISOS
    return EXPLICACIONES.get(codigo, "")


class ErrorWhatsApp(Exception):
    def __init__(self, mensaje: str, status: int | None = None, codigo: int | None = None):
        super().__init__(mensaje)
        self.status, self.codigo = status, codigo

    @property
    def explicacion(self) -> str:
        return explicar_error(self.codigo)

    def __str__(self) -> str:
        base = super().__str__()
        explicacion = self.explicacion
        return f"{base} -> {explicacion}" if explicacion else base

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
