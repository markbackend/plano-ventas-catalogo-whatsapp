"""Primera vez con un cliente real: BSUID (usuarios sin teléfono), errores de Meta explicados, el comando
`python -m ventas.verificar` (solo lectura, con respuestas imitando la Graph API y Mercado Pago) y la validación de
negocio.json, el catálogo y el .env con el valor exacto a poner. Sin internet: httpx.MockTransport."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from ventas import catalogo as cat
from ventas import verificar as ver
from ventas.app import crear_app
from ventas.config import RAIZ, Config, revisar_entorno
from ventas.negocio import ErrorNegocio, cargar
from ventas.servicios import armar
from ventas.whatsapp import (ClienteWhatsApp, ErrorWhatsApp, Plantilla, Texto, cuerpo_de, es_bsuid, leer_mensajes,
                             mostrar_contacto)

from conftest import CLAVE, firmar

BSUID = "US.13491208655302741918"   # ejemplo de la doc oficial de Meta
TOKEN = "EAAtokenfalsoDePrueba123456"
MP_TOKEN = "TEST-1234567890-falso"


# ---------------------------------------------------------------------- BSUID
def aviso_sin_telefono(texto="hola", bsuid=BSUID):
    """Como el ejemplo de la doc de BSUID: usuario con nombre de usuario, sin wa_id ni from."""
    return {"object": "whatsapp_business_account", "entry": [{"id": "102290129340398", "changes": [{"field": "messages",
            "value": {"messaging_product": "whatsapp",
                      "metadata": {"display_phone_number": "15550783881", "phone_number_id": "106540352242922"},
                      "contacts": [{"profile": {"name": "Sheena Nelson", "username": "@sheena"}, "user_id": bsuid}],
                      "messages": [{"from_user_id": bsuid, "id": "wamid.bsuid.1", "timestamp": "1749416383",
                                    "type": "text", "text": {"body": texto}}]}}]}]}


def test_mensaje_solo_con_bsuid_se_atiende_con_su_nombre():
    [m] = leer_mensajes(aviso_sin_telefono())
    assert (m.telefono, m.nombre, m.texto) == (BSUID, "Sheena Nelson", "hola")


def test_envio_a_bsuid_usa_recipient_y_no_to():
    cuerpo = cuerpo_de(Texto(BSUID, "hola"))
    assert cuerpo["recipient"] == BSUID and "to" not in cuerpo
    cuerpo = cuerpo_de(Plantilla("ENT.AR.abc123", "estado_pedido", "es_AR", ("1", "pagado")))
    assert cuerpo["recipient"] == "ENT.AR.abc123" and "to" not in cuerpo
    cuerpo = cuerpo_de(Texto("5491111111111", "hola"))
    assert cuerpo["to"] == "5491111111111" and "recipient" not in cuerpo


@pytest.mark.parametrize("valor,esperado", [(BSUID, True), ("ENT.US.ab12", True), ("AR.1", True),
                                            ("5491111111111", False), ("us.123", False), ("US.12-3", False),
                                            ("US." + "1" * 129, False), ("", False)])
def test_formato_de_bsuid(valor, esperado):
    assert es_bsuid(valor) is esperado


def test_compra_completa_de_un_usuario_sin_telefono_por_el_webhook(config, reloj):
    enviados = []

    def meta(request: httpx.Request):
        enviados.append(json.loads(request.content))
        return httpx.Response(200, json={"messaging_product": "whatsapp", "messages": [{"id": "wamid.ok"}]})

    cliente = ClienteWhatsApp("token", "106540352242922", http=httpx.Client(transport=httpx.MockTransport(meta)))
    s = armar(config, cliente=cliente, reloj=reloj)
    with TestClient(crear_app(s, tareas_de_fondo=False)) as http:
        cuerpo = json.dumps(aviso_sin_telefono("remera")).encode()
        r = http.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firmar(cuerpo),
                                                            "Content-Type": "application/json"})
        assert r.status_code == 200
    assert enviados and all(e.get("recipient") == BSUID and "to" not in e for e in enviados)


def test_panel_muestra_y_devuelve_al_bot_un_usuario_sin_telefono(s, http):
    s.almacen.pasar_a_humano(BSUID, "2099-01-01T00:00:00Z", "2026-11-27T15:00:00Z")
    auth = ("admin", CLAVE)
    pagina = http.get("/admin/atencion", auth=auth).text
    assert f"usuario de WhatsApp {BSUID}" in pagina and f"wa.me/{BSUID}" not in pagina
    csrf = pagina.split("name='csrf' value='")[1].split("'")[0]
    r = http.post("/admin/atencion/devolver", data={"telefono": BSUID, "csrf": csrf}, auth=auth,
                  follow_redirects=False)
    assert r.status_code == 303
    r = http.post("/admin/atencion/devolver", data={"telefono": "<script>", "csrf": csrf}, auth=auth)
    assert r.status_code == 422
    assert mostrar_contacto("5491111111111") == "+5491111111111"


# ---------------------------------------------------------------------- errores de Meta explicados
def test_error_de_meta_dice_que_hacer():
    def meta(_):
        return httpx.Response(401, json={"error": {"message": "Error validating access token: Session has expired",
                                                   "type": "OAuthException", "code": 190, "error_subcode": 463,
                                                   "fbtrace_id": "Az8or2yhqkZfEZ-_4Qn_Bam"}})

    cliente = ClienteWhatsApp("t", "1", http=httpx.Client(transport=httpx.MockTransport(meta)), dormir=lambda _: None)
    with pytest.raises(ErrorWhatsApp) as e:
        cliente.enviar(Texto("5491111111111", "hola"))
    assert e.value.codigo == 190 and "usuario del sistema" in str(e.value) and "WHATSAPP_TOKEN" in str(e.value)
    assert "Para" in ErrorWhatsApp("x", 400, 131030).explicacion
    assert "whatsapp_business_messaging" in ErrorWhatsApp("x", 403, 200).explicacion
    assert "2 variables" in ErrorWhatsApp("x", 400, 132000).explicacion
    assert ErrorWhatsApp("x", 400, 999999).explicacion == "" and str(ErrorWhatsApp("x", 400, None)) == "x"


# ---------------------------------------------------------------------- python -m ventas.verificar
def config_real(tmp_path, **cambios):
    datos = dict(token=TOKEN, phone_number_id="106540352242922", app_secret="secreto-app", verify_token="verificar-123",
                 base_datos=tmp_path / "v.db", negocio=RAIZ / "negocio.json", catalogo_origen=str(RAIZ / "catalogo.csv"),
                 admin_clave="clave-del-panel-123", dueno_telefono="5491199999999", plantilla_estado="estado_pedido",
                 plantilla_dueno="aviso_dueno", pagos_modo="mercadopago", mp_access_token=MP_TOKEN,
                 mp_webhook_secret="secreto-mp", url_publica="https://tienda.test")
    datos.update(cambios)
    return Config(**datos)


def plantilla(nombre, cuerpo, idioma="es_AR", estado="APPROVED"):
    return {"name": nombre, "status": estado, "language": idioma, "id": "1",
            "components": [{"type": "BODY", "text": cuerpo}]}


class Meta:
    """Imita la Graph API y Mercado Pago. Cada atributo se puede cambiar para simular un problema real."""

    def __init__(self):
        self.numero = (200, {"display_phone_number": "+54 9 11 5555-0000", "verified_name": "Uniformes Modelo",
                             "quality_rating": "GREEN", "code_verification_status": "VERIFIED",
                             "name_status": "APPROVED", "id": "106540352242922"})
        self.token = (200, {"data": {"app_id": "999", "type": "SYSTEM_USER", "is_valid": True, "expires_at": 0,
                                     "scopes": ["whatsapp_business_messaging", "whatsapp_business_management",
                                                "business_management"],
                                     "granular_scopes": [{"scope": "whatsapp_business_management",
                                                          "target_ids": ["555000111"]},
                                                         {"scope": "whatsapp_business_messaging",
                                                          "target_ids": ["555000111"]}]}})
        self.plantillas = [plantilla("estado_pedido", "Tu pedido #{{1}} cambió de estado: {{2}}."),
                           plantilla("aviso_dueno", "Aviso de la tienda: {{1}}")]
        self.suscritas = (200, {"data": [{"whatsapp_business_api_data": {"id": "999", "name": "Bot ventas"}}]})
        self.mp = (200, {"id": 123, "nickname": "TESTUSER123", "site_id": "MLA"})
        self.salud = 200
        self.pedidos: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.pedidos.append(request)
        assert request.method == "GET", "verificar no puede escribir nada"
        ruta = request.url.path
        if request.url.host == "api.mercadopago.com":
            return httpx.Response(self.mp[0], json=self.mp[1])
        if request.url.host == "tienda.test":
            if ruta == "/salud":
                return httpx.Response(self.salud, json={"estado": "ok"})
            ok = request.url.params.get("hub.verify_token") == "verificar-123"
            return httpx.Response(200 if ok else 403, text=request.url.params.get("hub.challenge") if ok else "no")
        if ruta.endswith("/debug_token"):
            return httpx.Response(self.token[0], json=self.token[1])
        if ruta.endswith("/message_templates"):
            nombre = request.url.params.get("name")
            return httpx.Response(200, json={"data": [p for p in self.plantillas if p["name"] == nombre]})
        if ruta.endswith("/subscribed_apps"):
            return httpx.Response(self.suscritas[0], json=self.suscritas[1])
        if ruta.endswith("/106540352242922"):
            return httpx.Response(self.numero[0], json=self.numero[1])
        return httpx.Response(400, json={"error": {"message": "Unsupported get request.", "type": "GraphMethodException",
                                                   "code": 100, "error_subcode": 33, "fbtrace_id": "x"}})


def correr(tmp_path, meta, **cambios):
    informe = ver.verificar(config_real(tmp_path, **cambios), httpx.Client(transport=httpx.MockTransport(meta)))
    texto = informe.texto()
    assert TOKEN not in texto and MP_TOKEN not in texto and "secreto-app" not in texto
    return informe, texto


def test_verificar_con_todo_bien(tmp_path):
    meta = Meta()
    informe, texto = correr(tmp_path, meta)
    assert informe.faltas == 0, texto
    for esperado in ("Número de WhatsApp: +54 9 11 5555-0000", "no vence", "estado_pedido (es_AR) aprobada",
                     "aviso_dueno (es_AR) aprobada", "Bot ventas", "Mercado Pago: cuenta TESTUSER123",
                     "Webhook listo para registrar"):
        assert esperado in texto
    assert all(p.method == "GET" for p in meta.pedidos)
    assert "example.com" in texto  # las fotos del catálogo de ejemplo se avisan


def test_verificar_token_vencido_codigo_190(tmp_path):
    meta = Meta()
    meta.numero = (401, {"error": {"message": "Error validating access token: Session has expired on Friday, "
                                              "11-Dec-26 10:00:00 PST.", "type": "OAuthException", "code": 190,
                                   "error_subcode": 463, "fbtrace_id": "A1"}})
    informe, texto = correr(tmp_path, meta)
    assert informe.faltas >= 1 and "código 190" in texto and "Usuarios del sistema" in texto


def test_verificar_phone_number_id_equivocado_codigo_100(tmp_path):
    meta = Meta()
    meta.numero = (400, {"error": {"message": "Unsupported get request. Object with ID '123' does not exist",
                                   "type": "GraphMethodException", "code": 100, "error_subcode": 33,
                                   "fbtrace_id": "A2"}})
    informe, texto = correr(tmp_path, meta)
    assert "código 100" in texto and "Identificador del número de teléfono" in texto


def test_verificar_token_sin_permiso_de_mensajes_y_temporal(tmp_path):
    meta = Meta()
    meta.token[1]["data"]["scopes"] = ["whatsapp_business_management"]
    meta.token[1]["data"]["expires_at"] = 1797000000
    informe, texto = correr(tmp_path, meta)
    assert "no tiene el permiso whatsapp_business_messaging" in texto and "marcá whatsapp_business_messaging" in texto
    assert "El token vence el" in texto and informe.faltas == 2


def test_verificar_debug_token_que_falla_es_solo_aviso(tmp_path):
    meta = Meta()
    meta.token = (400, {"error": {"message": "(#100) You must provide an app access token", "type": "OAuthException",
                                  "code": 100, "fbtrace_id": "A3"}})
    informe, texto = correr(tmp_path, meta)
    assert informe.faltas == 0 and "No se pudieron leer los permisos del token" in texto
    informe, texto = correr(tmp_path, meta, waba_id="555000111")  # con el WABA a mano revisa igual las plantillas
    assert "estado_pedido (es_AR) aprobada" in texto


def test_verificar_plantillas_con_problemas(tmp_path):
    meta = Meta()
    meta.plantillas = [plantilla("estado_pedido", "Pedido {{1}} {{2}}", idioma="es"),
                       plantilla("aviso_dueno", "Aviso {{1}} de {{2}}"),
                       plantilla("otra", "x", estado="PENDING")]
    informe, texto = correr(tmp_path, meta)
    assert "Arreglo: poné IDIOMA_PLANTILLAS=es" in texto
    assert "tiene 2 variable(s) en el cuerpo y el sistema manda 1" in texto
    informe, texto = correr(tmp_path, meta, plantilla_dueno="otra", plantilla_estado="no_existe")
    assert "PLANTILLA_AVISO_DUENO=otra está PENDING" in texto and "no existe esa plantilla" in texto
    meta.plantillas = [plantilla("estado_pedido", "Pedido {{pedido}} {{estado}}"), plantilla("aviso_dueno", "{{1}}")]
    _, texto = correr(tmp_path, meta)
    assert "variables con nombre" in texto


def test_verificar_app_no_suscrita_y_mercadopago_invalido(tmp_path):
    meta = Meta()
    meta.suscritas = (200, {"data": []})
    meta.mp = (401, {"message": "invalid access token", "error": "unauthorized", "status": 401})
    informe, texto = correr(tmp_path, meta)
    assert "los mensajes de los clientes NO llegan" in texto and "MP_ACCESS_TOKEN no es válido" in texto
    assert informe.faltas == 2


def test_verificar_moneda_distinta_a_la_cuenta_de_mercadopago(tmp_path):
    meta = Meta()
    meta.mp = (200, {"id": 1, "nickname": "TIENDA", "site_id": "MLU"})
    _, texto = correr(tmp_path, meta)
    assert 'Arreglo: poné "moneda": "UYU" en negocio.json' in texto


def test_verificar_sin_credenciales_y_sin_red(tmp_path):
    def sin_red(request):
        raise httpx.ConnectError("sin red", request=request)

    informe, texto = correr(tmp_path, sin_red, token="", phone_number_id="", pagos_modo="simulado")
    assert "Faltan WHATSAPP_TOKEN" in texto and "PAGOS_MODO=simulado" in texto
    assert "El servidor no responde" in texto and informe.faltas == 1
    informe, texto = correr(tmp_path, sin_red)
    assert "sin conexión con graph.facebook.com" in texto


def test_comando_con_env_absurdo_dice_el_valor_exacto(tmp_path, capsys, monkeypatch):
    for v in ("DUENO_TELEFONO", "PLANTILLA_ESTADO_PEDIDO", "IDIOMA_PLANTILLAS", "WHATSAPP_TOKEN", "ZONA_HORARIA"):
        monkeypatch.delenv(v, raising=False)
    env = tmp_path / ".env"
    env.write_text("DUENO_TELEFONO=11 4567-8910\nPLANTILLA_ESTADO_PEDIDO=Estado Pedido\nIDIOMA_PLANTILLAS=es-AR\n"
                   f"WHATSAPP_TOKEN=Bearer {TOKEN}\n", encoding="utf-8")
    assert ver.main(["--env", str(env)]) == 1
    salida = capsys.readouterr().out
    for esperado in ("Arreglo: poné DUENO_TELEFONO=5491145678910", "Arreglo: poné PLANTILLA_ESTADO_PEDIDO=estado_pedido",
                     "Arreglo: poné IDIOMA_PLANTILLAS=es_AR", "borrá 'Bearer '"):
        assert esperado in salida
    assert TOKEN not in salida
    assert ver.main(["--env", str(tmp_path / "no-existe.env")]) == 1


def test_comando_completo_con_env_bueno(tmp_path, capsys, monkeypatch):
    for v in list(__import__("os").environ):
        if v.startswith(("WHATSAPP_", "PLANTILLA_", "MP_", "PAGOS_", "DUENO_", "ADMIN_", "URL_", "IDIOMA_")):
            monkeypatch.delenv(v)
    env = tmp_path / ".env"
    env.write_text(f"WHATSAPP_TOKEN={TOKEN}\nWHATSAPP_PHONE_NUMBER_ID=106540352242922\nWHATSAPP_APP_SECRET=secreto-app\n"
                   "WHATSAPP_VERIFY_TOKEN=verificar-123\nPLANTILLA_ESTADO_PEDIDO=estado_pedido\n"
                   "PLANTILLA_AVISO_DUENO=aviso_dueno\nPAGOS_MODO=mercadopago\n"
                   f"MP_ACCESS_TOKEN={MP_TOKEN}\nMP_WEBHOOK_SECRET=secreto-mp\nURL_PUBLICA=https://tienda.test\n"
                   "ADMIN_CLAVE=clave-del-panel-123\nDUENO_TELEFONO=+54 9 11 9999-9999\n", encoding="utf-8")
    codigo = ver.main(["--env", str(env)], http=httpx.Client(transport=httpx.MockTransport(Meta())))
    salida = capsys.readouterr().out
    assert codigo == 0, salida
    assert "Resultado: todo lo que se puede revisar" in salida and TOKEN not in salida


# ---------------------------------------------------------------------- validación con el valor exacto
def negocio_con(tmp_path, **cambios):
    datos = json.loads((RAIZ / "negocio.json").read_text(encoding="utf-8"))
    for clave, valor in cambios.items():
        if "." in clave:
            bloque, campo = clave.split(".")
            datos[bloque][campo] = valor
        else:
            datos[clave] = valor
    ruta = tmp_path / "negocio.json"
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    return ruta


@pytest.mark.parametrize("cambios,arreglo", [
    ({"envio.habilitado": "no"}, '"habilitado": false (sin comillas)'),
    ({"retiro.habilitado": "si"}, '"habilitado": true (sin comillas)'),
    ({"envio.costo": 4.5}, '"costo": "4.500" (entre comillas)'),
    ({"envio.costo": "$4500 pesos"}, '"costo": "4.500"'),
    ({"envio.costo": "cuatro mil"}, '"costo": "4.500"'),
    ({"envio.costo": "80.000", "envio.gratis_desde": "4.500"}, '"costo": "4.500", "gratis_desde": "80.000"'),
    ({"moneda": "pesos"}, '"moneda": "ARS"'),
    ({"moneda": "U$S"}, '"moneda": "USD"'),
    ({"retiro.direccion": ""}, '"direccion"'),
    ({"envio": True}, '"envio": {"habilitado": true}'),
    ({"nombre": ""}, '"nombre"'),
])
def test_negocio_absurdo_frena_con_el_valor_exacto(tmp_path, cambios, arreglo):
    ruta = negocio_con(tmp_path, **cambios)
    with pytest.raises(ErrorNegocio) as e:
        cargar(ruta)
    assert "Arreglo: poné" in str(e.value) and arreglo in str(e.value)


def test_negocio_de_ejemplo_sigue_cargando_igual():
    n = cargar(RAIZ / "negocio.json")
    assert (n.envio_costo, n.envio_gratis_desde, n.envio_habilitado, n.retiro_habilitado) == (450000, 8000000, True, True)


def test_negocio_absurdo_frena_el_arranque(tmp_path, config, wa, reloj):
    config.negocio = negocio_con(tmp_path, **{"envio.habilitado": "no"})
    with pytest.raises(ErrorNegocio, match="Arreglo"):
        armar(config, cliente=wa, reloj=reloj)


def test_catalogo_dice_el_valor_exacto_a_poner():
    texto = ("sku,producto,precio,stock,foto\nA-1,Remera,12.500,1,\nA-2,Buzo,28.900,1,\nA-3,Campera,12.5,1,\n"
             "MAL 4,Gorra,9.900,1,\nA-5,Media,1.500,\"3,5\",\nA-6,Short,8.000,2,http://fotos.com/s.jpg\n"
             "A-7,Pantalón,$ 21000 pesos,1,\nA-1,Otra,100,1,\n")
    errores = "\n".join(cat.leer_csv(texto).errores)
    for esperado in ("Fila 4 (A-3): precio '12.5' es 100 veces menor", "Arreglo: si son 12 mil, poné 12.500",
                     "Arreglo: poné MAL-4", "Arreglo: poné 3", "Arreglo: poné https://fotos.com/s.jpg",
                     "Arreglo: poné 21.000", "Arreglo: si es otro producto, poné A-1-2"):
        assert esperado in errores, errores
    assert "Fila 2" not in errores  # las filas buenas no se tocan
    assert not cat.leer_csv(cat.descargar("catalogo.csv", RAIZ)).errores  # el catálogo de ejemplo sigue limpio


@pytest.mark.parametrize("variable,valor,arreglo", [
    ("DUENO_TELEFONO", "1145678910", "DUENO_TELEFONO=5491145678910"),
    ("DUENO_TELEFONO", "011 4567-8910", "DUENO_TELEFONO=5491145678910"),
    ("DUENO_TELEFONO", "541145678910", "DUENO_TELEFONO=5491145678910"),
    ("WHATSAPP_API_VERSION", "27", "WHATSAPP_API_VERSION=v27.0"),
    ("WHATSAPP_API_VERSION", "v27", "WHATSAPP_API_VERSION=v27.0"),
    ("PLANTILLA_AVISO_DUENO", "Aviso-Dueño", "PLANTILLA_AVISO_DUENO=aviso_dueno"),
    ("IDIOMA_PLANTILLAS", "ES_ar", "IDIOMA_PLANTILLAS=es_AR"),
    ("URL_PUBLICA", "https://tienda.com/webhook", "URL_PUBLICA=https://tienda.com"),
    ("WHATSAPP_PHONE_NUMBER_ID", "1065 4035 2242 922", "WHATSAPP_PHONE_NUMBER_ID=106540352242922"),
    ("PAGOS_MODO", "mercado pago", "PAGOS_MODO=mercadopago"),
])
def test_env_absurdo_frena_el_arranque_con_el_valor_exacto(monkeypatch, variable, valor, arreglo):
    monkeypatch.setenv(variable, valor)
    with pytest.raises(ValueError) as e:
        Config.desde_entorno(None)
    assert f"Arreglo: poné {arreglo}" in str(e.value)


def test_env_con_valores_normales_no_frena(monkeypatch):
    monkeypatch.setenv("DUENO_TELEFONO", "+54 9 11 4567-8910")
    monkeypatch.setenv("IDIOMA_PLANTILLAS", "es_AR")
    monkeypatch.setenv("PLANTILLA_ESTADO_PEDIDO", "estado_pedido")
    assert Config.desde_entorno(None).dueno_telefono == "5491145678910"
    assert revisar_entorno({"DUENO_TELEFONO": "5491199999999", "WHATSAPP_API_VERSION": "v27.0",
                            "MP_ACCESS_TOKEN": "APP_USR-123", "URL_PUBLICA": "https://tienda.com/"}) == []
