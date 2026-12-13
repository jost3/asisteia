"""
Lambda: POST /analisis

Genera un análisis de asistencia con IA para todo el colegio, un grado o una sección,
sobre un intervalo de fechas definido por el usuario.

Request body (JSON):
  {}
  { "grado": "3" }
  { "grado": "3", "seccion": "A" }
  { "grado": "3", "seccion": "A", "desde": "2025-07-01", "hasta": "2025-07-14" }

Si "desde" y "hasta" se omiten, el backend detecta automáticamente las últimas
10 fechas con registros para los alumnos del filtro.

Validaciones (400 con mensaje claro):
  - desde > hasta
  - hasta > hoy en Lima
  - el intervalo contiene menos de 3 fechas con registros reales

Caché:
  La clave incluye filtro + intervalo exacto (desde-hasta), de modo que dos
  peticiones con el mismo filtro pero distinto intervalo producen análisis distintos.
  Si las cifras del intervalo no cambiaron (misma huella SHA-256), se reutiliza
  el texto de Bedrock guardado.

Response 200:
  {
    "filtro":          { "grado": "3", "seccion": "A" },
    "periodo":         { "desde": "2025-07-01", "hasta": "2025-07-14", "dias": 10 },
    "cifras_globales": {
      "total_alumnos": 5,
      "asistencia_periodo_pct": 74.0,
      "total_faltas": 13,
      "total_tardanzas": 1,
      "dia_mas_faltas": "2025-07-10",
      "faltas_ese_dia": 3
    },
    "detalle_alumnos": [ ... ],
    "analisis_ia":     "Texto generado por Bedrock…",
    "reutilizado":     false,
    "generado_en":     "2025-07-14T10:30:00"
  }
"""

import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key

ZONA_LIMA        = ZoneInfo("America/Lima")
BEDROCK_MODEL_ID = os.environ["BEDROCK_MODEL_ID"]
AUSENCIAS_UMBRAL = int(os.environ.get("AUSENCIAS_UMBRAL", "3"))
MIN_DIAS         = 3   # mínimo de fechas con registros para aceptar el análisis

dynamodb          = boto3.resource("dynamodb")
bedrock_client    = boto3.client("bedrock-runtime")
tabla_alumnos     = dynamodb.Table(os.environ["ALUMNOS_TABLE"])
tabla_asistencias = dynamodb.Table(os.environ["ASISTENCIAS_TABLE"])
tabla_analisis    = dynamodb.Table(os.environ["ANALISIS_TABLE"])


