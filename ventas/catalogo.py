"""Catálogo desde un CSV local o desde Google Sheets (exportado como CSV), y búsqueda tolerante a errores de tipeo.

Formato: una fila por variante (talle/color). Las filas con el mismo "producto" se agrupan.

    sku,producto,categoria,talle,color,precio,stock,foto,descripcion,activo
    REM-AZ-M,Remera escolar,Remeras,M,Azul,"12.500",10,https://.../remera.jpg,Algodón peinado,si

Se lee por NOMBRE de encabezado (sin importar mayúsculas, acentos ni el orden de las columnas) y se aceptan
sinónimos comunes (código, nombre, talla, imagen, cantidad...). Cada fila se valida; los errores vuelven con número de
fila para mostrarlos en el panel.
"""

import csv
import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from .negocio import ErrorNegocio, a_centavos, sugerir_precio

log = logging.getLogger("ventas.catalogo")

MAX_BYTES = 3_000_000
MAX_FILAS = 5000
OBLIGATORIAS = ("sku", "producto", "precio")
SINONIMOS = {
    "codigo": "sku", "cod": "sku", "id": "sku", "content_id": "sku", "articulo": "sku",
    "nombre": "producto", "titulo": "producto", "item": "producto",
    "rubro": "categoria", "seccion": "categoria",
    "talla": "talle", "size": "talle", "medida": "talle", "numero": "talle",
    "colour": "color",
    "variante": "variante", "modelo": "variante", "otro": "variante",
    "precio_venta": "precio", "precio_unitario": "precio", "price": "precio", "valor": "precio",
    "cantidad": "stock", "existencia": "stock", "disponible": "stock",
    "imagen": "foto", "foto_url": "foto", "url_foto": "foto", "image_link": "foto", "imagen_url": "foto",
    "descripcion": "descripcion", "detalle": "descripcion", "description": "descripcion",
    "activo": "activo", "visible": "activo", "publicado": "activo",
}
CONOCIDAS = {"sku", "producto", "categoria", "talle", "color", "variante", "precio", "stock", "foto", "descripcion",
             "activo"}


class ErrorCatalogo(Exception):
    pass


def normalizar(texto: str) -> str:
    """'  Remera  AZUL Ñandú! ' -> 'remera azul nandu' (sin acentos, minúsculas, sin signos)."""
    sin_acentos = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", sin_acentos.lower()).split())


def _encabezado(nombre: str) -> str:
    clave = normalizar(nombre).replace(" ", "_")
    return SINONIMOS.get(clave, clave)


def id_producto(nombre: str) -> str:
    return normalizar(nombre).replace(" ", "-")[:60]


@dataclass(frozen=True)
class FilaCatalogo:
    sku: str
    producto_id: str
    producto: str
    categoria: str
    talle: str
    color: str
    variante: str
    precio_centavos: int
    stock: int
    foto: str
    descripcion: str
    activo: bool
    orden: int


@dataclass
class Lectura:
    filas: list[FilaCatalogo] = field(default_factory=list)
    errores: list[str] = field(default_factory=list)


def decodificar(datos: bytes) -> str:
    """UTF-8 (con o sin BOM, lo que exporta Google) y si falla cp1252 (CSV guardado con Excel en Windows)."""
    try:
        return datos.decode("utf-8-sig")
    except UnicodeDecodeError:
        return datos.decode("cp1252", errors="replace")


def _si_no(valor: str, defecto: bool = True) -> bool:
    v = normalizar(valor)
    if not v:
        return defecto
    return v not in ("no", "0", "false", "falso", "n", "inactivo", "oculto")


