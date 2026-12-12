"""La conversación por WhatsApp: menú, catálogo, búsqueda, carrito, envío o retiro, pago, mis pedidos y pase a una
persona.

Cada opción de lista o botón lleva en su id lo que hace falta ("var|REM-AZ-M", "cant|REM-AZ-M|2"), así un toque en
una lista vieja también funciona; igual todo se revalida (stock, precio, que el pedido sea de ese teléfono). Los ids
que vienen del chat se tratan como datos del usuario.
"""

import logging
import re
import threading
from collections import defaultdict, deque
from datetime import datetime, timedelta

from .catalogo import normalizar
from .tienda import ErrorTienda, Tienda, nombre_variante, texto_estado
from .tiempo import a_texto
from .whatsapp import Botones, Entrante, Fila, Imagen, Lista, Salida, Texto, mostrar_contacto

log = logging.getLogger("ventas.chat")

POR_PAGINA = 9  # + "Ver más" = 10 filas, el máximo de WhatsApp
SALUDOS = {"hola", "menu", "inicio", "volver", "buenas", "buen dia", "buenos dias", "buenas tardes", "buenas noches",
           "empezar", "0", "hi", "holis", "ola"}
PIDE_HUMANO = {"humano", "persona", "asesor", "vendedor", "operador", "hablar con una persona", "hablar con alguien",
               "atencion", "ayuda humana"}
PALABRAS_HUMANO = {"humano", "persona", "asesor", "asesora", "vendedor", "vendedora", "operador", "operadora"}
PIDE_PEDIDOS = {"mis pedidos", "mi pedido", "pedido", "pedidos", "estado", "estado de mi pedido", "seguimiento"}
PIDE_CARRITO = {"carrito", "mi carrito", "ver carrito"}
PIDE_CATALOGO = {"catalogo", "ver catalogo", "productos", "lista", "precios", "lista de precios"}


