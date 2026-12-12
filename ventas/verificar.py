"""Primera conexión real: revisa el .env del cliente contra Meta y Mercado Pago SIN cambiar nada.

    .venv/Scripts/python.exe -m ventas.verificar            (usa el .env de la carpeta)
    .venv/Scripts/python.exe -m ventas.verificar --env otro.env

Solo hace pedidos de LECTURA (GET): el número de WhatsApp, el token, las plantillas, la suscripción del webhook,
la cuenta de Mercado Pago y, si el servidor ya está publicado, /salud y la verificación del webhook. No manda
mensajes ni crea nada. Cada línea dice OK, FALTA (no va a andar; trae el paso exacto) o AVISO (anda, pero ojo).
Sale con código 1 si hay alguna FALTA. Nunca muestra el token.

Formatos según la documentación oficial (consultada 12-12-2026):
- GET /{phone-number-id}?fields=...   developers.facebook.com/docs/graph-api/reference/whatsapp-business-phone-number
- GET /debug_token?input_token=...    developers.facebook.com/docs/graph-api/reference/debug_token
- GET /{waba-id}/message_templates    developers.facebook.com/docs/graph-api/reference/whats-app-business-account/message_templates
- GET /{waba-id}/subscribed_apps      developers.facebook.com/docs/graph-api/reference/whats-app-business-account/subscribed_apps
- GET /users/me (Mercado Pago)        mercadopago.com.ar/developers/es/reference
- Códigos de error                     developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes
"""

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import catalogo as cat
from . import negocio as negocio_mod
from .config import RAIZ, Config, revisar_entorno
from .whatsapp import explicar_error

# Cuántas variables manda el código en cada plantilla (ver avisos.py y tienda.py).
VARIABLES_PLANTILLA = {"PLANTILLA_ESTADO_PEDIDO": 2, "PLANTILLA_AVISO_DUENO": 1}
SITIO_MONEDA = {"MLA": "ARS", "MLU": "UYU", "MLC": "CLP", "MLM": "MXN", "MCO": "COP", "MPE": "PEN", "MLB": "BRL"}
PERMISO_TOKEN = ("Arreglo: en business.facebook.com > Configuración > Usuarios del sistema > tu usuario > Generar "
                 "token, marcá {permiso} y pegá el token nuevo en WHATSAPP_TOKEN")


@dataclass
class Informe:
    lineas: list[tuple[str, str]] = field(default_factory=list)
    secretos: tuple[str, ...] = ()

    def _agregar(self, nivel: str, texto: str) -> None:
        for secreto in self.secretos:
            if secreto and len(secreto) >= 6:
                texto = texto.replace(secreto, "***")
        self.lineas.append((nivel, texto))

    def ok(self, texto: str) -> None:
        self._agregar("OK", texto)

    def falta(self, texto: str) -> None:
        self._agregar("FALTA", texto)

    def aviso(self, texto: str) -> None:
        self._agregar("AVISO", texto)

    @property
    def faltas(self) -> int:
        return sum(1 for n, _ in self.lineas if n == "FALTA")

    @property
    def avisos(self) -> int:
        return sum(1 for n, _ in self.lineas if n == "AVISO")

    def texto(self) -> str:
        cuerpo = "\n".join(f"{nivel:<6}{texto}" for nivel, texto in self.lineas)
        if self.faltas:
            final = f"\nResultado: {self.faltas} cosa(s) por arreglar y {self.avisos} aviso(s). Arreglá las FALTA y " \
                    "volvé a correr este comando."
        else:
            final = f"\nResultado: todo lo que se puede revisar sin mandar mensajes está bien ({self.avisos} " \
                    "aviso(s)). Siguiente paso: mandarle un mensaje al número y hacer una compra de prueba."
        return cuerpo + final


