"""Bugs encontrados en la revisión externa (tercera vuelta). Cada prueba se escribió ANTES del arreglo y fallaba."""

import pytest
from datetime import datetime, timezone

import httpx
from conftest import ANA, CLAVE, DUENO, pagar, textos

from ventas import catalogo as cat
from ventas.avisos import Avisos
from ventas.whatsapp import ClienteFalso


def stock(s, sku):
    return s.almacen.variante(sku)["stock"]


# ---------------------------------------------------------------------- pagos
@pytest.mark.parametrize("estado", ["refunded", "charged_back", "in_mediation"])
def test_reembolso_contracargo_o_disputa_de_un_pedido_pagado_avisa_al_dueno(s, ana, wa, estado):
    """Antes: Mercado Pago avisaba que el pago se devolvió o se disputó y el bot lo trataba como 'pendiente': el
    pedido seguía 'pagado' sin ninguna marca y el dueño podía despachar mercadería sin cobrar."""
    pedido = ana.comprar("REM-AZ-10", 1)
    pago_id = s.pagos.pagar(pedido, True, s.reloj())
    assert s.tienda.procesar_pago(pago_id, s.reloj()) == "pagado"
    # El mismo pago, consultado más tarde, ya figura devuelto o en disputa.
    with s.almacen.transaccion() as con:
        con.execute("UPDATE pagos_simulados SET estado = ? WHERE id = ?", (estado, pago_id))
    avisos_antes = len(wa.para(DUENO))
    assert s.tienda.procesar_pago(pago_id, s.reloj()) == "revertido"
    p = s.almacen.pedido(pedido["id"])
    assert estado in p["revisar"] and p["estado"] == "pagado"
    assert len(wa.para(DUENO)) == avisos_antes + 1 and "Revisar el pedido" in wa.para(DUENO)[-1].texto
    # Mercado Pago repite el aviso: no se duplica la nota ni el aviso al dueño.
    assert s.tienda.procesar_pago(pago_id, s.reloj()) == "revertido"
    assert s.almacen.pedido(pedido["id"])["revisar"].count(estado) == 1
    assert len(wa.para(DUENO)) == avisos_antes + 1


def test_pago_acreditado_despues_del_vencimiento_se_acepta(s, ana, wa, reloj):
    """Antes: un pago en efectivo (Rapipago / Pago Fácil) hecho antes de que venza el link se acredita 1-2 días
    después; para entonces la tarea periódica ya había cancelado el pedido y el pago quedaba 'para revisar' aunque el
    cliente pagó a tiempo y había stock. Ahora, si lo canceló el vencimiento (no el dueño), se toma como pagado."""
    pedido = ana.comprar("REM-AZ-10", 2)
    reloj.avanzar(hours=49)
    assert s.tienda.cancelar_vencidos(reloj()) == 1
    assert pagar(s, pedido) == "pagado"
    p = s.almacen.pedido(pedido["id"])
    assert p["estado"] == "pagado" and not p["revisar"] and not p["falta_stock"]
    assert stock(s, "REM-AZ-10") == 6
    assert "Recibimos tu pago" in textos(wa.para(ANA))
    assert "después del vencimiento" in p["historial"][-1]["detalle"]


def test_pago_de_un_pedido_cancelado_por_el_dueno_sigue_para_revisar(s, ana, reloj):
    """El arreglo anterior no tiene que aceptar pagos de pedidos que el dueño canceló a mano."""
    pedido = ana.comprar("REM-AZ-10", 1)
    s.tienda.cambiar_estado(pedido["id"], "cancelado", reloj())
    reloj.avanzar(hours=49)
    assert pagar(s, pedido) == "pedido_cancelado"
    assert s.almacen.pedido(pedido["id"])["estado"] == "cancelado"


def test_pago_tardio_con_monto_distinto_no_revive_el_pedido(s, ana, reloj):
    pedido = ana.comprar("REM-AZ-10", 1)
    reloj.avanzar(hours=49)
    s.tienda.cancelar_vencidos(reloj())
    assert pagar(s, pedido, monto=100) == "monto_distinto"
    assert s.almacen.pedido(pedido["id"])["estado"] == "cancelado"


# ---------------------------------------------------------------------- estados que ve el cliente
def test_pedido_para_retirar_no_figura_como_enviado(s, ana, reloj):
    """Antes: después de "Marcar enviado / listo" en un pedido de retiro, "mis pedidos" decía "Enviado"."""
    pedido = ana.comprar("REM-AZ-10", 1, entrega="retiro")
    pagar(s, pedido)
    s.tienda.cambiar_estado(pedido["id"], "enviado", reloj())
    texto = textos(ana.texto("mis pedidos"))
    assert "Listo para retirar" in texto and "Enviado" not in texto


# ---------------------------------------------------------------------- catálogo
def test_producto_con_nombre_sin_letras_ni_numeros_es_error_de_fila():
    """Antes: un producto llamado "★★★" (o solo con emojis) quedaba con id vacío y su opción "prod|" no abría nada."""
    lectura = cat.leer_csv("sku,producto,precio\nA1,★★★,1000\nA2,Remera,1000\n")
    assert [f.sku for f in lectura.filas] == ["A2"]
    assert "Fila 2" in lectura.errores[0]


# ---------------------------------------------------------------------- API del panel
def test_api_pedidos_acepta_estado_vacio_como_dice_el_readme(http, s, ana):
    """El README documenta `?estado=&antes_de=&limite=`; con `estado=` vacío respondía 422."""
    ana.comprar("REM-AZ-10", 1)
    r = http.get("/admin/api/pedidos?estado=&antes_de=", headers={"Authorization": f"Bearer {CLAVE}"})
    assert r.status_code == 200 and len(r.json()["pedidos"]) == 1


# ---------------------------------------------------------------------- memoria
def test_avisos_por_webhook_no_se_acumulan_en_memoria_para_siempre():
    """Antes: cada aviso al webhook se guardaba en una lista en memoria (pensada para la demo) que crecía sin límite
    mientras el servidor estaba prendido."""
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    avisos = Avisos(ClienteFalso(), webhook_url="https://avisos.test/x", http=http)
    for _ in range(600):
        avisos.al_dueno("prueba", "hola", datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert len(avisos.enviados_webhook) <= 100
