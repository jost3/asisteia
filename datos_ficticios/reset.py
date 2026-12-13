"""
reset.py — Vacía las tablas Asistencias y Alertas y recarga los datos de demo.

Uso:
  python reset.py

No toca la tabla Alumnos (los alumnos no cambian entre demos).
Al terminar queda el mismo estado que después de ejecutar seed.py por primera vez.
"""

import boto3
from seed import (
    PROFILE, REGION,
    TABLA_ASISTENCIAS, TABLA_ALERTAS,
    ALUMNOS,
    dias_habiles_anteriores, construir_asistencias, construir_alertas,
    hoy_lima, cargar,
)

TABLA_ANALISIS = "Analisis"

# ------------------------------------------------------------------
# Vaciar tabla completa
# Scan + batch delete: la forma estándar cuando no hay índice global
# que permita hacer Delete directamente por rango.
# ------------------------------------------------------------------

def vaciar_tabla(tabla, pk: str, sk: str | None = None) -> int:
    """
    Elimina todos los ítems de la tabla.
    pk:  nombre del atributo de clave de partición
    sk:  nombre del atributo de sort key (None si la tabla no tiene)
    Devuelve la cantidad de ítems eliminados.
    """
    total = 0
    # ProjectionExpression: solo pedimos las claves, no los atributos completos
    proj = pk if sk is None else f"{pk}, {sk}"
    resp = tabla.scan(ProjectionExpression=proj)

    while True:
        items = resp.get("Items", [])
        if items:
            with tabla.batch_writer() as batch:
                for item in items:
                    key = {pk: item[pk]}
                    if sk:
                        key[sk] = item[sk]
                    batch.delete_item(Key=key)
            total += len(items)

        if "LastEvaluatedKey" not in resp:
            break
        resp = tabla.scan(
            ProjectionExpression=proj,
            ExclusiveStartKey=resp["LastEvaluatedKey"],
        )

    return total


# ------------------------------------------------------------------
# Main
# ------------------------------------------------------------------

def main() -> None:
    print("=== AsisteIA — reset.py ===")
    print(f"Perfil: {PROFILE} | Región: {REGION}\n")

    session  = boto3.Session(profile_name=PROFILE, region_name=REGION)
    dynamodb = session.resource("dynamodb")

    t_asistencias = dynamodb.Table(TABLA_ASISTENCIAS)
    t_alertas     = dynamodb.Table(TABLA_ALERTAS)
    t_analisis    = dynamodb.Table(TABLA_ANALISIS)

    # 1. Vaciar tablas
    print("Vaciando tablas…")
    n_a = vaciar_tabla(t_asistencias, pk="alumno_id", sk="fecha")
    print(f"  ✓ Asistencias: {n_a} registros eliminados.")
    n_b = vaciar_tabla(t_alertas, pk="alumno_id", sk="fecha_alerta")
    print(f"  ✓ Alertas: {n_b} registros eliminados.")
    n_c = vaciar_tabla(t_analisis, pk="filtro_key", sk="huella")
    print(f"  ✓ Analisis: {n_c} registros eliminados.\n")

    # 2. Recargar datos ficticios
    hoy          = hoy_lima()
    dias_habiles = dias_habiles_anteriores(hoy, 10)

    print(f"Fecha de hoy en Lima: {hoy}")
    print(f"Días hábiles cargados: {dias_habiles[0]} → {dias_habiles[-1]}\n")

    asistencias = construir_asistencias(dias_habiles)
    cargar(t_asistencias, asistencias, "10 días hábiles × 10 alumnos")

    alertas = construir_alertas(hoy)
    cargar(t_alertas, alertas, "3 alertas pre-generadas (texto fijo)")

    print("\n=== Resumen del escenario ===")
    print("  A003 Valentina Cruz  3°A — 3 ausencias consecutivas → alerta pre-cargada")
    print("  A005 Camila Ríos     3°A — 3 ausencias consecutivas → alerta pre-cargada")
    print("  B002 Isabella Vega   4°B — 3 ausencias consecutivas → alerta pre-cargada")
    print("  B004 Gabriela Lara   4°B — 2 ausencias consecutivas → ALERTA EN VIVO con Bedrock")
    print("  A002 Mateo Fuentes   3°A — 2 ausencias no consecutivas → sin alerta")
    print("\n¡Reset completo! La demo está lista para volver a ejecutarse.")


if __name__ == "__main__":
    main()