# ------------------------------------------------------------------
# Encoder Decimal
# ------------------------------------------------------------------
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
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"error": "body_invalido"})

    grado   = str(body.get("grado",   "")).strip()
    seccion = str(body.get("seccion", "")).strip().upper()
    desde   = str(body.get("desde",   "")).strip()
    hasta   = str(body.get("hasta",   "")).strip()

    filtro = {}
    if grado:   filtro["grado"]   = grado
    if seccion: filtro["seccion"] = seccion

    hoy_str = datetime.now(ZONA_LIMA).date().isoformat()

    # --- Validar fechas recibidas ---
    if desde or hasta:
        # Si llega una, debe llegar la otra
        if not desde or not hasta:
            return _resp(400, {
                "error": "fechas_incompletas",
                "mensaje": "Debes indicar tanto 'desde' como 'hasta', o ninguna de las dos.",
            })
        # Formato ISO básico
        try:
            date.fromisoformat(desde)
            date.fromisoformat(hasta)
        except ValueError:
            return _resp(400, {
                "error": "fecha_formato_invalido",
                "mensaje": "Las fechas deben tener el formato YYYY-MM-DD.",
            })
        if desde > hasta:
            return _resp(400, {
                "error": "rango_invalido",
                "mensaje": f"'desde' ({desde}) no puede ser posterior a 'hasta' ({hasta}).",
            })
        if hasta > hoy_str:
            return _resp(400, {
                "error": "fecha_futura",
                "mensaje": f"'hasta' ({hasta}) no puede ser una fecha futura. Hoy es {hoy_str}.",
            })

    try:
        # 1. Alumnos filtrados
        alumnos = _obtener_alumnos(grado, seccion)
        if not alumnos:
            return _resp(404, {
                "error": "sin_alumnos",
                "mensaje": "No hay alumnos para el filtro indicado.",
            })

        ids_alumnos  = [a["alumno_id"] for a in alumnos]
        mapa_alumnos = {a["alumno_id"]: a for a in alumnos}

        # 2. Determinar fechas del intervalo
        if desde and hasta:
            # El usuario eligió el intervalo → tomar solo las fechas con registros reales
            fechas = _fechas_con_registros_en_rango(ids_alumnos, desde, hasta)
        else:
            # Sin intervalo → últimas 10 fechas con datos
            fechas = _obtener_ultimas_fechas(ids_alumnos, n=10)
            if fechas:
                desde = fechas[0]
                hasta = fechas[-1]

        if not fechas:
            return _resp(200, {
                "filtro": filtro,
                "periodo": {"desde": desde or None, "hasta": hasta or None, "dias": 0},
                "cifras_globales": None,
                "detalle_alumnos": [],
                "analisis_ia": "No hay registros de asistencia para el intervalo indicado.",
                "reutilizado": False,
                "generado_en": datetime.now(ZONA_LIMA).isoformat(timespec="seconds"),
            })

        # 3. Validar mínimo de días con registros
        if len(fechas) < MIN_DIAS:
            return _resp(400, {
                "error": "periodo_insuficiente",
                "mensaje": (
                    f"El intervalo solo contiene {len(fechas)} día(s) con registros. "
                    f"Se necesitan al menos {MIN_DIAS} para generar un análisis."
                ),
            })

        # 4. Leer registros del intervalo
        registros = _obtener_registros(ids_alumnos, fechas[0], fechas[-1])

        # 5. Calcular cifras
        detalle, cifras_globales = _calcular_cifras(alumnos, registros, fechas)

        # 6. Clave de caché: incluye filtro + intervalo exacto
        filtro_key = _clave_filtro(filtro, fechas[0], fechas[-1])

        # 7. Huella de cifras
        huella = _huella(cifras_globales, detalle)

        # 8. Buscar en caché
        cached = _obtener_analisis_guardado(filtro_key, huella)
        periodo = {"desde": fechas[0], "hasta": fechas[-1], "dias": len(fechas)}
        if cached:
            return _resp(200, {
                "filtro":          filtro,
                "periodo":         periodo,
                "cifras_globales": cifras_globales,
                "detalle_alumnos": _enriquecer_nombres(detalle, mapa_alumnos),
                "analisis_ia":     cached["analisis_ia"],
                "reutilizado":     True,
                "generado_en":     cached.get("generado_en", ""),
            })

        # 9. Llamar a Bedrock
        analisis_ia = _llamar_bedrock(filtro, fechas, cifras_globales, detalle)

        # 10. Guardar en caché
        generado_en = datetime.now(ZONA_LIMA).isoformat(timespec="seconds")
        _guardar_analisis(filtro_key, huella, analisis_ia, generado_en)

        return _resp(200, {
            "filtro":          filtro,
            "periodo":         periodo,
            "cifras_globales": cifras_globales,
            "detalle_alumnos": _enriquecer_nombres(detalle, mapa_alumnos),
            "analisis_ia":     analisis_ia,
            "reutilizado":     False,
            "generado_en":     generado_en,
        })

    except Exception as e:
        print(f"Error en POST /analisis: {e}")
        return _resp(500, {"error": "error_interno", "detalle": str(e)})


# ------------------------------------------------------------------
# Alumnos filtrados
# ------------------------------------------------------------------
def _obtener_alumnos(grado: str, seccion: str) -> list[dict]:
    items = []
    resp  = tabla_alumnos.scan()
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = tabla_alumnos.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        items.extend(resp.get("Items", []))

    if not grado and not seccion:
        return items

    resultado = []
    for a in items:
        g, s = _parsear_curso(a.get("curso", ""))
        if grado   and g != grado:   continue
        if seccion and s != seccion: continue
        resultado.append(a)
    return resultado