def leer_csv(texto: str) -> Lectura:
    """Convierte el texto de un CSV en filas validadas. No lanza por filas malas: las junta en `errores`."""
    lectura = Lectura()
    texto = texto.lstrip("﻿")
    primera = texto.split("\n", 1)[0]
    separador = ";" if primera.count(";") > primera.count(",") else ","
    lector = csv.reader(io.StringIO(texto), delimiter=separador)
    try:
        encabezados = [_encabezado(h) for h in next(lector)]
    except StopIteration:
        raise ErrorCatalogo("El catálogo está vacío") from None
    faltan = [c for c in OBLIGATORIAS if c not in encabezados]
    if faltan:
        raise ErrorCatalogo(f"Faltan columnas obligatorias: {', '.join(faltan)} (encontré: {', '.join(encabezados)})")
    if len(set(encabezados) & CONOCIDAS) != len([h for h in encabezados if h in CONOCIDAS]):
        raise ErrorCatalogo("Hay columnas repetidas en el encabezado")
    vistos: set[str] = set()
    precios_texto: dict[str, str] = {}
    for numero, valores in enumerate(lector, start=2):
        if numero - 1 > MAX_FILAS:
            lectura.errores.append(f"Más de {MAX_FILAS} filas: se ignoró el resto")
            break
        if not any(v.strip() for v in valores):
            continue
        fila = {h: (valores[i].strip() if i < len(valores) else "") for i, h in enumerate(encabezados)}
        sku, nombre = fila.get("sku", "")[:64], " ".join(fila.get("producto", "").split())[:80]
        if not sku or not nombre:
            lectura.errores.append(f"Fila {numero}: falta sku o producto")
            continue
        if not id_producto(nombre):
            lectura.errores.append(f"Fila {numero} ({sku}): el producto {nombre!r} tiene que tener letras o números")
            continue
        if not re.fullmatch(r"[A-Za-z0-9._\-/]+", sku):
            sugerido = re.sub(r"[^A-Za-z0-9._\-/]+", "-", normalizar_sku(sku)).strip("-") or f"SKU-{numero}"
            lectura.errores.append(f"Fila {numero}: el sku {sku!r} tiene caracteres no permitidos (usar letras, "
                                   f"números, guiones). Arreglo: poné {sugerido}")
            continue
        clave_sku = sku.upper()
        if clave_sku in vistos:
            otro = next(f"{sku}-{n}" for n in range(2, 10**6) if f"{sku}-{n}".upper() not in vistos)
            lectura.errores.append(f"Fila {numero}: sku {sku} repetido (se usa la primera aparición). Arreglo: si es "
                                   f"otro producto, poné {otro}")
            continue
        try:
            precio = a_centavos(fila.get("precio", ""))
        except ErrorNegocio:
            sugerido = sugerir_precio(fila.get("precio", ""))
            arreglo = f"poné {sugerido}" if sugerido else "poné el precio solo con números, por ejemplo 12.500"
            lectura.errores.append(f"Fila {numero} ({sku}): precio inválido {fila.get('precio')!r}. Arreglo: {arreglo}")
            continue
        if precio <= 0:
            lectura.errores.append(f"Fila {numero} ({sku}): el precio tiene que ser mayor a 0. Arreglo: poné el precio "
                                   "de venta (por ejemplo 12.500) o activo=no para ocultarlo")
            continue
        stock_texto = re.sub(r"[.\s]", "", fila.get("stock", "") or "0")
        if not stock_texto.isdigit():
            lectura.errores.append(f"Fila {numero} ({sku}): stock inválido {fila.get('stock')!r} (número entero). "
                                   f"Arreglo: poné {_sugerir_stock(fila.get('stock', ''))}")
            continue
        foto = fila.get("foto", "")
        if foto and not foto.startswith("https://"):
            arreglo = ("poné " + "https://" + foto[len("http://"):]) if foto.startswith("http://") else \
                "poné un link público que empiece con https://"
            lectura.errores.append(f"Fila {numero} ({sku}): la foto tiene que ser un link https (se ignora la foto). "
                                   f"Arreglo: {arreglo}")
            foto = ""
        vistos.add(clave_sku)
        precios_texto[sku] = fila.get("precio", "")
        lectura.filas.append(FilaCatalogo(
            sku=sku, producto_id=id_producto(nombre), producto=nombre,
            # "|" separa las partes del id de las opciones de WhatsApp: no puede ir en la categoría.
            categoria=" ".join(fila.get("categoria", "").replace("|", "/").split())[:40] or "General",
            talle=fila.get("talle", "")[:20], color=fila.get("color", "")[:20], variante=fila.get("variante", "")[:30],
            precio_centavos=precio, stock=min(int(stock_texto), 1_000_000), foto=foto[:500],
            descripcion=" ".join(fila.get("descripcion", "").split())[:500], activo=_si_no(fila.get("activo", "")),
            orden=numero))
    if not lectura.filas and not lectura.errores:
        raise ErrorCatalogo("El catálogo no tiene productos")
    _avisar_precios_absurdos(lectura, precios_texto)
    return lectura


