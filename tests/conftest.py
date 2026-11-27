"""Fixtures: base temporal, reloj que se puede mover, WhatsApp falso, pagos simulados y el catálogo de ejemplo.
Sin internet."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from ventas.app import crear_app
from ventas.config import RAIZ, Config
from ventas.servicios import armar
from ventas.whatsapp import ClienteFalso, Entrante, cuerpo_de

SECRETO = "secreto-de-prueba"
CLAVE = "clave-del-panel-123"
VERIFICAR = "verificar"  # valores falsos, solo para las pruebas
ANA, BRUNO, DUENO = "5491111111111", "5491122222222", "5491199999999"


class Reloj:
    """Reloj inyectado: viernes 27-11-2026 12:00 en Buenos Aires (15:00 UTC)."""

    def __init__(self):
        self.ahora = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, **kw) -> None:
        self.ahora += timedelta(**kw)


@pytest.fixture
def reloj():
    return Reloj()


@pytest.fixture
def config(tmp_path):
    return Config(base_datos=tmp_path / "ventas.db", negocio=RAIZ / "negocio.json",
                  catalogo_origen=str(RAIZ / "catalogo.csv"), app_secret=SECRETO, verify_token=VERIFICAR,
                  admin_clave=CLAVE, dueno_telefono=DUENO, url_publica="https://tienda.test")


@pytest.fixture
def wa():
    return ClienteFalso()  # valida los límites de Meta en cada envío, igual que el real


@pytest.fixture
def s(config, wa, reloj):
    return armar(config, cliente=wa, reloj=reloj)


@pytest.fixture
def http(s):
    with TestClient(crear_app(s, tareas_de_fondo=False)) as c:
        yield c


class Charla:
    """Ayuda para conversar con el bot como si fuera un cliente. Verifica los límites de Meta en cada respuesta."""

    def __init__(self, s, telefono=ANA, nombre="Ana Pérez"):
        self.s, self.telefono, self.nombre, self.n = s, telefono, nombre, 0

    def _enviar(self, **kw):
        self.n += 1
        m = Entrante(id=f"wamid.{self.telefono}.{self.n}", telefono=self.telefono, nombre=self.nombre, **kw)
        salidas = self.s.chat.procesar(m, self.s.reloj())
        for salida in salidas:
            cuerpo_de(salida)  # lanza si algo excede los límites de WhatsApp
        return salidas

    def texto(self, texto):
        return self._enviar(texto=texto)

    def elegir(self, opcion_id, titulo=""):
        return self._enviar(texto=titulo, opcion_id=opcion_id, tipo="interactive")

    def comprar(self, sku="REM-AZ-10", cantidad=2, entrega="retiro", datos="Ana Pérez"):
        """Agrega al carrito y confirma. Devuelve el pedido creado."""
        self.elegir(f"cant|{sku}|{cantidad}")
        self.elegir("car|fin")
        self.elegir(f"ent|{entrega}")
        self.texto(datos)
        self.elegir("conf|si")
        return self.s.almacen.pedidos_de(self.telefono, 1)[0]


@pytest.fixture
def ana(s):
    return Charla(s, ANA, "Ana Pérez")


@pytest.fixture
def bruno(s):
    return Charla(s, BRUNO, "Bruno")


def textos(salidas) -> str:
    """Todo lo que respondió el bot, en un solo texto (para buscar frases)."""
    partes = []
    for x in salidas:
        partes.append(getattr(x, "texto", "") or "")
        partes += [t for _, t in getattr(x, "botones", ())]
        partes += [f.titulo + " " + f.descripcion for f in getattr(x, "filas", ())]
    return "\n".join(partes)


def ids(salidas) -> list[str]:
    """Ids de todas las opciones (botones y filas) que mostró el bot."""
    resultado = []
    for x in salidas:
        resultado += [i for i, _ in getattr(x, "botones", ())]
        resultado += [f.id for f in getattr(x, "filas", ())]
    return resultado


def pagar(s, pedido, aprobar=True, monto=None):
    pago_id = s.pagos.pagar(pedido, aprobar, s.reloj(), monto)
    return s.tienda.procesar_pago(pago_id, s.reloj())


def firmar(cuerpo: bytes, secreto: str = SECRETO) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def aviso_meta(mensajes: list[dict], nombre="Ana") -> bytes:
    return json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages",
            "value": {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "123"},
                      "contacts": [{"wa_id": m["from"], "profile": {"name": nombre}} for m in mensajes],
                      "messages": mensajes}}]}]}).encode()
