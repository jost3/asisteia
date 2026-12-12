"""
Lambda: GET /alumnos
Devuelve la lista completa de alumnos desde DynamoDB.
Cada alumno incluye alumno_id, nombre y curso.
El frontend usa alumno_id para generar el código QR en el navegador.
"""

import json
import os
import boto3
from boto3.dynamodb.conditions import Key

# boto3.resource es el cliente de alto nivel de DynamoDB.
# Se inicializa fuera del handler para que se reutilice entre
# invocaciones del mismo contenedor Lambda (warm start).
dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ["ALUMNOS_TABLE"])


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

        return {
            "statusCode": 200,
            # API Gateway requiere que el body sea un string JSON,
            # no un dict. Por eso usamos json.dumps().
            "body": json.dumps(alumnos, ensure_ascii=False),
            "headers": {
                "Content-Type": "application/json; charset=utf-8",
            },
        }

    except Exception as e:
        # En caso de error inesperado, devolvemos 500 con el mensaje.
        # En producción real loguearíamos el error completo con
        # print() o logging, que Lambda envía a CloudWatch automáticamente.
        print(f"Error en GET /alumnos: {e}")
        return {
            "statusCode": 500,
            "body": json.dumps({"error": "error_interno", "detalle": str(e)}),
            "headers": {"Content-Type": "application/json"},
        }