class Chat:
    def __init__(self, tienda: Tienda, max_mensajes_minuto: int = 20, horas_pausa_humano: int = 12):
        self.t, self.almacen, self.negocio = tienda, tienda.almacen, tienda.negocio
        self.max_mensajes_minuto, self.horas_pausa_humano = max_mensajes_minuto, horas_pausa_humano
        self._recientes: dict[str, deque] = defaultdict(deque)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._lock_locks = threading.Lock()

    # ------------------------------------------------------------------ entrada
    def procesar(self, m: Entrante, ahora: datetime) -> list[Salida]:
        if not self.almacen.marcar_procesado(m.id, m.telefono, a_texto(ahora)):
            log.info("Mensaje %s repetido (reintento de Meta): se ignora", m.id)
            return []
        with self._lock_locks:
            lock = self._locks[m.telefono]
        with lock:  # dos mensajes casi juntos del mismo cliente no se pisan el carrito ni el estado
            self.almacen.registrar_entrante(m.telefono, m.nombre, a_texto(ahora))
            if self._demasiados(m.telefono, ahora):
                log.warning("Demasiados mensajes de %s en un minuto: se ignora %s", m.telefono, m.id)
                return []
            conv = self.almacen.conversacion(m.telefono)
            if conv["humano_hasta"] and conv["humano_hasta"] > a_texto(ahora):
                log.info("%s está con una persona: el bot no responde", m.telefono)
                return []
            try:
                return self._responder(m, conv, ahora)
            except ErrorTienda as e:
                return [Texto(m.telefono, str(e)), self._menu(m.telefono, ahora, "¿Qué querés hacer?")]

    def _demasiados(self, telefono: str, ahora: datetime) -> bool:
        cola = self._recientes[telefono]
        while cola and cola[0] < ahora - timedelta(minutes=1):
            cola.popleft()
        cola.append(ahora)
        return len(cola) > self.max_mensajes_minuto

    def _ir(self, tel: str, estado: str, datos: dict, ahora: datetime) -> None:
        self.almacen.guardar_estado(tel, estado, datos, a_texto(ahora))

    def _responder(self, m: Entrante, conv: dict, ahora: datetime) -> list[Salida]:
        tel, estado, datos = m.telefono, conv["estado"], conv["datos"]
        if m.tipo == "order":
            return self._orden(m, ahora)
        if m.opcion_id and m.tipo in ("interactive", "button"):
            return self._opcion(m, conv, ahora)
        if m.tipo != "text":
            return [Texto(tel, "Por ahora solo leo mensajes de texto y las opciones del menú."), self._menu(tel, ahora)]
        texto = normalizar(m.texto)
        if not texto:
            return [self._menu(tel, ahora)]
        if texto in SALUDOS:
            return [self._menu(tel, ahora, self._saludo(conv, m))]
        if texto in PIDE_HUMANO or PALABRAS_HUMANO & set(texto.split()):
            return self._humano(tel, conv, ahora)
        if texto in PIDE_PEDIDOS:
            return self._mis_pedidos(tel, ahora)
        if texto in PIDE_CARRITO:
            return self._carrito(tel, ahora)
        if texto in PIDE_CATALOGO:
            return self._categorias(tel, ahora)
        # Respuestas escritas a una pregunta del bot.
        if estado == "cantidad" and re.fullmatch(r"\d{1,4}", texto):
            return self._agregar(tel, datos.get("sku", ""), int(texto), ahora)
        if estado == "direccion":
            return self._recibir_direccion(tel, m.texto, conv, ahora)
        if estado == "nombre":
            return self._recibir_nombre(tel, m.texto, datos, ahora)
        if texto in ("cancelar", "salir"):
            self._ir(tel, "inicio", {}, ahora)
            return [self._menu(tel, ahora, "Listo. ¿Qué querés hacer?")]
        # Cualquier otra cosa: se busca en el catálogo.
        return self._buscar(tel, m.texto, ahora, saludo=self._saludo(conv, m) if estado == "inicio" else "")

    def _saludo(self, conv: dict, m: Entrante) -> str:
        nombre = (conv.get("nombre") or m.nombre or "").split(" ")[0]
        hola = f"Hola {nombre}!" if nombre else "Hola!"
        return self.negocio.bienvenida or f"{hola} Soy el asistente de ventas de {self.negocio.nombre}."

    # ------------------------------------------------------------------ opciones
    def _opcion(self, m: Entrante, conv: dict, ahora: datetime) -> list[Salida]:
        tel, datos = m.telefono, conv["datos"]
        partes = m.opcion_id.split("|")
        clave, arg = partes[0], (partes[1] if len(partes) > 1 else "")
        try:
            if clave == "m":
                return {"catalogo": lambda: self._categorias(tel, ahora),
                        "buscar": lambda: self._pedir_busqueda(tel, ahora),
                        "carrito": lambda: self._carrito(tel, ahora),
                        "pedidos": lambda: self._mis_pedidos(tel, ahora),
                        "humano": lambda: self._humano(tel, conv, ahora),
                        }.get(arg, lambda: [self._menu(tel, ahora)])()
            if clave == "cat":
                pagina = int(partes[2]) if len(partes) > 2 else 0
                return self._productos(tel, arg, max(0, pagina), ahora)
            if clave == "prod":
                pagina = int(partes[2]) if len(partes) > 2 else 0
                return self._producto(tel, arg, ahora, max(0, pagina))
            if clave == "var":
                return self._pedir_cantidad(tel, arg, ahora)
            if clave == "cant":
                return self._agregar(tel, arg, int(partes[2]), ahora)
            if clave == "car":
                if arg == "fin":
                    return self._finalizar(tel, ahora)
                if arg == "seguir":
                    return self._categorias(tel, ahora)
                if arg == "vaciar":
                    self.almacen.vaciar_carrito(tel)
                    return [self._menu(tel, ahora, "Vacié tu carrito. ¿Qué querés hacer?")]
                if arg == "quitar" and len(partes) > 2:
                    self.almacen.poner_cantidad(tel, partes[2], 0)
                    return self._carrito(tel, ahora)
                return self._carrito(tel, ahora)
            if clave == "ent":
                return self._elegir_entrega(tel, arg, conv, ahora)
            if clave == "conf":
                if arg == "si":
                    if conv["estado"] != "confirmar":
                        return self._confirmar_repetido(tel, ahora)
                    return self._confirmar(tel, datos, ahora)
                if arg == "datos":
                    return self._finalizar(tel, ahora)
                self._ir(tel, "inicio", {}, ahora)
                return [self._menu(tel, ahora, "Listo, no se hizo el pedido. Tu carrito sigue guardado.")]
            if clave == "ped":
                return self._detalle_pedido(tel, int(arg), ahora)
        except (ValueError, IndexError):
            log.warning("Opción inválida de %s: %r", tel, m.opcion_id)
        return [self._menu(tel, ahora, "Esa opción ya no está disponible. ¿Qué querés hacer?")]

    # ------------------------------------------------------------------ pantallas
    def _menu(self, tel: str, ahora: datetime, texto: str = "¿Qué querés hacer?") -> Lista:
        self._ir(tel, "menu", {}, ahora)
        filas = [Fila("m|catalogo", "Ver catálogo", "Productos por categoría"),
                 Fila("m|buscar", "Buscar un producto", "Escribí lo que buscás"),
                 Fila("m|carrito", "Ver mi carrito"),
                 Fila("m|pedidos", "Mis pedidos", "Estado y seguimiento"),
                 Fila("m|humano", "Hablar con una persona")]
        return Lista(tel, texto + "\n\nTambién podés escribir directamente lo que buscás (ej.: *remera azul*).",
                     "Ver opciones", tuple(filas), "Menú")

    def _pedir_busqueda(self, tel: str, ahora: datetime) -> list[Salida]:
        self._ir(tel, "buscando", {}, ahora)
        return [Texto(tel, "Escribí qué estás buscando (por ejemplo: *buzo talle 12* o *remera azul*).")]

    def _categorias(self, tel: str, ahora: datetime) -> list[Salida]:
        categorias = self.almacen.categorias()
        if not categorias:
            return [Texto(tel, "Por ahora no tenemos productos disponibles."), self._menu(tel, ahora)]
        if len(categorias) == 1:
            return self._productos(tel, categorias[0]["categoria"], 0, ahora)
        self._ir(tel, "categorias", {}, ahora)
        filas = [Fila(f"cat|{c['categoria']}", c["categoria"], f"{c['cantidad']} producto(s)") for c in categorias[:10]]
        if len(categorias) > 10:  # WhatsApp muestra 10 filas como máximo: la última pasa a ser "buscar"
            filas = filas[:9] + [Fila("m|buscar", "Buscar otro producto", f"Hay {len(categorias)} categorías")]
        return [Lista(tel, "Elegí una categoría:", "Categorías", tuple(filas), "Categorías")]

    def _productos(self, tel: str, categoria: str, pagina: int, ahora: datetime) -> list[Salida]:
        productos = self.almacen.productos(categoria)
        if not productos:
            return [Texto(tel, "No hay productos disponibles en esa categoría."), *self._categorias(tel, ahora)]
        self._ir(tel, "productos", {"categoria": categoria}, ahora)
        desde = pagina * POR_PAGINA
        if desde >= len(productos):
            desde, pagina = 0, 0
        trozo = productos[desde:desde + POR_PAGINA]
        filas = [Fila(f"prod|{p['id']}", p["nombre"], self.t.rango_precio(p)) for p in trozo]
        if desde + POR_PAGINA < len(productos):
            filas.append(Fila(f"cat|{categoria}|{pagina + 1}", "Ver más", f"Página {pagina + 2}"))
        return [Lista(tel, f"{categoria}: elegí un producto para ver talles, colores y fotos.", "Productos",
                      tuple(filas), categoria[:24])]

    def _buscar(self, tel: str, consulta: str, ahora: datetime, saludo: str = "") -> list[Salida]:
        resultados = self.t.buscar(consulta)
        if not resultados:
            self._ir(tel, "buscando", {}, ahora)
            return [Texto(tel, (saludo + "\n\n" if saludo else "") + f"No encontré nada parecido a \"{consulta[:60]}\". "
                          "Probá con otra palabra o mirá el catálogo."), self._menu(tel, ahora)]
        if len(resultados) == 1:
            salida = self._producto(tel, resultados[0]["id"], ahora)
            return ([Texto(tel, saludo)] if saludo else []) + salida
        self._ir(tel, "resultados", {"consulta": consulta[:100]}, ahora)
        filas = [Fila(f"prod|{p['id']}", p["nombre"], self.t.rango_precio(p)) for p in resultados]
        texto = (saludo + "\n\n" if saludo else "") + f"Encontré esto para \"{consulta[:60]}\":"
        return [Lista(tel, texto, "Ver resultados", tuple(filas), "Resultados")]

    def _producto(self, tel: str, producto_id: str, ahora: datetime, pagina: int = 0) -> list[Salida]:
        producto = self.almacen.producto(producto_id)
        variantes = self.almacen.variantes(producto_id) if producto else []
        if not producto or not variantes:
            return [Texto(tel, "Ese producto ya no está disponible."), self._menu(tel, ahora)]
        salidas: list[Salida] = []
        detalle = producto["nombre"] + (f"\n{producto['descripcion']}" if producto["descripcion"] else "")
        if pagina * POR_PAGINA >= len(variantes):
            pagina = 0
        if producto["foto"] and pagina == 0:
            salidas.append(Imagen(tel, producto["foto"], detalle))
        if len(variantes) == 1:
            v = {**variantes[0], "producto": producto["nombre"]}
            if not producto["foto"]:
                salidas.append(Texto(tel, detalle))
            return salidas + self._pedir_cantidad(tel, v["sku"], ahora)
        self._ir(tel, "variantes", {"producto": producto_id}, ahora)
        filas = []
        # 10 filas como máximo: si hay más variantes (ej. calzado del 34 al 45) se pagina con "Ver más".
        trozo = variantes if len(variantes) <= 10 else variantes[pagina * POR_PAGINA:(pagina + 1) * POR_PAGINA]
        for v in trozo:
            titulo = " - ".join(x for x in (v["talle"], v["color"], v["variante"]) if x) or v["sku"]
            quedan = f" (quedan {v['stock']})" if v["stock"] <= 3 else ""
            filas.append(Fila(f"var|{v['sku']}", titulo, self.negocio.precio(v["precio_centavos"]) + quedan))
        if len(variantes) > 10 and (pagina + 1) * POR_PAGINA < len(variantes):
            filas.append(Fila(f"prod|{producto_id}|{pagina + 1}", "Ver más", "Más talles y colores"))
        texto = ("" if producto["foto"] or pagina else detalle + "\n\n") + "Elegí talle / color:"
        return salidas + [Lista(tel, texto, "Ver opciones", tuple(filas), "Disponibles")]

    def _pedir_cantidad(self, tel: str, sku: str, ahora: datetime) -> list[Salida]:
        v = self.almacen.variante(sku)
        if not v or v["stock"] <= 0:
            return [Texto(tel, "Esa opción se quedó sin stock."), self._menu(tel, ahora)]
        self._ir(tel, "cantidad", {"sku": v["sku"]}, ahora)
        opciones = tuple((f"cant|{v['sku']}|{n}", str(n)) for n in (1, 2, 3) if n <= v["stock"])
        return [Botones(tel, f"{nombre_variante(v)}: {self.negocio.precio(v['precio_centavos'])} c/u.\n"
                             "¿Cuántos querés? Tocá un botón o escribí la cantidad.", opciones)]

    def _agregar(self, tel: str, sku: str, cantidad: int, ahora: datetime) -> list[Salida]:
        try:
            variante, final = self.t.agregar(tel, sku, cantidad, ahora)
        except ErrorTienda as e:
            self._ir(tel, "inicio", {}, ahora)
            return [Texto(tel, str(e)), self._botones_carrito(tel, "¿Qué hacemos?")]
        self._ir(tel, "carrito", {}, ahora)
        c = self.t.carrito(tel)
        return [self._botones_carrito(tel, f"Agregué {cantidad} x {nombre_variante(variante)} al carrito "
                                           f"(ahora tenés {final}).\nSubtotal: {self.negocio.precio(c.subtotal)}")]

    def _botones_carrito(self, tel: str, texto: str) -> Botones:
        return Botones(tel, texto, (("car|fin", "Finalizar compra"), ("car|seguir", "Seguir comprando"),
                                    ("m|carrito", "Ver carrito")))

    def _carrito(self, tel: str, ahora: datetime) -> list[Salida]:
        c = self.t.carrito(tel)
        avisos = [Texto(tel, "\n".join(c.problemas))] if c.problemas else []
        if not c.lineas:
            return avisos + [self._menu(tel, ahora, "Tu carrito está vacío. ¿Qué querés hacer?")]
        self._ir(tel, "carrito", {}, ahora)
        lineas = [f"- {l['cantidad']} x {l['descripcion']}: {self.negocio.precio(l['total_centavos'])}" for l in c.lineas]
        texto = "Tu carrito:\n" + "\n".join(lineas) + f"\n\nSubtotal: {self.negocio.precio(c.subtotal)}"
        filas = [Fila("car|fin", "Finalizar compra"), Fila("car|seguir", "Seguir comprando")]
        filas += [Fila(f"car|quitar|{l['sku']}", f"Quitar {l['descripcion']}", f"{l['cantidad']} unidad(es)")
                  for l in c.lineas[:7]]
        filas.append(Fila("car|vaciar", "Vaciar carrito"))
        return avisos + [Lista(tel, texto, "Opciones", tuple(filas), "Carrito")]

    def _orden(self, m: Entrante, ahora: datetime) -> list[Salida]:
        if not m.orden:
            return [Texto(m.telefono, "No pude leer tu pedido del catálogo."), self._menu(m.telefono, ahora)]
        cargados, problemas = self.t.cargar_orden(m.telefono, m.orden, ahora)
        salidas: list[Salida] = []
        if problemas:
            salidas.append(Texto(m.telefono, "\n".join(problemas[:10])))
        if not cargados:
            return salidas + [self._menu(m.telefono, ahora)]
        return salidas + self._carrito(m.telefono, ahora)

    # ------------------------------------------------------------------ compra
    def _finalizar(self, tel: str, ahora: datetime) -> list[Salida]:
        c = self.t.carrito(tel)
        if not c.lineas:
            return ([Texto(tel, "\n".join(c.problemas))] if c.problemas else []) + [
                self._menu(tel, ahora, "Tu carrito está vacío. ¿Qué querés hacer?")]
        n = self.negocio
        if n.envio_habilitado and n.retiro_habilitado:
            self._ir(tel, "entrega", {}, ahora)
            envio = self._texto_envio(c.subtotal)
            retiro = f"Retiro sin cargo en {n.retiro_direccion}" if n.retiro_direccion else "Retiro sin cargo"
            return [Botones(tel, f"¿Cómo lo querés recibir?\n- Envío: {envio}\n- {retiro}"
                                 + (f" ({n.retiro_horario})" if n.retiro_horario else ""),
                            (("ent|envio", "Envío a domicilio"), ("ent|retiro", "Retiro en el local")))]
        return self._elegir_entrega(tel, "envio" if n.envio_habilitado else "retiro",
                                    self.almacen.conversacion(tel), ahora)

    def _texto_envio(self, subtotal: int) -> str:
        n = self.negocio
        costo = n.costo_envio(subtotal)
        texto = self.negocio.precio(costo) if costo else "gratis"
        if costo and n.envio_gratis_desde:
            texto += f" (gratis desde {n.precio(n.envio_gratis_desde)})"
        return texto + (f". {n.envio_detalle}" if n.envio_detalle else "")

    def _elegir_entrega(self, tel: str, entrega: str, conv: dict, ahora: datetime) -> list[Salida]:
        if entrega == "envio":
            self._ir(tel, "direccion", {"entrega": "envio"}, ahora)
            return [Texto(tel, "Escribí en un solo mensaje: nombre y apellido, dirección (calle y número, piso/depto), "
                               "localidad y código postal.")]
        if entrega == "retiro":
            self._ir(tel, "nombre", {"entrega": "retiro"}, ahora)
            return [Texto(tel, "¿A nombre de quién preparamos el pedido? (nombre y apellido)")]
        return [self._menu(tel, ahora)]

    def _recibir_direccion(self, tel: str, texto: str, conv: dict, ahora: datetime) -> list[Salida]:
        direccion = " ".join(texto.split())[:300]
        if len(direccion) < 15 or not re.search(r"\d", direccion):
            return [Texto(tel, "Me falta información: necesito nombre, calle y número, localidad y código postal "
                               "en un solo mensaje. (Escribí *cancelar* para volver al menú.)")]
        nombre = direccion.split(",")[0][:80] if "," in direccion else (conv.get("nombre") or "")
        return self._resumen(tel, {"entrega": "envio", "direccion": direccion, "nombre": nombre}, ahora)

    def _recibir_nombre(self, tel: str, texto: str, datos: dict, ahora: datetime) -> list[Salida]:
        nombre = " ".join(texto.split())[:80]
        if len(nombre) < 3:
            return [Texto(tel, "Escribí nombre y apellido de quien retira.")]
        return self._resumen(tel, {"entrega": "retiro", "direccion": "", "nombre": nombre}, ahora)

    def _resumen(self, tel: str, datos: dict, ahora: datetime) -> list[Salida]:
        c = self.t.carrito(tel)
        if not c.lineas:
            return [self._menu(tel, ahora, "Tu carrito está vacío.")]
        self._ir(tel, "confirmar", datos, ahora)
        envio = self.negocio.costo_envio(c.subtotal) if datos["entrega"] == "envio" else 0
        lineas = [f"- {l['cantidad']} x {l['descripcion']}: {self.negocio.precio(l['total_centavos'])}" for l in c.lineas]
        if datos["entrega"] == "envio":
            lineas.append(f"Envío a: {datos['direccion']} ({self.negocio.precio(envio) if envio else 'gratis'})")
        else:
            lineas.append(f"Retira: {datos['nombre']}"
                          + (f" en {self.negocio.retiro_direccion}" if self.negocio.retiro_direccion else ""))
        lineas.append(f"Total: {self.negocio.precio(c.subtotal + envio)}")
        avisos = [Texto(tel, "\n".join(c.problemas))] if c.problemas else []
        return avisos + [Botones(tel, "Revisá tu pedido:\n" + "\n".join(lineas),
                                 (("conf|si", "Confirmar y pagar"), ("conf|datos", "Cambiar datos"),
                                  ("conf|no", "Cancelar")))]

    def _confirmar(self, tel: str, datos: dict, ahora: datetime) -> list[Salida]:
        if datos.get("entrega") not in ("envio", "retiro"):
            return self._finalizar(tel, ahora)  # botón viejo: se vuelve a pedir la entrega
        pedido = self.t.crear_pedido(tel, datos.get("nombre", ""), datos["entrega"], datos.get("direccion", ""), ahora)
        self._ir(tel, "inicio", {}, ahora)
        if not pedido["link_pago"]:
            return [Texto(tel, f"Registré tu pedido #{pedido['id']} pero no pude generar el link de pago. "
                               "Te escribimos enseguida para coordinar el pago.")]
        vence = self.t.fecha(pedido["vence"])
        return [Texto(tel, f"Listo, tu pedido es el #{pedido['id']}.\n\n{self.t.texto_pedido(pedido, con_estado=False)}"
                           f"\n\nPagá desde este link (vence el {vence}):\n{pedido['link_pago']}\n\n"
                           "Cuando se acredite te aviso por acá. El stock se reserva recién al pagar.")]

    def _confirmar_repetido(self, tel: str, ahora: datetime) -> list[Salida]:
        """Doble toque en "Confirmar y pagar" (o un botón viejo): no se crea otro pedido; se reenvía el link."""
        ultimos = self.almacen.pedidos_de(tel, 1)
        if ultimos and ultimos[0]["estado"] == "nuevo" and ultimos[0]["link_pago"] and ultimos[0]["vence"] > a_texto(ahora):
            return [Texto(tel, f"Tu pedido #{ultimos[0]['id']} ya está registrado. Link de pago:\n"
                               f"{ultimos[0]['link_pago']}")]
        return self._finalizar(tel, ahora)

    # ------------------------------------------------------------------ pedidos y humano
    def _mis_pedidos(self, tel: str, ahora: datetime) -> list[Salida]:
        pedidos = self.almacen.pedidos_de(tel, limite=9)
        if not pedidos:
            return [self._menu(tel, ahora, "Todavía no tenés pedidos. ¿Qué querés hacer?")]
        if len(pedidos) == 1:
            return self._detalle_pedido(tel, pedidos[0]["id"], ahora)
        self._ir(tel, "pedidos", {}, ahora)
        filas = [Fila(f"ped|{p['id']}", f"#{p['id']} {texto_estado(p)}",
                      f"{self.negocio.precio(p['total_centavos'])} - {self.t.fecha(p['creado'])}") for p in pedidos]
        return [Lista(tel, "Tus últimos pedidos:", "Ver pedidos", tuple(filas), "Pedidos")]

    def _detalle_pedido(self, tel: str, pedido_id: int, ahora: datetime) -> list[Salida]:
        pedido = self.almacen.pedido_de(pedido_id, tel)
        if not pedido:
            return [self._menu(tel, ahora, "No encontré ese pedido. ¿Qué querés hacer?")]
        texto = self.t.texto_pedido(pedido)
        if pedido["estado"] == "nuevo" and pedido["link_pago"] and pedido["vence"] > a_texto(ahora):
            texto += f"\n\nLink de pago:\n{pedido['link_pago']}"
        return [Texto(tel, texto), self._menu(tel, ahora, "¿Algo más?")]

    def _humano(self, tel: str, conv: dict, ahora: datetime) -> list[Salida]:
        hasta = ahora + timedelta(hours=self.horas_pausa_humano)
        self.almacen.pasar_a_humano(tel, a_texto(hasta), a_texto(ahora))
        c = self.t.carrito(tel)
        carrito = ("\nCarrito: " + "; ".join(f"{l['cantidad']} x {l['descripcion']}" for l in c.lineas)) if c.lineas else ""
        self.t.avisos.al_dueno("pide_humano", f"{conv.get('nombre') or 'Un cliente'} ({mostrar_contacto(tel)}) quiere hablar con una "
                               f"persona.{carrito}\nEl bot queda en pausa con ese cliente hasta el "
                               f"{self.t.fecha(a_texto(hasta))} (o hasta que lo devuelvas desde el panel).", ahora)
        horario = f" Horario de atención: {self.negocio.atencion_humana}." if self.negocio.atencion_humana else ""
        return [Texto(tel, f"Listo, le avisé al equipo y te va a escribir una persona por este mismo chat.{horario}")]
