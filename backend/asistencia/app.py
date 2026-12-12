"""
Lambda: POST /asistencia
Registra la presencia de un alumno al escanear su QR.

Flujo:
  1. Valida que la fecha recibida (o la calculada) coincida con hoy en Lima.
  2. Verifica que el alumno_id exista en la tabla Alumnos.
  3. Consulta el registro del alumno para esa fecha en Asistencias:
       a. No existe           → inserta {presente: True}             → 200 "ok"
       b. Existe, presente=True  → ya estaba presente                → 409 "ya_registrado"
       c. Existe, presente=False → actualiza a presente=True, tarde=True
                                   y elimina su alerta del día si existe → 200 "tardanza"

Request body (JSON):
  { "alumno_id": "A001" }          ← fecha es opcional; si falta se usa hoy en Lima
  { "alumno_id": "A001", "fecha": "2025-07-14" }

Respuestas:
  200 { "ok": true }
  200 { "ok": true, "tardanza": true }
  400 { "ok": false, "error": "fecha_incorrecta",
        "mensaje": "La fecha no es correcta: solo se puede registrar la asistencia de hoy" }
  400 { "ok": false, "error": "alumno_no_encontrado" }
  409 { "ok": false, "error": "ya_registrado" }
  500 { "ok": false, "error": "error_interno", "detalle": "..." }
"""

import json
import os
from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

ZONA_LIMA = ZoneInfo("America/Lima")

dynamodb         = boto3.resource("dynamodb")
tabla_asistencias = dynamodb.Table(os.environ["ASISTENCIAS_TABLE"])
tabla_alumnos     = dynamodb.Table(os.environ["ALUMNOS_TABLE"])
tabla_alertas     = dynamodb.Table(os.environ["ALERTAS_TABLE"])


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


def lambda_handler(event, context):
    # --- Parsear body ---
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"ok": False, "error": "body_invalido"})

    alumno_id = body.get("alumno_id", "").strip()
    fecha_recibida = body.get("fecha", "").strip()

    if not alumno_id:
        return _resp(400, {"ok": False, "error": "campos_requeridos"})

    # --- Calcular fecha de hoy en Lima ---
    hoy = datetime.now(ZONA_LIMA).date().isoformat()

    # Si se recibe fecha, debe coincidir con hoy. Si no se recibe, se usa hoy.
    if fecha_recibida and fecha_recibida != hoy:
        return _resp(400, {
            "ok": False,
            "error": "fecha_incorrecta",
            "mensaje": "La fecha no es correcta: solo se puede registrar la asistencia de hoy",
        })
    fecha = hoy

    # --- Verificar que el alumno existe ---
    resp_alumno = tabla_alumnos.get_item(Key={"alumno_id": alumno_id})
    if "Item" not in resp_alumno:
        return _resp(400, {"ok": False, "error": "alumno_no_encontrado"})

    # --- Consultar registro existente ---
    resp_reg = tabla_asistencias.get_item(
        Key={"alumno_id": alumno_id, "fecha": fecha}
    )
    registro = resp_reg.get("Item")

    # Caso a: sin registro previo → insertar presente=True
    if registro is None:
        tabla_asistencias.put_item(Item={
            "alumno_id": alumno_id,
            "fecha":     fecha,
            "presente":  True,
        })
        return _resp(200, {"ok": True})

    # Caso b: ya estaba presente
    if registro.get("presente", False):
        return _resp(409, {"ok": False, "error": "ya_registrado"})

    # Caso c: estaba marcado ausente → tardanza
    # UpdateItem sobreescribe solo los campos indicados sin reemplazar el ítem completo.
    tabla_asistencias.update_item(
        Key={"alumno_id": alumno_id, "fecha": fecha},
        UpdateExpression="SET presente = :p, tarde = :t",
        ExpressionAttributeValues={":p": True, ":t": True},
    )

    # Eliminar la alerta del día si existe (ya no es ausente)
    try:
        tabla_alertas.delete_item(
            Key={"alumno_id": alumno_id, "fecha_alerta": fecha}
        )
    except ClientError as e:
        # Si falla el borrado de la alerta, no bloqueamos el registro de tardanza.
        # Registramos el error para CloudWatch pero devolvemos éxito igual.
        print(f"Aviso: no se pudo eliminar alerta de {alumno_id} para {fecha}: {e}")

    return _resp(200, {"ok": True, "tardanza": True})
