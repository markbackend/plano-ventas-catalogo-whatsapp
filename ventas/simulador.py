"""Chatear con el bot por consola, sin WhatsApp (sirve para probar el catálogo de un cliente).

    .venv/Scripts/python.exe -m ventas.simulador

Escribí como cliente. Cuando el bot muestra botones o una lista, respondé con el número de la opción.
Comandos: /pagar (aprueba el último pedido), /rechazar, /enviar (el dueño lo marca enviado),
/cliente 549... (cambia de cliente), /salir. Usa su propia base (datos/simulador.db), no toca la de producción.
"""

import sys
import uuid

from .config import RAIZ, Config
from .pagos import PagosSimulados
from .servicios import armar
from .whatsapp import Botones, ClienteFalso, Entrante, Lista, resumen


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    config = Config.desde_entorno()
    config.base_datos = RAIZ / "datos" / "simulador.db"
    s = armar(config, cliente=ClienteFalso())
    s.pagos = s.tienda.pagos = PagosSimulados(s.almacen, config.url_publica)
    telefono, opciones = "5491100000001", []
    print(__doc__)

    def mostrar(salidas) -> list[tuple[str, str]]:
        nuevas = []
        for salida in salidas:
            print("\nBot: " + resumen(salida).replace("\n", "\n     "))
            if isinstance(salida, Botones):
                nuevas = list(salida.botones)
            elif isinstance(salida, Lista):
                nuevas = [(f.id, f.titulo) for f in salida.filas]
        for i, (_, titulo) in enumerate(nuevas, 1):
            print(f"  {i}. {titulo}")
        return nuevas

    while True:
        try:
            linea = input(f"\n[{telefono}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not linea:
            continue
        if linea == "/salir":
            return 0
        if linea in ("/pagar", "/rechazar", "/enviar"):
            pedidos = s.almacen.pedidos_de(telefono, 1)
            if not pedidos:
                print("No hay pedidos de este cliente.")
                continue
            antes = len(s.cliente.enviados)
            if linea == "/enviar":
                try:
                    s.tienda.cambiar_estado(pedidos[0]["id"], "enviado", s.reloj(), "Correo 123")
                except Exception as e:  # noqa: BLE001 - mostrar el motivo y seguir
                    print(e)
            else:
                pago = s.pagos.pagar(pedidos[0], linea == "/pagar", s.reloj())
                print("Resultado:", s.tienda.procesar_pago(pago, s.reloj()))
            for _, salida in s.cliente.enviados[antes:]:
                print(f"\n[WhatsApp a +{salida.para}] " + resumen(salida))
            continue
        if linea.startswith("/cliente "):
            telefono, opciones = linea.split(" ", 1)[1].strip().lstrip("+"), []
            continue
        if linea.isdigit() and 1 <= int(linea) <= len(opciones):
            opcion_id, titulo = opciones[int(linea) - 1]
            m = Entrante(f"sim-{uuid.uuid4().hex}", telefono, titulo, opcion_id=opcion_id, tipo="interactive",
                         nombre="Cliente de prueba")
        else:
            m = Entrante(f"sim-{uuid.uuid4().hex}", telefono, linea, nombre="Cliente de prueba")
        opciones = mostrar(s.chat.procesar(m, s.reloj()))


if __name__ == "__main__":
    sys.exit(main())
