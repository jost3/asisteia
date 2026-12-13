# AsisteIA — Sistema de Asistencia Escolar con QR y Alertas de Ausentismo

Demo pública con AWS Lambda, API Gateway (HTTP API), DynamoDB, Amazon Bedrock y AWS Amplify.

---

## Arquitectura

```
[AWS Amplify Hosting — Frontend HTML+JS]
        │
        │  HTTPS (fetch)
        ▼
[API Gateway HTTP API]  ← throttling: 10 req/s, burst 20
        │
        ├── GET  /alumnos
        ├── POST /asistencia
        ├── POST /cerrar-asistencia
        ├── POST /analisis
        └── GET  /alertas
                │
                ▼
         [DynamoDB]  ←→  [Amazon Bedrock — Claude Haiku 4.5]
```

---

## Prerrequisitos

Instala estas herramientas antes de continuar.

| Herramienta | Versión mínima | Para qué se usa |
|---|---|---|
| [Python](https://www.python.org/downloads/) | 3.12 | código de las funciones Lambda |
| [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/install-cliv2.html) | **2.32** | autenticarse con `aws login` sin access keys |
| [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) | 1.100+ | construir y desplegar el backend |

---

## Crear un usuario IAM

Nunca uses las credenciales del usuario root de tu cuenta AWS (el email con el que te registraste).
Crea un usuario IAM específico para este proyecto:

1. En la consola AWS, busca el servicio **IAM**.
2. Ve a **Users → Create user**.
3. Nombre: `asisteia-dev`. Marca **Provide user access to the AWS Management Console** solo si quieres que ese usuario pueda entrar a la consola; para la terminal no es necesario.
4. En permisos, elige **Attach policies directly** y agrega:
   - `AWSLambda_FullAccess`
   - `AmazonDynamoDBFullAccess`
   - `AmazonAPIGatewayAdministrator`
   - `AWSCloudFormationFullAccess`
   - `IAMFullAccess`
   - `AmazonBedrockFullAccess`
   - `AmazonS3FullAccess` (SAM necesita S3 para subir el código empaquetado)
5. Termina de crear el usuario. Luego ve a **Security credentials → Create access key**.
6. Elige **Command Line Interface (CLI)** y descarga el archivo `.csv` con las credenciales.

Guarda ese archivo en un lugar seguro. No lo subas a GitHub.

---

## Configuración inicial de AWS CLI

A partir de la versión 2.32, AWS CLI incluye el comando `aws login`, que abre el navegador
y obtiene credenciales temporales sin necesidad de access keys permanentes.

Elige un nombre de perfil local — puede ser cualquier palabra, por ejemplo `mi-perfil` o
`asisteia`. Ese nombre es solo local a tu máquina; no tiene que coincidir con ningún nombre
en AWS. Úsalo de forma consistente en todos los comandos de esta sección.

```bash
aws login --profile TU_PERFIL
```

El navegador abre la consola de AWS. Inicia sesión con tu usuario IAM (no con el root).
Al terminar, la CLI guarda credenciales temporales que se renuevan automáticamente.

Indica la región por defecto para ese perfil:

```bash
aws configure set region us-east-2 --profile TU_PERFIL
```

Verifica que funcione:

```bash
aws sts get-caller-identity --profile TU_PERFIL
```

Debes ver el `UserId` y el `Account` de tu usuario IAM.

### Instalar botocore[crt]

Los scripts de Python (`seed.py`, `reset.py`) usan boto3 con el perfil configurado por
`aws login`. Para que boto3 pueda leer esa sesión necesita el componente CRT:

```bash
pip install "botocore[crt]"
```

Instálalo en el mismo entorno Python donde correrás los scripts.

---

## Habilitar Amazon Bedrock

El modelo Claude Haiku 4.5 puede requerir aprobación de Anthropic antes de usarse.

1. En la consola AWS, busca **Amazon Bedrock**.
2. En el menú izquierdo, ve a **Playgrounds → Chat**.
3. Haz clic en **Select model**, busca **Claude Haiku 4.5** y selecciónalo.
4. Si aparece un aviso de acceso restringido con un enlace a un formulario de Anthropic,
   complétalo (nombre, empresa, caso de uso). La aprobación suele llegar en minutos.
5. Cuando puedas enviar un mensaje en el playground sin errores, el modelo está habilitado.

> Sin este paso, `cerrar-asistencia` lanzará un error de acceso al intentar generar alertas.

---

## Despliegue del backend

### 1. Construir

Desde la carpeta `backend/`:

```bash
cd backend
sam build --profile TU_PERFIL
```

SAM lee `template.yaml`, descarga las dependencias de cada función Lambda y empaqueta todo.
Genera una carpeta `.aws-sam/` automáticamente — no la edites ni la subas a GitHub.

### 2. Desplegar por primera vez

```bash
sam deploy --guided --profile TU_PERFIL
```

SAM te hará varias preguntas. Usa estos valores:

| Pregunta | Respuesta |
|---|---|
| Stack Name | `asisteia` |
| AWS Region | `us-east-2` |
| Confirm changes before deploy | `y` |
| Allow SAM CLI IAM role creation | `y` |
| Disable rollback | `n` |
| AlumnosFunction has no authentication — is this okay? | `y` |
| AsistenciaFunction has no authentication — is this okay? | `y` |
| CerrarAsistenciaFunction has no authentication — is this okay? | `y` |
| AlertasFunction has no authentication — is this okay? | `y` |
| Save arguments to configuration file | `y` |

SAM pregunta por la autenticación porque el API es público. Para esta demo es intencional:
responde `y` en cada caso.

Al terminar, SAM imprime los outputs en pantalla. Copia el valor de `ApiUrl`; lo necesitarás
en el siguiente paso. Tiene este formato:

```
https://xxxxxxxxxx.execute-api.us-east-2.amazonaws.com
```

### 3. Despliegues siguientes

```bash
sam deploy --profile TU_PERFIL
```

SAM usa la configuración guardada en `samconfig.toml` (se crea automáticamente tras el primer deploy).

---

## Cargar datos ficticios

Con el backend desplegado, carga los datos de demo.

Antes de ejecutar los scripts, abre `datos_ficticios/seed.py` y cambia el valor de la
constante `PROFILE` por el nombre del perfil que usaste en `aws login`:

```python
PROFILE = "TU_PERFIL"   # línea cerca del inicio de seed.py
```

`reset.py` importa `PROFILE` directamente desde `seed.py`, así que con cambiar ese
archivo es suficiente para ambos scripts.

```bash
cd datos_ficticios
pip install boto3 "botocore[crt]"
python seed.py
```

El script crea 10 alumnos en 2 cursos (`3°A` y `4°B`) y registra asistencias de los últimos
10 días hábiles con este escenario:

- 3 alumnos con 3 o más ausencias consecutivas → alertas ya generadas (visibles al abrir la demo).
- 1 alumno con exactamente 2 ausencias consecutivas → sin alerta aún; se genera en vivo al
  ejecutar **Cerrar asistencia** durante la demo, lo que muestra Bedrock funcionando en tiempo real.
- El resto con asistencia perfecta o ausencias aisladas.

---

## Despliegue del frontend en AWS Amplify Hosting

El frontend se publica directamente desde la consola de AWS, sin instalar herramientas adicionales.

### 1. Configurar la URL del API

Abre `frontend/app.js` y reemplaza la URL de ejemplo con el valor de `ApiUrl` que copiaste
del output de SAM:

```js
const API_URL = 'https://xxxxxxxxxx.execute-api.us-east-2.amazonaws.com';
```

Guarda el archivo y haz commit + push a tu repositorio de GitHub.

### 2. Conectar Amplify a GitHub

1. En la consola AWS, busca **AWS Amplify**.
2. Haz clic en **Create new app**.
3. Elige **GitHub** como origen y autoriza el acceso a tu repositorio.
4. Selecciona el repositorio `asistente_ia` y la rama `main`.
5. En **App settings**, cambia el directorio raíz a `frontend/`.
6. Haz clic en **Save and deploy**.

Amplify construye y publica el frontend automáticamente. Al terminar entrega una URL pública
del tipo `https://main.xxxxxxxxxx.amplifyapp.com`. Cada vez que hagas push a `main`,
Amplify redespliega el frontend solo.

---

## Uso de la demo

1. Abre la URL de Amplify en el navegador.
2. `index.html` muestra la lista de alumnos con sus códigos QR.
3. Para registrar presencia, escanea el QR con la cámara de tu celular **o**, si estás
   en la demo desde el navegador, haz clic directamente sobre el QR (esto es un atajo
   solo para demostración; en un aula real se usaría siempre la cámara).
4. Cuando termines de registrar, haz clic en **Cerrar asistencia** → marca ausentes y
   genera alertas con IA para quienes superan el umbral de ausencias.
5. Abre `alertas.html` → verás las alertas con el mensaje redactado por Bedrock y el
   resumen de ausentismo por curso.

---

## Variables de entorno

Configuradas en `template.yaml`. Puedes cambiarlas sin tocar el código Python:

| Variable | Valor por defecto |
|---|---|
| `ALUMNOS_TABLE` | `Alumnos` |
| `ASISTENCIAS_TABLE` | `Asistencias` |
| `ALERTAS_TABLE` | `Alertas` |
| `BEDROCK_MODEL_ID` | `global.anthropic.claude-haiku-4-5-20251001-v1:0` |
| `AUSENCIAS_UMBRAL` | `3` |
| `TZ` | `America/Lima` |
| `ANALISIS_TABLE` | `Analisis` |

---

## Estructura del proyecto

```
asistente_ia/
├── frontend/
│   ├── index.html          # panel de asistencia + escaneo QR
│   ├── alertas.html        # alertas + resumen por curso
│   └── app.js              # lógica JS compartida
├── backend/
│   ├── template.yaml       # infraestructura SAM completa
│   ├── alumnos/
│   │   └── app.py
│   ├── asistencia/
│   │   └── app.py
│   ├── cerrar_asistencia/
│   │   └── app.py
│   ├── analisis/
│   │   └── app.py
│   └── alertas/
│       └── app.py
├── datos_ficticios/
│   └── seed.py
└── README.md
```

---

## Mejoras futuras

Funcionalidades no implementadas en la demo pero recomendadas para un entorno real:

**Soporte de niveles educativos (inicial, primaria, secundaria)**
El sistema actual trata todos los cursos de forma uniforme. En un colegio real, los cursos
pertenecen a niveles distintos con reglas propias: umbrales de asistencia diferentes, ciclos
de alerta independientes y coordinadores distintos por nivel. Una implementación recomendada:

- Agregar un campo `nivel` al ítem de cada alumno en DynamoDB
  (`"inicial"`, `"primaria"`, `"secundaria"`).
- Parametrizar `AUSENCIAS_UMBRAL` por nivel mediante una tabla de configuración en DynamoDB
  o variables de entorno adicionales (`UMBRAL_PRIMARIA`, `UMBRAL_SECUNDARIA`, etc.).
- Extender el filtro de `POST /analisis` para aceptar `{"nivel": "primaria"}`, además de
  grado y sección, de modo que los coordinadores puedan ver el análisis de su nivel
  sin mezclar datos con otros.
- Mostrar el nivel en el frontend como un tercer nivel de agrupación en el resumen por curso.

**Edición de asistencias por personal autorizado**
El sistema actual solo permite registrar presencia el día de hoy. En un colegio real puede
ser necesario corregir errores (alumno marcado ausente por error del sistema, justificación
médica tardía, etc.). Una implementación recomendada:

- Agregar un endpoint `PATCH /asistencia/{alumno_id}/{fecha}` que permita modificar un
  registro existente.
- Exigir un campo `motivo` obligatorio (texto libre) y un campo `modificado_por` que
  identifique al personal que realizó el cambio.
- Proteger ese endpoint con autenticación (Amazon Cognito) y autorización por rol: solo
  usuarios con rol `director` o `secretaria` podrían modificar registros de días anteriores;
  los profesores solo podrían registrar el día actual.
- Guardar un historial de modificaciones en una tabla `HistorialAsistencias` con el valor
  anterior, el nuevo valor, el motivo y el timestamp, para auditoría.

---

## Eliminar todos los recursos de AWS

Cuando ya no necesites la demo, borra todo para evitar costos:

```bash
cd backend
sam delete --profile TU_PERFIL
```

SAM elimina el stack completo: Lambdas, API Gateway, tablas DynamoDB y roles IAM.
Para el frontend, ve a la consola de Amplify, abre tu app y elige **Actions → Delete app**.
