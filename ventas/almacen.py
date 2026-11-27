"""SQLite: catálogo (productos y variantes con stock), carritos, pedidos, conversaciones y mensajes procesados.

Fechas como texto UTC '2026-11-30T13:00:00Z' (un solo formato: ordena bien como texto). Dinero en centavos (int).
"""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .catalogo import FilaCatalogo, normalizar

ESQUEMA = """
CREATE TABLE IF NOT EXISTS productos (
    id TEXT PRIMARY KEY,
    nombre TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT 'General',
    descripcion TEXT NOT NULL DEFAULT '',
    foto TEXT NOT NULL DEFAULT '',
    busqueda TEXT NOT NULL DEFAULT '',     -- nombre, categoría, descripción, talles y colores normalizados
    activo INTEGER NOT NULL DEFAULT 1,
    orden INTEGER NOT NULL DEFAULT 0,
    actualizado TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS variantes (
    sku TEXT PRIMARY KEY COLLATE NOCASE,
    producto_id TEXT NOT NULL REFERENCES productos(id),
    talle TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    variante TEXT NOT NULL DEFAULT '',
    precio_centavos INTEGER NOT NULL CHECK (precio_centavos > 0),
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    stock_planilla INTEGER NOT NULL DEFAULT 0,   -- último valor importado (para aplicar solo las diferencias)
    activo INTEGER NOT NULL DEFAULT 1,
    orden INTEGER NOT NULL DEFAULT 0,
    actualizado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS variantes_producto ON variantes (producto_id, orden);

CREATE TABLE IF NOT EXISTS carritos (
    telefono TEXT NOT NULL,
    sku TEXT NOT NULL COLLATE NOCASE,
    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
    agregado TEXT NOT NULL,
    PRIMARY KEY (telefono, sku)
);

CREATE TABLE IF NOT EXISTS pedidos (
    id INTEGER PRIMARY KEY,
    referencia TEXT NOT NULL UNIQUE,            -- external_reference para Mercado Pago (no adivinable)
    telefono TEXT NOT NULL,
    nombre_cliente TEXT NOT NULL DEFAULT '',
    entrega TEXT NOT NULL CHECK (entrega IN ('envio', 'retiro')),
    direccion TEXT NOT NULL DEFAULT '',
    subtotal_centavos INTEGER NOT NULL,
    envio_centavos INTEGER NOT NULL DEFAULT 0,
    total_centavos INTEGER NOT NULL CHECK (total_centavos > 0),
    moneda TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'nuevo'
        CHECK (estado IN ('nuevo', 'pagado', 'enviado', 'entregado', 'cancelado')),
    falta_stock TEXT NOT NULL DEFAULT '',       -- detalle si al pagar no alcanzó el stock
    revisar TEXT NOT NULL DEFAULT '',           -- algo raro con el pago (monto distinto, pago de un cancelado...)
    pago_id TEXT,
    preferencia_id TEXT,
    link_pago TEXT NOT NULL DEFAULT '',
    seguimiento TEXT NOT NULL DEFAULT '',
    vence TEXT NOT NULL,
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL,
    pagado_en TEXT
);
CREATE INDEX IF NOT EXISTS pedidos_telefono ON pedidos (telefono, id);
CREATE INDEX IF NOT EXISTS pedidos_estado ON pedidos (estado, id);

CREATE TABLE IF NOT EXISTS pedido_items (
    id INTEGER PRIMARY KEY,
    pedido_id INTEGER NOT NULL REFERENCES pedidos(id),
    sku TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
    precio_unitario_centavos INTEGER NOT NULL,
    descontado INTEGER NOT NULL DEFAULT 0       -- unidades descontadas del stock al pagar
);
CREATE INDEX IF NOT EXISTS pedido_items_pedido ON pedido_items (pedido_id);

CREATE TABLE IF NOT EXISTS historial (
    id INTEGER PRIMARY KEY,
    pedido_id INTEGER NOT NULL REFERENCES pedidos(id),
    estado TEXT NOT NULL,
    detalle TEXT NOT NULL DEFAULT '',
    fecha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS historial_pedido ON historial (pedido_id, id);

CREATE TABLE IF NOT EXISTS pagos_simulados (
    id TEXT PRIMARY KEY,
    referencia TEXT NOT NULL,
    monto_centavos INTEGER NOT NULL,
    moneda TEXT NOT NULL,
    estado TEXT NOT NULL,
    creado TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversaciones (
    telefono TEXT PRIMARY KEY,
    nombre TEXT NOT NULL DEFAULT '',
    estado TEXT NOT NULL DEFAULT 'inicio',
    datos TEXT NOT NULL DEFAULT '{}',
    humano_hasta TEXT,                          -- mientras no venza, el bot no responde (atiende una persona)
    ultimo_entrante TEXT,
    actualizada TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mensajes_procesados (
    id TEXT PRIMARY KEY,
    telefono TEXT NOT NULL,
    recibido TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sincronizaciones (
    id INTEGER PRIMARY KEY,
    fecha TEXT NOT NULL,
    origen TEXT NOT NULL,
    resultado TEXT NOT NULL,
    detalle TEXT NOT NULL DEFAULT ''
);
"""

