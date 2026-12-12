"""
seed.py — Carga datos ficticios en DynamoDB para la demo de AsisteIA.

Tablas que puebla:
  - Alumnos:     10 alumnos en 2 cursos (3°A y 4°B)
  - Asistencias: registros de los últimos 10 días hábiles calculados
                 desde la fecha actual en zona horaria America/Lima
  - Alertas:     mensajes pre-generados para los alumnos con 3+ ausencias
                 consecutivas (texto fijo, sin llamar a Bedrock)

Escenario de demo:
  - 3 alumnos con 3 ausencias consecutivas → alerta ya cargada
  - 1 alumno  con 2 ausencias consecutivas → sin alerta; se genera en
    vivo con Bedrock al ejecutar POST /cerrar-asistencia en la demo
  - 1 alumno  con 2 ausencias NO consecutivas → sin alerta
  - 5 alumnos con asistencia perfecta

Uso:
  pip install boto3
  python seed.py

Requiere credenciales del perfil josue-dev configuradas con:
  aws configure --profile josue-dev
"""

import boto3
from datetime import date, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal

# ------------------------------------------------------------------
# Configuración
# ------------------------------------------------------------------
PROFILE  = "josue-dev"
REGION   = "us-east-2"
ZONA     = ZoneInfo("America/Lima")

TABLA_ALUMNOS     = "Alumnos"
TABLA_ASISTENCIAS = "Asistencias"
TABLA_ALERTAS     = "Alertas"

# ------------------------------------------------------------------
# Alumnos ficticios
# Campos: alumno_id, nombre, curso
# ------------------------------------------------------------------
ALUMNOS = [
    # --- 3°A ---
    {"alumno_id": "A001", "nombre": "Sofía Reyes",    "curso": "3°A"},
    {"alumno_id": "A002", "nombre": "Mateo Fuentes",  "curso": "3°A"},
    {"alumno_id": "A003", "nombre": "Valentina Cruz", "curso": "3°A"},
    {"alumno_id": "A004", "nombre": "Sebastián Mora", "curso": "3°A"},
    {"alumno_id": "A005", "nombre": "Camila Ríos",    "curso": "3°A"},
    # --- 4°B ---
    {"alumno_id": "B001", "nombre": "Lucas Herrera",  "curso": "4°B"},
    {"alumno_id": "B002", "nombre": "Isabella Vega",  "curso": "4°B"},
    {"alumno_id": "B003", "nombre": "Nicolás Castro", "curso": "4°B"},
    {"alumno_id": "B004", "nombre": "Gabriela Lara",  "curso": "4°B"},
    {"alumno_id": "B005", "nombre": "Andrés Peña",    "curso": "4°B"},
]

# ------------------------------------------------------------------
# Helpers de fecha
# ------------------------------------------------------------------

def hoy_lima() -> date:
    """Fecha actual en zona horaria America/Lima."""
    from datetime import datetime
    return datetime.now(ZONA).date()


def dias_habiles_anteriores(desde: date, cantidad: int) -> list[date]:
    """
    Devuelve 'cantidad' días hábiles (lunes-viernes) anteriores a 'desde',
    en orden cronológico ascendente (el más antiguo primero).
    No incluye 'desde'.
    """
    dias = []
    cursor = desde - timedelta(days=1)
    while len(dias) < cantidad:
        if cursor.weekday() < 5:   # 0=lunes … 4=viernes
            dias.append(cursor)
        cursor -= timedelta(days=1)
    return list(reversed(dias))    # orden ascendente


# ------------------------------------------------------------------
# Escenario de asistencias
#
# dias_habiles contiene las últimas 10 fechas hábiles ANTERIORES a hoy.
# Índice 0 = el día más antiguo, índice 9 = ayer.
#
# Ausencias programadas (presente=False):
#   A003 — índices 7, 8, 9  → 3 ausencias consecutivas al final → ALERTA
#   A005 — índices 7, 8, 9  → 3 ausencias consecutivas al final → ALERTA
#   B002 — índices 7, 8, 9  → 3 ausencias consecutivas al final → ALERTA
#   B004 — índices 8, 9     → 2 ausencias consecutivas al final → SIN ALERTA (se genera en vivo)
#   A002 — índices 3, 7     → 2 ausencias NO consecutivas       → SIN ALERTA
#   Resto                   → asistencia perfecta
# ------------------------------------------------------------------

