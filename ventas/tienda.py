"""Reglas de la tienda: buscar, carrito, armar el pedido, link de pago, confirmar pagos y cambiar estados.

La usan el chat de WhatsApp, el panel /admin, los webhooks de pago, la demo y las pruebas.
"""

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import catalogo as cat
from .almacen import DETALLE_VENCIDO, Almacen
from .avisos import Avisos
from .negocio import Negocio
from .pagos import ErrorPagos, nueva_referencia
from .tiempo import a_texto, local
from .whatsapp import mostrar_contacto

log = logging.getLogger("ventas.tienda")

ESTADOS_TEXTO = {"nuevo": "Esperando el pago", "pagado": "Pagado, lo estamos preparando", "enviado": "Enviado",
                 "entregado": "Entregado", "cancelado": "Cancelado"}
# Cambios de estado permitidos desde el panel.
PAGO_REVERTIDO = {"refunded": "se devolvió el dinero", "charged_back": "contracargo de la tarjeta",
                  "in_mediation": "el comprador abrió una disputa"}
TRANSICIONES = {"pagado": ("nuevo",), "enviado": ("pagado",), "entregado": ("pagado", "enviado"),
                "cancelado": ("nuevo", "pagado")}


class ErrorTienda(Exception):
    """Algo que se le puede explicar al cliente o al dueño tal cual (sin detalles internos)."""


def texto_estado(p: dict) -> str:
    """Estado para el cliente. Un pedido de retiro en estado 'enviado' está listo para retirar, no enviado."""
    if p["estado"] == "enviado" and p.get("entrega") == "retiro":
        return "Listo para retirar"
    return ESTADOS_TEXTO[p["estado"]]


def nombre_variante(v: dict) -> str:
    """'Remera escolar (M, Azul)'."""
    extras = ", ".join(x for x in (v.get("talle"), v.get("color"), v.get("variante")) if x)
    return f"{v['producto']} ({extras})" if extras else v["producto"]


@dataclass
class Carrito:
    lineas: list[dict] = field(default_factory=list)
    subtotal: int = 0
    problemas: list[str] = field(default_factory=list)


