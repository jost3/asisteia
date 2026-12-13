"""
Lambda: GET /asistencias

Devuelve registros de asistencia individuales con nombre y curso de cada alumno,
listos para mostrar en una tabla en el frontend.

Query string (todos opcionales):
  ?desde=2025-07-01   fecha inicio del rango (ISO)
  ?hasta=2025-07-14   fecha fin del rango (ISO)
  ?grado=3            filtra por grado (dígitos iniciales del campo "curso")
  ?seccion=A          filtra por sección (última letra mayúscula del campo "curso")

Si desde/hasta se omiten, se usan las últimas 10 fechas con registros.

Response 200:
  {
    "registros": [
      {
        "fecha":    "2025-07-14",
        "alumno_id": "A001",
        "nombre":   "Sofía Reyes",
        "curso":    "3°A",
        "estado":   "Presente"   |   "Tardanza"   |   "Falta"
      }
    ],
    "periodo": { "desde": "2025-07-05", "hasta": "2025-07-14", "dias": 10 }
  }

Los registros se ordenan por fecha descendente y dentro de cada fecha por curso y nombre.
"""

import json
import os
import re
from collections import defaultdict
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

dynamodb          = boto3.resource("dynamodb")
tabla_alumnos     = dynamodb.Table(os.environ["ALUMNOS_TABLE"])
tabla_asistencias = dynamodb.Table(os.environ["ASISTENCIAS_TABLE"])


class _DecimalEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super().default(obj)


def _resp(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "body": json.dumps(body, cls=_DecimalEncoder, ensure_ascii=False),
        "headers": {"Content-Type": "application/json; charset=utf-8"},
    }


# ------------------------------------------------------------------
# Handler
# ------------------------------------------------------------------
def lambda_handler(event, context):
    params  = event.get("queryStringParameters") or {}
    desde   = params.get("desde",   "").strip()
    hasta   = params.get("hasta",   "").strip()
    grado   = params.get("grado",   "").strip()
    seccion = params.get("seccion", "").strip().upper()

    try:
        # 1. Cargar alumnos y filtrar por grado/sección
        todos_alumnos = _obtener_alumnos()
        alumnos       = _filtrar_alumnos(todos_alumnos, grado, seccion)

        if not alumnos:
            return _resp(200, {"registros": [], "periodo": None})

        ids_alumnos  = [a["alumno_id"] for a in alumnos]
        mapa_alumnos = {a["alumno_id"]: a for a in alumnos}

        # 2. Determinar el intervalo de fechas
        if desde and hasta:
            fechas = _fechas_en_rango(ids_alumnos, desde, hasta)
        else:
            fechas = _ultimas_fechas(ids_alumnos, n=10)
            if fechas:
                desde = fechas[0]
                hasta = fechas[-1]

        if not fechas:
            return _resp(200, {"registros": [], "periodo": None})

        # 3. Leer registros del intervalo
        registros_raw = _obtener_registros(ids_alumnos, fechas[0], fechas[-1])

        # 4. Construir filas para la tabla
        filas = []
        for aid in ids_alumnos:
            alumno = mapa_alumnos[aid]
            for fecha in fechas:
                item = registros_raw.get(aid, {}).get(fecha)
                if item is None:
                    continue   # sin registro para este alumno en esta fecha
                if item.get("presente", False):
                    estado = "Tardanza" if item.get("tarde", False) else "Presente"
                else:
                    estado = "Falta"
                filas.append({
                    "fecha":     fecha,
                    "alumno_id": aid,
                    "nombre":    alumno.get("nombre", aid),
                    "curso":     alumno.get("curso", ""),
                    "estado":    estado,
                })

        # Ordenar: fecha descendente, luego curso y nombre ascendente
        filas.sort(key=lambda r: (-ord(r["fecha"][0]) * 0 - 0,
                                   r["fecha"], r["curso"], r["nombre"]))
        filas.sort(key=lambda r: (r["fecha"], r["curso"], r["nombre"]))
        filas.sort(key=lambda r: r["fecha"], reverse=True)

        return _resp(200, {
            "registros": filas,
            "periodo":   {"desde": fechas[0], "hasta": fechas[-1], "dias": len(fechas)},
        })

    except Exception as e:
        print(f"Error en GET /asistencias: {e}")
        return _resp(500, {"error": "error_interno", "detalle": str(e)})


