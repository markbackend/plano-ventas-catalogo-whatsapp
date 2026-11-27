"""Pagos: descuento de stock solo al pagar (atómico), webhooks repetidos, montos distintos, estados, vencimientos y el
adaptador real de Mercado Pago contra httpx.MockTransport (sin internet)."""

import json
import threading
from datetime import timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from conftest import ANA, BRUNO, DUENO, Charla, pagar, textos

from ventas.pagos import ErrorPagos, PagosMercadoPago
from ventas.tienda import ErrorTienda
from ventas.whatsapp import ErrorWhatsApp, Plantilla, Texto


def stock(s, sku):
    return s.almacen.variante(sku)["stock"]


def test_pago_aprobado_descuenta_stock_y_avisa_a_cliente_y_duenio(s, ana, wa):
    pedido = ana.comprar("REM-AZ-10", 2)
    assert stock(s, "REM-AZ-10") == 8
    assert pagar(s, pedido) == "pagado"
    assert stock(s, "REM-AZ-10") == 6
    p = s.almacen.pedido(pedido["id"])
    assert p["estado"] == "pagado" and p["pagado_en"] and p["items"][0]["descontado"] == 2
    assert "Recibimos tu pago" in wa.para(ANA)[-1].texto
    aviso = wa.para(DUENO)[-1].texto
    assert f"Nuevo pedido pagado #{pedido['id']}" in aviso and "2 x Remera escolar (10, Azul)" in aviso


def test_webhook_repetido_no_descuenta_dos_veces(s, ana):
    pedido = ana.comprar("REM-AZ-10", 2)
    pago_id = s.pagos.pagar(pedido, True, s.reloj())
    assert s.tienda.procesar_pago(pago_id, s.reloj()) == "pagado"
    assert s.tienda.procesar_pago(pago_id, s.reloj()) == "repetido"
    assert stock(s, "REM-AZ-10") == 6


def test_pago_rechazado_no_toca_nada_y_reenvia_el_link(s, ana, wa):
    pedido = ana.comprar("REM-AZ-10", 2)
    assert pagar(s, pedido, aprobar=False) == "rechazado"
    assert s.almacen.pedido(pedido["id"])["estado"] == "nuevo" and stock(s, "REM-AZ-10") == 8
    assert pedido["link_pago"] in wa.para(ANA)[-1].texto


def test_monto_distinto_no_se_marca_pagado_y_avisa(s, ana, wa):
    pedido = ana.comprar("REM-AZ-10", 2)
    assert pagar(s, pedido, monto=100) == "monto_distinto"
    p = s.almacen.pedido(pedido["id"])
    assert p["estado"] == "nuevo" and "NO se marcó pagado" in p["revisar"]
    assert stock(s, "REM-AZ-10") == 8
    assert "Revisar el pedido" in wa.para(DUENO)[-1].texto


def test_pago_de_un_pedido_cancelado_queda_para_revisar(s, ana, wa, reloj):
    pedido = ana.comprar("REM-AZ-10", 1)
    s.tienda.cambiar_estado(pedido["id"], "cancelado", reloj())
    assert pagar(s, pedido) == "pedido_cancelado"
    p = s.almacen.pedido(pedido["id"])
    assert p["estado"] == "cancelado" and "devolver" in p["revisar"]
    assert stock(s, "REM-AZ-10") == 8


def test_segundo_pago_distinto_del_mismo_pedido_queda_para_revisar(s, ana):
    pedido = ana.comprar("REM-AZ-10", 1)
    assert pagar(s, pedido) == "pagado"
    assert pagar(s, pedido) == "ya_pagado_otro"
    assert "estaba pagado" in s.almacen.pedido(pedido["id"])["revisar"]
    assert stock(s, "REM-AZ-10") == 7


def test_si_al_pagar_no_alcanza_el_stock_queda_pagado_con_alerta(s, ana, bruno, wa):
    """Dos clientes compran la última unidad (el stock no se reserva) y pagan los dos."""
    p1 = ana.comprar("BUZ-AZ-14", 1)
    p2 = bruno.comprar("BUZ-AZ-14", 1)
    assert pagar(s, p1) == "pagado" and pagar(s, p2) == "pagado"
    assert stock(s, "BUZ-AZ-14") == 0
    segundo = s.almacen.pedido(p2["id"])
    assert "faltan 1" in segundo["falta_stock"] and segundo["items"][0]["descontado"] == 0
    assert "falta stock" in wa.para(DUENO)[-1].texto