class Tienda:
    def __init__(self, almacen: Almacen, negocio: Negocio, zona: ZoneInfo, pagos, avisos: Avisos,
                 catalogo_origen: str, raiz: Path, pago_vence_horas: int = 48, max_unidades: int = 20, http=None):
        self.almacen, self.negocio, self.zona, self.pagos, self.avisos = almacen, negocio, zona, pagos, avisos
        self.catalogo_origen, self.raiz, self.http = catalogo_origen, raiz, http
        self.pago_vence = timedelta(hours=pago_vence_horas)
        self.max_unidades = max_unidades
        self._lock_sync = threading.Lock()

    # ------------------------------------------------------------------ catálogo
    def sincronizar_catalogo(self, ahora: datetime) -> dict:
        """Lee el CSV o la planilla y lo aplica. Si viene roto, NO toca el catálogo que ya había."""
        with self._lock_sync:
            origen_visible = self.catalogo_origen.split("?")[0][:120]
            try:
                lectura = cat.leer_csv(cat.descargar(self.catalogo_origen, self.raiz, self.http))
            except cat.ErrorCatalogo as e:
                self.almacen.registrar_sincronizacion(a_texto(ahora), origen_visible, "error", str(e))
                log.error("Catálogo no actualizado: %s", e)
                return {"ok": False, "error": str(e), "errores": []}
            if not lectura.filas:
                detalle = "Ninguna fila válida: no se cambió nada. " + " | ".join(lectura.errores[:20])
                self.almacen.registrar_sincronizacion(a_texto(ahora), origen_visible, "error", detalle)
                return {"ok": False, "error": "Ninguna fila válida", "errores": lectura.errores}
            cuenta = self.almacen.sincronizar(lectura.filas, a_texto(ahora))
            resumen = (f"{len(lectura.filas)} variantes ({cuenta['nuevas']} nuevas, {cuenta['actualizadas']} "
                       f"actualizadas, {cuenta['desactivadas']} desactivadas), {len(lectura.errores)} filas con error")
            self.almacen.registrar_sincronizacion(a_texto(ahora), origen_visible, resumen,
                                                  "\n".join(lectura.errores[:100]))
            log.info("Catálogo sincronizado: %s", resumen)
            return {"ok": True, **cuenta, "filas": len(lectura.filas), "errores": lectura.errores}

    def buscar(self, consulta: str, limite: int = 9) -> list[dict]:
        productos = self.almacen.productos()
        puntuados = []
        for p in productos:
            # El nombre pesa más que la descripción: se suma el puntaje del nombre solo.
            valor = cat.puntaje(consulta, [p["busqueda"]]) + 0.5 * cat.puntaje(consulta, [p["nombre"], p["categoria"]])
            if valor > 0:
                puntuados.append((valor, p["orden"], p))
        puntuados.sort(key=lambda x: (-x[0], x[1]))
        if not puntuados:
            return []
        mejor = puntuados[0][0]
        return [p for valor, _, p in puntuados if valor >= mejor * 0.6][:limite]

    def rango_precio(self, p: dict) -> str:
        if p["precio_desde"] == p["precio_hasta"]:
            return self.negocio.precio(p["precio_desde"])
        return "desde " + self.negocio.precio(p["precio_desde"])

    # ------------------------------------------------------------------ carrito
    def agregar(self, telefono: str, sku: str, cantidad: int, ahora: datetime) -> tuple[dict, int]:
        variante = self.almacen.variante(sku)
        if not variante:
            raise ErrorTienda("Ese producto ya no está disponible.")
        if variante["stock"] <= 0:
            raise ErrorTienda(f"{nombre_variante(variante)} se quedó sin stock.")
        if not 1 <= cantidad <= self.max_unidades:
            raise ErrorTienda(f"Podés llevar entre 1 y {self.max_unidades} unidades de cada producto.")
        en_carrito = next((l["cantidad"] for l in self.almacen.carrito(telefono) if l["sku"].upper() == sku.upper()), 0)
        if en_carrito + cantidad > variante["stock"]:
            raise ErrorTienda(f"De {nombre_variante(variante)} quedan {variante['stock']}"
                              + (f" y ya tenés {en_carrito} en el carrito." if en_carrito else "."))
        final = self.almacen.agregar_al_carrito(telefono, variante["sku"], cantidad, a_texto(ahora), self.max_unidades)
        return variante, final

    def carrito(self, telefono: str) -> Carrito:
        """Carrito con precios y stock ACTUALES. Lo que ya no está o no alcanza va en `problemas`."""
        c = Carrito()
        for l in self.almacen.carrito(telefono):
            if not l["disponible"] or l["precio_centavos"] is None:
                c.problemas.append(f"{l['producto'] or l['sku']} ya no está disponible (lo saqué del carrito).")
                self.almacen.poner_cantidad(telefono, l["sku"], 0)
                continue
            descripcion = nombre_variante(l)
            if l["stock"] <= 0:
                c.problemas.append(f"{descripcion} se quedó sin stock (lo saqué del carrito).")
                self.almacen.poner_cantidad(telefono, l["sku"], 0)
                continue
            cantidad = l["cantidad"]
            if cantidad > l["stock"]:
                c.problemas.append(f"De {descripcion} quedan {l['stock']}: ajusté la cantidad.")
                cantidad = l["stock"]
                self.almacen.poner_cantidad(telefono, l["sku"], cantidad)
            c.lineas.append({"sku": l["sku"], "descripcion": descripcion, "cantidad": cantidad,
                             "precio_unitario_centavos": l["precio_centavos"],
                             "total_centavos": cantidad * l["precio_centavos"]})
            c.subtotal += cantidad * l["precio_centavos"]
        return c

    def cargar_orden(self, telefono: str, items, ahora: datetime) -> tuple[int, list[str]]:
        """Mensaje `order` del catálogo nativo de WhatsApp -> carrito. Usa los precios PROPIOS, no los del mensaje."""
        cargados, problemas = 0, []
        for item in items:
            try:
                self.agregar(telefono, item.sku, min(item.cantidad, self.max_unidades), ahora)
                cargados += 1
            except ErrorTienda as e:
                variante = self.almacen.variante(item.sku)
                problemas.append(str(e) if variante else f"El producto {item.sku} no está en el catálogo.")
        return cargados, problemas

    # ------------------------------------------------------------------ pedido
    def crear_pedido(self, telefono: str, nombre: str, entrega: str, direccion: str, ahora: datetime) -> dict:
        if entrega not in ("envio", "retiro"):
            raise ErrorTienda("Elegí envío o retiro.")
        if entrega == "envio" and not self.negocio.envio_habilitado:
            raise ErrorTienda("Por ahora no hacemos envíos.")
        if entrega == "retiro" and not self.negocio.retiro_habilitado:
            raise ErrorTienda("Por ahora no hay retiro en el local.")
        carrito = self.carrito(telefono)
        if carrito.problemas:
            raise ErrorTienda("Cambió algo en tu carrito: " + " ".join(carrito.problemas))
        if not carrito.lineas:
            raise ErrorTienda("Tu carrito está vacío.")
        envio = self.negocio.costo_envio(carrito.subtotal) if entrega == "envio" else 0
        vence = ahora + self.pago_vence
        datos = {"referencia": nueva_referencia(), "telefono": telefono, "nombre_cliente": nombre[:80],
                 "entrega": entrega, "direccion": direccion[:300] if entrega == "envio" else "",
                 "subtotal_centavos": carrito.subtotal, "envio_centavos": envio,
                 "total_centavos": carrito.subtotal + envio, "moneda": self.negocio.moneda, "vence": a_texto(vence)}
        pedido_id = self.almacen.crear_pedido(datos, carrito.lineas, a_texto(ahora))
        pedido = self.almacen.pedido(pedido_id)
        try:
            link = self.pagos.crear_link(pedido, pedido["items"], vence)
            self.almacen.guardar_link(pedido_id, link.preferencia_id, link.url, a_texto(ahora))
        except ErrorPagos as e:
            # El pedido queda creado: el dueño lo ve en el panel y puede cobrarlo de otra forma.
            log.error("No se pudo crear el link de pago del pedido %s: %s", pedido_id, e)
            self.avisos.al_dueno("link_fallido", f"Pedido #{pedido_id}: no se pudo generar el link de pago "
                                 f"({self.negocio.precio(pedido['total_centavos'])}). Contactá al cliente {mostrar_contacto(telefono)}.",
                                 ahora, pedido)
        return self.almacen.pedido(pedido_id)

    def texto_pedido(self, p: dict, con_estado: bool = True) -> str:
        lineas = [f"Pedido #{p['id']}"]
        if con_estado:
            lineas[0] += f" - {texto_estado(p)}"
        for i in p["items"]:
            lineas.append(f"- {i['cantidad']} x {i['descripcion']}: "
                          f"{self.negocio.precio(i['cantidad'] * i['precio_unitario_centavos'])}")
        if p["entrega"] == "envio":
            costo = self.negocio.precio(p["envio_centavos"]) if p["envio_centavos"] else "gratis"
            lineas.append(f"Envío a {p['direccion']}: {costo}")
        else:
            lineas.append(f"Retiro en {self.negocio.retiro_direccion}" if self.negocio.retiro_direccion else "Retiro en el local")
        lineas.append(f"Total: {self.negocio.precio(p['total_centavos'])}")
        if p.get("seguimiento") and p["estado"] in ("enviado", "entregado"):
            lineas.append(f"Seguimiento: {p['seguimiento']}")
        return "\n".join(lineas)

    # ------------------------------------------------------------------ pagos
    def procesar_pago(self, pago_id: str, ahora: datetime) -> str:
        """Consulta el pago al proveedor y actúa según lo que diga. Lanza ErrorPagos si el proveedor no responde
        (el webhook devuelve 503 para que Mercado Pago reintente)."""
        pago = self.pagos.consultar(pago_id)
        if pago is None:
            log.warning("Aviso de un pago que no existe (%s): se ignora", pago_id)
            return "inexistente"
        pedido = self.almacen.pedido_por_referencia(pago.referencia)
        if not pedido:
            log.warning("Pago %s con referencia desconocida %r: se ignora", pago_id, pago.referencia)
            return "desconocido"
        if pago.estado in ("rejected", "cancelled"):
            if pedido["estado"] == "nuevo":
                self.avisos.al_cliente(pedido["telefono"], f"El pago del pedido #{pedido['id']} no se aprobó. Podés "
                                       f"intentar de nuevo con el mismo link:\n{pedido['link_pago']}",
                                       (str(pedido["id"]), "pago rechazado"))
            return "rechazado"
        if pago.estado in PAGO_REVERTIDO:
            # Un pago que ya estaba aprobado y después se devolvió, se contracargó o entró en disputa: el pedido
            # sigue como está (el dueño decide), pero queda marcado y se le avisa una sola vez.
            if pedido["pago_id"] == pago.id and pedido["estado"] in ("pagado", "enviado", "entregado"):
                nota = (f"El pago {pago.id} figura '{pago.estado}' ({PAGO_REVERTIDO[pago.estado]}) en Mercado Pago: "
                        "revisar antes de despachar")
                if self.almacen.marcar_revisar(pedido["id"], nota, a_texto(ahora)):
                    self.avisos.al_dueno("revisar_pago", f"Revisar el pedido #{pedido['id']}: {nota}", ahora,
                                         self.almacen.pedido(pedido["id"]))
            return "revertido"
        if pago.estado != "approved":
            return "pendiente"  # pending / in_process: se espera el próximo aviso
        resultado, pedido = self.almacen.confirmar_pago(pago.referencia, pago.id, pago.monto_centavos, pago.moneda,
                                                        a_texto(ahora))
        self._despues_del_pago(resultado, pedido, pago.id, ahora)
        return resultado

    def marcar_pagado_manual(self, pedido_id: int, ahora: datetime) -> str:
        """Pago por transferencia o efectivo: el dueño lo marca desde el panel (descuenta stock igual)."""
        pedido = self.almacen.pedido(pedido_id)
        if not pedido:
            raise ErrorTienda("No existe ese pedido")
        resultado, pedido = self.almacen.confirmar_pago(pedido["referencia"], f"manual-{pedido_id}",
                                                        pedido["total_centavos"], pedido["moneda"], a_texto(ahora))
        self._despues_del_pago(resultado, pedido, f"manual-{pedido_id}", ahora)
        return resultado

    def _despues_del_pago(self, resultado: str, pedido: dict | None, pago_id: str, ahora: datetime) -> None:
        if resultado == "pagado":
            self.avisos.al_cliente(pedido["telefono"],
                                   f"Recibimos tu pago. Gracias!\n\n{self.texto_pedido(pedido, con_estado=False)}\n\n"
                                   "Te avisamos por acá cuando lo despachemos. Para ver el estado escribí *mis pedidos*.",
                                   (str(pedido["id"]), ESTADOS_TEXTO["pagado"]))
            texto = (f"Nuevo pedido pagado #{pedido['id']} de {pedido['nombre_cliente'] or 'cliente'} "
                     f"({mostrar_contacto(pedido['telefono'])})\n{self.texto_pedido(pedido, con_estado=False)}")
            if pedido["falta_stock"]:
                texto += f"\nATENCIÓN, falta stock: {pedido['falta_stock']}"
            self.avisos.al_dueno("pedido_pagado", texto, ahora, pedido)
        elif resultado in ("monto_distinto", "ya_pagado_otro", "pedido_cancelado"):
            pedido = self.almacen.pedido(pedido["id"])
            self.avisos.al_dueno("revisar_pago", f"Revisar el pedido #{pedido['id']}: {pedido['revisar']}", ahora, pedido)

    # ------------------------------------------------------------------ estados (panel)
    def cambiar_estado(self, pedido_id: int, nuevo: str, ahora: datetime, seguimiento: str = "",
                       avisar: bool = True) -> str:
        """Devuelve cómo se avisó al cliente: 'texto', 'plantilla', 'sin_aviso', 'error' o 'no'."""
        if nuevo == "pagado":
            resultado = self.marcar_pagado_manual(pedido_id, ahora)
            if resultado != "pagado":
                raise ErrorTienda(f"No se pudo marcar como pagado ({resultado})")
            return "texto"
        if nuevo not in TRANSICIONES:
            raise ErrorTienda("Estado inválido")
        if not self.almacen.cambiar_estado(pedido_id, nuevo, TRANSICIONES[nuevo], a_texto(ahora), "desde el panel",
                                           seguimiento.strip()):
            pedido = self.almacen.pedido(pedido_id)
            if not pedido:
                raise ErrorTienda("No existe ese pedido")
            raise ErrorTienda(f"El pedido #{pedido_id} está {pedido['estado']}: no se puede pasar a {nuevo}")
        if not avisar:
            return "no"
        pedido = self.almacen.pedido(pedido_id)
        textos = {"enviado": "Tu pedido #{id} ya salió." + (f" Seguimiento: {pedido['seguimiento']}"
                                                            if pedido["seguimiento"] else ""),
                  "entregado": "Tu pedido #{id} figura como entregado. Gracias por tu compra!",
                  "cancelado": "Tu pedido #{id} fue cancelado. Si tenés dudas escribí *hablar con una persona*."}
        if nuevo == "enviado" and pedido["entrega"] == "retiro":
            textos["enviado"] = "Tu pedido #{id} está listo para retirar" + (
                f" en {self.negocio.retiro_direccion}" if self.negocio.retiro_direccion else "") + (
                f" ({self.negocio.retiro_horario})" if self.negocio.retiro_horario else "") + "."
        return self.avisos.al_cliente(pedido["telefono"], textos[nuevo].format(id=pedido_id),
                                      (str(pedido_id), texto_estado(pedido)))

    def cancelar_vencidos(self, ahora: datetime) -> int:
        """Pedidos sin pagar cuyo link venció: se cancelan (no tenían stock descontado)."""
        cancelados = 0
        for pedido_id in self.almacen.pedidos_vencidos(a_texto(ahora)):
            if self.almacen.cambiar_estado(pedido_id, "cancelado", ("nuevo",), a_texto(ahora), DETALLE_VENCIDO):
                cancelados += 1
        return cancelados

    def fecha(self, texto: str | None) -> str:
        return local(texto, self.zona)