def _parsear_curso(curso: str) -> tuple[str, str]:
    """
    "3°A" → ("3", "A")   |   "10°B" → ("10", "B")
    """
    m       = re.match(r"^(\d+)", curso)
    grado   = m.group(1) if m else ""
    letras  = re.findall(r"[A-Z]", curso)
    seccion = letras[-1] if letras else ""
    return grado, seccion


# ------------------------------------------------------------------
# Determinación del intervalo de fechas
# ------------------------------------------------------------------
def _obtener_ultimas_fechas(ids_alumnos: list[str], n: int) -> list[str]:
    """
    Últimas n fechas distintas con registros para cualquiera de los alumnos.
    Devuelve lista ordenada ASC.
    """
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


def _fechas_con_registros_en_rango(
    ids_alumnos: list[str], desde: str, hasta: str
) -> list[str]:
    """
    Devuelve las fechas distintas que realmente tienen al menos un registro
    dentro del rango [desde, hasta], en orden ASC.
    Solo consulta las fechas que existen en DynamoDB, no genera un calendario.
    """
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
# Registros del periodo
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


# ------------------------------------------------------------------
# Cálculo de cifras
# ------------------------------------------------------------------
def _calcular_cifras(
    alumnos: list[dict],
    registros: dict[str, dict[str, dict]],
    fechas: list[str],          # fechas reales con registros, orden ASC
) -> tuple[list[dict], dict]:

    detalle: list[dict] = []
    faltas_por_fecha: dict[str, int] = defaultdict(int)

    for alumno in alumnos:
        aid = alumno["alumno_id"]
        reg = registros.get(aid, {})

        asistencias = faltas = tardanzas = 0

        for fecha in fechas:
            item = reg.get(fecha)
            if item is None:
                continue   # sin registro para este alumno en esta fecha
            if item.get("presente", False):
                asistencias += 1
                if item.get("tarde", False):
                    tardanzas += 1
            else:
                faltas += 1
                faltas_por_fecha[fecha] += 1

        # Ausencias consecutivas desde "hasta" (última fecha del intervalo) hacia atrás
        cons = 0
        for fecha in reversed(fechas):
            item = reg.get(fecha)
            if item and not item.get("presente", True):
                cons += 1
            else:
                break

        if cons >= AUSENCIAS_UMBRAL:
            estado = "En riesgo"
        elif cons == AUSENCIAS_UMBRAL - 1:
            estado = "En observación"
        else:
            estado = "Regular"

        detalle.append({
            "alumno_id":              aid,
            "asistencias":            asistencias,
            "faltas":                 faltas,
            "tardanzas":              tardanzas,
            "ausencias_consecutivas": cons,
            "estado":                 estado,
        })

    total_alumnos             = len(alumnos)
    total_registros_posibles  = total_alumnos * len(fechas)
    total_faltas              = sum(d["faltas"]      for d in detalle)
    total_tardanzas           = sum(d["tardanzas"]   for d in detalle)
    total_asist               = sum(d["asistencias"] for d in detalle)
    tasa = round(total_asist / total_registros_posibles * 100, 1) if total_registros_posibles else 0.0

    dia_mas_faltas = max(faltas_por_fecha, key=faltas_por_fecha.get) if faltas_por_fecha else None
    faltas_ese_dia = faltas_por_fecha.get(dia_mas_faltas, 0) if dia_mas_faltas else 0

    cifras_globales = {
        "total_alumnos":          total_alumnos,
        "asistencia_periodo_pct": tasa,         # renombrado desde tasa_asistencia_pct
        "total_faltas":           total_faltas,
        "total_tardanzas":        total_tardanzas,
        "dia_mas_faltas":         dia_mas_faltas,
        "faltas_ese_dia":         faltas_ese_dia,
    }
    return detalle, cifras_globales