def test_pagos_simultaneos_nunca_venden_de_mas(s):
    """10 pedidos de 1 unidad con stock 5, pagados a la vez desde 10 hilos: se descuentan exactamente 5."""
    with s.almacen.transaccion() as con:
        con.execute("UPDATE variantes SET stock = 10 WHERE sku = 'CHO-AZ-U'")
    pedidos = [Charla(s, f"54911000001{i:02d}").comprar("CHO-AZ-U", 1) for i in range(10)]
    with s.almacen.transaccion() as con:
        con.execute("UPDATE variantes SET stock = 5 WHERE sku = 'CHO-AZ-U'")
    resultados = []
    hilos = [threading.Thread(target=lambda p=p: resultados.append(pagar(s, p))) for p in pedidos]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert resultados.count("pagado") == 10
    assert stock(s, "CHO-AZ-U") == 0
    descontado = sum(s.almacen.pedido(p["id"])["items"][0]["descontado"] for p in pedidos)
    assert descontado == 5
    assert sum(1 for p in pedidos if s.almacen.pedido(p["id"])["falta_stock"]) == 5


def test_estados_del_pedido_y_aviso_al_cliente(s, ana, wa, reloj):
    pedido = ana.comprar("REM-AZ-10", 1, "envio", "Ana, Corrientes 1234, CABA, 1043")
    with pytest.raises(ErrorTienda, match="no se puede pasar a enviado"):
        s.tienda.cambiar_estado(pedido["id"], "enviado", reloj())
    pagar(s, pedido)
    assert s.tienda.cambiar_estado(pedido["id"], "enviado", reloj(), "OCA 123456") == "texto"
    assert "Seguimiento: OCA 123456" in wa.para(ANA)[-1].texto
    assert "Seguimiento: OCA 123456" in textos(ana.texto("mis pedidos"))
    s.tienda.cambiar_estado(pedido["id"], "entregado", reloj())
    assert [h["estado"] for h in s.almacen.pedido(pedido["id"])["historial"]] == ["nuevo", "pagado", "enviado",
                                                                                   "entregado"]
    with pytest.raises(ErrorTienda):
        s.tienda.cambiar_estado(pedido["id"], "cancelado", reloj())


def test_retiro_listo_avisa_donde_retirar(s, ana, wa, reloj):
    pedido = ana.comprar("REM-AZ-10", 1)
    pagar(s, pedido)
    s.tienda.cambiar_estado(pedido["id"], "enviado", reloj())
    assert "listo para retirar en Av. Siempreviva 742" in wa.para(ANA)[-1].texto


def test_fuera_de_la_ventana_de_24h_usa_la_plantilla(s, ana, wa, reloj):
    pedido = ana.comprar("REM-AZ-10", 1)
    pagar(s, pedido)
    reloj.avanzar(days=3)
    wa.fallar, wa.fallar_solo_texto = ErrorWhatsApp("fuera de ventana", 400, 131047), True
    assert s.tienda.cambiar_estado(pedido["id"], "enviado", reloj()) == "sin_aviso"  # sin plantilla configurada
    s.tienda.avisos.plantilla_estado = "estado_pedido"
    s.tienda.cambiar_estado(pedido["id"], "entregado", reloj())
    ultimo = wa.para(ANA)[-1]
    assert isinstance(ultimo, Plantilla) and ultimo.parametros == (str(pedido["id"]), "Entregado")


def test_cancelar_un_pedido_pagado_devuelve_el_stock(s, ana, reloj):
    pedido = ana.comprar("REM-AZ-10", 3)
    pagar(s, pedido)
    assert stock(s, "REM-AZ-10") == 5
    s.tienda.cambiar_estado(pedido["id"], "cancelado", reloj())
    assert stock(s, "REM-AZ-10") == 8
    assert s.almacen.pedido(pedido["id"])["items"][0]["descontado"] == 0


def test_marcar_pagado_a_mano_por_transferencia(s, ana, reloj):
    pedido = ana.comprar("REM-AZ-10", 1)
    s.tienda.cambiar_estado(pedido["id"], "pagado", reloj())
    p = s.almacen.pedido(pedido["id"])
    assert p["estado"] == "pagado" and p["pago_id"] == f"manual-{pedido['id']}" and stock(s, "REM-AZ-10") == 7


def test_pedidos_sin_pagar_vencen(s, ana, reloj):
    pedido = ana.comprar("REM-AZ-10", 1)
    reloj.avanzar(hours=47)
    assert s.tienda.cancelar_vencidos(reloj()) == 0
    reloj.avanzar(hours=2)
    assert s.tienda.cancelar_vencidos(reloj()) == 1
    assert s.almacen.pedido(pedido["id"])["estado"] == "cancelado"
    assert "Link de pago" not in textos(ana.texto("mis pedidos"))


