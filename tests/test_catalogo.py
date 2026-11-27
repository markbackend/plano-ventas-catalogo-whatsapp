"""Catálogo: precios en formato argentino, lectura del CSV, Google Sheets, sincronización del stock y búsqueda."""

import httpx
import pytest

from ventas import catalogo as cat
from ventas.negocio import ErrorNegocio, a_centavos, formatear_precio

CSV = "sku,producto,categoria,talle,color,precio,stock\nA-1,Remera,Remeras,M,Azul,1000,5\n"


@pytest.mark.parametrize("texto,centavos", [
    ("12500", 1250000), ("12.500", 1250000), ("12.500,50", 1250050), ("$ 12.500,50", 1250050),
    ("12500.50", 1250050), ("12,500.50", 1250050), ("12,5", 1250), ("1.234.567", 123456700), ("ARS 990", 99000),
    (750, 75000), ("0,99", 99),
])
def test_precios_en_formato_argentino(texto, centavos):
    assert a_centavos(texto) == centavos


@pytest.mark.parametrize("texto", ["", "gratis", "-100", "1.2.3", "12,345,6", "NaN", "1e5", "12.5.00", True,
                                   "99999999999999", "1,2345"])
def test_precios_invalidos(texto):
    with pytest.raises(ErrorNegocio):
        a_centavos(texto)


def test_formatear_precio():
    assert formatear_precio(1250050) == "$ 12.500,50"
    assert formatear_precio(1250000) == "$ 12.500"
    assert formatear_precio(99) == "$ 0,99"
    assert formatear_precio(100000, "USD") == "US$ 1.000"


def test_lee_el_catalogo_de_ejemplo_y_agrupa_variantes(s):
    productos = {p["id"]: p for p in s.almacen.productos(solo_con_stock=False)}
    assert "remera-escolar" in productos and "campera-modelo-2024" not in productos  # activo=no
    variantes = s.almacen.variantes("remera-escolar", solo_con_stock=False)
    assert [v["sku"] for v in variantes] == ["REM-AZ-8", "REM-AZ-10", "REM-AZ-12", "REM-BL-10", "REM-BL-12"]
    assert s.almacen.variante("MED-BL-U")["precio_centavos"] == 650050


def test_encabezados_con_sinonimos_acentos_y_punto_y_coma():
    texto = "Código;Nombre;Categoría;Talla;Precio Venta;Cantidad;Imagen\nX1;Buzo;Buzos;L;$ 1.500,00;3;https://a.b/c.jpg\n"
    lectura = cat.leer_csv(texto)
    assert not lectura.errores
    f = lectura.filas[0]
    assert (f.sku, f.producto, f.talle, f.precio_centavos, f.stock, f.foto) == ("X1", "Buzo", "L", 150000, 3,
                                                                                "https://a.b/c.jpg")


def test_csv_de_excel_en_windows_cp1252_y_con_bom():
    assert cat.leer_csv(cat.decodificar("sku,producto,precio\nP1,Pantalón niño,100\n".encode("cp1252"))).filas[0].producto \
        == "Pantalón niño"
    assert cat.leer_csv(cat.decodificar("﻿sku,producto,precio\nP1,Ñandú,100\n".encode("utf-8"))).filas[0].sku == "P1"


def test_filas_malas_se_informan_con_su_numero_y_no_frenan_las_buenas():
    texto = ("sku,producto,precio,stock,foto\nOK-1,Remera,100,1,\n,Sin sku,100,1,\nMAL-2,Buzo,gratis,1,\n"
             "MAL-3,Buzo,100,muchos,\nOK-1,Repetido,100,1,\nOK-2,Gorra,100,2,http://inseguro.com/a.jpg\n"
             "MAL 4,Con espacio,100,1,\nCERO,Cero,0,1,\n")
    lectura = cat.leer_csv(texto)
    assert [f.sku for f in lectura.filas] == ["OK-1", "OK-2"]
    assert lectura.filas[1].foto == ""  # foto http ignorada
    errores = "\n".join(lectura.errores)
    for esperado in ("Fila 3", "Fila 4 (MAL-2)", "Fila 5 (MAL-3)", "Fila 6: sku OK-1 repetido", "Fila 7 (OK-2)",
                     "Fila 8", "Fila 9 (CERO)"):
        assert esperado in errores


def test_faltan_columnas_obligatorias():
    with pytest.raises(cat.ErrorCatalogo, match="precio"):
        cat.leer_csv("sku,producto\nA,B\n")
    with pytest.raises(cat.ErrorCatalogo):
        cat.leer_csv("")


def test_link_de_google_sheets_se_convierte_a_csv():
    base = "https://docs.google.com/spreadsheets/d/1AbC_d-9/"
    assert cat.url_de_google_sheets(base + "edit#gid=123") == base + "export?format=csv&gid=123"
    assert cat.url_de_google_sheets(base + "edit?usp=sharing") == base + "export?format=csv"
    assert cat.url_de_google_sheets(base + "export?format=csv&gid=5") == base + "export?format=csv&gid=5"
    assert cat.url_de_google_sheets("https://otro.com/x.csv") == "https://otro.com/x.csv"


def _http(respuesta):
    return httpx.Client(transport=httpx.MockTransport(respuesta))


