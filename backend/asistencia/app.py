"""
Lambda: POST /asistencia
Registra a un alumno como presente al escanear su QR.

Request body (JSON):
  { "alumno_id": "A001", "fecha": "2025-07-14" }

Respuestas:
  200 { "ok": true }
      El registro se insertó correctamente.

  409 { "ok": false, "error": "ya_registrado" }
      Ya existía un registro para ese alumno en esa fecha.
      Garantizado sin condición de carrera gracias a ConditionExpression.

  400 { "ok": false, "error": "campos_requeridos" }
      Falta alumno_id o fecha en el body.

  500 { "ok": false, "error": "error_interno", "detalle": "..." }
      Error inesperado.
"""

import json
import os
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ["ASISTENCIAS_TABLE"])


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
    # --- Parsear body ---
    # API Gateway HTTP envía el body como string; hay que deserializarlo.
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"ok": False, "error": "body_invalido"})

    alumno_id = body.get("alumno_id", "").strip()
    fecha     = body.get("fecha", "").strip()

    if not alumno_id or not fecha:
        return _resp(400, {"ok": False, "error": "campos_requeridos"})

    # --- Insertar con ConditionExpression ---
    # attribute_not_exists(alumno_id) falla si ya existe un ítem con
    # esa clave primaria (alumno_id + fecha). Esto garantiza que un
    # alumno no pueda ser marcado presente dos veces el mismo día,
    # incluso si dos peticiones llegan al mismo tiempo (atómica en DynamoDB).
    try:
        table.put_item(
            Item={
                "alumno_id": alumno_id,
                "fecha":     fecha,
                "presente":  True,
            },
            ConditionExpression=Attr("alumno_id").not_exists(),
        )
        return _resp(200, {"ok": True})

    except ClientError as e:
        # ConditionalCheckFailedException es el error específico que
        # lanza DynamoDB cuando la condición no se cumple.
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _resp(409, {"ok": False, "error": "ya_registrado"})
        print(f"Error DynamoDB en POST /asistencia: {e}")
        return _resp(500, {"ok": False, "error": "error_interno", "detalle": str(e)})

    except Exception as e:
        print(f"Error inesperado en POST /asistencia: {e}")
        return _resp(500, {"ok": False, "error": "error_interno", "detalle": str(e)})
