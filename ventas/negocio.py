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


def sugerir_precio(valor) -> str:
    """Para un precio mal escrito devuelve cómo escribirlo ('$4500 pesos' -> '4.500'); '' si no se puede adivinar."""
    texto = re.sub(r"[^0-9.,]", "", str(valor or ""))
    try:
        centavos = a_centavos(texto) if texto else None
    except ErrorNegocio:
        return ""
    if centavos is None:
        return ""
    return formatear_precio(centavos).replace("$ ", "").replace("US$ ", "")


MONEDAS = ("ARS", "USD", "UYU", "CLP", "MXN", "COP", "PEN", "BRL")
_MONEDA_PARECIDA = {"$": "ARS", "PESOS": "ARS", "PESO": "ARS", "AR$": "ARS", "ARG": "ARS", "U$S": "USD",
                    "US$": "USD", "DOLARES": "USD", "DÓLARES": "USD", "DOLAR": "USD", "U$D": "USD", "UY$": "UYU",
                    "REAL": "BRL", "REALES": "BRL", "R$": "BRL"}
_SI_NO = {"si": True, "sí": True, "true": True, "1": True, "yes": True, "no": False, "false": False, "0": False}


def _si_no(valor, campo: str, archivo: str) -> bool:
    """true/false de JSON. Un texto como "no" es un error (en Python "no" valdría verdadero)."""
    if isinstance(valor, bool):
        return valor
    sugerido = _SI_NO.get(str(valor).strip().lower())
    arreglo = f'poné "habilitado": {"true" if sugerido else "false"} (sin comillas)' if sugerido is not None else \
        'poné "habilitado": true o "habilitado": false (sin comillas)'
    raise ErrorNegocio(f"{archivo}: {campo}.habilitado vale {valor!r}. Arreglo: {arreglo}")


# Monedas donde nadie cobra centavos en un envío: 4.5 escrito sin comillas casi seguro es 4.500.
SIN_CENTAVOS = ("ARS", "CLP", "COP", "UYU")


def _precio_json(valor, campo: str, archivo: str, moneda: str = "ARS") -> int:
    """Un precio de negocio.json. 4.500 escrito como número (sin comillas) es 4,5 para JSON: se frena con el valor."""
    if (moneda in SIN_CENTAVOS and isinstance(valor, float) and not valor.is_integer() and valor < 1000 and abs(round(valor * 1000) - valor * 1000) < 1e-6):
        miles = formatear_precio(int(round(valor * 1000)) * 100).replace("$ ", "")
        raise ErrorNegocio(f"{archivo}: {campo} vale {valor} (escrito sin comillas, se lee como {valor} y no como "
                           f"{miles}). Arreglo: poné \"{campo.split('.')[-1]}\": \"{miles}\" (entre comillas)")
    try:
        return a_centavos(valor)
    except ErrorNegocio:
        sugerido = sugerir_precio(valor) or "4.500"
        raise ErrorNegocio(f"{archivo}: {campo} inválido ({valor!r}). Arreglo: poné \"{campo.split('.')[-1]}\": "
                           f"\"{sugerido}\"") from None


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
        raise ErrorNegocio(f"{ruta.name}: falta 'nombre'. Arreglo: poné \"nombre\": \"<nombre del negocio>\"")
    envio, retiro = datos.get("envio") or {}, datos.get("retiro") or {}
    for campo, valor in (("envio", envio), ("retiro", retiro)):
        if not isinstance(valor, dict):
            raise ErrorNegocio(f"{ruta.name}: {campo!r} tiene que ser un bloque con llaves. Arreglo: poné "
                               f"\"{campo}\": {{\"habilitado\": {'true' if valor else 'false'}}}")
    moneda = str(datos.get("moneda") or "ARS").upper()
    if moneda not in MONEDAS:
        sugerida = _MONEDA_PARECIDA.get(moneda.strip(), "ARS")
        raise ErrorNegocio(f"{ruta.name}: moneda desconocida {moneda!r}. Arreglo: poné \"moneda\": \"{sugerida}\" "
                           f"(valen {', '.join(MONEDAS)})")
    envio_costo = _precio_json(envio.get("costo", 0), "envio.costo", ruta.name, moneda)
    gratis_desde = _precio_json(envio.get("gratis_desde", 0), "envio.gratis_desde", ruta.name, moneda)
    envio_habilitado = _si_no(envio.get("habilitado", True), "envio", ruta.name)
    retiro_habilitado = _si_no(retiro.get("habilitado", True), "retiro", ruta.name)
    if envio_habilitado and gratis_desde and gratis_desde <= envio_costo:
        # "Envío $80.000, gratis desde $4.500": casi seguro están al revés.
        raise ErrorNegocio(f"{ruta.name}: el envío es gratis desde {formatear_precio(gratis_desde, moneda)} pero "
                           f"cuesta {formatear_precio(envio_costo, moneda)} (parecen al revés). Arreglo: poné "
                           f"\"costo\": \"{sugerir_precio(gratis_desde / 100)}\", \"gratis_desde\": "
                           f"\"{sugerir_precio(envio_costo / 100)}\"")
    if retiro_habilitado and not str(retiro.get("direccion") or "").strip():
        raise ErrorNegocio(f"{ruta.name}: el retiro está habilitado pero falta la dirección. Arreglo: poné "
                           "\"direccion\": \"<calle y número, ciudad>\" dentro de \"retiro\", o \"habilitado\": false")
    negocio = Negocio(
        nombre=str(datos["nombre"]).strip()[:60],
        moneda=moneda,
        envio_habilitado=envio_habilitado,
        envio_costo=envio_costo,
        envio_gratis_desde=gratis_desde,
        envio_detalle=str(envio.get("detalle") or "")[:300],
        retiro_habilitado=retiro_habilitado,
        retiro_direccion=str(retiro.get("direccion") or "")[:200],
        retiro_horario=str(retiro.get("horario") or "")[:200],
        atencion_humana=str(datos.get("atencion_humana") or "")[:200],
        bienvenida=str(datos.get("bienvenida") or "")[:500],
    )
    if not (negocio.envio_habilitado or negocio.retiro_habilitado):
        raise ErrorNegocio(f"{ruta.name}: habilitá al menos envío o retiro. Arreglo: poné \"habilitado\": true "
                           "dentro de \"envio\" o de \"retiro\"")
    return negocio
