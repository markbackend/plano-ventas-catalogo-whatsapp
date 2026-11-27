"""Demo de punta a punta, sin internet ni cuentas (WhatsApp falso y pago simulado). Tarda unos segundos.

    .venv/Scripts/python.exe demo.py

Recorre: búsqueda con errores de tipeo, foto y talles, carrito, envío, resumen, link de pago, pago aprobado (descuenta
stock y avisa al dueño), pedido desde el catálogo nativo de WhatsApp con retiro y pago rechazado, cambio de estado
desde el panel, consulta del cliente y pase a una persona. Usa una base temporal: no toca datos/.
"""

import sys
import tempfile
from pathlib import Path

from ventas.config import RAIZ, Config
from ventas.servicios import armar
from ventas.whatsapp import ClienteFalso, Entrante, ItemOrden, resumen

ANA, BRUNO, DUENO = "5491111111111", "5491122222222", "5491199999999"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with tempfile.TemporaryDirectory() as carpeta:
        config = Config(base_datos=Path(carpeta) / "demo.db", negocio=RAIZ / "negocio.json",
                        catalogo_origen=str(RAIZ / "catalogo.csv"), dueno_telefono=DUENO,
                        url_publica="https://mi-tienda.ejemplo")
        wa = ClienteFalso()
        s = armar(config, cliente=wa)
        contador = [0]

        def cliente(telefono, nombre, texto="", opcion=None, orden=()):
            contador[0] += 1
            tipo = "order" if orden else ("interactive" if opcion else "text")
            print(f"\n>>> {nombre}: {texto or opcion or 'pedido desde el catálogo de WhatsApp'}")
            m = Entrante(f"demo-{contador[0]}", telefono, texto, opcion_id=opcion, tipo=tipo, nombre=nombre, orden=orden)
            for salida in s.chat.procesar(m, s.reloj()):
                print("    Bot: " + resumen(salida).replace("\n", "\n         "))

        def titulo(texto):
            print("\n" + "=" * 78 + f"\n{texto}\n" + "=" * 78)

        def avisos_al_dueno(desde):
            for _, salida in wa.enviados[desde:]:
                if salida.para == DUENO:
                    print("    [WhatsApp al dueño] " + resumen(salida).replace("\n", "\n                        "))

        titulo("1. Ana busca con errores de tipeo, elige talle y agrega al carrito")
        cliente(ANA, "Ana", "hola")
        cliente(ANA, "Ana", "tenes buso talle 12?")
        cliente(ANA, "Ana", opcion="var|BUZ-AZ-12")
        cliente(ANA, "Ana", "2")
        cliente(ANA, "Ana", "remras")
        cliente(ANA, "Ana", opcion="prod|remera-escolar")
        cliente(ANA, "Ana", opcion="var|REM-AZ-10")
        cliente(ANA, "Ana", opcion="cant|REM-AZ-10|1")

        titulo("2. Ana finaliza con envío a domicilio")
        cliente(ANA, "Ana", opcion="car|fin")
        cliente(ANA, "Ana", opcion="ent|envio")
        cliente(ANA, "Ana", "Ana Pérez, Av. Corrientes 1234 3B, CABA, 1043")
        cliente(ANA, "Ana", opcion="conf|si")
        pedido_ana = s.almacen.pedidos_de(ANA, 1)[0]
        print(f"\n    Stock del buzo talle 12 antes de pagar: {s.almacen.variante('BUZ-AZ-12')['stock']} "
              "(no se descuenta hasta que se pague)")

        titulo("3. Ana paga (Mercado Pago simulado): se descuenta el stock y se avisa al dueño")
        antes = len(wa.enviados)
        pago = s.pagos.pagar(pedido_ana, True, s.reloj())
        print(f"    Resultado del pago: {s.tienda.procesar_pago(pago, s.reloj())}")
        print(f"    Stock del buzo talle 12 después de pagar: {s.almacen.variante('BUZ-AZ-12')['stock']}")
        for _, salida in wa.enviados[antes:]:
            if salida.para == ANA:
                print("    [WhatsApp a Ana] " + resumen(salida).replace("\n", "\n                     "))
        avisos_al_dueno(antes)

        titulo("4. Bruno arma el carrito en el catálogo nativo de WhatsApp (mensaje 'order') y retira en el local")
        cliente(BRUNO, "Bruno", orden=(ItemOrden("LIB-MAT-1", 1), ItemOrden("LIB-LEN-1", 1), ItemOrden("GOR-AZ-U", 1)))
        cliente(BRUNO, "Bruno", opcion="car|fin")
        cliente(BRUNO, "Bruno", opcion="ent|retiro")
        cliente(BRUNO, "Bruno", "Bruno Díaz")
        cliente(BRUNO, "Bruno", opcion="conf|si")
        pedido_bruno = s.almacen.pedidos_de(BRUNO, 1)[0]
        print(f"\n    Primer intento de pago: {s.tienda.procesar_pago(s.pagos.pagar(pedido_bruno, False, s.reloj()), s.reloj())}")
        print(f"    Segundo intento: {s.tienda.procesar_pago(s.pagos.pagar(pedido_bruno, True, s.reloj()), s.reloj())}")

        titulo("5. El dueño marca los pedidos desde el panel y los clientes consultan")
        antes = len(wa.enviados)
        s.tienda.cambiar_estado(pedido_ana["id"], "enviado", s.reloj(), "Andreani 3600012345")
        s.tienda.cambiar_estado(pedido_bruno["id"], "enviado", s.reloj())
        for _, salida in wa.enviados[antes:]:
            print(f"    [WhatsApp a +{salida.para}] {resumen(salida)}")
        cliente(ANA, "Ana", "estado de mi pedido")

        titulo("6. Ana pide hablar con una persona: el bot se pausa y avisa al dueño")
        antes = len(wa.enviados)
        cliente(ANA, "Ana", "quiero hablar con una persona")
        avisos_al_dueno(antes)
        cliente(ANA, "Ana", "hola? sigue alguien?")
        print("    (el bot no responde: la charla la sigue una persona)")

        titulo("Resumen")
        for estado, cantidad in s.almacen.contar_por_estado().items():
            if cantidad:
                print(f"    Pedidos {estado}: {cantidad}")
        print(f"    Avisos por WhatsApp (aparte de las respuestas del chat): {len(wa.enviados)}")
        print("    Panel: uvicorn ventas.app:crear_app_por_defecto --factory  ->  http://127.0.0.1:8000/admin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
