"""
Lambda: GET /alertas

Devuelve las alertas generadas y un resumen de ausentismo por curso.

Query string opcional:
  ?curso=3°A          filtra alertas por curso
  ?desde=2025-07-01   filtra alertas desde esa fecha inclusive

Response 200:
  {
    "alertas": [
      {
        "alumno_id":          "B004",
        "nombre":             "Gabriela Lara",
        "curso":              "4°B",
        "fecha_alerta":       "2025-07-14",
        "ausencias_seguidas": 3,
        "mensaje":            "Estimado apoderado...",
        "origen":             "bedrock"
      }
    ],
    "resumen_por_curso": [
      {
        "curso":               "3°A",
        "total_alumnos":       5,
        "con_alerta_activa":   2,
        "ausentes_hoy":        2,
        "tasa_asistencia_pct": 60.0
      }
    ]
  }

"ausentes_hoy" y "tasa_asistencia_pct" se calculan para la fecha
más reciente que exista en la tabla Asistencias, que es la última
jornada cerrada.
"""

import json
import os
from collections import defaultdict
from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Attr

dynamodb          = boto3.resource("dynamodb")
tabla_alertas     = dynamodb.Table(os.environ["ALERTAS_TABLE"])
tabla_alumnos     = dynamodb.Table(os.environ["ALUMNOS_TABLE"])
tabla_asistencias = dynamodb.Table(os.environ["ASISTENCIAS_TABLE"])

ZONA_LIMA = ZoneInfo("America/Lima")


class _DecimalEncoder(json.JSONEncoder):
    """
    DynamoDB devuelve todos los números como decimal.Decimal.
    json.dumps falla con ese tipo por defecto; este encoder lo convierte
    a int si no tiene parte decimal, o a float si la tiene.
    """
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


def lambda_handler(event, context):
    params       = event.get("queryStringParameters") or {}
    filtro_curso = params.get("curso", "").strip() or None
    filtro_desde = params.get("desde", "").strip() or None

    try:
        alertas = _obtener_alertas(filtro_curso, filtro_desde)
        alumnos = _obtener_alumnos()
        resumen = _calcular_resumen(alumnos, alertas, filtro_curso)

        return _resp(200, {
            "alertas":           alertas,
            "resumen_por_curso": resumen,
        })

    except Exception as e:
        print(f"Error en GET /alertas: {e}")
        return _resp(500, {"error": "error_interno", "detalle": str(e)})


# ------------------------------------------------------------------
# Alertas
# ------------------------------------------------------------------

def _obtener_alertas(curso: str | None, desde: str | None) -> list[dict]:
    """
    Scan de la tabla Alertas con filtros opcionales.
    Las alertas son pocas (una por alumno por día), por lo que
    Scan es suficiente para esta demo.
    """
    filtros = []
    if curso:
        filtros.append(Attr("curso").eq(curso))
    if desde:
        filtros.append(Attr("fecha_alerta").gte(desde))

    kwargs = {}
    if filtros:
        expr = filtros[0]
        for f in filtros[1:]:
            expr = expr & f
        kwargs["FilterExpression"] = expr

    items = []
    resp  = tabla_alertas.scan(**kwargs)
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = tabla_alertas.scan(
            ExclusiveStartKey=resp["LastEvaluatedKey"], **kwargs
        )
        items.extend(resp.get("Items", []))

    # Ordenar: más reciente primero, luego por curso y nombre
    items.sort(
        key=lambda a: (a.get("fecha_alerta", ""), a.get("curso", ""), a.get("nombre", "")),
        reverse=True,
    )
    return items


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


# ------------------------------------------------------------------
# Resumen por curso
# ------------------------------------------------------------------

def _calcular_resumen(
    alumnos: list[dict],
    alertas: list[dict],
    filtro_curso: str | None,
) -> list[dict]:
    """
    Para cada curso calcula:
      - total_alumnos
      - con_alerta_activa  (alumnos con alerta en la fecha de alerta más reciente)
      - ausentes_hoy       (ausentes en la última jornada cerrada)
      - tasa_asistencia_pct
    """
    # Agrupar alumnos por curso
    cursos: dict[str, list[dict]] = defaultdict(list)
    for a in alumnos:
        c = a.get("curso", "")
        if filtro_curso and c != filtro_curso:
            continue
        cursos[c].append(a)

    if not cursos:
        return []

    # Fecha más reciente con registros en Asistencias
    ultima_fecha = _ultima_fecha_cerrada()

    # alerta_activa: alumnos con alerta en la fecha de alerta más reciente
    ultima_fecha_alerta = max((a.get("fecha_alerta", "") for a in alertas), default="")
    alumnos_con_alerta  = {
        a["alumno_id"]
        for a in alertas
        if a.get("fecha_alerta") == ultima_fecha_alerta
    }

    resumen = []
    for curso, miembros in sorted(cursos.items()):
        ids           = {m["alumno_id"] for m in miembros}
        total         = len(ids)
        con_alerta    = len(ids & alumnos_con_alerta)
        ausentes_hoy  = _contar_ausentes_en_fecha(ids, ultima_fecha) if ultima_fecha else 0
        presentes_hoy = total - ausentes_hoy
        tasa          = round(presentes_hoy / total * 100, 1) if total else 0.0

        resumen.append({
            "curso":               curso,
            "total_alumnos":       total,
            "con_alerta_activa":   con_alerta,
            "ausentes_hoy":        ausentes_hoy,
            "tasa_asistencia_pct": tasa,
        })

    return resumen


def _ultima_fecha_cerrada() -> str | None:
    """
    Obtiene la fecha más reciente en la tabla Asistencias.
    Proyecta solo el atributo 'fecha' para minimizar datos transferidos.
    """
    resp  = tabla_asistencias.scan(ProjectionExpression="fecha")
    items = resp.get("Items", [])
    while "LastEvaluatedKey" in resp:
        resp  = tabla_asistencias.scan(
            ExclusiveStartKey=resp["LastEvaluatedKey"],
            ProjectionExpression="fecha",
        )
        items.extend(resp.get("Items", []))

    if not items:
        return None
    return max(i["fecha"] for i in items)


def _contar_ausentes_en_fecha(alumno_ids: set[str], fecha: str) -> int:
    """
    Cuenta cuántos alumnos del conjunto estuvieron ausentes en 'fecha'.
    Hace un get_item por alumno (lectura puntual, la más barata en DynamoDB).
    """
    ausentes = 0
    for aid in alumno_ids:
        resp = tabla_asistencias.get_item(
            Key={"alumno_id": aid, "fecha": fecha}
        )
        item = resp.get("Item")
        if item and not item.get("presente", True):
            ausentes += 1
    return ausentes