def test_link_de_pago_que_falla_deja_el_pedido_y_avisa_al_duenio(s, ana, wa):
    class PagosCaidos:
        nombre = "caido"

        def crear_link(self, *a):
            raise ErrorPagos("sin red")

    s.tienda.pagos = PagosCaidos()
    ana.elegir("cant|REM-AZ-10|1")
    ana.elegir("car|fin")
    ana.elegir("ent|retiro")
    ana.texto("Ana Pérez")
    respuesta = ana.elegir("conf|si")
    assert "no pude generar el link de pago" in textos(respuesta)
    assert s.almacen.pedidos_de(ANA, 1)[0]["link_pago"] == ""
    assert "no se pudo generar el link" in wa.para(DUENO)[-1].texto


def test_aviso_al_duenio_por_webhook(s, ana):
    recibidos = []

    def responder(req):
        recibidos.append(json.loads(req.content))
        return httpx.Response(200)

    s.tienda.avisos.webhook_url = "https://hooks.test/n8n"
    s.tienda.avisos._http = httpx.Client(transport=httpx.MockTransport(responder))
    pagar(s, ana.comprar("REM-AZ-10", 2))
    assert recibidos[-1]["evento"] == "pedido_pagado"
    assert recibidos[-1]["pedido"]["items"][0] == {"sku": "REM-AZ-10", "descripcion": "Remera escolar (10, Azul)",
                                                   "cantidad": 2, "precio_unitario_centavos": 1250000}


# ---------------------------------------------------------------------- Mercado Pago real (con MockTransport)
def mp(responder):
    return PagosMercadoPago("TEST-token", "https://tienda.test", ZoneInfo("America/Argentina/Buenos_Aires"),
                            transporte=httpx.MockTransport(responder))


def test_mercadopago_crea_la_preferencia_con_el_formato_de_la_doc(s, ana, reloj):
    pedido = ana.comprar("REM-AZ-10", 2, "envio", "Ana, Corrientes 1234, CABA, 1043")
    pedido = s.almacen.pedido(pedido["id"])
    pedidos_http = []

    def responder(req):
        pedidos_http.append(req)
        return httpx.Response(201, json={"id": "123-abc", "init_point": "https://www.mercadopago.com.ar/checkout/v1/x"})

    link = mp(responder).crear_link(pedido, pedido["items"], reloj() + timedelta(hours=48))
    assert link.url.startswith("https://www.mercadopago.com.ar/")
    req = pedidos_http[0]
    assert req.url.path == "/checkout/preferences" and req.headers["Authorization"] == "Bearer TEST-token"
    assert req.headers["X-Idempotency-Key"] == pedido["referencia"]
    cuerpo = json.loads(req.content)
    assert cuerpo["external_reference"] == pedido["referencia"]
    assert cuerpo["notification_url"] == "https://tienda.test/pagos/webhook"
    assert cuerpo["items"][0] == {"id": "REM-AZ-10", "title": "Remera escolar (10, Azul)", "quantity": 2,
                                  "currency_id": "ARS", "unit_price": 12500.0}
    assert cuerpo["items"][1]["title"] == "Envío" and cuerpo["items"][1]["unit_price"] == 4500.0
    assert cuerpo["expiration_date_to"] == "2026-11-29T12:00:00.000-03:00"
    assert sum(i["unit_price"] * i["quantity"] for i in cuerpo["items"]) * 100 == pedido["total_centavos"]


def test_mercadopago_consulta_el_pago_con_montos_decimales_exactos():
    def responder(req):
        assert req.url.path == "/v1/payments/987"
        return httpx.Response(200, json={"id": 987, "status": "approved", "external_reference": "ref",
                                         "transaction_amount": 29500.1, "currency_id": "ARS"})

    pago = mp(responder).consultar("987")
    assert (pago.id, pago.estado, pago.monto_centavos, pago.moneda) == ("987", "approved", 2950010, "ARS")


def test_mercadopago_errores():
    assert mp(lambda req: httpx.Response(404, json={})).consultar("1") is None
    assert mp(lambda req: httpx.Response(200)).consultar("../admin") is None  # id no numérico: ni se consulta
    with pytest.raises(ErrorPagos) as e:
        mp(lambda req: httpx.Response(500, text="caído")).consultar("1")
    assert e.value.temporal

    def sin_red(req):
        raise httpx.ConnectTimeout("timeout")

    with pytest.raises(ErrorPagos) as e:
        mp(sin_red).consultar("1")
    assert e.value.temporal
    with pytest.raises(ErrorPagos) as e:
        mp(lambda req: httpx.Response(400, json={"message": "invalid_items"})).crear_link(
            {"referencia": "r", "moneda": "ARS", "envio_centavos": 0}, [], __import__("datetime").datetime.now(
                ZoneInfo("UTC")))
    assert not e.value.temporal
