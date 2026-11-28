"""Servidor: webhooks de WhatsApp y Mercado Pago, pago simulado, panel /admin (clave, CSRF, XSS) y API JSON."""

import base64
import json
import time

import httpx
import pytest
from conftest import ANA, CLAVE, SECRETO, VERIFICAR, aviso_meta, firmar, pagar
from fastapi.testclient import TestClient

from ventas.app import crear_app
from ventas.firma_mp import armar_encabezado
from ventas.pagos import PagosMercadoPago
from ventas.servicios import armar
from ventas.whatsapp import Lista

BEARER = {"Authorization": f"Bearer {CLAVE}"}
BASIC = {"Authorization": "Basic " + base64.b64encode(f"admin:{CLAVE}".encode()).decode()}
SECRETO_MP = "secreto-mp"  # valor falso, solo para las pruebas


def test_salud(http):
    r = http.get("/salud")
    assert r.status_code == 200
    assert r.json()["pagos"] == "simulado" and r.json()["productos"] == 8  # la campera está inactiva


# ---------------------------------------------------------------------- webhook de WhatsApp
def test_verificacion_del_webhook(http):
    ok = http.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": VERIFICAR, "hub.challenge": "123"})
    assert ok.status_code == 200 and ok.text == "123"
    mal = http.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "otro", "hub.challenge": "123"})
    assert mal.status_code == 403


def test_webhook_firmado_responde_y_procesa(http, wa):
    cuerpo = aviso_meta([{"from": ANA, "id": "wamid.1", "timestamp": "1764255600", "type": "text",
                          "text": {"body": "hola"}}])
    r = http.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firmar(cuerpo),
                                                       "Content-Type": "application/json"})
    assert r.status_code == 200 and r.json()["recibidos"] == 1
    assert isinstance(wa.para(ANA)[-1], Lista)


@pytest.mark.parametrize("firma", [None, "sha256=00", "sha256=" + "a" * 64, "basura"])
def test_webhook_sin_firma_valida_se_rechaza(http, wa, firma):
    cuerpo = aviso_meta([{"from": ANA, "id": "wamid.2", "type": "text", "text": {"body": "hola"}}])
    headers = {"X-Hub-Signature-256": firma} if firma else {}
    assert http.post("/webhook", content=cuerpo, headers=headers).status_code == 401
    assert wa.enviados == []


def test_webhook_con_otro_secreto_o_cuerpo_cambiado(http):
    cuerpo = aviso_meta([{"from": ANA, "id": "wamid.3", "type": "text", "text": {"body": "hola"}}])
    assert http.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firmar(cuerpo, "otro")}).status_code == 401
    firma = firmar(cuerpo)
    assert http.post("/webhook", content=cuerpo + b" ", headers={"X-Hub-Signature-256": firma}).status_code == 401


def test_webhook_json_invalido_y_demasiado_grande(http):
    assert http.post("/webhook", content=b"{no", headers={"X-Hub-Signature-256": firmar(b"{no")}).status_code == 400
    grande = b"x" * 1_000_001
    assert http.post("/webhook", content=grande, headers={"X-Hub-Signature-256": firmar(grande)}).status_code == 413


def test_webhook_de_estados_sin_mensajes(http):
    cuerpo = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "read"}]}}]}]}).encode()
    r = http.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firmar(cuerpo)})
    assert r.status_code == 200 and r.json()["recibidos"] == 0


# ---------------------------------------------------------------------- pago simulado
def test_pagina_de_pago_simulado_aprueba_el_pedido(s, http, ana):
    pedido = ana.comprar("REM-AZ-10", 2)
    pagina = http.get(f"/pago-simulado/{pedido['referencia']}")
    assert pagina.status_code == 200 and "SIMULACIÓN" in pagina.text and "$ 25.000" in pagina.text
    r = http.post(f"/pago-simulado/{pedido['referencia']}", data={"accion": "aprobar"})
    assert "Pago aprobado" in r.text
    assert s.almacen.pedido(pedido["id"])["estado"] == "pagado"
    assert "ya está: pagado" in http.get(f"/pago-simulado/{pedido['referencia']}").text