class _Graph:
    """GET a la Graph API con el token en el encabezado. Devuelve (datos, error) y nunca lanza."""

    def __init__(self, config: Config, http: httpx.Client):
        self.base = f"{config.graph_url.rstrip('/')}/{config.api_version}"
        self.http = http
        self.encabezados = {"Authorization": f"Bearer {config.token}"}

    def get(self, ruta: str, **params) -> tuple[dict | None, dict | None]:
        try:
            r = self.http.get(f"{self.base}/{ruta.lstrip('/')}", params=params, headers=self.encabezados)
        except httpx.HTTPError as e:
            return None, {"code": None, "message": f"sin conexión con graph.facebook.com ({type(e).__name__})"}
        try:
            datos = r.json()
        except ValueError:
            datos = {}
        if r.status_code >= 400 or (isinstance(datos, dict) and "error" in datos):
            error = (datos.get("error") if isinstance(datos, dict) else None) or {}
            return None, {"code": error.get("code"), "subcode": error.get("error_subcode"),
                          "message": error.get("message") or f"HTTP {r.status_code}"}
        return (datos if isinstance(datos, dict) else {}), None


def _error_meta(error: dict) -> str:
    explicacion = explicar_error(error.get("code"))
    codigo = f" (código {error['code']})" if error.get("code") is not None else ""
    return f"Meta respondió{codigo}: {error.get('message')}" + (f". Qué pasa: {explicacion}" if explicacion else "")


def _revisar_numero(graph: _Graph, config: Config, informe: Informe) -> bool:
    datos, error = graph.get(config.phone_number_id, fields="display_phone_number,verified_name,quality_rating,"
                                                            "code_verification_status,name_status")
    if error:
        informe.falta(f"Número de WhatsApp (WHATSAPP_PHONE_NUMBER_ID): {_error_meta(error)}")
        return False
    informe.ok(f"Número de WhatsApp: {datos.get('display_phone_number', '?')} "
               f"({datos.get('verified_name') or 'sin nombre visible'})")
    calidad = str(datos.get("quality_rating") or "").upper()
    if calidad in ("RED", "YELLOW"):
        informe.aviso(f"La calidad del número está en {calidad}: Meta puede limitar los envíos. Revisá las quejas "
                      "en WhatsApp Manager > Números de teléfono > Calidad")
    verificacion = str(datos.get("code_verification_status") or "").upper()
    if verificacion and verificacion != "VERIFIED":
        informe.aviso(f"El número figura {verificacion} (no verificado). Arreglo: en WhatsApp Manager > Números "
                      "de teléfono, verificalo con el código por SMS o llamada")
    nombre = str(datos.get("name_status") or "").upper()
    if nombre and nombre not in ("APPROVED", "AVAILABLE_WITHOUT_REVIEW"):
        informe.aviso(f"El nombre visible está {nombre}: hasta que Meta lo apruebe, el número puede tener límites "
                      "de envío. Se ve en WhatsApp Manager > Números de teléfono")
    return True


def _revisar_token(graph: _Graph, config: Config, informe: Informe) -> list[str]:
    """Permisos y vencimiento del token. Devuelve los ids de WABA que el token puede administrar."""
    datos, error = graph.get("debug_token", input_token=config.token)
    if error:
        informe.aviso(f"No se pudieron leer los permisos del token ({_error_meta(error)}). No es grave si el "
                      "número respondió OK; las plantillas se revisan solo si ponés WHATSAPP_WABA_ID")
        return []
    d = datos.get("data") or {}
    if d.get("is_valid") is False:
        informe.falta("El token no es válido o venció. " + explicar_error(190))
        return []
    permisos = set(d.get("scopes") or [])
    if "whatsapp_business_messaging" not in permisos:
        informe.falta("El token no tiene el permiso whatsapp_business_messaging (sin él no manda mensajes). "
                      + PERMISO_TOKEN.format(permiso="whatsapp_business_messaging"))
    if "whatsapp_business_management" not in permisos:
        informe.aviso("El token no tiene whatsapp_business_management (no se pueden revisar las plantillas). "
                      + PERMISO_TOKEN.format(permiso="whatsapp_business_management"))
    if permisos >= {"whatsapp_business_messaging", "whatsapp_business_management"}:
        informe.ok("Token con permisos whatsapp_business_messaging y whatsapp_business_management")
    vence = d.get("expires_at")
    if vence in (0, None):
        informe.ok("El token no vence (usuario del sistema)")
    else:
        try:
            fecha = datetime.fromtimestamp(int(vence), tz=timezone.utc).strftime("%d-%m-%Y %H:%M UTC")
        except (TypeError, ValueError, OverflowError):
            fecha = str(vence)
        informe.falta(f"El token vence el {fecha} (es temporal: el bot deja de andar ese día). " + explicar_error(190))
    wabas: list[str] = []
    for g in d.get("granular_scopes") or []:
        if isinstance(g, dict) and g.get("scope") in ("whatsapp_business_management", "whatsapp_business_messaging"):
            for i in g.get("target_ids") or []:
                if str(i) not in wabas:
                    wabas.append(str(i))
    return wabas