def construir_asistencias(dias_habiles: list[date]) -> list[dict]:
    """
    Genera los registros de asistencia para todos los alumnos
    en los 10 días hábiles dados.
    Devuelve una lista de dicts listos para insertar en DynamoDB.
    """
    # alumno_id → conjunto de índices en que estuvo AUSENTE
    ausencias_por_alumno = {
        "A003": {7, 8, 9},   # 3 consecutivas → alerta pre-cargada
        "A005": {7, 8, 9},   # 3 consecutivas → alerta pre-cargada
        "B002": {7, 8, 9},   # 3 consecutivas → alerta pre-cargada
        "B004": {8, 9},      # 2 consecutivas → alerta en vivo
        "A002": {3, 7},      # no consecutivas → sin alerta
    }

    registros = []
    for alumno in ALUMNOS:
        aid = alumno["alumno_id"]
        ausentes = ausencias_por_alumno.get(aid, set())
        for idx, fecha in enumerate(dias_habiles):
            registros.append({
                "alumno_id": aid,
                "fecha":     fecha.isoformat(),
                "presente":  idx not in ausentes,
                "curso":     alumno["curso"],   # desnormalizado para facilitar consultas
            })
    return registros


# ------------------------------------------------------------------
# Alertas pre-generadas (texto fijo, sin Bedrock)
# Solo para los 3 alumnos con 3+ ausencias consecutivas.
# ------------------------------------------------------------------

def construir_alertas(hoy: date) -> list[dict]:
    casos = [
        ("A003", "Valentina Cruz", "3°A", 3),
        ("A005", "Camila Ríos",    "3°A", 3),
        ("B002", "Isabella Vega",  "4°B", 3),
    ]
    alertas = []
    for alumno_id, nombre, curso, n in casos:
        mensaje = (
            f"Estimado apoderado, le informamos que {nombre}, alumno(a) de {curso}, "
            f"lleva {n} ausencias consecutivas en nuestro establecimiento. "
            f"Le solicitamos comunicarse con la dirección del colegio a la brevedad "
            f"para regularizar la situación."
        )
        alertas.append({
            "alumno_id":        alumno_id,
            "fecha_alerta":     hoy.isoformat(),
            "nombre":           nombre,
            "curso":            curso,
            "ausencias_seguidas": n,
            "mensaje":          mensaje,
            "origen":           "seed",   # distingue alertas del seed vs alertas de Bedrock
        })
    return alertas


# ------------------------------------------------------------------
# Carga en DynamoDB
# ------------------------------------------------------------------

def cargar(tabla, items: list[dict], descripcion: str) -> None:
    """Inserta todos los items usando batch_writer (hasta 25 por llamada)."""
    print(f"  Cargando {len(items)} registros en '{tabla.name}' ({descripcion})...")
    with tabla.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)
    print(f"  ✓ {tabla.name} listo.")


def main() -> None:
    print("=== AsisteIA — seed.py ===")
    print(f"Perfil: {PROFILE} | Región: {REGION}\n")

    session  = boto3.Session(profile_name=PROFILE, region_name=REGION)
    dynamodb = session.resource("dynamodb")

    t_alumnos     = dynamodb.Table(TABLA_ALUMNOS)
    t_asistencias = dynamodb.Table(TABLA_ASISTENCIAS)
    t_alertas     = dynamodb.Table(TABLA_ALERTAS)

    hoy          = hoy_lima()
    dias_habiles = dias_habiles_anteriores(hoy, 10)

    print(f"Fecha de hoy en Lima: {hoy}")
    print(f"Días hábiles cargados: {dias_habiles[0]} → {dias_habiles[-1]}\n")

    # 1. Alumnos
    cargar(t_alumnos, ALUMNOS, "10 alumnos en 3°A y 4°B")

    # 2. Asistencias
    asistencias = construir_asistencias(dias_habiles)
    cargar(t_asistencias, asistencias, "10 días hábiles × 10 alumnos")

    # 3. Alertas pre-generadas
    alertas = construir_alertas(hoy)
    cargar(t_alertas, alertas, "3 alertas pre-generadas (texto fijo)")

    print("\n=== Resumen del escenario ===")
    print("  A003 Valentina Cruz  3°A — 3 ausencias consecutivas → alerta pre-cargada")
    print("  A005 Camila Ríos     3°A — 3 ausencias consecutivas → alerta pre-cargada")
    print("  B002 Isabella Vega   4°B — 3 ausencias consecutivas → alerta pre-cargada")
    print("  B004 Gabriela Lara   4°B — 2 ausencias consecutivas → ALERTA EN VIVO con Bedrock")
    print("  A002 Mateo Fuentes   3°A — 2 ausencias no consecutivas → sin alerta")
    print("  Resto                    — asistencia perfecta")
    print("\n¡Datos cargados! Puedes ejecutar la demo.")


if __name__ == "__main__":
    main()