def test_pago_simulado_con_referencia_inexistente(http):
    assert http.get("/pago-simulado/no-existe").status_code == 404
    assert http.post("/pago-simulado/no-existe", data={"accion": "aprobar"}).status_code == 404


def test_webhook_de_mercadopago_no_existe_en_modo_simulado(http):
    assert http.post("/pagos/webhook?type=payment&data.id=1").status_code == 404


def test_la_url_de_vuelta_no_confirma_nada(s, http, ana):
    pedido = ana.comprar()
    assert http.get("/pago/resultado?status=approved&external_reference=" + pedido["referencia"]).status_code == 200
    assert s.almacen.pedido(pedido["id"])["estado"] == "nuevo"


# ---------------------------------------------------------------------- webhook de Mercado Pago (modo real)
@pytest.fixture
def mp_http(config, wa, reloj):
    estado = {"pagos": {}, "caido": False}

    def responder(req):
        if estado["caido"]:
            return httpx.Response(503)
        pago_id = req.url.path.rsplit("/", 1)[-1]
        if pago_id not in estado["pagos"]:
            return httpx.Response(404, json={"message": "Payment not found"})
        return httpx.Response(200, json=estado["pagos"][pago_id])

    config.pagos_modo = "mercadopago"
    config.mp_webhook_secret = SECRETO_MP
    pagos = PagosMercadoPago("TEST", config.url_publica, __import__("zoneinfo").ZoneInfo(config.zona_horaria),
                             transporte=httpx.MockTransport(responder))
    s = armar(config, cliente=wa, reloj=reloj, pagos=pagos)
    with TestClient(crear_app(s, tareas_de_fondo=False)) as c:
        yield c, s, estado


def _aviso_mp(c, pago_id, secreto=SECRETO_MP, ts=None):
    ts = ts or str(int(time.time()))
    firma = armar_encabezado(secreto, pago_id, "req-1", ts)
    return c.post(f"/pagos/webhook?data.id={pago_id}&type=payment", json={"type": "payment", "data": {"id": pago_id}},
                  headers={"x-signature": firma, "x-request-id": "req-1"})


def test_webhook_mercadopago_confirma_consultando_la_api(mp_http):
    from conftest import Charla
    c, s, estado = mp_http
    # Crear el pedido sin pasar por la API de preferencias (no la necesita esta prueba).
    s.tienda.pagos.crear_link = lambda *a: __import__("ventas.pagos", fromlist=["Link"]).Link("p1", "https://mp/x")
    pedido = Charla(s).comprar("REM-AZ-10", 2)
    estado["pagos"]["555"] = {"id": 555, "status": "approved", "external_reference": pedido["referencia"],
                              "transaction_amount": 25000, "currency_id": "ARS"}
    r = _aviso_mp(c, "555")
    assert r.status_code == 200 and r.json()["resultado"] == "pagado"
    assert s.almacen.variante("REM-AZ-10")["stock"] == 6
    assert _aviso_mp(c, "555").json()["resultado"] == "repetido"
    assert s.almacen.variante("REM-AZ-10")["stock"] == 6


def test_webhook_mercadopago_firma_invalida_o_vieja(mp_http):
    c, _, _ = mp_http
    assert _aviso_mp(c, "555", secreto="otro").status_code == 401
    assert _aviso_mp(c, "555", ts=str(int(time.time()) - 3600)).status_code == 401
    assert c.post("/pagos/webhook?data.id=555&type=payment").status_code == 401


def test_webhook_mercadopago_api_caida_pide_reintento_y_pago_inexistente_no(mp_http):
    c, _, estado = mp_http
    assert _aviso_mp(c, "777").json()["resultado"] == "inexistente"  # 200: que no reintente
    estado["caido"] = True
    assert _aviso_mp(c, "777").status_code == 503  # que Mercado Pago reintente


