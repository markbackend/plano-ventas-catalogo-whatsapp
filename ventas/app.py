"""Servidor: webhook de WhatsApp, webhook de Mercado Pago, página de pago simulado, panel /admin y su API JSON.

Arrancar:  .venv/Scripts/python.exe -m uvicorn ventas.app:crear_app_por_defecto --factory --port 8000
"""

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import urlencode

from fastapi import BackgroundTasks, Depends, FastAPI, Form, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from .almacen import ESTADOS
from .firma_mp import FirmaInvalida, validar_firma
from .pagos import ErrorPagos, PagosSimulados
from .servicios import Servicios, armar
from .tienda import ErrorTienda, texto_estado
from .tiempo import a_texto
from .whatsapp import (Entrante, ErrorWhatsApp, Texto, cuerpo_de, es_bsuid, firma_valida, leer_mensajes,
                       mostrar_contacto, resumen)
from .estilo import ESTILO_BASE

log = logging.getLogger("ventas.app")

MAX_CUERPO_WEBHOOK = 1_000_000  # bytes; los avisos de Meta y Mercado Pago pesan pocos KB
TOLERANCIA_FIRMA_MP = 600       # segundos: rechaza avisos de Mercado Pago repetidos mucho después


class CambioEstado(BaseModel):
    model_config = ConfigDict(extra="forbid")
    estado: Literal["pagado", "enviado", "entregado", "cancelado"]
    seguimiento: str = Field("", max_length=200, description="Código o link de seguimiento del envío (opcional)")
    avisar_cliente: bool = True


class MensajeDemo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    telefono: str = Field("5491100000001", pattern=r"^\+?\d{8,15}$")
    texto: str = Field("", max_length=1000)
    opcion_id: str | None = Field(None, max_length=200)
    nombre: str | None = Field("Cliente demo", max_length=80)