def normalizar_sku(sku: str) -> str:
    """Saca acentos para sugerir un sku válido ('REMERA AZUL Ñ' -> 'REMERA AZUL N')."""
    return unicodedata.normalize("NFKD", sku).encode("ascii", "ignore").decode()


def _sugerir_stock(valor: str) -> str:
    """'3,0' -> '3'; '-2' -> '0'; 'diez' -> 'un número entero (por ejemplo 0)'."""
    texto = str(valor or "").strip().replace(",", ".")
    try:
        numero = float(texto)
    except ValueError:
        return "un número entero (por ejemplo 0)"
    if numero != numero or numero in (float("inf"), float("-inf")):
        return "un número entero (por ejemplo 0)"
    return str(max(0, int(numero)))


def _avisar_precios_absurdos(lectura: Lectura, precios_texto: dict[str, str]) -> None:
    """Un precio 100 veces menor que la mediana del catálogo casi siempre es '12.5' escrito en vez de '12.500'.
    La fila se mantiene (puede ser a propósito), pero queda el aviso con el valor exacto a poner."""
    if len(lectura.filas) < 3:
        return
    precios = sorted(f.precio_centavos for f in lectura.filas)
    mediana = precios[len(precios) // 2]
    for f in lectura.filas:
        if f.precio_centavos * 100 > mediana:
            continue
        texto = precios_texto.get(f.sku, "")
        m = re.fullmatch(r"\$?\s*(\d{1,3})[.,](\d{1,2})", texto.strip())
        arreglo = (f"si son {m.group(1)} mil, poné {m.group(1)}.{m.group(2).ljust(3, '0')}" if m
                   else "revisá que no falten ceros")
        lectura.errores.append(f"Fila {f.orden} ({f.sku}): precio {texto!r} es 100 veces menor que el resto del "
                               f"catálogo (se cargó igual). Arreglo: {arreglo}")


# ---------------------------------------------------------------------- origen: archivo o Google Sheets
def url_de_google_sheets(url: str) -> str:
    """Convierte el link de una planilla (.../d/<ID>/edit#gid=123) en el link de exportación a CSV."""
    partes = urlparse(url)
    m = re.match(r"^/spreadsheets/d/([A-Za-z0-9_-]+)", partes.path)
    if partes.netloc != "docs.google.com" or not m:
        return url
    if "/export" in partes.path or "/pub" in partes.path:
        return url
    gid = (parse_qs(partes.query).get("gid") or [""])[0] or (re.search(r"gid=(\d+)", partes.fragment or "") or [None, ""])[1]
    return f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv" + (f"&gid={gid}" if gid else "")


def descargar(origen: str, raiz: Path, http: httpx.Client | None = None) -> str:
    """Devuelve el texto del CSV desde una ruta local o una URL https (Google Sheets u otra)."""
    if origen.startswith(("http://", "https://")):
        if not origen.startswith("https://"):
            raise ErrorCatalogo("CATALOGO_ORIGEN: usar una URL https")
        url = url_de_google_sheets(origen)
        cliente = http or httpx.Client(timeout=httpx.Timeout(20, connect=5), follow_redirects=True)
        try:
            with cliente.stream("GET", url) as r:
                if r.status_code != 200:
                    raise ErrorCatalogo(f"No se pudo descargar el catálogo (HTTP {r.status_code}). ¿La planilla está "
                                        "compartida como 'cualquiera con el enlace puede ver'?")
                tipo = r.headers.get("content-type", "")
                if "html" in tipo:
                    raise ErrorCatalogo("La URL devolvió una página web, no un CSV (¿la planilla es privada?)")
                datos = bytearray()
                for parte in r.iter_bytes():
                    datos.extend(parte)
                    if len(datos) > MAX_BYTES:
                        raise ErrorCatalogo("El catálogo pesa demasiado (más de 3 MB)")
        except httpx.HTTPError as e:
            raise ErrorCatalogo(f"No se pudo descargar el catálogo: {e}") from e
        finally:
            if http is None:
                cliente.close()
        return decodificar(bytes(datos))
    ruta = Path(origen)
    ruta = ruta if ruta.is_absolute() else raiz / ruta
    try:
        datos = ruta.read_bytes()
    except FileNotFoundError:
        raise ErrorCatalogo(f"No existe el archivo de catálogo {ruta}") from None
    if len(datos) > MAX_BYTES:
        raise ErrorCatalogo("El catálogo pesa demasiado (más de 3 MB)")
    return decodificar(datos)


# ---------------------------------------------------------------------- búsqueda
PALABRAS_VACIAS = {"de", "la", "el", "los", "las", "un", "una", "para", "con", "y", "en", "del", "al", "busco", "quiero",
                   "tenes", "tienen", "hay", "precio", "me", "por", "favor", "algo", "talle", "color"}


def distancia(a: str, b: str, tope: int = 3) -> int:
    """Distancia de edición (Levenshtein): letras a cambiar, agregar o sacar. Corta en `tope` para ser rápida."""
    if abs(len(a) - len(b)) >= tope:
        return tope
    anterior = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        actual = [i]
        for j, cb in enumerate(b, 1):
            actual.append(min(anterior[j] + 1, actual[j - 1] + 1, anterior[j - 1] + (ca != cb)))
        if min(actual) >= tope:
            return tope
        anterior = actual
    return min(anterior[-1], tope)


def _parecido(palabra: str, candidata: str) -> float:
    """1 = igual; 0.95 = empieza igual ("rem" -> "remera"); 0.9/0.8 = 1 o 2 errores de tipeo; 0 = nada que ver.

    Errores permitidos: 1 en palabras de 4 a 6 letras ("buso" -> "buzo", "remeras" -> "remera"), 2 desde 7
    ("pantalom" -> "pantalon", "matematica" -> "matemtica"). En palabras de 3 o menos solo vale igual o prefijo.
    """
    if palabra == candidata:
        return 1.0
    if len(palabra) >= 3 and candidata.startswith(palabra):
        return 0.95
    if len(palabra) < 4 or len(candidata) < 3:
        return 0.0
    permitidos = 1 if len(palabra) <= 6 else 2
    errores = distancia(palabra, candidata, permitidos + 1)
    return 1.0 - 0.1 * errores if errores <= permitidos else 0.0


def puntaje(consulta: str, textos: list[str]) -> float:
    """Qué tanto coincide la consulta con un producto (0 = nada). Cada palabra busca su mejor parecido."""
    palabras = [p for p in normalizar(consulta).split() if p not in PALABRAS_VACIAS]
    if not palabras:
        return 0.0
    candidatas = set(" ".join(normalizar(t) for t in textos).split())
    if not candidatas:
        return 0.0
    total, encontradas = 0.0, 0
    for p in palabras:
        mejor = max(_parecido(p, c) for c in candidatas)
        if mejor >= 0.78:
            total += mejor
            encontradas += 1
    if encontradas == 0:
        return 0.0
    # Penaliza que falten palabras de la consulta ("remera roja" con una remera azul vale menos).
    return total * encontradas / len(palabras)