def test_webhook_mercadopago_de_otro_tipo_se_ignora(mp_http):
    c, _, _ = mp_http
    firma = armar_encabezado(SECRETO_MP, "9", "r", str(int(time.time())))
    r = c.post("/pagos/webhook?data.id=9&type=merchant_order", headers={"x-signature": firma, "x-request-id": "r"})
    assert r.status_code == 200 and r.json()["ignorado"] == "merchant_order"


# ---------------------------------------------------------------------- panel /admin
def test_panel_pide_clave(http):
    assert http.get("/admin/pedidos").status_code == 401
    assert http.get("/admin/pedidos", headers={"Authorization": "Basic " + base64.b64encode(b"a:mal").decode()}).status_code == 401
    assert http.get("/admin/pedidos", headers=BASIC).status_code == 200
    assert http.get("/admin/api/pedidos", headers=BASIC).status_code == 401  # la API no acepta Basic (CSRF)
    assert http.get("/admin/api/pedidos", headers=BEARER).status_code == 200


def test_panel_deshabilitado_sin_clave(config, wa, reloj):
    config.admin_clave = ""
    with TestClient(crear_app(armar(config, cliente=wa, reloj=reloj), tareas_de_fondo=False)) as c:
        assert c.get("/admin/pedidos", headers=BASIC).status_code == 503


def test_panel_lista_pedidos_con_filtro_y_detalle(s, http, ana):
    pedido = ana.comprar("REM-AZ-10", 2)
    pagar(s, pedido)
    lista = http.get("/admin/pedidos?estado=pagado", headers=BASIC)
    assert f">#{pedido['id']}</a>" in lista.text and "pagado (1)" in lista.text
    assert f">#{pedido['id']}</a>" not in http.get("/admin/pedidos?estado=nuevo", headers=BASIC).text
    detalle = http.get(f"/admin/pedidos/{pedido['id']}", headers=BASIC)
    assert "Remera escolar (10, Azul)" in detalle.text and "Marcar enviado" in detalle.text
    assert http.get("/admin/pedidos/9999", headers=BASIC).status_code == 404
    assert lista.headers["X-Frame-Options"] == "DENY" and lista.headers["Cache-Control"] == "no-store"


def test_panel_cambia_estado_con_csrf(s, http, ana, wa):
    pedido = ana.comprar("REM-AZ-10", 1)
    pagar(s, pedido)
    sin_csrf = http.post(f"/admin/pedidos/{pedido['id']}/estado", data={"estado": "enviado"}, headers=BASIC)
    assert sin_csrf.status_code == 403
    pagina = http.get(f"/admin/pedidos/{pedido['id']}", headers=BASIC).text
    csrf = pagina.split("name='csrf' value='")[1].split("'")[0]
    r = http.post(f"/admin/pedidos/{pedido['id']}/estado", headers=BASIC, follow_redirects=False,
                  data={"estado": "enviado", "seguimiento": "OCA 1", "csrf": csrf})
    assert r.status_code == 303 and "avis" in r.headers["location"]
    assert s.almacen.pedido(pedido["id"])["estado"] == "enviado"
    # Transición inválida: vuelve con el mensaje, no explota.
    r = http.post(f"/admin/pedidos/{pedido['id']}/estado", headers=BASIC, data={"estado": "pagado", "csrf": csrf})
    assert r.status_code == 200 and "No se pudo marcar" in r.text


def test_panel_escapa_lo_que_escribe_el_cliente(s, http, ana):
    ana.nombre = "<script>alert(1)</script>"
    ana.texto("hola")
    pedido = ana.comprar("REM-AZ-10", 1, "envio", "<img src=x onerror=alert(1)>, Calle 123, CABA, 1000")
    detalle = http.get(f"/admin/pedidos/{pedido['id']}", headers=BASIC).text
    assert "<img src=x" not in detalle and "&lt;img src=x" in detalle
    assert "<script>" not in http.get("/admin/pedidos", headers=BASIC).text