def _variables(texto: str) -> tuple[set[str], bool]:
    """{{1}}, {{2}}... de un texto de plantilla. El segundo valor es True si usa variables con nombre."""
    encontradas = set(re.findall(r"\{\{\s*([^}\s]+)\s*\}\}", texto or ""))
    return encontradas, any(not v.isdigit() for v in encontradas)


def _revisar_plantillas(graph: _Graph, config: Config, waba: str, informe: Informe) -> None:
    configuradas = {"PLANTILLA_ESTADO_PEDIDO": config.plantilla_estado, "PLANTILLA_AVISO_DUENO": config.plantilla_dueno}
    for variable, nombre in configuradas.items():
        esperadas = VARIABLES_PLANTILLA[variable]
        if not nombre:
            quien = "al cliente" if variable == "PLANTILLA_ESTADO_PEDIDO" else "al dueño"
            informe.aviso(f"{variable} vacía: si pasaron más de 24 h desde el último mensaje, no se le avisa {quien} "
                          f"por WhatsApp (queda en el panel). Si lo quiere: plantilla Utility con {esperadas} "
                          "variable(s)")
            continue
        datos, error = graph.get(f"{waba}/message_templates", name=nombre,
                                 fields="name,status,language,components", limit=100)
        if error:
            informe.falta(f"{variable}: no se pudieron leer las plantillas. {_error_meta(error)}")
            continue
        todas = [p for p in datos.get("data") or [] if isinstance(p, dict) and p.get("name") == nombre]
        if not todas:
            informe.falta(f"{variable}={nombre}: no existe esa plantilla en la cuenta. Arreglo: creala en WhatsApp "
                          f"Manager > Plantillas (categoría Utility, {esperadas} variable(s)) o poné el nombre exacto "
                          "de una que exista")
            continue
        plantilla = next((p for p in todas if p.get("language") == config.idioma_plantillas), None)
        if plantilla is None:
            idiomas = sorted({str(p.get("language")) for p in todas})
            informe.falta(f"{variable}={nombre}: existe en {', '.join(idiomas)} pero no en {config.idioma_plantillas}. "
                          f"Arreglo: poné IDIOMA_PLANTILLAS={idiomas[0]}")
            continue
        estado = str(plantilla.get("status") or "").upper()
        if estado != "APPROVED":
            pasos = {"PENDING": "esperá la aprobación de Meta (suele tardar minutos, a veces horas)",
                     "REJECTED": "mirá el motivo en WhatsApp Manager > Plantillas, corregila y mandala de nuevo",
                     "PAUSED": "está pausada por baja calidad: editala o creá otra",
                     "DISABLED": "quedó deshabilitada: creá una nueva y cambiá el nombre en " + variable}
            informe.falta(f"{variable}={nombre} está {estado or 'sin estado'}. Arreglo: "
                          + pasos.get(estado, "revisala en WhatsApp Manager > Plantillas"))
            continue
        cuerpo = next((c for c in plantilla.get("components") or []
                       if isinstance(c, dict) and str(c.get("type")).upper() == "BODY"), {})
        variables, con_nombre = _variables(str(cuerpo.get("text") or ""))
        if con_nombre:
            informe.falta(f"{variable}={nombre} usa variables con nombre ({', '.join(sorted(variables))}); el "
                          f"sistema manda variables numeradas. Arreglo: creá la plantilla con "
                          + " y ".join(f"{{{{{i}}}}}" for i in range(1, esperadas + 1)))
        elif len(variables) != esperadas:
            informe.falta(f"{variable}={nombre} tiene {len(variables)} variable(s) en el cuerpo y el sistema manda "
                          f"{esperadas} (Meta la rechazaría con el error 132000). Arreglo: usá una plantilla con "
                          + " y ".join(f"{{{{{i}}}}}" for i in range(1, esperadas + 1)))
        else:
            informe.ok(f"{variable}={nombre} ({config.idioma_plantillas}) aprobada, con {esperadas} variable(s)")