# ------------------------------------------------------------------
# Alumnos
# ------------------------------------------------------------------
def _obtener_alumnos() -> list[dict]:
    items = []
    resp  = tabla_alumnos.scan()
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = tabla_alumnos.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        items.extend(resp.get("Items", []))
    return items


def _parsear_curso(curso: str) -> tuple[str, str]:
    m       = re.match(r"^(\d+)", curso)
    g       = m.group(1) if m else ""
    letras  = re.findall(r"[A-Z]", curso)
    s       = letras[-1] if letras else ""
    return g, s


def _filtrar_alumnos(alumnos: list[dict], grado: str, seccion: str) -> list[dict]:
    if not grado and not seccion:
        return alumnos
    resultado = []
    for a in alumnos:
        g, s = _parsear_curso(a.get("curso", ""))
        if grado   and g != grado:   continue
        if seccion and s != seccion: continue
        resultado.append(a)
    return resultado


# ------------------------------------------------------------------
# Determinación del intervalo
# ------------------------------------------------------------------
def _ultimas_fechas(ids_alumnos: list[str], n: int) -> list[str]:
    fechas: set[str] = set()
    for aid in ids_alumnos:
        resp = tabla_asistencias.query(
            KeyConditionExpression=Key("alumno_id").eq(aid),
            ProjectionExpression="#f",
            ExpressionAttributeNames={"#f": "fecha"},
            ScanIndexForward=False,
            Limit=n,
        )
        for item in resp.get("Items", []):
            fechas.add(item["fecha"])
    ordenadas = sorted(fechas)
    return ordenadas[-n:] if len(ordenadas) > n else ordenadas


def _fechas_en_rango(ids_alumnos: list[str], desde: str, hasta: str) -> list[str]:
    fechas: set[str] = set()
    for aid in ids_alumnos:
        resp = tabla_asistencias.query(
            KeyConditionExpression=(
                Key("alumno_id").eq(aid) &
                Key("fecha").between(desde, hasta)
            ),
            ProjectionExpression="#f",
            ExpressionAttributeNames={"#f": "fecha"},
        )
        for item in resp.get("Items", []):
            fechas.add(item["fecha"])
        while "LastEvaluatedKey" in resp:
            resp = tabla_asistencias.query(
                KeyConditionExpression=(
                    Key("alumno_id").eq(aid) &
                    Key("fecha").between(desde, hasta)
                ),
                ProjectionExpression="#f",
                ExpressionAttributeNames={"#f": "fecha"},
                ExclusiveStartKey=resp["LastEvaluatedKey"],
            )
            for item in resp.get("Items", []):
                fechas.add(item["fecha"])
    return sorted(fechas)


# ------------------------------------------------------------------
# Registros del intervalo
# ------------------------------------------------------------------
def _obtener_registros(
    ids_alumnos: list[str], fecha_desde: str, fecha_hasta: str
) -> dict[str, dict[str, dict]]:
    resultado: dict[str, dict[str, dict]] = defaultdict(dict)
    for aid in ids_alumnos:
        resp = tabla_asistencias.query(
            KeyConditionExpression=(
                Key("alumno_id").eq(aid) &
                Key("fecha").between(fecha_desde, fecha_hasta)
            )
        )
        for item in resp.get("Items", []):
            resultado[aid][item["fecha"]] = item
        while "LastEvaluatedKey" in resp:
            resp = tabla_asistencias.query(
                KeyConditionExpression=(
                    Key("alumno_id").eq(aid) &
                    Key("fecha").between(fecha_desde, fecha_hasta)
                ),
                ExclusiveStartKey=resp["LastEvaluatedKey"],
            )
            for item in resp.get("Items", []):
                resultado[aid][item["fecha"]] = item
    return resultado
