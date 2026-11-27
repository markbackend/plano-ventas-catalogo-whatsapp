"""La conversación: menú, catálogo, búsqueda, carrito, envío/retiro, pedido, mis pedidos, pase a una persona."""

import threading

from conftest import ANA, BRUNO, DUENO, Charla, ids, pagar, textos

from ventas.whatsapp import Botones, Entrante, Imagen, ItemOrden, Lista, Texto


def test_saludo_muestra_el_menu_con_lista(ana):
    salidas = ana.texto("Hola!")
    assert isinstance(salidas[-1], Lista)
    assert "Hola Ana!" in salidas[-1].texto
    assert {"m|catalogo", "m|buscar", "m|carrito", "m|pedidos", "m|humano"} <= set(ids(salidas))


def test_catalogo_categorias_productos_y_variantes_con_stock(ana):
    categorias = ana.elegir("m|catalogo")
    assert set(ids(categorias)) == {"cat|Remeras", "cat|Buzos", "cat|Pantalones", "cat|Accesorios", "cat|Libros"}
    productos = ana.elegir("cat|Accesorios")
    assert ids(productos) == ["prod|medias-pack-x3"]  # la gorra no tiene stock: no aparece
    variantes = ana.elegir("prod|remera-escolar")
    assert isinstance(variantes[0], Imagen) and variantes[0].url.startswith("https://")
    assert "var|REM-BL-12" not in ids(variantes)  # stock 0
    assert "quedan 2" in textos(variantes)  # REM-AZ-12 tiene poco stock


def test_producto_con_una_sola_variante_va_directo_a_la_cantidad(ana):
    salidas = ana.elegir("prod|libro-matematica-1")
    assert isinstance(salidas[-1], Botones)
    assert ids(salidas)[0] == "cant|LIB-MAT-1|1"


def test_paginacion_cuando_hay_mas_de_9_productos(s, ana, tmp_path, reloj):
    filas = "\n".join(f"P{i},Producto {i},Ropa,100{i},5" for i in range(23))
    (tmp_path / "c.csv").write_text("sku,producto,categoria,precio,stock\n" + filas, encoding="utf-8")
    s.tienda.catalogo_origen = str(tmp_path / "c.csv")
    s.tienda.sincronizar_catalogo(reloj())
    pagina1 = ana.elegir("m|catalogo")  # una sola categoría: va directo a los productos
    assert len(ids(pagina1)) == 10 and ids(pagina1)[-1] == "cat|Ropa|1"
    pagina3 = ana.elegir("cat|Ropa|2")
    assert len(ids(pagina3)) == 5 and "Ver más" not in textos(pagina3)
    assert ids(ana.elegir("cat|Ropa|99"))[0] == "prod|producto-0"  # página inexistente: vuelve a la primera


def test_texto_libre_busca_con_errores_de_tipeo(ana):
    salidas = ana.texto("tienen buso talle 12?")
    assert any(isinstance(x, Imagen) for x in salidas)
    assert "var|BUZ-AZ-12" in ids(salidas)
    varios = ana.texto("remra")
    assert "prod|remera-escolar" in ids(varios) or "var|REM-AZ-10" in ids(varios)


def test_busqueda_sin_resultados_ofrece_el_menu(ana):
    salidas = ana.texto("heladera samsung")
    assert "No encontré" in textos(salidas)
    assert "m|catalogo" in ids(salidas)


def test_agregar_cantidad_escrita_y_ver_carrito(ana):
    ana.elegir("var|REM-AZ-10")
    respuesta = ana.texto("4")
    assert "Agregué 4 x Remera escolar (10, Azul)" in textos(respuesta)
    assert "$ 50.000" in textos(respuesta)
    carrito = ana.elegir("m|carrito")
    assert "4 x Remera escolar (10, Azul): $ 50.000" in textos(carrito)
    assert {"car|fin", "car|quitar|REM-AZ-10", "car|vaciar"} <= set(ids(carrito))


def test_no_deja_agregar_mas_que_el_stock_ni_cantidades_raras(ana):
    assert "quedan 2" in textos(ana.elegir("cant|REM-AZ-12|3"))
    ana.elegir("cant|REM-AZ-12|2")
    assert "ya tenés 2" in textos(ana.elegir("cant|REM-AZ-12|1"))
    assert "entre 1 y 20" in textos(ana.elegir("cant|PAN-GR-10|0"))
    assert "sin stock" in textos(ana.elegir("cant|GOR-AZ-U|1"))
    assert "ya no está disponible" in textos(ana.elegir("cant|NO-EXISTE|1"))