def _revisar_suscripcion(graph: _Graph, waba: str, informe: Informe) -> None:
    datos, error = graph.get(f"{waba}/subscribed_apps")
    if error:
        informe.aviso(f"No se pudo ver si la app recibe los mensajes de la cuenta. {_error_meta(error)}")
        return
    apps = [a for a in datos.get("data") or [] if isinstance(a, dict)]
    if not apps:
        informe.falta("Ninguna app está suscrita a la cuenta de WhatsApp: los mensajes de los clientes NO llegan al "
                      "webhook. Arreglo: en developers.facebook.com > tu app > WhatsApp > Configuración > Webhook, "
                      "tocá 'Administrar' y suscribí el campo messages")
        return
    nombres = [str((a.get("whatsapp_business_api_data") or {}).get("name") or "?") for a in apps]
    informe.ok(f"La cuenta de WhatsApp manda los mensajes a: {', '.join(nombres)}")


def _revisar_mercadopago(config: Config, http: httpx.Client, informe: Informe, moneda: str | None) -> None:
    if config.pagos_modo != "mercadopago":
        informe.aviso("PAGOS_MODO=simulado: los links de pago no cobran. Para cobrar de verdad poné "
                      "PAGOS_MODO=mercadopago y MP_ACCESS_TOKEN")
        return
    if not config.mp_access_token:
        informe.falta("MP_ACCESS_TOKEN vacío. Arreglo: Mercado Pago > Tus integraciones > tu aplicación > "
                      "Credenciales de prueba > Access Token")
        return
    try:
        r = http.get(f"{config.mp_api_url}/users/me", headers={"Authorization": f"Bearer {config.mp_access_token}"})
    except httpx.HTTPError as e:
        informe.falta(f"Mercado Pago: sin conexión con api.mercadopago.com ({type(e).__name__})")
        return
    if r.status_code in (401, 403):
        informe.falta("MP_ACCESS_TOKEN no es válido (Mercado Pago respondió 401). Arreglo: copiá de nuevo el "
                      "'Access Token' de Tus integraciones > tu aplicación > Credenciales (no la Public Key)")
        return
    if r.status_code >= 400:
        informe.falta(f"Mercado Pago respondió {r.status_code} al revisar la cuenta. Probá de nuevo en un rato")
        return
    try:
        cuenta = r.json()
    except ValueError:
        cuenta = {}
    prueba = config.mp_access_token.startswith("TEST-")
    informe.ok(f"Mercado Pago: cuenta {cuenta.get('nickname') or cuenta.get('id') or '?'} "
               f"({cuenta.get('site_id') or 'sitio ?'}), credenciales de {'PRUEBA' if prueba else 'producción'}")
    if prueba:
        informe.aviso("Mercado Pago con credenciales de prueba: hacé una compra con tarjeta de prueba y después "
                      "cambiá a las de producción (APP_USR-...)")
    sitio_moneda = SITIO_MONEDA.get(str(cuenta.get("site_id") or ""))
    if moneda and sitio_moneda and sitio_moneda != moneda:
        informe.falta(f"La cuenta de Mercado Pago es de {cuenta.get('site_id')} (cobra en {sitio_moneda}) y "
                      f"negocio.json dice moneda {moneda}. Arreglo: poné \"moneda\": \"{sitio_moneda}\" en negocio.json")
    if not config.mp_webhook_secret:
        informe.falta("MP_WEBHOOK_SECRET vacío: se rechazan todos los avisos de pago. Arreglo: Tus integraciones > "
                      "tu aplicación > Webhooks > Configurar notificaciones, evento Pagos, URL "
                      f"{config.url_publica}/pagos/webhook, y copiá la clave secreta")