def crear_app(s: Servicios | None = None, tareas_de_fondo: bool = True) -> FastAPI:
    s = s or armar()
    config = s.config
    csrf = hmac.new(config.admin_clave.encode(), b"csrf-panel-ventas", hashlib.sha256).hexdigest()[:32]

    @asynccontextmanager
    async def ciclo_de_vida(_app: FastAPI):
        tarea = asyncio.create_task(_bucle(s)) if tareas_de_fondo else None
        yield
        if tarea:
            tarea.cancel()

    app = FastAPI(title="Ventas por WhatsApp", version="1.0.0", lifespan=ciclo_de_vida,
                  description="Bot de ventas por WhatsApp (Cloud API de Meta) con catálogo, carrito, link de pago "
                              "y panel de pedidos.")
    app.state.servicios = s

    @app.middleware("http")
    async def encabezados_seguridad(request: Request, siguiente):
        respuesta = await siguiente(request)
        respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.url.path.startswith(("/admin", "/pago")):
            respuesta.headers.setdefault("X-Frame-Options", "DENY")
            respuesta.headers.setdefault("Cache-Control", "no-store")
            respuesta.headers.setdefault("Content-Security-Policy",
                                         "default-src 'none'; style-src 'unsafe-inline'; img-src https:; form-action 'self'")
        return respuesta

    @app.exception_handler(ErrorTienda)
    async def _error_tienda(_: Request, e: ErrorTienda):
        return JSONResponse({"detail": str(e)}, status_code=409)

    def enviar_todo(salidas) -> None:
        for salida in salidas:
            try:
                s.cliente.enviar(salida)
            except (ErrorWhatsApp, ValueError) as e:  # un envío fallido no frena los demás
                log.error("No se pudo enviar a %s: %s", salida.para, e)

    def procesar(mensajes: list[Entrante]) -> None:
        for mensaje in mensajes:
            try:
                enviar_todo(s.chat.procesar(mensaje, s.reloj()))
            except Exception:  # noqa: BLE001 - un mensaje con error no debe frenar a los demás
                log.exception("Error procesando el mensaje %s de %s", mensaje.id, mensaje.telefono)
                try:
                    s.cliente.enviar(Texto(mensaje.telefono, "Tuve un problema para responderte. Probá de nuevo en "
                                                             "un rato o escribí *persona* para hablar con alguien."))
                except Exception:  # noqa: BLE001
                    pass

    async def leer_cuerpo(request: Request) -> bytes:
        largo = request.headers.get("content-length") or "0"
        if not largo.isdigit():
            raise HTTPException(400, "Content-Length inválido")
        if int(largo) > MAX_CUERPO_WEBHOOK:
            raise HTTPException(413, "Aviso demasiado grande")
        cuerpo = await request.body()
        if len(cuerpo) > MAX_CUERPO_WEBHOOK:
            raise HTTPException(413, "Aviso demasiado grande")
        return cuerpo

    @app.get("/salud")
    def salud():
        return {"estado": "ok", "whatsapp": "sin enviar (falta token)" if _es_falso(s.cliente) else "real",
                "pagos": s.pagos.nombre, "productos": len(s.almacen.productos(solo_con_stock=False)),
                "configuracion_completa": not config.problemas()}

    # ------------------------------------------------------------------ webhook de WhatsApp (Meta)
    @app.get("/webhook", response_class=PlainTextResponse)
    def verificar(modo: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
                  desafio: str = Query("", alias="hub.challenge", max_length=200)):
        """Meta llama acá una vez, al registrar el webhook."""
        if modo == "subscribe" and config.verify_token and secrets.compare_digest(token.encode(), config.verify_token.encode()):
            return desafio
        log.warning("Verificación del webhook rechazada (modo=%r)", modo)
        raise HTTPException(403, "Token de verificación incorrecto")

    @app.post("/webhook")
    async def recibir(request: Request, tareas: BackgroundTasks,
                      firma: str | None = Header(None, alias="X-Hub-Signature-256")):
        cuerpo = await leer_cuerpo(request)
        if not firma_valida(cuerpo, firma, config.app_secret):
            log.warning("Aviso de WhatsApp con firma inválida rechazado")
            raise HTTPException(401, "Firma inválida")
        try:
            aviso = json.loads(cuerpo)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(400, "JSON inválido") from None
        mensajes = leer_mensajes(aviso)
        if mensajes:
            tareas.add_task(procesar, mensajes)  # Meta necesita un 200 rápido: se responde después
        return {"ok": True, "recibidos": len(mensajes)}

    # ------------------------------------------------------------------ pagos
    @app.post("/pagos/webhook")
    async def aviso_pago(request: Request, x_signature: str | None = Header(None),
                         x_request_id: str | None = Header(None)):
        """Aviso de Mercado Pago. Se valida la firma, se CONSULTA el pago y se actúa según lo que diga la API."""
        if s.pagos.nombre != "mercadopago":
            raise HTTPException(404, "Pagos en modo simulado")
        cuerpo = await leer_cuerpo(request)
        try:
            datos = json.loads(cuerpo) if cuerpo else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            datos = {}
        datos = datos if isinstance(datos, dict) else {}
        tipo = request.query_params.get("type") or datos.get("type") or request.query_params.get("topic") or ""
        data_id = request.query_params.get("data.id") or str((datos.get("data") or {}).get("id") or "")
        try:
            validar_firma(config.mp_webhook_secret, x_signature, x_request_id, data_id or None, TOLERANCIA_FIRMA_MP)
        except FirmaInvalida as e:
            log.warning("Aviso de pago rechazado: %s", e)
            raise HTTPException(401, "Firma inválida") from None
        if tipo != "payment" or not data_id:
            return {"ok": True, "ignorado": tipo or "sin tipo"}
        try:
            resultado = await asyncio.to_thread(s.tienda.procesar_pago, data_id[:40], s.reloj())
        except ErrorPagos as e:
            log.error("No se pudo procesar el pago %s: %s", data_id, e)
            # 503: Mercado Pago reintenta más tarde. Un error definitivo (4xx) no se arregla reintentando.
            if e.temporal:
                raise HTTPException(503, "Reintentar más tarde") from None
            return {"ok": False, "resultado": "error_definitivo"}
        return {"ok": True, "resultado": resultado}

    @app.get("/pago/resultado", response_class=HTMLResponse)
    def pago_resultado():
        """Adonde vuelve el comprador desde Mercado Pago. NO confirma nada (eso lo hace el webhook)."""
        return _pagina("Gracias", f"<p>Si el pago se aprobó, te llega la confirmación por WhatsApp en unos minutos.</p>"
                                  f"<p>Podés volver al chat de {_e(s.negocio.nombre)}.</p>")

    if isinstance(s.pagos, PagosSimulados):
        @app.get("/pago-simulado/{referencia}", response_class=HTMLResponse)
        def pago_simulado(referencia: str):
            pedido = s.almacen.pedido_por_referencia(referencia[:40])
            if not pedido:
                raise HTTPException(404, "No existe ese pago")
            items = "".join(f"<li>{i['cantidad']} x {_e(i['descripcion'])}</li>" for i in pedido["items"])
            botones = ("<form method='post'><button name='accion' value='aprobar'>Aprobar pago</button> "
                       "<button name='accion' value='rechazar'>Rechazar pago</button></form>"
                       if pedido["estado"] == "nuevo" else f"<p>Este pedido ya está: {_e(pedido['estado'])}</p>")
            return _pagina("Pago simulado", f"<p class='aviso'>Esto es una SIMULACIÓN de Mercado Pago: no se cobra "
                                            f"nada.</p><p>Pedido #{pedido['id']} de {_e(s.negocio.nombre)}</p>"
                                            f"<ul>{items}</ul><p><b>Total: {_e(s.negocio.precio(pedido['total_centavos']))}"
                                            f"</b></p>{botones}")

        @app.post("/pago-simulado/{referencia}", response_class=HTMLResponse)
        def pagar_simulado(referencia: str, accion: str = Form(...), authorization: str | None = Header(None)):
            if not _es_falso(s.cliente):
                # WhatsApp real + pagos simulados (demo con clientes de verdad): aprobar un pago falso marcaría el
                # pedido como pagado, así que solo lo puede hacer quien tiene la clave del panel.
                _controlar(_clave_de(authorization, permitir_basic=True))
            pedido = s.almacen.pedido_por_referencia(referencia[:40])
            if not pedido or accion not in ("aprobar", "rechazar"):
                raise HTTPException(404, "No existe ese pago")
            pago_id = s.pagos.pagar(pedido, accion == "aprobar", s.reloj())
            resultado = s.tienda.procesar_pago(pago_id, s.reloj())
            texto = {"pagado": "Pago aprobado. Te llega la confirmación por WhatsApp.",
                     "rechazado": "Pago rechazado (simulado)."}.get(resultado, f"Resultado: {resultado}")
            return _pagina("Pago simulado", f"<p>{_e(texto)}</p>")

    # ------------------------------------------------------------------ autenticación del panel
    def _clave_de(authorization: str | None, permitir_basic: bool) -> str:
        if authorization and authorization.startswith("Bearer "):
            return authorization.removeprefix("Bearer ").strip()
        if permitir_basic and authorization and authorization.startswith("Basic "):
            try:
                return base64.b64decode(authorization.removeprefix("Basic "), validate=True).decode().split(":", 1)[1]
            except (ValueError, IndexError, UnicodeDecodeError):
                return ""
        return ""

    def _controlar(clave: str) -> None:
        if not config.admin_clave:
            raise HTTPException(503, "Panel deshabilitado: falta ADMIN_CLAVE en el .env")
        if not clave or not secrets.compare_digest(clave.encode(), config.admin_clave.encode()):
            raise HTTPException(401, "No autorizado", headers={"WWW-Authenticate": 'Basic realm="ventas", charset="UTF-8"'})

    def admin_web(authorization: str | None = Header(None)) -> None:
        """Navegador: usuario cualquiera + ADMIN_CLAVE (Basic)."""
        _controlar(_clave_de(authorization, permitir_basic=True))

    def admin_api(authorization: str | None = Header(None)) -> None:
        """Scripts: Authorization: Bearer <ADMIN_CLAVE>. Sin Basic, así un formulario de otro sitio no puede usarla."""
        _controlar(_clave_de(authorization, permitir_basic=False))

    def controlar_csrf(token: str) -> None:
        if not secrets.compare_digest(token.encode(), csrf.encode()):
            raise HTTPException(403, "Formulario vencido o de otro sitio: recargá la página")

    def _pedido_publico(p: dict, detalle: bool = False) -> dict:
        datos = {k: p[k] for k in ("id", "estado", "telefono", "nombre_cliente", "entrega", "direccion",
                                   "subtotal_centavos", "envio_centavos", "total_centavos", "moneda", "falta_stock",
                                   "revisar", "pago_id", "link_pago", "seguimiento", "creado", "pagado_en", "vence")}
        datos["total"] = s.negocio.precio(p["total_centavos"])
        if detalle:
            datos["items"] = [{k: i[k] for k in ("sku", "descripcion", "cantidad", "precio_unitario_centavos",
                                                 "descontado")} for i in p["items"]]
            datos["historial"] = [{k: h[k] for k in ("estado", "detalle", "fecha")} for h in p["historial"]]
        return datos

    # ------------------------------------------------------------------ API JSON del panel
    @app.get("/admin/api/pedidos", dependencies=[Depends(admin_api)])
    def api_pedidos(estado: Literal["", "nuevo", "pagado", "enviado", "entregado", "cancelado"] = "",
                    antes_de: str = Query("", pattern=r"^\d{0,12}$", description="id del último pedido de la página"),
                    limite: int = Query(50, ge=1, le=200)):
        # `estado=` y `antes_de=` vacíos (como los arma un formulario o n8n) significan "sin filtro".
        pedidos = s.almacen.listar_pedidos(estado or None, limite, int(antes_de) if antes_de else None)
        return {"pedidos": [_pedido_publico(p) for p in pedidos],
                "siguiente": pedidos[-1]["id"] if len(pedidos) == limite else None}

    @app.get("/admin/api/pedidos/{pedido_id}", dependencies=[Depends(admin_api)])
    def api_pedido(pedido_id: int):
        pedido = s.almacen.pedido(pedido_id)
        if not pedido:
            raise HTTPException(404, "No existe ese pedido")
        return _pedido_publico(pedido, detalle=True)

    @app.post("/admin/api/pedidos/{pedido_id}/estado", dependencies=[Depends(admin_api)])
    def api_estado(pedido_id: int, cambio: CambioEstado):
        aviso = s.tienda.cambiar_estado(pedido_id, cambio.estado, s.reloj(), cambio.seguimiento, cambio.avisar_cliente)
        return {**_pedido_publico(s.almacen.pedido(pedido_id)), "aviso_cliente": aviso}

    @app.post("/admin/api/catalogo/sincronizar", dependencies=[Depends(admin_api)])
    def api_sincronizar():
        resultado = s.tienda.sincronizar_catalogo(s.reloj())
        if not resultado["ok"]:
            return JSONResponse(resultado, status_code=422)
        return resultado

    # ------------------------------------------------------------------ panel HTML
    @app.get("/admin", include_in_schema=False)
    def admin_raiz():
        return RedirectResponse("/admin/pedidos", status_code=303)

    def _menu_admin() -> str:
        return ("<nav><a href='/admin/pedidos'>Pedidos</a> · <a href='/admin/catalogo'>Catálogo y stock</a> · "
                "<a href='/admin/atencion'>Atención humana</a></nav>")

    @app.get("/admin/pedidos", response_class=HTMLResponse, dependencies=[Depends(admin_web)])
    def panel_pedidos(estado: str = Query("", max_length=20), antes_de: int | None = Query(None, ge=1),
                      aviso: str = Query("", max_length=300)):
        estado = estado if estado in ESTADOS else ""
        pedidos = s.almacen.listar_pedidos(estado or None, 50, antes_de)
        cuenta = s.almacen.contar_por_estado()
        filtros = " · ".join(
            (f"<b>{_e(e)} ({cuenta[e]})</b>" if e == estado else f"<a href='/admin/pedidos?estado={e}'>{_e(e)} ({cuenta[e]})</a>")
            for e in ESTADOS)
        filas = "".join(
            f"<tr class='{_e(p['estado'])}'><td><a href='/admin/pedidos/{p['id']}'>#{p['id']}</a></td>"
            f"<td>{_e(s.tienda.fecha(p['creado']))}</td><td>{_e(p['nombre_cliente'] or '-')}<br>"
            f"<small>{_e(mostrar_contacto(p['telefono']))}</small></td><td>{_e(p['entrega'])}</td>"
            f"<td>{_e(s.negocio.precio(p['total_centavos']))}</td><td>{_e(p['estado'])}"
            f"{'<br><b class=alerta>FALTA STOCK</b>' if p['falta_stock'] else ''}"
            f"{'<br><b class=alerta>REVISAR PAGO</b>' if p['revisar'] else ''}</td></tr>" for p in pedidos)
        mas = (f"<p><a href='/admin/pedidos?{urlencode({'estado': estado, 'antes_de': pedidos[-1]['id']})}'>"
               "Más viejos &rarr;</a></p>" if len(pedidos) == 50 else "")
        cuerpo = (_menu_admin() + (f"<p class='aviso'>{_e(aviso)}</p>" if aviso else "")
                  + f"<p><a href='/admin/pedidos'>Todos</a> · {filtros}</p>"
                  + "<table><tr><th>Pedido</th><th>Fecha</th><th>Cliente</th><th>Entrega</th><th>Total</th>"
                    "<th>Estado</th></tr>" + (filas or "<tr><td colspan=6>No hay pedidos</td></tr>") + "</table>" + mas)
        return _pagina(f"Pedidos de {s.negocio.nombre}", cuerpo)

    @app.get("/admin/pedidos/{pedido_id}", response_class=HTMLResponse, dependencies=[Depends(admin_web)])
    def panel_pedido(pedido_id: int, aviso: str = Query("", max_length=300)):
        p = s.almacen.pedido(pedido_id)
        if not p:
            raise HTTPException(404, "No existe ese pedido")
        items = "".join(f"<tr><td>{_e(i['sku'])}</td><td>{_e(i['descripcion'])}</td><td>{i['cantidad']}</td>"
                        f"<td>{_e(s.negocio.precio(i['precio_unitario_centavos']))}</td><td>{i['descontado']}</td></tr>"
                        for i in p["items"])
        historial = "".join(f"<li>{_e(s.tienda.fecha(h['fecha']))}: {_e(h['estado'])} {_e(h['detalle'])}</li>"
                            for h in p["historial"])
        acciones = []
        for nuevo, titulo in (("pagado", "Marcar pagado (transferencia/efectivo)"), ("enviado", "Marcar enviado / listo"),
                              ("entregado", "Marcar entregado"), ("cancelado", "Cancelar pedido")):
            if p["estado"] in {"pagado": ("nuevo",), "enviado": ("pagado",), "entregado": ("pagado", "enviado"),
                               "cancelado": ("nuevo", "pagado")}[nuevo]:
                extra = ("<input name='seguimiento' maxlength='200' placeholder='Seguimiento (opcional)'> "
                         if nuevo == "enviado" else "")
                acciones.append(f"<form method='post' action='/admin/pedidos/{p['id']}/estado'>"
                                f"<input type='hidden' name='csrf' value='{csrf}'>{extra}"
                                f"<button name='estado' value='{nuevo}'>{_e(titulo)}</button></form>")
        alertas = ""
        if p["falta_stock"]:
            alertas += f"<p class='alerta'>Falta stock: {_e(p['falta_stock'])}</p>"
        if p["revisar"]:
            alertas += f"<p class='alerta'>Revisar: {_e(p['revisar'])}</p>"
        entrega = (f"Envío a {_e(p['direccion'])} ({_e(s.negocio.precio(p['envio_centavos']))})"
                   if p["entrega"] == "envio" else "Retiro en el local")
        cuerpo = (_menu_admin() + (f"<p class='aviso'>{_e(aviso)}</p>" if aviso else "") + alertas
                  + f"<p><b>{_e(texto_estado(p))}</b> · creado {_e(s.tienda.fecha(p['creado']))}"
                    f"{' · pagado ' + _e(s.tienda.fecha(p['pagado_en'])) if p['pagado_en'] else ''}</p>"
                  + f"<p>Cliente: {_e(p['nombre_cliente'] or '-')} · {_contacto_html(p['telefono'])}</p><p>{entrega}</p>"
                  + "<table><tr><th>SKU</th><th>Producto</th><th>Cant.</th><th>Precio</th><th>Stock descontado</th></tr>"
                  + items + "</table>"
                  + f"<p><b>Total: {_e(s.negocio.precio(p['total_centavos']))}</b> · pago: {_e(p['pago_id'] or '-')}"
                    f"{' · seguimiento: ' + _e(p['seguimiento']) if p['seguimiento'] else ''}</p>"
                  + "<div class='acciones'>" + "".join(acciones) + "</div>"
                  + f"<h2>Historial</h2><ul>{historial}</ul>")
        return _pagina(f"Pedido #{p['id']}", cuerpo)

    @app.post("/admin/pedidos/{pedido_id}/estado", dependencies=[Depends(admin_web)])
    def panel_estado(pedido_id: int, estado: str = Form(...), seguimiento: str = Form("", max_length=200),
                     csrf_form: str = Form("", alias="csrf")):
        controlar_csrf(csrf_form)
        if estado not in ("pagado", "enviado", "entregado", "cancelado"):
            raise HTTPException(422, "Estado inválido")
        try:
            aviso = s.tienda.cambiar_estado(pedido_id, estado, s.reloj(), seguimiento)
            mensaje = f"Pedido #{pedido_id}: {estado}." + {
                "texto": " Se le avisó al cliente por WhatsApp.",
                "plantilla": " Se le avisó al cliente con la plantilla.",
                "sin_aviso": " NO se le pudo avisar (más de 24 h sin hablar y sin plantilla): escribile vos.",
                "error": " Falló el aviso por WhatsApp: avisale vos."}.get(aviso, "")
        except ErrorTienda as e:
            mensaje = str(e)
        return RedirectResponse(f"/admin/pedidos/{pedido_id}?{urlencode({'aviso': mensaje[:300]})}", status_code=303)

    @app.get("/admin/catalogo", response_class=HTMLResponse, dependencies=[Depends(admin_web)])
    def panel_catalogo(aviso: str = Query("", max_length=300)):
        ultima = s.almacen.ultima_sincronizacion()
        productos = s.almacen.productos(solo_con_stock=False)
        bajo = s.almacen.stock_bajo()
        filas = "".join(f"<tr><td>{_e(p['nombre'])}</td><td>{_e(p['categoria'])}</td>"
                        f"<td>{_e(s.tienda.rango_precio(p))}</td><td>{p['stock_total']}</td></tr>" for p in productos)
        bajos = "".join(f"<li>{_e(b['producto'])} {_e(' '.join(x for x in (b['talle'], b['color'], b['variante']) if x))}"
                        f" ({_e(b['sku'])}): {b['stock']}</li>" for b in bajo)
        sync = (f"<p>Última sincronización: {_e(s.tienda.fecha(ultima['fecha']))} · {_e(ultima['resultado'])}</p>"
                + (f"<pre>{_e(ultima['detalle'])}</pre>" if ultima["detalle"] else "")) if ultima else ""
        cuerpo = (_menu_admin() + (f"<p class='aviso'>{_e(aviso)}</p>" if aviso else "") + sync
                  + f"<form method='post' action='/admin/catalogo/sincronizar'><input type='hidden' name='csrf' "
                    f"value='{csrf}'><button>Actualizar desde la planilla</button></form>"
                  + f"<h2>Stock bajo (3 o menos)</h2><ul>{bajos or '<li>Nada</li>'}</ul>"
                  + "<h2>Productos</h2><table><tr><th>Producto</th><th>Categoría</th><th>Precio</th><th>Stock</th></tr>"
                  + filas + "</table>")
        return _pagina("Catálogo y stock", cuerpo)

    @app.post("/admin/catalogo/sincronizar", dependencies=[Depends(admin_web)])
    def panel_sincronizar(csrf_form: str = Form("", alias="csrf")):
        controlar_csrf(csrf_form)
        r = s.tienda.sincronizar_catalogo(s.reloj())
        mensaje = (f"Catálogo actualizado: {r['filas']} variantes, {len(r['errores'])} filas con error."
                   if r["ok"] else f"No se actualizó: {r['error']}")
        return RedirectResponse(f"/admin/catalogo?{urlencode({'aviso': mensaje[:300]})}", status_code=303)

    @app.get("/admin/atencion", response_class=HTMLResponse, dependencies=[Depends(admin_web)])
    def panel_atencion(aviso: str = Query("", max_length=300)):
        filas = "".join(
            f"<tr><td>{_e(c['nombre'] or '-')}</td><td>{_contacto_html(c['telefono'])}"
            f"</td><td>{_e(s.tienda.fecha(c['humano_hasta']))}</td><td><form method='post' action='/admin/atencion/"
            f"devolver'><input type='hidden' name='csrf' value='{csrf}'><input type='hidden' name='telefono' "
            f"value='{_e(c['telefono'])}'><button>Devolver al bot</button></form></td></tr>"
            for c in s.almacen.en_atencion_humana(a_texto(s.reloj())))
        cuerpo = (_menu_admin() + (f"<p class='aviso'>{_e(aviso)}</p>" if aviso else "")
                  + "<p>Clientes que pidieron hablar con una persona. Mientras estén acá, el bot no les responde. "
                    "Contestales desde la app de WhatsApp Business del número (o desde la bandeja que uses).</p>"
                  + "<table><tr><th>Nombre</th><th>Teléfono</th><th>Bot en pausa hasta</th><th></th></tr>"
                  + (filas or "<tr><td colspan=4>Nadie esperando</td></tr>") + "</table>")
        return _pagina("Atención humana", cuerpo)

    @app.post("/admin/atencion/devolver", dependencies=[Depends(admin_web)])
    def panel_devolver(telefono: str = Form(..., max_length=140), csrf_form: str = Form("", alias="csrf")):
        controlar_csrf(csrf_form)
        # Teléfono (8 a 15 dígitos) o BSUID de un usuario sin teléfono visible (US.123...).
        if not (telefono.isdigit() and 8 <= len(telefono) <= 15) and not es_bsuid(telefono):
            raise HTTPException(422, "Teléfono o usuario de WhatsApp inválido")
        s.almacen.pasar_a_humano(telefono, None, a_texto(s.reloj()))
        aviso = f"{mostrar_contacto(telefono)} vuelve a hablar con el bot."
        return RedirectResponse(f"/admin/atencion?{urlencode({'aviso': aviso})}",
                                status_code=303)

    # ------------------------------------------------------------------ modo demo (sin WhatsApp)
    if config.modo_demo:
        log.warning("MODO_DEMO activo: POST /demo/chat responde sin pasar por WhatsApp. No usar en producción.")

        @app.post("/demo/chat")
        def demo_chat(m: MensajeDemo):
            entrante = Entrante(f"demo-{uuid.uuid4().hex}", m.telefono.lstrip("+"), m.texto,
                                opcion_id=m.opcion_id, tipo="interactive" if m.opcion_id else "text", nombre=m.nombre)
            salidas = s.chat.procesar(entrante, s.reloj())
            return {"respuestas": [{"texto": resumen(x), "mensaje_meta": cuerpo_de(x)} for x in salidas]}

    return app