ESTADOS = ("nuevo", "pagado", "enviado", "entregado", "cancelado")
DETALLE_VENCIDO = "venció el link de pago"  # historial de los pedidos que canceló la tarea periódica


def _dicts(filas) -> list[dict]:
    return [dict(f) for f in filas]


class Almacen:
    def __init__(self, ruta: str | Path):
        self.ruta = str(ruta)
        if self.ruta != ":memory:":
            Path(self.ruta).parent.mkdir(parents=True, exist_ok=True)
        with self._conexion() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(ESQUEMA)

    @contextmanager
    def _conexion(self) -> Iterator[sqlite3.Connection]:
        # isolation_level=None: las transacciones se abren a mano (BEGIN IMMEDIATE) donde hace falta.
        con = sqlite3.connect(self.ruta, timeout=15, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=15000")
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def transaccion(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE toma el lock de escritura ANTES de leer: dos pagos o compras a la vez quedan en fila."""
        with self._conexion() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")

    @contextmanager
    def lectura(self) -> Iterator[sqlite3.Connection]:
        with self._conexion() as con:
            yield con

    # ------------------------------------------------------------------ catálogo
    def sincronizar(self, filas: list[FilaCatalogo], ahora: str) -> dict:
        """Aplica el catálogo leído. Stock: suma la DIFERENCIA con el último valor importado de la planilla.

        Ej.: la planilla decía 10, el bot vendió 3 (stock 7). Si la planilla sigue en 10, el stock queda 7. Si el dueño
        la sube a 15 (+5), el stock pasa a 12. Lo que ya no está en la planilla se desactiva (no se borra: hay pedidos
        que lo nombran).
        """
        cuenta = {"nuevas": 0, "actualizadas": 0, "desactivadas": 0}
        productos: dict[str, dict] = {}
        for f in filas:
            p = productos.setdefault(f.producto_id, {"nombre": f.producto, "categoria": f.categoria, "descripcion": "",
                                                     "foto": "", "orden": f.orden, "activo": False, "palabras": set()})
            p["descripcion"] = p["descripcion"] or f.descripcion
            p["foto"] = p["foto"] or f.foto
            p["activo"] = p["activo"] or f.activo
            p["palabras"].update(normalizar(" ".join((f.producto, f.categoria, f.descripcion, f.talle, f.color,
                                                      f.variante))).split())
        with self.transaccion() as con:
            for pid, p in productos.items():
                con.execute(
                    "INSERT INTO productos (id, nombre, categoria, descripcion, foto, busqueda, activo, orden, actualizado) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET nombre = excluded.nombre, "
                    "categoria = excluded.categoria, descripcion = excluded.descripcion, foto = excluded.foto, "
                    "busqueda = excluded.busqueda, activo = excluded.activo, orden = excluded.orden, "
                    "actualizado = excluded.actualizado",
                    (pid, p["nombre"], p["categoria"], p["descripcion"], p["foto"], " ".join(sorted(p["palabras"])),
                     int(p["activo"]), p["orden"], ahora))
            for f in filas:
                previa = con.execute("SELECT stock, stock_planilla FROM variantes WHERE sku = ?", (f.sku,)).fetchone()
                if previa is None:
                    con.execute(
                        "INSERT INTO variantes (sku, producto_id, talle, color, variante, precio_centavos, stock, "
                        "stock_planilla, activo, orden, actualizado) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (f.sku, f.producto_id, f.talle, f.color, f.variante, f.precio_centavos, f.stock, f.stock,
                         int(f.activo), f.orden, ahora))
                    cuenta["nuevas"] += 1
                else:
                    stock = max(0, previa["stock"] + f.stock - previa["stock_planilla"])
                    con.execute(
                        "UPDATE variantes SET producto_id = ?, talle = ?, color = ?, variante = ?, precio_centavos = ?, "
                        "stock = ?, stock_planilla = ?, activo = ?, orden = ?, actualizado = ? WHERE sku = ?",
                        (f.producto_id, f.talle, f.color, f.variante, f.precio_centavos, stock, f.stock, int(f.activo),
                         f.orden, ahora, f.sku))
                    cuenta["actualizadas"] += 1
            skus = [f.sku.upper() for f in filas]
            marcas = ",".join("?" * len(skus))
            cuenta["desactivadas"] = con.execute(
                f"UPDATE variantes SET activo = 0, actualizado = ? WHERE activo = 1 AND UPPER(sku) NOT IN ({marcas})",
                (ahora, *skus)).rowcount
            ids = list(productos)
            con.execute(f"UPDATE productos SET activo = 0 WHERE id NOT IN ({','.join('?' * len(ids))})", ids)
        return cuenta

    def registrar_sincronizacion(self, ahora: str, origen: str, resultado: str, detalle: str) -> None:
        with self.transaccion() as con:
            con.execute("INSERT INTO sincronizaciones (fecha, origen, resultado, detalle) VALUES (?, ?, ?, ?)",
                        (ahora, origen[:300], resultado[:300], detalle[:5000]))

    def ultima_sincronizacion(self) -> dict | None:
        with self.lectura() as con:
            fila = con.execute("SELECT * FROM sincronizaciones ORDER BY id DESC LIMIT 1").fetchone()
        return dict(fila) if fila else None

    def categorias(self) -> list[dict]:
        """Categorías con productos activos y con stock."""
        with self.lectura() as con:
            return _dicts(con.execute(
                "SELECT p.categoria, COUNT(DISTINCT p.id) AS cantidad, MIN(p.orden) AS orden FROM productos p "
                "JOIN variantes v ON v.producto_id = p.id AND v.activo = 1 AND v.stock > 0 "
                "WHERE p.activo = 1 GROUP BY p.categoria ORDER BY orden, p.categoria").fetchall())

    def productos(self, categoria: str | None = None, solo_con_stock: bool = True, limite: int = 500) -> list[dict]:
        consulta = ("SELECT p.*, MIN(v.precio_centavos) AS precio_desde, MAX(v.precio_centavos) AS precio_hasta, "
                    "SUM(v.stock) AS stock_total FROM productos p JOIN variantes v ON v.producto_id = p.id AND v.activo = 1 "
                    "WHERE p.activo = 1")
        params: list = []
        if categoria is not None:
            consulta += " AND p.categoria = ?"
            params.append(categoria)
        consulta += " GROUP BY p.id"
        if solo_con_stock:
            consulta += " HAVING SUM(v.stock) > 0"
        consulta += " ORDER BY p.orden, p.id LIMIT ?"
        with self.lectura() as con:
            return _dicts(con.execute(consulta, (*params, limite)).fetchall())

    def producto(self, producto_id: str) -> dict | None:
        with self.lectura() as con:
            fila = con.execute("SELECT * FROM productos WHERE id = ? AND activo = 1", (producto_id,)).fetchone()
        return dict(fila) if fila else None

    def variantes(self, producto_id: str, solo_con_stock: bool = True) -> list[dict]:
        consulta = "SELECT * FROM variantes WHERE producto_id = ? AND activo = 1"
        if solo_con_stock:
            consulta += " AND stock > 0"
        with self.lectura() as con:
            return _dicts(con.execute(consulta + " ORDER BY orden, sku", (producto_id,)).fetchall())

    def variante(self, sku: str) -> dict | None:
        """Variante activa con los datos de su producto."""
        with self.lectura() as con:
            fila = con.execute(
                "SELECT v.*, p.nombre AS producto, p.foto, p.categoria FROM variantes v JOIN productos p "
                "ON p.id = v.producto_id WHERE v.sku = ? AND v.activo = 1 AND p.activo = 1", (sku,)).fetchone()
        return dict(fila) if fila else None

    def stock_bajo(self, limite: int = 3) -> list[dict]:
        with self.lectura() as con:
            return _dicts(con.execute(
                "SELECT v.sku, v.talle, v.color, v.variante, v.stock, p.nombre AS producto FROM variantes v "
                "JOIN productos p ON p.id = v.producto_id WHERE v.activo = 1 AND v.stock <= ? "
                "ORDER BY v.stock, v.sku LIMIT 100", (limite,)).fetchall())

    # ------------------------------------------------------------------ carrito
    def carrito(self, telefono: str) -> list[dict]:
        """Renglones del carrito con precio ACTUAL del catálogo (y si la variante sigue activa)."""
        with self.lectura() as con:
            return _dicts(con.execute(
                "SELECT c.sku, c.cantidad, v.precio_centavos, v.stock, v.talle, v.color, v.variante, "
                "p.nombre AS producto, (v.activo = 1 AND p.activo = 1) AS disponible FROM carritos c "
                "LEFT JOIN variantes v ON v.sku = c.sku LEFT JOIN productos p ON p.id = v.producto_id "
                "WHERE c.telefono = ? ORDER BY c.agregado, c.sku", (telefono,)).fetchall())

    def agregar_al_carrito(self, telefono: str, sku: str, cantidad: int, ahora: str, maximo: int) -> int:
        """Suma unidades (con tope). Devuelve la cantidad final de ese renglón."""
        with self.transaccion() as con:
            con.execute(
                "INSERT INTO carritos (telefono, sku, cantidad, agregado) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (telefono, sku) DO UPDATE SET cantidad = MIN(?, carritos.cantidad + excluded.cantidad)",
                (telefono, sku, min(cantidad, maximo), ahora, maximo))
            return con.execute("SELECT cantidad FROM carritos WHERE telefono = ? AND sku = ?",
                               (telefono, sku)).fetchone()[0]

    def poner_cantidad(self, telefono: str, sku: str, cantidad: int) -> None:
        with self.transaccion() as con:
            if cantidad <= 0:
                con.execute("DELETE FROM carritos WHERE telefono = ? AND sku = ?", (telefono, sku))
            else:
                con.execute("UPDATE carritos SET cantidad = ? WHERE telefono = ? AND sku = ?", (cantidad, telefono, sku))

    def vaciar_carrito(self, telefono: str) -> None:
        with self.transaccion() as con:
            con.execute("DELETE FROM carritos WHERE telefono = ?", (telefono,))

    # ------------------------------------------------------------------ pedidos
    def crear_pedido(self, datos: dict, items: list[dict], ahora: str) -> int:
        """Inserta el pedido con sus renglones (precio del momento) y vacía el carrito, todo junto."""
        with self.transaccion() as con:
            pedido_id = con.execute(
                "INSERT INTO pedidos (referencia, telefono, nombre_cliente, entrega, direccion, subtotal_centavos, "
                "envio_centavos, total_centavos, moneda, vence, creado, actualizado) "
                "VALUES (:referencia, :telefono, :nombre_cliente, :entrega, :direccion, :subtotal_centavos, "
                ":envio_centavos, :total_centavos, :moneda, :vence, :ahora, :ahora)", {**datos, "ahora": ahora}).lastrowid
            for item in items:
                con.execute("INSERT INTO pedido_items (pedido_id, sku, descripcion, cantidad, precio_unitario_centavos) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (pedido_id, item["sku"], item["descripcion"], item["cantidad"], item["precio_unitario_centavos"]))
            con.execute("INSERT INTO historial (pedido_id, estado, detalle, fecha) VALUES (?, 'nuevo', ?, ?)",
                        (pedido_id, "creado por WhatsApp", ahora))
            con.execute("DELETE FROM carritos WHERE telefono = ?", (datos["telefono"],))
        return pedido_id

    def guardar_link(self, pedido_id: int, preferencia_id: str, link: str, ahora: str) -> None:
        with self.transaccion() as con:
            con.execute("UPDATE pedidos SET preferencia_id = ?, link_pago = ?, actualizado = ? WHERE id = ?",
                        (preferencia_id, link, ahora, pedido_id))

    def pedido(self, pedido_id: int) -> dict | None:
        with self.lectura() as con:
            fila = con.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            if not fila:
                return None
            pedido = dict(fila)
            pedido["items"] = _dicts(con.execute("SELECT * FROM pedido_items WHERE pedido_id = ? ORDER BY id",
                                                 (pedido_id,)).fetchall())
            pedido["historial"] = _dicts(con.execute("SELECT * FROM historial WHERE pedido_id = ? ORDER BY id",
                                                     (pedido_id,)).fetchall())
        return pedido

    def pedido_de(self, pedido_id: int, telefono: str) -> dict | None:
        """El pedido solo si es de ese teléfono (un número que llega por el chat no alcanza para ver uno ajeno)."""
        pedido = self.pedido(pedido_id)
        return pedido if pedido and pedido["telefono"] == telefono else None

    def pedido_por_referencia(self, referencia: str) -> dict | None:
        with self.lectura() as con:
            fila = con.execute("SELECT id FROM pedidos WHERE referencia = ?", (referencia,)).fetchone()
        return self.pedido(fila["id"]) if fila else None

    def pedidos_de(self, telefono: str, limite: int = 5) -> list[dict]:
        with self.lectura() as con:
            return _dicts(con.execute("SELECT * FROM pedidos WHERE telefono = ? ORDER BY id DESC LIMIT ?",
                                      (telefono, limite)).fetchall())

    def listar_pedidos(self, estado: str | None = None, limite: int = 50, antes_de: int | None = None) -> list[dict]:
        """Del más nuevo al más viejo, paginado por id (orden estable)."""
        consulta, params = "SELECT * FROM pedidos WHERE 1 = 1", []
        if estado:
            consulta += " AND estado = ?"
            params.append(estado)
        if antes_de:
            consulta += " AND id < ?"
            params.append(antes_de)
        with self.lectura() as con:
            return _dicts(con.execute(consulta + " ORDER BY id DESC LIMIT ?", (*params, min(limite, 200))).fetchall())

    def contar_por_estado(self) -> dict[str, int]:
        with self.lectura() as con:
            filas = con.execute("SELECT estado, COUNT(*) AS n FROM pedidos GROUP BY estado").fetchall()
        return {e: 0 for e in ESTADOS} | {f["estado"]: f["n"] for f in filas}

    def confirmar_pago(self, referencia: str, pago_id: str, monto: int, moneda: str, ahora: str) -> tuple[str, dict | None]:
        """Marca el pedido como pagado y descuenta el stock, una sola vez y de forma atómica.

        Devuelve (resultado, pedido): 'pagado', 'repetido', 'desconocido', 'monto_distinto', 'ya_pagado_otro',
        'pedido_cancelado'. Si no alcanza el stock, igual queda pagado (el dinero ya entró) con `falta_stock`.
        """
        with self.transaccion() as con:
            fila = con.execute("SELECT * FROM pedidos WHERE referencia = ?", (referencia,)).fetchone()
            if not fila:
                return "desconocido", None
            pedido = dict(fila)
            if pedido["pago_id"] == pago_id and pedido["estado"] != "nuevo":
                return "repetido", pedido
            # Un pago en efectivo (Rapipago, Pago Fácil) hecho antes del vencimiento puede acreditarse días después,
            # cuando la tarea periódica ya canceló el pedido. Si lo canceló el VENCIMIENTO (no el dueño), se acepta.
            tardio = pedido["estado"] == "cancelado" and self._cancelado_por_vencimiento(con, pedido["id"])
            if pedido["estado"] != "nuevo" and not tardio:
                resultado = "pedido_cancelado" if pedido["estado"] == "cancelado" else "ya_pagado_otro"
                nota = (f"Entró el pago {pago_id} de {monto / 100:.2f} {moneda} pero el pedido estaba "
                        f"{pedido['estado']}: revisar y devolver si corresponde")
                self._marcar_revisar(con, pedido["id"], nota, ahora)
                return resultado, pedido
            if monto != pedido["total_centavos"] or moneda != pedido["moneda"]:
                nota = (f"El pago {pago_id} fue de {monto / 100:.2f} {moneda} y el pedido es de "
                        f"{pedido['total_centavos'] / 100:.2f} {pedido['moneda']}: NO se marcó pagado")
                self._marcar_revisar(con, pedido["id"], nota, ahora)
                return "monto_distinto", pedido
            faltantes = []
            for item in con.execute("SELECT * FROM pedido_items WHERE pedido_id = ? ORDER BY id", (pedido["id"],)).fetchall():
                disponible = con.execute("SELECT stock FROM variantes WHERE sku = ?", (item["sku"],)).fetchone()
                descontar = min(item["cantidad"], disponible["stock"] if disponible else 0)
                if descontar:
                    # Atómico y con condición: nunca deja el stock negativo.
                    cur = con.execute("UPDATE variantes SET stock = stock - ? WHERE sku = ? AND stock >= ?",
                                      (descontar, item["sku"], descontar))
                    if cur.rowcount != 1:
                        descontar = 0
                con.execute("UPDATE pedido_items SET descontado = ? WHERE id = ?", (descontar, item["id"]))
                if descontar < item["cantidad"]:
                    faltantes.append(f"{item['descripcion']}: faltan {item['cantidad'] - descontar}")
            con.execute("UPDATE pedidos SET estado = 'pagado', pago_id = ?, pagado_en = ?, actualizado = ?, "
                        "falta_stock = ? WHERE id = ? AND estado = ?",
                        (pago_id, ahora, ahora, "; ".join(faltantes)[:500], pedido["id"], pedido["estado"]))
            con.execute("INSERT INTO historial (pedido_id, estado, detalle, fecha) VALUES (?, 'pagado', ?, ?)",
                        (pedido["id"], f"pago {pago_id}" + (" (llegó después del vencimiento)" if tardio else "")
                         + (" - FALTA STOCK" if faltantes else ""), ahora))
        return "pagado", self.pedido(pedido["id"])

    @staticmethod
    def _cancelado_por_vencimiento(con: sqlite3.Connection, pedido_id: int) -> bool:
        ultimo = con.execute("SELECT estado, detalle FROM historial WHERE pedido_id = ? ORDER BY id DESC LIMIT 1",
                             (pedido_id,)).fetchone()
        return bool(ultimo) and ultimo["estado"] == "cancelado" and ultimo["detalle"] == DETALLE_VENCIDO

    def marcar_revisar(self, pedido_id: int, nota: str, ahora: str) -> bool:
        """Agrega una nota 'para revisar' si todavía no estaba (los avisos de pago llegan repetidos)."""
        with self.transaccion() as con:
            fila = con.execute("SELECT revisar FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            if not fila or nota[:300] in fila["revisar"]:
                return False
            self._marcar_revisar(con, pedido_id, nota, ahora)
        return True

    @staticmethod
    def _marcar_revisar(con: sqlite3.Connection, pedido_id: int, nota: str, ahora: str) -> None:
        con.execute("UPDATE pedidos SET revisar = CASE WHEN revisar = '' THEN ? ELSE revisar || ' | ' || ? END, "
                    "actualizado = ? WHERE id = ?", (nota[:300], nota[:300], ahora, pedido_id))
        con.execute("INSERT INTO historial (pedido_id, estado, detalle, fecha) "
                    "SELECT id, estado, ?, ? FROM pedidos WHERE id = ?", ("REVISAR: " + nota[:280], ahora, pedido_id))

    def cambiar_estado(self, pedido_id: int, nuevo: str, desde: tuple[str, ...], ahora: str, detalle: str = "",
                       seguimiento: str = "") -> bool:
        """Cambia el estado solo si está en uno de `desde`. Cancelar un pedido pagado devuelve el stock descontado."""
        with self.transaccion() as con:
            fila = con.execute("SELECT estado FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            if not fila or fila["estado"] not in desde:
                return False
            if nuevo == "cancelado" and fila["estado"] != "nuevo":
                for item in con.execute("SELECT sku, descontado FROM pedido_items WHERE pedido_id = ? AND descontado > 0",
                                        (pedido_id,)).fetchall():
                    con.execute("UPDATE variantes SET stock = stock + ? WHERE sku = ?", (item["descontado"], item["sku"]))
                con.execute("UPDATE pedido_items SET descontado = 0 WHERE pedido_id = ?", (pedido_id,))
            con.execute("UPDATE pedidos SET estado = ?, actualizado = ?, "
                        "seguimiento = CASE WHEN ? != '' THEN ? ELSE seguimiento END WHERE id = ?",
                        (nuevo, ahora, seguimiento, seguimiento[:200], pedido_id))
            con.execute("INSERT INTO historial (pedido_id, estado, detalle, fecha) VALUES (?, ?, ?, ?)",
                        (pedido_id, nuevo, detalle[:300], ahora))
        return True

    def pedidos_vencidos(self, ahora: str, limite: int = 200) -> list[int]:
        with self.lectura() as con:
            return [f["id"] for f in con.execute("SELECT id FROM pedidos WHERE estado = 'nuevo' AND vence < ? "
                                                 "ORDER BY id LIMIT ?", (ahora, limite)).fetchall()]

    # ------------------------------------------------------------------ pagos simulados
    def guardar_pago_simulado(self, pago_id: str, referencia: str, monto: int, moneda: str, estado: str,
                              ahora: str) -> None:
        with self.transaccion() as con:
            con.execute("INSERT INTO pagos_simulados (id, referencia, monto_centavos, moneda, estado, creado) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (pago_id, referencia, monto, moneda, estado, ahora))

    def pago_simulado(self, pago_id: str) -> dict | None:
        with self.lectura() as con:
            fila = con.execute("SELECT * FROM pagos_simulados WHERE id = ?", (pago_id,)).fetchone()
        return dict(fila) if fila else None

    # ------------------------------------------------------------------ conversaciones
    def marcar_procesado(self, mensaje_id: str, telefono: str, ahora: str) -> bool:
        """True si es la primera vez que vemos este mensaje (Meta reintenta y manda duplicados)."""
        with self.transaccion() as con:
            cur = con.execute("INSERT INTO mensajes_procesados (id, telefono, recibido) VALUES (?, ?, ?) "
                              "ON CONFLICT (id) DO NOTHING", (mensaje_id, telefono, ahora))
            return cur.rowcount == 1

    def conversacion(self, telefono: str) -> dict:
        with self.lectura() as con:
            fila = con.execute("SELECT * FROM conversaciones WHERE telefono = ?", (telefono,)).fetchone()
        if not fila:
            return {"telefono": telefono, "nombre": "", "estado": "inicio", "datos": {}, "humano_hasta": None,
                    "ultimo_entrante": None}
        conv = dict(fila)
        try:
            conv["datos"] = json.loads(conv["datos"] or "{}")
        except json.JSONDecodeError:
            conv["datos"] = {}
        return conv

    def registrar_entrante(self, telefono: str, nombre: str | None, ahora: str) -> None:
        with self.transaccion() as con:
            con.execute(
                "INSERT INTO conversaciones (telefono, nombre, ultimo_entrante, actualizada) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (telefono) DO UPDATE SET ultimo_entrante = excluded.ultimo_entrante, "
                "nombre = CASE WHEN excluded.nombre != '' THEN excluded.nombre ELSE conversaciones.nombre END, "
                "actualizada = excluded.actualizada",
                (telefono, (nombre or "")[:80], ahora, ahora))

    def guardar_estado(self, telefono: str, estado: str, datos: dict, ahora: str) -> None:
        with self.transaccion() as con:
            con.execute(
                "INSERT INTO conversaciones (telefono, estado, datos, actualizada) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (telefono) DO UPDATE SET estado = excluded.estado, datos = excluded.datos, "
                "actualizada = excluded.actualizada",
                (telefono, estado, json.dumps(datos, ensure_ascii=False), ahora))

    def pasar_a_humano(self, telefono: str, hasta: str | None, ahora: str) -> None:
        with self.transaccion() as con:
            con.execute(
                "INSERT INTO conversaciones (telefono, humano_hasta, actualizada) VALUES (?, ?, ?) "
                "ON CONFLICT (telefono) DO UPDATE SET humano_hasta = excluded.humano_hasta, "
                "estado = CASE WHEN excluded.humano_hasta IS NULL THEN 'inicio' ELSE conversaciones.estado END, "
                "actualizada = excluded.actualizada", (telefono, hasta, ahora))

    def en_atencion_humana(self, ahora: str, limite: int = 100) -> list[dict]:
        with self.lectura() as con:
            return _dicts(con.execute("SELECT telefono, nombre, humano_hasta, ultimo_entrante FROM conversaciones "
                                      "WHERE humano_hasta > ? ORDER BY humano_hasta LIMIT ?", (ahora, limite)).fetchall())