def _revisar_servidor(config: Config, http: httpx.Client, informe: Informe) -> None:
    """Si el servidor ya está publicado: /salud y la verificación del webhook (lo mismo que hace Meta)."""
    if not config.url_publica.startswith("https://"):
        informe.aviso(f"URL_PUBLICA={config.url_publica}: Meta y Mercado Pago necesitan una URL https pública "
                      "(para probar: un túnel con cloudflared o ngrok)")
        return
    try:
        r = http.get(f"{config.url_publica}/salud")
    except httpx.HTTPError as e:
        informe.aviso(f"El servidor no responde en {config.url_publica} ({type(e).__name__}). Si todavía no lo "
                      "publicaste, está bien; si ya está, revisá que esté prendido")
        return
    if r.status_code != 200:
        informe.aviso(f"{config.url_publica}/salud respondió {r.status_code}: ¿es la URL de este servidor?")
        return
    informe.ok(f"El servidor responde en {config.url_publica}")
    if config.verify_token:
        try:
            r = http.get(f"{config.url_publica}/webhook", params={"hub.mode": "subscribe", "hub.challenge": "1234",
                                                                  "hub.verify_token": config.verify_token})
        except httpx.HTTPError:
            return
        if r.status_code == 200 and r.text.strip() == "1234":
            informe.ok(f"Webhook listo para registrar en Meta: {config.url_publica}/webhook")
        else:
            informe.falta(f"{config.url_publica}/webhook no acepta el WHATSAPP_VERIFY_TOKEN de este .env (respondió "
                          f"{r.status_code}). Arreglo: usá el mismo .env en el servidor y reinicialo")