# ---------------------------------------------------------------------- ayudas
def _e(valor) -> str:
    return html.escape(str(valor if valor is not None else ""), quote=True)


def _contacto_html(telefono: str) -> str:
    """Link a wa.me para un teléfono; un BSUID (usuario sin teléfono visible) no tiene link: solo el texto."""
    if es_bsuid(telefono):
        return _e(mostrar_contacto(telefono))
    return f"<a href='https://wa.me/{_e(telefono)}'>{_e(mostrar_contacto(telefono))}</a>"


def _es_falso(cliente) -> bool:
    return type(cliente).__name__ == "ClienteFalso"


def _pagina(titulo: str, cuerpo: str) -> str:
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{_e(titulo)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1000px;margin:20px auto;padding:0 16px;color:#222}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px;text-align:left;vertical-align:top}}
tr.cancelado{{color:#999}}tr.pagado{{background:#eef7ee}}tr.nuevo{{background:#fffbe6}}
.aviso{{background:#fff7d6;padding:8px;border-radius:6px}}.alerta{{color:#b00020}}nav{{margin-bottom:12px}}
.acciones form{{display:inline-block;margin:4px 8px 4px 0}}small{{color:#666}}pre{{white-space:pre-wrap}}{ESTILO_BASE}</style></head>
<body><h1>{_e(titulo)}</h1>{cuerpo}</body></html>"""


async def _bucle(s: Servicios) -> None:
    """Cada 5 minutos: cancela pedidos con el link vencido y, si está configurado, resincroniza el catálogo."""
    minutos = 0
    while True:
        try:
            cancelados = await asyncio.to_thread(s.tienda.cancelar_vencidos, s.reloj())
            if cancelados:
                log.info("Pedidos vencidos cancelados: %s", cancelados)
            refresco = s.config.catalogo_refresco_min
            if refresco and minutos and minutos % refresco < 5:
                await asyncio.to_thread(s.tienda.sincronizar_catalogo, s.reloj())
        except Exception:  # noqa: BLE001 - que un error no apague el bucle
            log.exception("Falló la tarea periódica")
        await asyncio.sleep(300)
        minutos += 5


def crear_app_por_defecto() -> FastAPI:
    """Punto de entrada para uvicorn (--factory)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        servicios = armar()
    except ValueError as e:  # incluye ErrorNegocio: mensaje claro en vez de un traceback
        log.error("No se pudo arrancar: %s", e)
        raise SystemExit(1) from None
    for problema in servicios.config.problemas():
        log.warning("Configuración: %s", problema)
    return crear_app(servicios)
