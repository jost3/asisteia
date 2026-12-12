"""
Lambda: POST /cerrar-asistencia

Cierra la jornada escolar de una fecha dada:
  1. Lee todos los alumnos (del curso indicado o de todos).
  2. Para cada alumno sin registro en esa fecha, inserta {presente: False}.
  3. Consulta las asistencias recientes y cuenta ausencias CONSECUTIVAS
     desde la más reciente hacia atrás.
  4. Si consecutivas >= AUSENCIAS_UMBRAL (por defecto 3):
       a. Verifica si ya existe una alerta para (alumno_id, fecha).
       b. Si NO existe → llama a Bedrock → inserta la alerta con
          ConditionExpression para evitar duplicados en caso de reintento.
       c. Si YA existe → la omite (no llama a Bedrock).
  5. Si Bedrock falla en algún alumno, registra el error en la respuesta
     pero continúa con los demás. El endpoint devuelve 207 (Multi-Status)
     para indicar éxito parcial. Reintentar es seguro: la alerta no se
     duplicará porque el ConditionExpression lo impide.

Request body (JSON):
  { "fecha": "2025-07-14", "curso": "3°A" }   ← curso es opcional

Response 200 — todo OK:
  {
    "fecha": "2025-07-14",
    "ausentes_marcados": 2,
    "alertas_generadas": 1,
    "alertas_omitidas_duplicado": 0,
    "errores_bedrock": []
  }

Response 207 — éxito parcial (algún alumno falló en Bedrock):
  {
    "fecha": "2025-07-14",
    "ausentes_marcados": 2,
    "alertas_generadas": 0,
    "alertas_omitidas_duplicado": 0,
    "errores_bedrock": [
      { "alumno_id": "B004", "nombre": "Gabriela Lara", "error": "..." }
    ]
  }
"""

import json
import os
from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key, Attr
from botocore.exceptions import ClientError

# ------------------------------------------------------------------
# Clientes AWS — inicializados fuera del handler para warm start
# ------------------------------------------------------------------
dynamodb       = boto3.resource("dynamodb")
bedrock_client = boto3.client("bedrock-runtime")

tabla_alumnos     = dynamodb.Table(os.environ["ALUMNOS_TABLE"])
tabla_asistencias = dynamodb.Table(os.environ["ASISTENCIAS_TABLE"])
tabla_alertas     = dynamodb.Table(os.environ["ALERTAS_TABLE"])

BEDROCK_MODEL_ID = os.environ["BEDROCK_MODEL_ID"]
AUSENCIAS_UMBRAL = int(os.environ.get("AUSENCIAS_UMBRAL", "3"))
ZONA_LIMA        = ZoneInfo("America/Lima")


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


# ------------------------------------------------------------------
# Handler principal
# ------------------------------------------------------------------

def lambda_handler(event, context):
    # --- Parsear body ---
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"ok": False, "error": "body_invalido"})

    fecha_recibida = body.get("fecha", "").strip()
    curso          = body.get("curso", "").strip() or None   # None = todos los cursos

    # Calcular fecha de hoy en Lima
    hoy = datetime.now(ZONA_LIMA).date().isoformat()

    # Si se recibe fecha, debe coincidir con hoy. Si no se recibe, se usa hoy.
    if fecha_recibida and fecha_recibida != hoy:
        return _resp(400, {
            "ok": False,
            "error": "fecha_incorrecta",
            "mensaje": "La fecha no es correcta: solo se puede registrar la asistencia de hoy",
        })
    fecha = hoy

    # --- Obtener alumnos ---
    alumnos = _obtener_alumnos(curso)
    if not alumnos:
        return _resp(200, {
            "fecha": fecha,
            "ausentes_marcados": 0,
            "alertas_generadas": 0,
            "alertas_omitidas_duplicado": 0,
            "errores_bedrock": [],
        })

    # --- Marcar ausentes ---
    ausentes_marcados = _marcar_ausentes(alumnos, fecha)

    # --- Generar alertas ---
    alertas_generadas = 0
    alertas_omitidas  = 0
    errores_bedrock   = []

    for alumno in alumnos:
        aid    = alumno["alumno_id"]
        nombre = alumno["nombre"]
        cur    = alumno["curso"]

        consecutivas = _contar_ausencias_consecutivas(aid, fecha)
        if consecutivas < AUSENCIAS_UMBRAL:
            continue

        # Verificar duplicado antes de llamar a Bedrock
        if _alerta_existe(aid, fecha):
            alertas_omitidas += 1
            continue

        # Llamar a Bedrock
        try:
            mensaje = _generar_mensaje_bedrock(nombre, cur, consecutivas)
        except Exception as e:
            print(f"Error Bedrock para {aid} ({nombre}): {e}")
            errores_bedrock.append({
                "alumno_id": aid,
                "nombre":    nombre,
                "error":     str(e),
            })
            continue

        # Insertar alerta con ConditionExpression atómica.
        # Si entre el check y el insert otro proceso ya insertó la alerta
        # (reintento concurrente), la condición falla silenciosamente.
        insertada = _insertar_alerta(aid, nombre, cur, fecha, consecutivas, mensaje)
        if insertada:
            alertas_generadas += 1
        else:
            alertas_omitidas += 1

    status = 207 if errores_bedrock else 200
    return _resp(status, {
        "fecha":                      fecha,
        "ausentes_marcados":          ausentes_marcados,
        "alertas_generadas":          alertas_generadas,
        "alertas_omitidas_duplicado": alertas_omitidas,
        "errores_bedrock":            errores_bedrock,
    })