def test_api_json_pedidos_paginada_y_validada(s, http, ana):
    for _ in range(3):
        ana.comprar("LIB-LEN-1", 1)
    r = http.get("/admin/api/pedidos?limite=2", headers=BEARER).json()
    assert [p["id"] for p in r["pedidos"]] == [3, 2] and r["siguiente"] == 2
    r2 = http.get(f"/admin/api/pedidos?limite=2&antes_de={r['siguiente']}", headers=BEARER).json()
    assert [p["id"] for p in r2["pedidos"]] == [1] and r2["siguiente"] is None
    assert http.get("/admin/api/pedidos?estado=robado", headers=BEARER).status_code == 422
    assert http.get("/admin/api/pedidos?limite=5000", headers=BEARER).status_code == 422
    detalle = http.get("/admin/api/pedidos/1", headers=BEARER).json()
    assert detalle["items"][0]["sku"] == "LIB-LEN-1" and "referencia" not in detalle


def test_api_cambio_de_estado(s, http, ana):
    pedido = ana.comprar("REM-AZ-10", 1)
    r = http.post(f"/admin/api/pedidos/{pedido['id']}/estado", headers=BEARER, json={"estado": "enviado"})
    assert r.status_code == 409  # todavía no está pagado
    r = http.post(f"/admin/api/pedidos/{pedido['id']}/estado", headers=BEARER, json={"estado": "pagado"})
    assert r.status_code == 200 and r.json()["estado"] == "pagado"
    r = http.post(f"/admin/api/pedidos/{pedido['id']}/estado", headers=BEARER, json={"estado": "enviado", "id": 5})
    assert r.status_code == 422  # campos de más: se rechazan (mass assignment)


def test_panel_catalogo_y_sincronizar(s, http):
    pagina = http.get("/admin/catalogo", headers=BASIC)
    assert "Remera escolar" in pagina.text and "Stock bajo" in pagina.text and "BUZ-AZ-14" in pagina.text
    csrf = pagina.text.split("name='csrf' value='")[1].split("'")[0]
    r = http.post("/admin/catalogo/sincronizar", data={"csrf": csrf}, headers=BASIC)
    assert "Catálogo actualizado" in r.text
    assert http.post("/admin/api/catalogo/sincronizar", headers=BEARER).json()["ok"]
    s.tienda.catalogo_origen = "no-existe.csv"
    assert http.post("/admin/api/catalogo/sincronizar", headers=BEARER).status_code == 422


def test_panel_atencion_humana_devuelve_al_bot(s, http, ana):
    ana.texto("quiero hablar con una persona")
    pagina = http.get("/admin/atencion", headers=BASIC).text
    assert f"+{ANA}" in pagina
    csrf = pagina.split("name='csrf' value='")[1].split("'")[0]
    http.post("/admin/atencion/devolver", data={"telefono": ANA, "csrf": csrf}, headers=BASIC)
    assert ana.texto("hola") != []
    assert http.post("/admin/atencion/devolver", data={"telefono": "x' or 1=1", "csrf": csrf},
                     headers=BASIC).status_code == 422


def test_modo_demo_solo_si_esta_activado(http, config, wa, reloj):
    assert http.post("/demo/chat", json={"texto": "hola"}).status_code in (404, 405)
    config.modo_demo = True
    with TestClient(crear_app(armar(config, cliente=wa, reloj=reloj), tareas_de_fondo=False)) as c:
        r = c.post("/demo/chat", json={"texto": "remera"})
        assert r.status_code == 200 and r.json()["respuestas"]


def test_config_valida_las_variables(monkeypatch):
    from ventas.config import Config
    monkeypatch.setenv("PAGOS_MODO", "bitcoin")
    with pytest.raises(ValueError, match="PAGOS_MODO"):
        Config.desde_entorno(None)
    monkeypatch.setenv("PAGOS_MODO", "mercadopago")
    monkeypatch.setenv("PAGO_VENCE_HORAS", "0")
    with pytest.raises(ValueError, match="PAGO_VENCE_HORAS"):
        Config.desde_entorno(None)
    monkeypatch.setenv("PAGO_VENCE_HORAS", "24")
    problemas = " ".join(Config.desde_entorno(None).problemas())
    assert "MP_ACCESS_TOKEN" in problemas and "URL_PUBLICA" in problemas
