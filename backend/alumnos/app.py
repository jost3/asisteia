"""
Lambda: GET /alumnos
Devuelve la lista completa de alumnos desde DynamoDB.
Cada alumno incluye alumno_id, nombre y curso.
El frontend usa alumno_id para generar el código QR en el navegador.
"""

import json
import os
from decimal import Decimal

import boto3

# boto3.resource es el cliente de alto nivel de DynamoDB.
# Se inicializa fuera del handler para que se reutilice entre
# invocaciones del mismo contenedor Lambda (warm start).
dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ["ALUMNOS_TABLE"])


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


def _resp(status: int, body) -> dict:
    return {
        "statusCode": status,
        "body": json.dumps(body, cls=_DecimalEncoder, ensure_ascii=False),
        "headers": {"Content-Type": "application/json; charset=utf-8"},
    }


def lambda_handler(event, context):
    """
    Punto de entrada de Lambda. API Gateway llama a esta función
    con cada petición GET /alumnos.

    'event' contiene los datos de la petición HTTP (headers, query
    string, body, etc.). No necesitamos ninguno para este endpoint.
    'context' contiene metadatos de la ejecución (tiempo restante,
    nombre de la función, etc.). Tampoco lo usamos aquí.
    """
    try:
        # Scan lee TODOS los ítems de la tabla.
        # Es aceptable aquí porque la tabla de alumnos es pequeña
        # (decenas de registros) y no tiene filtros.
        # Para tablas grandes se usaría Query con un índice.
        response = table.scan()
        alumnos = response.get("Items", [])

        # DynamoDB puede devolver los resultados en páginas si son
        # muchos. LastEvaluatedKey indica que hay más páginas.
        # Con 10 alumnos de demo esto nunca ocurrirá, pero es buena
        # práctica manejarlo igual.
        while "LastEvaluatedKey" in response:
            response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            alumnos.extend(response.get("Items", []))

        # Ordenar por curso y luego por nombre para mostrar una lista
        # consistente en el frontend.
        alumnos.sort(key=lambda a: (a.get("curso", ""), a.get("nombre", "")))

        return _resp(200, alumnos)

    except Exception as e:
        print(f"Error en GET /alumnos: {e}")
        return _resp(500, {"error": "error_interno", "detalle": str(e)})
