"""Fechas: en la base siempre UTC con un solo formato ('2026-11-30T13:00:00Z'); la zona del negocio solo para mostrar."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FORMATO = "%Y-%m-%dT%H:%M:%SZ"


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def a_texto(momento: datetime) -> str:
    if momento.tzinfo is None:
        raise ValueError("Fecha sin zona horaria: usar datetime con tzinfo")
    return momento.astimezone(timezone.utc).strftime(FORMATO)


def de_texto(texto: str) -> datetime:
    return datetime.strptime(texto, FORMATO).replace(tzinfo=timezone.utc)


def local(texto: str | None, zona: ZoneInfo, formato: str = "%d/%m/%Y %H:%M") -> str:
    """'2026-11-30T13:00:00Z' -> '30/11/2026 10:00' en la zona del negocio."""
    if not texto:
        return ""
    return de_texto(texto).astimezone(zona).strftime(formato)