# ------------------------------------------------------------------
# Funciones auxiliares
# ------------------------------------------------------------------

def _obtener_alumnos(curso: str | None) -> list[dict]:
    """
    Devuelve todos los alumnos. Si se especifica curso, filtra por él.
    Usa Scan con FilterExpression para cursos específicos.
    Con 10 alumnos en la demo, Scan es suficiente.
    """
    if curso:
        resp = tabla_alumnos.scan(FilterExpression=Attr("curso").eq(curso))
    else:
        resp = tabla_alumnos.scan()

    alumnos = resp.get("Items", [])
    while "LastEvaluatedKey" in resp:
        kwargs = {"ExclusiveStartKey": resp["LastEvaluatedKey"]}
        if curso:
            kwargs["FilterExpression"] = Attr("curso").eq(curso)
        resp    = tabla_alumnos.scan(**kwargs)
        alumnos.extend(resp.get("Items", []))

    return alumnos


def _marcar_ausentes(alumnos: list[dict], fecha: str) -> int:
    """
    Para cada alumno sin registro en 'fecha', inserta presente=False.
    Usa ConditionExpression para no sobreescribir un registro existente
    (ej: alumno que sí escaneó pero cuyo registro llegó tarde).
    Devuelve la cantidad de ausencias efectivamente insertadas.
    """
    marcados = 0
    for alumno in alumnos:
        aid = alumno["alumno_id"]
        try:
            tabla_asistencias.put_item(
                Item={
                    "alumno_id": aid,
                    "fecha":     fecha,
                    "presente":  False,
                    "curso":     alumno["curso"],
                },
                ConditionExpression=Attr("alumno_id").not_exists(),
            )
            marcados += 1
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # Ya tenía registro (presente o ausente) — no hacer nada
                pass
            else:
                raise
    return marcados


def _contar_ausencias_consecutivas(alumno_id: str, hasta_fecha: str) -> int:
    """
    Consulta las asistencias del alumno ordenadas DESC por fecha
    y cuenta cuántas ausencias consecutivas hay desde 'hasta_fecha'
    hacia atrás (incluyendo 'hasta_fecha').

    Usa ScanIndexForward=False para obtener el orden descendente
    directamente desde DynamoDB, sin ordenar en memoria.
    """
    resp = tabla_asistencias.query(
        KeyConditionExpression=(
            Key("alumno_id").eq(alumno_id) &
            Key("fecha").lte(hasta_fecha)
        ),
        ScanIndexForward=False,  # descendente: más reciente primero
        Limit=10,                # suficiente para detectar cualquier racha ≥ 3
    )

    consecutivas = 0
    for item in resp.get("Items", []):
        if not item.get("presente", True):
            consecutivas += 1
        else:
            break  # la racha se interrumpe en cuanto hay un día presente

    return consecutivas


def _alerta_existe(alumno_id: str, fecha_alerta: str) -> bool:
    """
    Verifica si ya existe una alerta para (alumno_id, fecha_alerta).
    Usa get_item para una lectura por clave primaria exacta (más barata que Query).
    """
    resp = tabla_alertas.get_item(
        Key={"alumno_id": alumno_id, "fecha_alerta": fecha_alerta}
    )
    return "Item" in resp


def _generar_mensaje_bedrock(nombre: str, curso: str, n: int) -> str:
    """
    Llama a Amazon Bedrock usando la API Converse.
    Devuelve el texto del mensaje generado.

    La API Converse es el método recomendado por AWS: unifica la
    interfaz para todos los modelos, independientemente del proveedor.
    """
    prompt = (
        f"Redacta un mensaje formal y breve en español para el apoderado "
        f"del alumno {nombre}, de {curso}, que lleva {n} ausencias consecutivas. "
        f"El mensaje debe ser cordial, informar la situación y pedir que se "
        f"comunique con el colegio. Máximo 3 oraciones. "
        f"Responde únicamente con el texto del mensaje, sin saludos previos ni aclaraciones."
    )

    response = bedrock_client.converse(
        modelId=BEDROCK_MODEL_ID,
        messages=[
            {
                "role": "user",
                "content": [{"text": prompt}],
            }
        ],
        inferenceConfig={
            "maxTokens": 300,
            "temperature": 0.3,  # baja temperatura = respuestas más consistentes
        },
    )

    # La respuesta de Converse siempre tiene esta estructura:
    # response["output"]["message"]["content"][0]["text"]
    return response["output"]["message"]["content"][0]["text"].strip()


def _insertar_alerta(
    alumno_id: str,
    nombre: str,
    curso: str,
    fecha_alerta: str,
    ausencias_seguidas: int,
    mensaje: str,
) -> bool:
    """
    Inserta la alerta en DynamoDB con ConditionExpression atómica.
    Devuelve True si se insertó, False si ya existía (duplicado).
    """
    try:
        tabla_alertas.put_item(
            Item={
                "alumno_id":          alumno_id,
                "fecha_alerta":       fecha_alerta,
                "nombre":             nombre,
                "curso":              curso,
                "ausencias_seguidas": ausencias_seguidas,
                "mensaje":            mensaje,
                "origen":             "bedrock",
            },
            ConditionExpression=Attr("alumno_id").not_exists(),
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
