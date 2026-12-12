"""Módulo de WhatsApp: lectura de avisos (incluido el mensaje `order` de la doc oficial), formato de envío y
reintentos del cliente real con httpx.MockTransport."""

import json

import httpx
import pytest

from ventas.whatsapp import (Botones, ClienteWhatsApp, ErrorWhatsApp, Fila, Imagen, Lista, Plantilla, Texto,
                             cuerpo_de, firma_valida, leer_mensajes)

# Ejemplo oficial de Meta (webhooks/reference/messages/order), sin cambios salvo el teléfono.
AVISO_ORDEN = {
    "object": "whatsapp_business_account",
    "entry": [{"id": "102290129340398", "changes": [{"value": {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "15550783881", "phone_number_id": "106540352242922"},
        "contacts": [{"profile": {"name": "Sheena Nelson"}, "wa_id": "16505551234",
                      "user_id": "US.13491208655302741918"}],
        "messages": [{"from": "16505551234", "from_user_id": "US.13491208655302741918",
                      "id": "wamid.HBgLMTY1MDM4Nzk0MzkVAgASGBQzQUFERjg0NDEzNDdFODU3MUMxMAA=",
                      "timestamp": "1750096325", "type": "order",
                      "order": {"catalog_id": "194836987003835", "text": "Love these!",
                                "product_items": [
                                    {"product_retailer_id": "di9ozbzfi4", "quantity": 2, "item_price": 30,
                                     "currency": "USD"},
                                    {"product_retailer_id": "nqryix03ez", "quantity": 1, "item_price": 25,
                                     "currency": "USD"}]}}]},
        "field": "messages"}]}]}


def test_lee_el_mensaje_order_del_ejemplo_oficial():
    [m] = leer_mensajes(AVISO_ORDEN)
    assert (m.tipo, m.telefono, m.nombre, m.texto) == ("order", "16505551234", "Sheena Nelson", "Love these!")
    assert [(i.sku, i.cantidad) for i in m.orden] == [("di9ozbzfi4", 2), ("nqryix03ez", 1)]


def test_order_con_renglones_raros_se_filtra():
    aviso = json.loads(json.dumps(AVISO_ORDEN))
    aviso["entry"][0]["changes"][0]["value"]["messages"][0]["order"]["product_items"] = [
        {"product_retailer_id": "ok", "quantity": "3"}, {"product_retailer_id": "", "quantity": 1},
        {"product_retailer_id": "neg", "quantity": -2}, {"product_retailer_id": "x", "quantity": "mucho"}, "basura"]
    [m] = leer_mensajes(aviso)
    assert [(i.sku, i.cantidad) for i in m.orden] == [("ok", 3)]


def test_lee_respuestas_de_lista_y_botones_e_ignora_lo_demas():
    aviso = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "549", "id": "a", "type": "interactive", "interactive": {"list_reply": {"id": "prod|x", "title": "X"}}},
        {"from": "549", "id": "b", "type": "interactive", "interactive": {"button_reply": {"id": "car|fin", "title": "F"}}},
        {"from_user_id": "AR.1", "id": "c", "type": "text", "text": {"body": "sin teléfono"}},
        {"from_user_id": "no es un bsuid", "id": "d", "type": "text", "text": {"body": "x"}},
        {"from": "549", "type": "text"}, "basura"]}}]}]}
    mensajes = leer_mensajes(aviso)
    # Desde abril de 2026 un usuario puede llegar solo con BSUID (from_user_id): ahora se atiende (antes se ignoraba).
    assert [(m.id, m.opcion_id) for m in mensajes] == [("a", "prod|x"), ("b", "car|fin"), ("c", None)]
    assert mensajes[2].telefono == "AR.1"
    assert leer_mensajes([]) == [] and leer_mensajes({"entry": None}) == []


def test_imagen_con_epigrafe_y_solo_https():
    cuerpo = cuerpo_de(Imagen("549", "https://a.com/f.jpg", "Remera"))
    assert cuerpo["type"] == "image" and cuerpo["image"] == {"link": "https://a.com/f.jpg", "caption": "Remera"}
    with pytest.raises(ValueError):
        cuerpo_de(Imagen("549", "http://a.com/f.jpg"))


def test_limites_de_listas_y_botones():
    lista = cuerpo_de(Lista("549", "t", "Un botón larguísimo de más", (Fila("x" * 300, "Título muy largo para una fila",
                                                                            "d" * 100),)))
    fila = lista["interactive"]["action"]["sections"][0]["rows"][0]
    assert len(fila["id"]) == 200 and len(fila["title"]) == 24 and len(fila["description"]) == 72
    assert len(lista["interactive"]["action"]["button"]) == 20
    with pytest.raises(ValueError):
        cuerpo_de(Lista("549", "t", "b", tuple(Fila(str(i), str(i)) for i in range(11))))
    with pytest.raises(ValueError):
        cuerpo_de(Botones("549", "t", (("1", "a"), ("2", "b"), ("3", "c"), ("4", "d"))))


def test_plantilla_limpia_parametros():
    cuerpo = cuerpo_de(Plantilla("549", "estado_pedido", "es_AR", ("12", "línea\nnueva    con  espacios", "")))
    params = [p["text"] for p in cuerpo["template"]["components"][0]["parameters"]]
    assert params == ["12", "línea nueva con espacios", "-"]


def test_firma_de_meta():
    assert firma_valida(b"{}", "sha256=" + __import__("hmac").new(b"s", b"{}", "sha256").hexdigest(), "s")
    assert not firma_valida(b"{}", "sha256=abc", "s")
    assert not firma_valida(b"{}", None, "s") and not firma_valida(b"{}", "x", "")


def test_cliente_real_reintenta_429_y_respeta_retry_after():
    llamadas, esperas = [], []

    def responder(req):
        llamadas.append(json.loads(req.content))
        if len(llamadas) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"code": 4}})
        return httpx.Response(200, json={"messages": [{"id": "wamid.OK"}]})

    cliente = ClienteWhatsApp("tok", "123", http=httpx.Client(transport=httpx.MockTransport(responder)),
                              dormir=esperas.append)
    assert cliente.enviar(Texto("549", "hola")) == "wamid.OK"
    assert esperas == [2.0] and llamadas[0]["to"] == "549"


def test_cliente_real_no_reintenta_errores_definitivos_y_detecta_ventana():
    def responder(req):
        return httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement message"}})

    cliente = ClienteWhatsApp("tok", "123", http=httpx.Client(transport=httpx.MockTransport(responder)),
                              dormir=lambda x: None)
    with pytest.raises(ErrorWhatsApp) as e:
        cliente.enviar(Texto("549", "hola"))
    assert e.value.fuera_de_ventana


def test_cliente_real_sin_red():
    def responder(req):
        raise httpx.ConnectError("sin red")

    cliente = ClienteWhatsApp("tok", "123", http=httpx.Client(transport=httpx.MockTransport(responder)),
                              dormir=lambda x: None)
    with pytest.raises(ErrorWhatsApp, match="Sin conexión"):
        cliente.enviar(Texto("549", "hola"))