def test_quitar_y_vaciar_el_carrito(s, ana):
    ana.elegir("cant|REM-AZ-10|1")
    ana.elegir("cant|PAN-GR-10|1")
    ana.elegir("car|quitar|REM-AZ-10")
    assert [l["sku"] for l in s.almacen.carrito(ANA)] == ["PAN-GR-10"]
    assert "vacié" in textos(ana.elegir("car|vaciar")).lower()
    assert s.almacen.carrito(ANA) == []
    assert "vacío" in textos(ana.elegir("car|fin"))


def test_compra_completa_con_envio(s, ana, reloj):
    ana.elegir("cant|BUZ-AZ-10|2")
    entrega = ana.elegir("car|fin")
    assert ids(entrega) == ["ent|envio", "ent|retiro"]
    assert "$ 4.500" in textos(entrega) and "gratis desde $ 80.000" in textos(entrega)
    ana.elegir("ent|envio")
    assert "Me falta información" in textos(ana.texto("en casa"))
    resumen = ana.texto("Ana Pérez, Av. Corrientes 1234 3B, CABA, 1043")
    assert "Total: $ 62.300" in textos(resumen)  # 2 x 28.900 + 4.500
    final = ana.elegir("conf|si")
    pedido = s.almacen.pedidos_de(ANA, 1)[0]
    assert pedido["estado"] == "nuevo" and pedido["total_centavos"] == 6230000
    assert pedido["direccion"].startswith("Ana Pérez, Av. Corrientes") and pedido["nombre_cliente"] == "Ana Pérez"
    assert f"https://tienda.test/pago-simulado/{pedido['referencia']}" in textos(final)
    assert s.almacen.carrito(ANA) == []
    assert s.almacen.variante("BUZ-AZ-10")["stock"] == 4  # el stock NO se toca hasta que se pague


def test_envio_gratis_desde_el_monto_configurado(s, ana):
    ana.elegir("cant|BUZ-AZ-10|3")  # 86.700 > 80.000
    ana.elegir("car|fin")
    ana.elegir("ent|envio")
    assert "gratis" in textos(ana.texto("Ana, Corrientes 1234, CABA, 1043"))
    ana.elegir("conf|si")
    assert s.almacen.pedidos_de(ANA, 1)[0]["envio_centavos"] == 0


def test_compra_con_retiro(s, ana):
    pedido = ana.comprar("LIB-MAT-1", 1, "retiro", "Ana Pérez")
    assert (pedido["entrega"], pedido["envio_centavos"], pedido["nombre_cliente"]) == ("retiro", 0, "Ana Pérez")


def test_precio_cambiado_entre_carrito_y_compra_usa_el_actual(s, ana):
    ana.elegir("cant|PAN-GR-10|1")
    with s.almacen.transaccion() as con:
        con.execute("UPDATE variantes SET precio_centavos = 2500000 WHERE sku = 'PAN-GR-10'")
    ana.elegir("car|fin")
    ana.elegir("ent|retiro")
    ana.texto("Ana Pérez")
    ana.elegir("conf|si")
    pedido = s.almacen.pedido(s.almacen.pedidos_de(ANA, 1)[0]["id"])
    assert pedido["items"][0]["precio_unitario_centavos"] == 2500000


def test_producto_que_se_quedo_sin_stock_sale_del_carrito_con_aviso(s, ana):
    ana.elegir("cant|PAN-GR-10|1")
    ana.elegir("cant|LIB-LEN-1|1")
    with s.almacen.transaccion() as con:
        con.execute("UPDATE variantes SET stock = 0 WHERE sku = 'PAN-GR-10'")
    salidas = ana.elegir("m|carrito")
    assert "se quedó sin stock" in textos(salidas)
    assert [l["sku"] for l in s.almacen.carrito(ANA)] == ["LIB-LEN-1"]


def test_confirmar_con_carrito_que_cambio_no_crea_el_pedido(s, ana):
    ana.elegir("cant|PAN-GR-10|3")
    ana.elegir("car|fin")
    ana.elegir("ent|retiro")
    ana.texto("Ana Pérez")
    with s.almacen.transaccion() as con:
        con.execute("UPDATE variantes SET stock = 1 WHERE sku = 'PAN-GR-10'")
    salidas = ana.elegir("conf|si")
    assert "Cambió algo en tu carrito" in textos(salidas)
    assert s.almacen.pedidos_de(ANA) == []


def test_boton_viejo_de_confirmar_sin_datos_vuelve_a_pedir_la_entrega(s, ana):
    ana.elegir("cant|PAN-GR-10|1")
    salidas = ana.elegir("conf|si")
    assert ids(salidas) == ["ent|envio", "ent|retiro"]
    assert s.almacen.pedidos_de(ANA) == []


def test_cancelar_en_el_resumen_conserva_el_carrito(s, ana):
    ana.elegir("cant|PAN-GR-10|1")
    ana.elegir("car|fin")
    ana.elegir("ent|retiro")
    ana.texto("Ana Pérez")
    assert "no se hizo el pedido" in textos(ana.elegir("conf|no"))
    assert len(s.almacen.carrito(ANA)) == 1 and s.almacen.pedidos_de(ANA) == []