def verificar(config: Config, http: httpx.Client | None = None, raiz: Path = RAIZ) -> Informe:
    """Corre todas las revisiones de solo lectura y devuelve el informe (no imprime)."""
    informe = Informe(secretos=(config.token, config.mp_access_token, config.app_secret, config.mp_webhook_secret,
                                config.admin_clave, config.verify_token))
    propio = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(15, connect=5))
    try:
        # 1. Datos del negocio y catálogo (sin red salvo que el catálogo sea una planilla de Google)
        moneda = None
        try:
            negocio = negocio_mod.cargar(config.negocio)
            moneda = negocio.moneda
            informe.ok(f"negocio.json: {negocio.nombre} ({negocio.moneda})")
        except negocio_mod.ErrorNegocio as e:
            informe.falta(str(e))
        try:
            lectura = cat.leer_csv(cat.descargar(config.catalogo_origen, raiz, http))
            informe.ok(f"Catálogo: {len(lectura.filas)} variante(s) desde {config.catalogo_origen}")
            for error in lectura.errores[:15]:
                informe.aviso(f"Catálogo: {error}")
            if len(lectura.errores) > 15:
                informe.aviso(f"Catálogo: {len(lectura.errores) - 15} error(es) más (se ven en el panel > Catálogo)")
            fotos = sum(1 for f in lectura.filas if "example.com" in f.foto)
            if fotos:
                informe.aviso(f"Catálogo: {fotos} foto(s) apuntan a example.com (son del ejemplo). Poné links https "
                              "públicos reales o dejá la columna vacía")
        except cat.ErrorCatalogo as e:
            informe.falta(f"Catálogo ({config.catalogo_origen}): {e}")
        # 2. Variables que faltan
        if not config.app_secret:
            informe.falta("WHATSAPP_APP_SECRET vacío: se rechazan todos los mensajes. Arreglo: developers.facebook.com "
                          "> tu app > Configuración > Básica > Clave secreta de la app")
        if not config.verify_token:
            informe.falta("WHATSAPP_VERIFY_TOKEN vacío. Arreglo: inventá un texto largo (ej. 20 letras al azar) y "
                          "ponelo acá y en Meta al registrar el webhook")
        if not config.admin_clave or len(config.admin_clave) < 12:
            informe.falta("ADMIN_CLAVE vacía o corta: el panel no se puede usar. Arreglo: poné una clave de 12 "
                          "caracteres o más")
        if not config.dueno_telefono and not config.aviso_webhook_url:
            informe.aviso("Sin DUENO_TELEFONO ni AVISO_WEBHOOK_URL: los pedidos solo se ven en el panel")
        # 3. WhatsApp (Meta)
        if not (config.token and config.phone_number_id):
            informe.falta("Faltan WHATSAPP_TOKEN y/o WHATSAPP_PHONE_NUMBER_ID: el bot no manda nada. Arreglo: "
                          "developers.facebook.com > tu app > WhatsApp > Configuración de la API (identificador del "
                          "número) y un token de usuario del sistema")
        else:
            graph = _Graph(config, http)
            if _revisar_numero(graph, config, informe):
                wabas = _revisar_token(graph, config, informe)
                waba = config.waba_id
                if not waba and len(wabas) == 1:
                    waba = wabas[0]
                elif not waba and len(wabas) > 1:
                    informe.aviso(f"El token administra varias cuentas de WhatsApp ({', '.join(wabas)}). Para revisar "
                                  f"plantillas, poné WHATSAPP_WABA_ID con la del número (ej. WHATSAPP_WABA_ID={wabas[0]})")
                elif waba and wabas and waba not in wabas:
                    informe.falta(f"WHATSAPP_WABA_ID={waba} no es una de las cuentas del token. Arreglo: poné "
                                  f"WHATSAPP_WABA_ID={wabas[0]}")
                    waba = ""
                if waba:
                    _revisar_plantillas(graph, config, waba, informe)
                    _revisar_suscripcion(graph, waba, informe)
                elif not wabas:
                    informe.aviso("No se revisaron las plantillas ni el webhook: poné WHATSAPP_WABA_ID (WhatsApp "
                                  "Manager > Configuración de la cuenta > Identificador de la cuenta)")
        # 4. Mercado Pago y servidor publicado
        _revisar_mercadopago(config, http, informe, moneda)
        _revisar_servidor(config, http, informe)
    finally:
        if propio:
            http.close()
    return informe


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Revisa el .env del cliente contra Meta y Mercado Pago (solo lectura).")
    parser.add_argument("--env", default=str(RAIZ / ".env"), help="archivo .env (por defecto el de la carpeta)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not Path(args.env).exists():
        print(f"FALTA  No existe {args.env}. Arreglo: copiá .env.example a .env y completalo")
        return 1
    from dotenv import dotenv_values
    valores = {k: v or "" for k, v in dotenv_values(args.env).items()}
    errores = revisar_entorno(valores)
    if errores:
        print("\n".join(f"FALTA  {e}" for e in errores))
        print("\nResultado: arreglá esos valores del .env y volvé a correr este comando.")
        return 1
    try:
        config = Config.desde_entorno(args.env)
    except ValueError as e:
        print(f"FALTA  {e}")
        return 1
    informe = verificar(config, http)
    print(informe.texto())
    return 1 if informe.faltas else 0


if __name__ == "__main__":
    sys.exit(main())