def test_descarga_de_google_sheets_sin_internet(tmp_path):
    pedidas = []

    def responder(req):
        pedidas.append(str(req.url))
        return httpx.Response(200, content=CSV.encode(), headers={"content-type": "text/csv"})

    texto = cat.descargar("https://docs.google.com/spreadsheets/d/ID1/edit#gid=7", tmp_path, _http(responder))
    assert cat.leer_csv(texto).filas[0].sku == "A-1"
    assert pedidas == ["https://docs.google.com/spreadsheets/d/ID1/export?format=csv&gid=7"]


@pytest.mark.parametrize("respuesta,mensaje", [
    (httpx.Response(404), "HTTP 404"),
    (httpx.Response(200, content=b"<html>login</html>", headers={"content-type": "text/html"}), "privada"),
    (httpx.Response(200, content=b"a" * (cat.MAX_BYTES + 10), headers={"content-type": "text/csv"}), "3 MB"),
])
def test_descarga_con_problemas(tmp_path, respuesta, mensaje):
    with pytest.raises(cat.ErrorCatalogo, match=mensaje):
        cat.descargar("https://docs.google.com/spreadsheets/d/ID1/edit", tmp_path, _http(lambda req: respuesta))


def test_descarga_sin_red_y_sin_https(tmp_path):
    def caido(req):
        raise httpx.ConnectError("sin red")

    with pytest.raises(cat.ErrorCatalogo, match="No se pudo descargar"):
        cat.descargar("https://docs.google.com/spreadsheets/d/ID1/edit", tmp_path, _http(caido))
    with pytest.raises(cat.ErrorCatalogo, match="https"):
        cat.descargar("http://docs.google.com/spreadsheets/d/ID1/edit", tmp_path)


def test_sincronizar_suma_solo_la_diferencia_de_stock(s, tmp_path, reloj):
    """Planilla 10 -> el bot vende 3 -> planilla sigue en 10: queda 7. Si la suben a 15, queda 12."""
    csv = tmp_path / "c.csv"
    csv.write_text("sku,producto,precio,stock\nA-1,Remera,1000,10\n", encoding="utf-8")
    s.tienda.catalogo_origen = str(csv)
    assert s.tienda.sincronizar_catalogo(reloj())["ok"]
    with s.almacen.transaccion() as con:
        con.execute("UPDATE variantes SET stock = stock - 3 WHERE sku = 'A-1'")
    s.tienda.sincronizar_catalogo(reloj())
    assert s.almacen.variante("A-1")["stock"] == 7
    csv.write_text("sku,producto,precio,stock\nA-1,Remera,1200,15\n", encoding="utf-8")
    s.tienda.sincronizar_catalogo(reloj())
    v = s.almacen.variante("A-1")
    assert (v["stock"], v["precio_centavos"]) == (12, 120000)
    # Bajarla por debajo de lo vendido nunca deja stock negativo.
    csv.write_text("sku,producto,precio,stock\nA-1,Remera,1200,0\n", encoding="utf-8")
    s.tienda.sincronizar_catalogo(reloj())
    assert s.almacen.variante("A-1")["stock"] == 0


def test_lo_que_sale_de_la_planilla_se_desactiva(s, tmp_path, reloj):
    csv = tmp_path / "c.csv"
    csv.write_text("sku,producto,precio,stock\nREM-AZ-10,Remera escolar,1000,10\n", encoding="utf-8")
    s.tienda.catalogo_origen = str(csv)
    r = s.tienda.sincronizar_catalogo(reloj())
    assert r["desactivadas"] > 5
    assert s.almacen.variante("BUZ-AZ-10") is None
    assert [p["id"] for p in s.almacen.productos()] == ["remera-escolar"]


def test_planilla_rota_no_borra_el_catalogo(s, tmp_path, reloj):
    antes = len(s.almacen.productos())
    csv = tmp_path / "c.csv"
    csv.write_text("sku,producto,precio\nA,B,gratis\n", encoding="utf-8")
    s.tienda.catalogo_origen = str(csv)
    assert not s.tienda.sincronizar_catalogo(reloj())["ok"]
    s.tienda.catalogo_origen = str(tmp_path / "no-existe.csv")
    r = s.tienda.sincronizar_catalogo(reloj())
    assert not r["ok"] and "No existe" in r["error"]
    assert len(s.almacen.productos()) == antes
    assert s.almacen.ultima_sincronizacion()["resultado"] == "error"


@pytest.mark.parametrize("consulta,primero", [
    ("remera", "remera-escolar"), ("remeras", "remera-escolar"), ("REMERA", "remera-escolar"),
    ("remra", "remera-escolar"), ("buso", "buzo-con-capucha"), ("buzo azul talle 12", "buzo-con-capucha"),
    ("pantalon", "pantalon-deportivo"), ("pantalom", "pantalon-deportivo"), ("pantalón", "pantalon-deportivo"),
    ("libro de matematica", "libro-matematica-1"), ("matemtica", "libro-matematica-1"), ("medias", "medias-pack-x3"),
    ("chomba", "chomba-pique"), ("quiero una chomva", "chomba-pique"),
])
def test_busqueda_tolera_errores_de_tipeo(s, consulta, primero):
    assert s.tienda.buscar(consulta)[0]["id"] == primero


def test_busqueda_sin_resultados_y_sin_productos_inactivos_o_sin_stock(s):
    assert s.tienda.buscar("heladera") == []
    assert s.tienda.buscar("de la") == []
    assert s.tienda.buscar("campera") == []      # activo = no
    assert s.tienda.buscar("gorra") == []        # stock 0


def test_distancia_de_edicion():
    assert cat.distancia("buso", "buzo") == 1
    assert cat.distancia("remra", "remera") == 1
    assert cat.distancia("abc", "xyz") == 3