def test_mis_pedidos_muestra_estado_y_link(s, ana):
    pedido = ana.comprar()
    salidas = ana.texto("mis pedidos")
    assert "Esperando el pago" in textos(salidas) and pedido["link_pago"] in textos(salidas)
    pagar(s, pedido)
    assert "Pagado, lo estamos preparando" in textos(ana.texto("estado"))
    ana.comprar("LIB-LEN-1", 1)
    lista = ana.texto("mis pedidos")
    assert ids(lista)[:2] == [f"ped|{pedido['id'] + 1}", f"ped|{pedido['id']}"]


def test_no_se_puede_ver_el_pedido_de_otro_cliente(s, ana, bruno):
    pedido = ana.comprar()
    salidas = bruno.elegir(f"ped|{pedido['id']}")
    assert "No encontré ese pedido" in textos(salidas)
    assert "Remera" not in textos(salidas)


def test_pase_a_una_persona_pausa_el_bot_y_avisa_al_duenio(s, ana, wa, reloj):
    ana.elegir("cant|PAN-GR-10|1")
    salidas = ana.texto("Quiero hablar con una persona")
    assert "te va a escribir una persona" in textos(salidas)
    aviso = [x for x in wa.para(DUENO) if isinstance(x, Texto)][-1]
    assert f"+{ANA}" in aviso.texto and "Pantalón deportivo" in aviso.texto
    assert ana.texto("hola?") == []  # el bot no interrumpe a la persona
    reloj.avanzar(hours=13)
    assert ana.texto("hola") != []  # pasó la pausa (12 h por defecto)


def test_mensaje_repetido_de_meta_se_procesa_una_sola_vez(s):
    m = Entrante("wamid.repetido", ANA, "hola", nombre="Ana")
    assert s.chat.procesar(m, s.reloj()) != []
    assert s.chat.procesar(m, s.reloj()) == []


def test_limite_de_mensajes_por_minuto(s, ana):
    respuestas = [ana.texto("hola") for _ in range(25)]
    assert respuestas[19] != [] and respuestas[20] == []


def test_audio_o_imagen_responde_que_solo_lee_texto(s):
    salidas = s.chat.procesar(Entrante("wamid.audio", ANA, "", tipo="audio"), s.reloj())
    assert "solo leo mensajes de texto" in textos(salidas)


def test_opciones_manipuladas_no_rompen_nada(ana):
    for opcion in ("cant|REM-AZ-10|xx", "cant|REM-AZ-10", "ped|abc", "ped|", "cat|", "prod|../../etc", "zzz|1",
                   "car|quitar", "m|nada", "ent|avion", "|" * 50):
        salidas = ana.elegir(opcion)
        assert salidas, opcion  # siempre responde algo entendible


def test_pedido_desde_el_catalogo_de_whatsapp_usa_precios_propios(s):
    m = Entrante("wamid.orden", ANA, "", tipo="order", nombre="Ana",
                 orden=(ItemOrden("REM-AZ-10", 2), ItemOrden("NO-EXISTE", 1), ItemOrden("GOR-AZ-U", 1)))
    salidas = s.chat.procesar(m, s.reloj())
    texto = textos(salidas)
    assert "NO-EXISTE no está en el catálogo" in texto and "sin stock" in texto
    assert "2 x Remera escolar (10, Azul): $ 25.000" in texto  # precio del CSV, no el que mande WhatsApp
    assert [l["sku"] for l in s.almacen.carrito(ANA)] == ["REM-AZ-10"]


def test_dos_clientes_a_la_vez_no_se_mezclan(s):
    charlas = [Charla(s, f"54911000000{i:02d}", f"Cliente {i}") for i in range(8)]
    errores = []

    def comprar(c):
        try:
            c.comprar("CHO-AZ-U", 1)
        except Exception as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=comprar, args=(c,)) for c in charlas]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert not errores
    pedidos = s.almacen.listar_pedidos()
    assert len(pedidos) == 8 and len({p["telefono"] for p in pedidos}) == 8


def test_todas_las_pantallas_respetan_los_limites_de_whatsapp(s, ana, bruno):
    """Charla larga: Charla.elegir/texto ya valida cada salida con cuerpo_de (lanza si algo excede)."""
    ana.texto("hola")
    for opcion in ("m|catalogo", "cat|Remeras", "prod|remera-escolar", "var|REM-AZ-8", "cant|REM-AZ-8|1", "m|carrito",
                   "car|fin", "m|pedidos", "m|buscar"):
        ana.elegir(opcion)
    ana.texto("x" * 4000)
    bruno.comprar()
    bruno.texto("mis pedidos")
