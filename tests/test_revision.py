"""Bugs encontrados en la segunda vuelta (relectura del código), cada uno con su prueba."""

import base64

from conftest import ANA, CLAVE, ids, textos
from fastapi.testclient import TestClient

from ventas import catalogo as cat
from ventas.app import crear_app
from ventas.servicios import armar
from ventas.whatsapp import ClienteFalso


def _cargar(s, reloj, tmp_path, texto):
    (tmp_path / "c.csv").write_text(texto, encoding="utf-8")
    s.tienda.catalogo_origen = str(tmp_path / "c.csv")
    assert s.tienda.sincronizar_catalogo(reloj())["ok"]


def test_doble_toque_en_confirmar_no_crea_dos_pedidos_y_reenvia_el_link(s, ana):
    """Antes: el segundo toque respondía "tu carrito está vacío" (confuso)."""
    ana.elegir("cant|REM-AZ-10|1")
    ana.elegir("car|fin")
    ana.elegir("ent|retiro")
    ana.texto("Ana Pérez")
    ana.elegir("conf|si")
    segundo = ana.elegir("conf|si")
    pedidos = s.almacen.pedidos_de(ANA)
    assert len(pedidos) == 1
    assert "ya está registrado" in textos(segundo) and pedidos[0]["link_pago"] in textos(segundo)


def test_mas_de_10_variantes_se_paginan(s, ana, reloj, tmp_path):
    """Antes: un calzado del 34 al 45 (12 talles) perdía los talles 44 y 45."""
    filas = "\n".join(f"ZAP-{n},Zapatilla,Calzado,{n},Negra,50000,3" for n in range(34, 46))
    _cargar(s, reloj, tmp_path, "sku,producto,categoria,talle,color,precio,stock\n" + filas)
    pagina1 = ana.elegir("prod|zapatilla")
    assert len(ids(pagina1)) == 10 and ids(pagina1)[-1] == "prod|zapatilla|1"
    pagina2 = ana.elegir("prod|zapatilla|1")
    assert ids(pagina2) == ["var|ZAP-43", "var|ZAP-44", "var|ZAP-45"]


def test_mas_de_10_categorias_no_rompe_la_lista(s, ana, reloj, tmp_path):
    filas = "\n".join(f"C{i},Producto {i},Categoria {i},1000,1" for i in range(14))
    _cargar(s, reloj, tmp_path, "sku,producto,categoria,precio,stock\n" + filas)
    salidas = ana.elegir("m|catalogo")
    assert len(ids(salidas)) == 10 and ids(salidas)[-1] == "m|buscar"


def test_categoria_con_barra_vertical_no_rompe_las_opciones(s, ana, reloj, tmp_path):
    _cargar(s, reloj, tmp_path, "sku,producto,categoria,precio,stock\nA,Remera,Ropa|Verano,1000,1\nB,Buzo,Invierno,1000,1\n")
    assert "cat|Ropa/Verano" in ids(ana.elegir("m|catalogo"))
    assert ids(ana.elegir("cat|Ropa/Verano")) == ["prod|remera"]
    assert cat.leer_csv("sku,producto,categoria,precio\nA,B,x|y,1\n").filas[0].categoria == "x/y"


def test_pago_simulado_con_whatsapp_real_pide_la_clave(config, reloj):
    """Antes: con WhatsApp real y PAGOS_MODO=simulado olvidado, cualquiera con el link aprobaba un pago falso."""

    class WhatsAppReal(ClienteFalso):
        pass  # otro nombre de clase: la app lo trata como cliente real

    s = armar(config, cliente=WhatsAppReal(), reloj=reloj)
    from conftest import Charla
    pedido = Charla(s).comprar("REM-AZ-10", 1)
    with TestClient(crear_app(s, tareas_de_fondo=False)) as c:
        assert c.post(f"/pago-simulado/{pedido['referencia']}", data={"accion": "aprobar"}).status_code == 401
        assert s.almacen.pedido(pedido["id"])["estado"] == "nuevo"
        basic = {"Authorization": "Basic " + base64.b64encode(f"x:{CLAVE}".encode()).decode()}
        assert c.post(f"/pago-simulado/{pedido['referencia']}", data={"accion": "aprobar"}, headers=basic).status_code == 200
        assert s.almacen.pedido(pedido["id"])["estado"] == "pagado"