# ------------------------------------------------------------------
# Huella de cifras
# ------------------------------------------------------------------
def _huella(cifras_globales: dict, detalle: list[dict]) -> str:
    datos = {
        "g": cifras_globales,
        "d": sorted(detalle, key=lambda x: x["alumno_id"]),
    }
    raw = json.dumps(datos, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


# ------------------------------------------------------------------
# Caché en tabla Analisis
# La clave incluye el intervalo para que distintos rangos de fecha
# generen entradas independientes en la tabla.
# ------------------------------------------------------------------
def _clave_filtro(filtro: dict, desde: str, hasta: str) -> str:
    if filtro.get("grado") and filtro.get("seccion"):
        base = f"grado:{filtro['grado']}:seccion:{filtro['seccion']}"
    elif filtro.get("grado"):
        base = f"grado:{filtro['grado']}"
    else:
        base = "todo"
    return f"{base}:{desde}:{hasta}"


def _obtener_analisis_guardado(filtro_key: str, huella: str) -> dict | None:
    resp = tabla_analisis.get_item(
        Key={"filtro_key": filtro_key, "huella": huella}
    )
    return resp.get("Item")


def _guardar_analisis(
    filtro_key: str, huella: str, analisis_ia: str, generado_en: str
) -> None:
    tabla_analisis.put_item(Item={
        "filtro_key":  filtro_key,
        "huella":      huella,
        "analisis_ia": analisis_ia,
        "generado_en": generado_en,
    })


# ------------------------------------------------------------------
# Llamada a Bedrock
# ------------------------------------------------------------------
def _llamar_bedrock(
    filtro: dict,
    fechas: list[str],
    cifras: dict,
    detalle: list[dict],
) -> str:
    alcance = "todo el colegio"
    if filtro.get("seccion"):
        alcance = f"grado {filtro['grado']}, sección {filtro['seccion']}"
    elif filtro.get("grado"):
        alcance = f"grado {filtro['grado']}"

    detalle_texto = "\n".join(
        f"  ID:{d['alumno_id']} asist:{d['asistencias']} faltas:{d['faltas']} "
        f"tard:{d['tardanzas']} cons:{d['ausencias_consecutivas']} estado:{d['estado']}"
        for d in sorted(detalle, key=lambda x: x["alumno_id"])
    )

    prompt = (
        f"Eres un asistente de análisis escolar. Tienes los siguientes datos de asistencia "
        f"para {alcance}, periodo del {fechas[0]} al {fechas[-1]} ({len(fechas)} días con registros).\n\n"
        f"CIFRAS GLOBALES:\n"
        f"  Total alumnos: {cifras['total_alumnos']}\n"
        f"  Asistencia del periodo: {cifras['asistencia_periodo_pct']}%\n"
        f"  Total faltas: {cifras['total_faltas']}\n"
        f"  Total tardanzas: {cifras['total_tardanzas']}\n"
        f"  Día con más faltas: {cifras['dia_mas_faltas']} ({cifras['faltas_ese_dia']} faltas)\n\n"
        f"DETALLE POR ALUMNO (ID, asistencias, faltas, tardanzas, "
        f"ausencias consecutivas hacia atrás desde {fechas[-1]}, estado):\n{detalle_texto}\n\n"
        f"Con base ÚNICAMENTE en estas cifras, redacta en español y sin usar markdown:\n"
        f"1. Un resumen breve de la situación.\n"
        f"2. Los IDs de los alumnos a priorizar y por qué (solo según los datos).\n"
        f"3. Exactamente 3 acciones concretas recomendadas para el colegio.\n"
        f"No inventes datos, causas ni nombres. No uses listas con guiones ni asteriscos."
    )

    response = bedrock_client.converse(
        modelId=BEDROCK_MODEL_ID,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={"maxTokens": 600, "temperature": 0.3},
    )
    return response["output"]["message"]["content"][0]["text"].strip()


# ------------------------------------------------------------------
# Enriquecer detalle con nombres (solo para la respuesta al frontend)
# ------------------------------------------------------------------
def _enriquecer_nombres(detalle: list[dict], mapa: dict[str, dict]) -> list[dict]:
    resultado = []
    for d in detalle:
        alumno = mapa.get(d["alumno_id"], {})
        resultado.append({
            **d,
            "nombre": alumno.get("nombre", d["alumno_id"]),
            "curso":  alumno.get("curso", ""),
        })
    orden_estado = {"En riesgo": 0, "En observación": 1, "Regular": 2}
    resultado.sort(key=lambda x: (orden_estado.get(x["estado"], 3), -x["faltas"]))
    return resultado
