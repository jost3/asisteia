# AsisteIA — Sistema de Asistencia Escolar con QR e IA

**Reto:** Impacto Social  
**Demo pública:** [https://asisteia.amplify.app/]

AsisteIA digitaliza el control de asistencia en colegios: el profesor escanea el QR de cada alumno, el sistema registra presencias y tardanzas, y al cerrar la jornada genera automáticamente alertas y análisis con IA para los alumnos en riesgo.

> ⚠ Todos los datos mostrados en la demo son ficticios.

---

## Funcionalidades

- Registro de asistencia por escaneo de QR o clic (atajo de demo)
- Detección automática de tardanzas al escanear después del cierre
- Cierre de jornada con marcado automático de ausentes
- Alertas de ausentismo generadas con Amazon Bedrock (Claude Haiku 4.5)
- Análisis de asistencia por grado, sección e intervalo de fechas, con IA
- Descarga del análisis en PDF directamente desde el navegador
- Consulta de asistencias históricas con filtros por fecha, grado y sección

---

## Arquitectura

```mermaid
graph LR
  A[Amplify Hosting\nHTML + JS] -->|HTTPS| B[API Gateway\nHTTP API]
  B --> C[Lambda]
  C --> D[(DynamoDB)]
  C --> E[Amazon Bedrock\nClaude Haiku 4.5]
```

### Endpoints

| Método | Ruta | Función | Descripción |
|--------|------|---------|-------------|
| GET  | `/alumnos`           | `asisteia-alumnos`            | Lista alumnos con `alumno_id` para generar QR |
| POST | `/asistencia`        | `asisteia-asistencia`         | Marca presente (o tardanza si ya cerró) |
| POST | `/cerrar-asistencia` | `asisteia-cerrar-asistencia`  | Marca ausentes y genera alertas con Bedrock |
| GET  | `/asistencias`       | `asisteia-asistencias`        | Consulta registros individuales con filtros |
| GET  | `/alertas`           | `asisteia-alertas`            | Lista alertas y resumen de ausentismo por curso |
| POST | `/analisis`          | `asisteia-analisis`           | Genera análisis con IA por grado/sección/fechas |

Throttling: 10 req/s, burst 20. Timeout general: 10 s. `cerrar-asistencia` y `analisis`: 29 s.

### Tablas DynamoDB

| Tabla | Clave primaria | Sort key | Contenido |
|-------|---------------|----------|-----------|
| `Alumnos` | `alumno_id` | — | nombre, curso |
| `Asistencias` | `alumno_id` | `fecha` | presente, tarde |
| `Alertas` | `alumno_id` | `fecha_alerta` | mensaje, origen, ausencias_seguidas |
| `Analisis` | `filtro_key` | `huella` | análisis generado, fecha |

### Cómo usamos cada servicio de AWS

| Servicio | Uso en AsisteIA |
|----------|----------------|
| **AWS Lambda** | Una función por endpoint; código Python 3.12 sin servidor |
| **API Gateway HTTP API** | Punto de entrada único con CORS y throttling para la demo pública |
| **Amazon DynamoDB** | Base de datos NoSQL con `PAY_PER_REQUEST`; ConditionExpression para evitar duplicados |
| **Amazon Bedrock** | API Converse con `global.anthropic.claude-haiku-4-5-20251001-v1:0` para alertas y análisis |
| **AWS Amplify Hosting** | Frontend estático publicado desde GitHub con `amplify.yml` y carpeta `frontend/` |
| **AWS SAM** | Define y despliega toda la infraestructura desde `template.yaml` |

---

## Cómo usamos Kiro

Construimos AsisteIA con **Kiro IDE** siguiendo un flujo iterativo de especificación antes de código:

1. **Especificación primero** — describimos en lenguaje natural cada endpoint, tabla, flujo de datos y restricción de negocio (sin duplicados, solo fecha de hoy, tardanzas). Kiro generó y refinó la especificación con nosotros hasta aprobarla.

2. **Construcción por partes** — cada componente se construyó y desplegó por separado antes de continuar con el siguiente: primero `template.yaml`, luego cada Lambda, luego el frontend. Kiro ejecutó `sam build` después de cada pieza para verificar que el proyecto compilaba antes de seguir.

3. **Revisiones incrementales** — corregimos detalles (ARN de Bedrock, zona horaria Lima, encoder Decimal, validaciones de fecha) sin reescribir el resto. Kiro localizó el cambio mínimo necesario en cada caso.

---

## Prerrequisitos

| Herramienta | Versión mínima | Para qué se usa |
|-------------|---------------|-----------------|
| [Python](https://www.python.org/downloads/) | 3.12 | código de las funciones Lambda |
| [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/install-cliv2.html) | **2.32** | autenticarse con `aws login` sin access keys |
| [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) | 1.100+ | construir y desplegar el backend |

---

## Crear un usuario IAM

Nunca uses las credenciales del usuario root (el email de la cuenta AWS).
Crea un usuario IAM específico para este proyecto:

1. En la consola AWS, ve a **IAM → Users → Create user**.
2. Nombre: `asisteia-dev`.
3. En permisos, elige **Attach policies directly** y agrega:
   - `AWSLambda_FullAccess`
   - `AmazonDynamoDBFullAccess`
   - `AmazonAPIGatewayAdministrator`
   - `AWSCloudFormationFullAccess`
   - `IAMFullAccess`
   - `AmazonBedrockFullAccess`
   - `AmazonS3FullAccess`

Ese usuario es el que usarás para iniciar sesión en el siguiente paso.

---

## Configurar AWS CLI

A partir de la versión 2.32, `aws login` abre el navegador y obtiene credenciales temporales sin access keys permanentes. Elige un nombre de perfil local (cualquier palabra; solo existe en tu máquina):

```bash
aws login --profile TU_PERFIL
```

Fija la región del perfil:

```bash
aws configure set region us-east-2 --profile TU_PERFIL
```

Verifica:

```bash
aws sts get-caller-identity --profile TU_PERFIL
```

### Instalar botocore[crt]

Los scripts Python necesitan este componente para leer la sesión creada por `aws login`:

```bash
pip install "botocore[crt]"
```

---

## Habilitar Amazon Bedrock

1. En la consola AWS, abre **Amazon Bedrock → Playgrounds → Chat**.
2. Haz clic en **Select model** y busca **Claude Haiku 4.5**.
3. Si aparece un formulario de Anthropic, complétalo. La aprobación llega en minutos.
4. Cuando puedas enviar un mensaje en el playground sin errores, el modelo está activo.

> Sin este paso, `cerrar-asistencia` y `analisis` fallarán con error de acceso.

---

## Desplegar el backend

### 1. Construir

```bash
cd backend
sam build --profile TU_PERFIL
```

### 2. Primer despliegue

```bash
sam deploy --guided --profile TU_PERFIL
```

Respuestas recomendadas:

| Pregunta | Respuesta |
|----------|-----------|
| Stack Name | `asisteia` |
| AWS Region | `us-east-2` |
| Confirm changes before deploy | `y` |
| Allow SAM CLI IAM role creation | `y` |
| Disable rollback | `n` |
| AlumnosFunction has no authentication — is this okay? | `y` |
| AsistenciaFunction has no authentication — is this okay? | `y` |
| CerrarAsistenciaFunction has no authentication — is this okay? | `y` |
| AsistenciasFunction has no authentication — is this okay? | `y` |
| AlertasFunction has no authentication — is this okay? | `y` |
| AnalisisFunction has no authentication — is this okay? | `y` |
| Save arguments to configuration file | `y` |

SAM pregunta por autenticación porque el API es público — es intencional para esta demo.

Al terminar, el output muestra `ApiUrl` con este formato:

```
https://xxxxxxxxxx.execute-api.us-east-2.amazonaws.com/prod
```

La URL termina en `/prod` porque el stage se llama `prod` (definido en `template.yaml`).

### 3. Despliegues siguientes

```bash
sam deploy --profile TU_PERFIL
```

SAM usa la configuración guardada en `backend/samconfig.toml`.

---

## Cargar datos ficticios

Antes de ejecutar los scripts, abre `datos_ficticios/seed.py` y cambia `PROFILE` por el nombre de tu perfil:

```python
PROFILE = "TU_PERFIL"
```

`reset.py` importa `PROFILE` desde `seed.py`; con cambiar ese archivo es suficiente para ambos.

```bash
cd datos_ficticios
pip install boto3 "botocore[crt]"
python seed.py
```

El script crea 10 alumnos en 2 cursos (`3°A` y `4°B`) con este escenario:

| Alumno | Situación | Resultado en la demo |
|--------|-----------|----------------------|
| Valentina Cruz, Camila Ríos, Isabella Vega | 3 ausencias consecutivas | Alerta ya cargada |
| Gabriela Lara | 2 ausencias consecutivas | Alerta se genera en vivo con Bedrock al cerrar |
| Mateo Fuentes | 2 ausencias no consecutivas | Sin alerta |
| Los demás | Asistencia perfecta | — |

Para resetear entre demos:

```bash
python reset.py
```

Vacía las tablas `Asistencias`, `Alertas` y `Analisis`, y recarga el escenario desde cero.

---

## Publicar el frontend en AWS Amplify

El repositorio debe llamarse `asisteia`. El archivo `amplify.yml` en la raíz del repositorio le indica a Amplify que el frontend está en la carpeta `frontend/`.

1. En la consola AWS, abre **AWS Amplify → Create new app**.
2. Elige **GitHub** y autoriza acceso al repositorio `asisteia`.
3. Selecciona la rama `main`.
4. Amplify detecta `amplify.yml` automáticamente — no hace falta configurar nada más.
5. Haz clic en **Save and deploy**.

Amplify entrega una URL pública tipo `https://main.xxxxxxxxxx.amplifyapp.com`.
Cada push a `main` redespliega el frontend automáticamente.

### Configurar la URL del API

Abre `frontend/app.js` y reemplaza la URL con el valor de `ApiUrl` del output de SAM:

```js
const API_URL = 'https://xxxxxxxxxx.execute-api.us-east-2.amazonaws.com/prod';
```

Haz commit y push para que Amplify redespliegue.

---

## Uso de la demo

1. Abre la URL de Amplify → `index.html` muestra la lista de alumnos con sus QR.
2. Escanea un QR con la cámara del celular (o haz clic en la tarjeta como atajo de demo).
3. Haz clic en **Cerrar asistencia** → marca ausentes y genera alertas con IA.
4. Abre **Alertas y análisis** → ve alertas, resumen por curso y el análisis con IA.
5. Desde **Alertas y análisis**, ajusta el intervalo de fechas y haz clic en **Generar análisis**.
6. Haz clic en **Descargar PDF** para imprimir el análisis.
7. Abre **Consulta** → filtra registros individuales por fecha, grado y sección.

---

## Variables de entorno

Configuradas en `template.yaml`. Se pueden cambiar sin tocar el código:

| Variable | Valor |
|----------|-------|
| `ALUMNOS_TABLE` | `Alumnos` |
| `ASISTENCIAS_TABLE` | `Asistencias` |
| `ALERTAS_TABLE` | `Alertas` |
| `ANALISIS_TABLE` | `Analisis` |
| `BEDROCK_MODEL_ID` | `global.anthropic.claude-haiku-4-5-20251001-v1:0` |
| `AUSENCIAS_UMBRAL` | `3` |
| `TZ` | `America/Lima` |

---

## Estructura del proyecto

```
asistente_ia/
├── amplify.yml                  # indica a Amplify que el frontend está en frontend/
├── .gitignore
├── README.md
├── frontend/
│   ├── index.html               # panel de asistencia y escaneo QR
│   ├── asistencias.html         # consulta de registros con filtros
│   ├── alertas.html             # alertas, resumen por curso y análisis con IA
│   └── app.js                   # API_URL y utilidades compartidas
├── backend/
│   ├── template.yaml            # infraestructura SAM completa
│   ├── samconfig.toml           # configuración guardada tras el primer deploy
│   ├── alumnos/
│   │   └── app.py               # GET /alumnos
│   ├── asistencia/
│   │   └── app.py               # POST /asistencia
│   ├── cerrar_asistencia/
│   │   └── app.py               # POST /cerrar-asistencia
│   ├── asistencias/
│   │   └── app.py               # GET /asistencias
│   ├── alertas/
│   │   └── app.py               # GET /alertas
│   └── analisis/
│       └── app.py               # POST /analisis
└── datos_ficticios/
    ├── seed.py                  # carga datos de demo (alumnos, asistencias, alertas)
    └── reset.py                 # vacía Asistencias, Alertas y Analisis y recarga
```

---

## Mejoras futuras

- **Autenticación y roles** — proteger los endpoints de escritura con Amazon Cognito; roles diferenciados para profesores, secretaría y dirección.
- **Edición de asistencias** — endpoint `PATCH /asistencia/{alumno_id}/{fecha}` con motivo obligatorio, registro de quién lo modificó y auditoría en DynamoDB.
- **Niveles educativos** — campo `nivel` en cada alumno (`inicial`, `primaria`, `secundaria`) con umbrales de ausencia configurables por nivel.
- **Notificaciones automáticas** — enviar las alertas por correo o WhatsApp usando Amazon SES o AWS End User Messaging en lugar de solo mostrarlas en pantalla.

---

## Eliminar todos los recursos

```bash
cd backend
sam delete --profile TU_PERFIL
```

Elimina el stack completo: Lambdas, API Gateway, tablas DynamoDB y roles IAM.
Para el frontend, en la consola de Amplify elige **Actions → Delete app**.
