"""Datos del negocio (negocio.json) y manejo de dinero: centavos enteros, precios en formato argentino."""

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

MAXIMO_CENTAVOS = 10**12  # 10 mil millones: más que eso es un error de tipeo


class ErrorNegocio(ValueError):
    pass


def a_centavos(valor) -> int:
    """'$ 12.500,50' -> 1250050. Acepta formato argentino (12.500,50) y con punto decimal (12500.50).

    Reglas para el separador: si hay punto y coma, el último es el decimal. Si solo hay uno de los dos y le siguen
    exactamente 3 dígitos, es de miles ('12.500' = doce mil quinientos); si le siguen 1 o 2, es decimal ('12,5').
    """
    if isinstance(valor, bool):
        raise ErrorNegocio("Precio inválido")
    if isinstance(valor, int):
        numero = Decimal(valor)
    else:
        texto = re.sub(r"(?i)\s|ars|\$|u\$s|usd", "", str(valor or ""))
        if not texto or not re.fullmatch(r"[0-9.,]+", texto):
            raise ErrorNegocio(f"Precio inválido: {valor!r}")
        if "." in texto and "," in texto:
            decimal = "." if texto.rfind(".") > texto.rfind(",") else ","
            miles = "," if decimal == "." else "."
            texto = texto.replace(miles, "").replace(decimal, ".")
        elif "," in texto or "." in texto:
            sep = "," if "," in texto else "."
            ultimo = texto.rsplit(sep, 1)[1]
            if texto.count(sep) > 1 or len(ultimo) == 3:
                if not all(len(p) == 3 for p in texto.split(sep)[1:]):
                    raise ErrorNegocio(f"Precio inválido: {valor!r}")
                texto = texto.replace(sep, "")
            else:
                texto = texto.replace(sep, ".")
        try:
            numero = Decimal(texto)
        except InvalidOperation:
            raise ErrorNegocio(f"Precio inválido: {valor!r}") from None
    if not numero.is_finite() or numero < 0:
        raise ErrorNegocio(f"Precio inválido: {valor!r}")
    centavos = int((numero * 100).to_integral_value())
    if centavos != numero * 100:
        raise ErrorNegocio(f"Precio con más de 2 decimales: {valor!r}")
    if centavos > MAXIMO_CENTAVOS:
        raise ErrorNegocio(f"Precio demasiado alto: {valor!r}")
    return centavos


def formatear_precio(centavos: int, moneda: str = "ARS") -> str:
    """1250050 -> '$ 12.500,50' (y '$ 12.500' si no tiene centavos)."""
    signo = "-" if centavos < 0 else ""
    pesos, cent = divmod(abs(int(centavos)), 100)
    entero = f"{pesos:,}".replace(",", ".")
    simbolo = "US$" if moneda == "USD" else "$"
    return f"{signo}{simbolo} {entero}" + (f",{cent:02d}" if cent else "")


@dataclass(frozen=True)
class Negocio:
    nombre: str
    moneda: str = "ARS"
    envio_habilitado: bool = True
    envio_costo: int = 0
    envio_gratis_desde: int = 0          # 0 = nunca gratis
    envio_detalle: str = ""
    retiro_habilitado: bool = True
    retiro_direccion: str = ""
    retiro_horario: str = ""
    atencion_humana: str = ""
    bienvenida: str = ""

    def costo_envio(self, subtotal: int) -> int:
        if self.envio_gratis_desde and subtotal >= self.envio_gratis_desde:
            return 0
        return self.envio_costo

    def precio(self, centavos: int) -> str:
        return formatear_precio(centavos, self.moneda)


def cargar(ruta: str | Path) -> Negocio:
    ruta = Path(ruta)
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ErrorNegocio(f"No existe {ruta} (copiá negocio.json del plano y completalo)") from None
    except json.JSONDecodeError as e:
        raise ErrorNegocio(f"{ruta.name} no es JSON válido (línea {e.lineno}): {e.msg}") from None
    if not isinstance(datos, dict) or not str(datos.get("nombre") or "").strip():
        raise ErrorNegocio(f"{ruta.name}: falta 'nombre'")
    envio, retiro = datos.get("envio") or {}, datos.get("retiro") or {}
    moneda = str(datos.get("moneda") or "ARS").upper()
    if moneda not in ("ARS", "USD", "UYU", "CLP", "MXN", "COP", "PEN", "BRL"):
        raise ErrorNegocio(f"{ruta.name}: moneda desconocida {moneda!r}")
    negocio = Negocio(
        nombre=str(datos["nombre"]).strip()[:60],
        moneda=moneda,
        envio_habilitado=bool(envio.get("habilitado", True)),
        envio_costo=a_centavos(envio.get("costo", 0)),
        envio_gratis_desde=a_centavos(envio.get("gratis_desde", 0)),
        envio_detalle=str(envio.get("detalle") or "")[:300],
        retiro_habilitado=bool(retiro.get("habilitado", True)),
        retiro_direccion=str(retiro.get("direccion") or "")[:200],
        retiro_horario=str(retiro.get("horario") or "")[:200],
        atencion_humana=str(datos.get("atencion_humana") or "")[:200],
        bienvenida=str(datos.get("bienvenida") or "")[:500],
    )
    if not (negocio.envio_habilitado or negocio.retiro_habilitado):
        raise ErrorNegocio(f"{ruta.name}: habilitá al menos envío o retiro")
    return negocio
