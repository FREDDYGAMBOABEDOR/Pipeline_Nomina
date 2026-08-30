# Pipeline ETL con Machine Learning para Nómina

Este proyecto responde a dos preguntas sobre la nómina de una empresa:
**¿cuánto va a costar el próximo mes?** (modelo de predicción) y **¿qué
pagos deberían revisarse porque se ven raros?** (modelo de detección de
anomalías). Para responderlas de forma confiable, los datos pasan por un
pipeline de 5 etapas encadenadas, cada una con una entrada y una salida
claras, así cualquiera puede ejecutar o revisar un solo tramo sin tener
que entender el resto.

Los datos son sintéticos pero siguen reglas reales de la legislación
laboral ecuatoriana: décimo tercer y décimo cuarto sueldo, fondos de
reserva, aporte personal (9.45 %) y aporte patronal (11.15 %).

```
Ingesta → Validación → Carga (Pentaho) → Modelos → Reporte
```

## ¿Por qué está armado así?

| Etapa | Qué hace | Por qué existe |
|---|---|---|
| **Ingesta** | Lee el CSV y lo convierte a JSON, un registro por línea. | Simula que la nómina llega de un sistema externo cuyos nombres de columna no controlamos. Un diccionario de mapeo (`config/mapeo_columnas.json`) traduce esos nombres a los canónicos, sin tocar código. |
| **Validación** | Revisa cada registro en 4 dimensiones: completitud, exactitud aritmética, consistencia normativa (9.45 % del aporte) y oportunidad (fechas no futuras). | Antes de guardar cualquier dato en la base, hay que saber si es confiable. Separa lo que pasa ("conformes") de lo que no ("observados"), con el motivo de cada rechazo. |
| **Carga** | Lleva el CSV validado a PostgreSQL con Pentaho Data Integration (Spoon). | Es la herramienta ETL estándar de la industria para este tipo de carga por lotes; separa "leer y transformar" de "qué se hace con la base" (un job con manejo explícito de errores, ver más abajo). |
| **Modelos** | Corren sobre las vistas de PostgreSQL, no sobre los CSV. | Así siempre entrenan con el dato ya limpio y reconciliado, nunca con una copia vieja. |
| **Reporte** | Arma un HTML de un solo archivo con gráficos incrustados. | Se puede abrir en cualquier navegador y enviar por correo sin depender de que el destinatario tenga Python o acceso a la base. |

Un utilitario adicional, `src/ingesta/simular_origen_externo.py`, no es
una etapa del pipeline: solo renombra columnas de
`datos/validacion/nomina_anom.csv` para producir un CSV de entrada
realista (`datos/origen/nomina_externa.csv`), como si viniera de un ERP
con su propia nomenclatura. En producción ese archivo lo entregaría el
sistema origen directamente.

## Requisitos

- Python 3.11+
- Un servidor PostgreSQL al que puedas conectarte (local, en Docker, o uno
  compartido donde tengas permiso para crear una base nueva — ver más
  abajo)
- Pentaho Data Integration / Spoon, solo si vas a correr la carga por ahí
  en vez del loader provisional de Python

## Instalación

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements/requirements.txt
```

## Base de datos

### 1. Credenciales

Copia `config/config.example.ini` a `config/config.ini` y completa
host/puerto/usuario/password. Ese archivo nunca se sube al repositorio
(está en `.gitignore`). También puedes usar variables de entorno con
prefijo `NOMINA_DB_` (`NOMINA_DB_HOST`, `NOMINA_DB_PORT`,
`NOMINA_DB_DBNAME`, `NOMINA_DB_USER`, `NOMINA_DB_PASSWORD`) — si están
definidas, ganan sobre lo que diga `config.ini`. Esto es lo que usa
también la conexión `nomina_pg` de Pentaho (ver
`etl_pdi/config/db_connection.md`), así que basta con exportarlas una vez
antes de abrir Spoon o correr Python.

### 2. Crear el esquema

El pipeline nunca crea tablas por sí solo: hay que aplicar el modelo de
datos una vez, en este orden (cada script depende del anterior):

```bash
psql -h <host> -p <puerto> -U <usuario> -d <basededatos> -f sql/01_ddl.sql
psql -h <host> -p <puerto> -U <usuario> -d <basededatos> -f sql/02_validaciones.sql
psql -h <host> -p <puerto> -U <usuario> -d <basededatos> -f sql/03_vistas_analiticas.sql
```

### 3. Si no tienes un servidor a mano

Opción rápida y descartable, en un puerto libre (ajusta `5433` si ya usas
ese puerto):

```bash
docker run -d --name pipeline_nomina_pg \
  -e POSTGRES_USER=nomina_app -e POSTGRES_PASSWORD=nomina_dev_pw \
  -e POSTGRES_DB=nomina_pipeline -p 5433:5432 postgres:16
```

Si ya tienes un Postgres compartido corriendo (por ejemplo uno que usas
con pgAdmin para otros proyectos) y quieres que este proyecto viva ahí en
vez de en un contenedor aparte, basta con crear un rol y una base nuevos
sin tocar nada de lo existente:

```sql
CREATE ROLE nomina_app LOGIN PASSWORD 'nomina_app';
CREATE DATABASE nomina_pipeline OWNER nomina_app;
```

y después aplicar el DDL del paso 2 contra esa base.

## Ejecución

```bash
./run_all.sh
```

Corre las 5 etapas en orden (más el utilitario de simulación de origen) y
deja el reporte final en `salidas/reporte/reporte_nomina.html`. Cada etapa
también se puede correr suelta, por ejemplo para depurar un paso
puntual:

```bash
source .venv/bin/activate
export PYTHONPATH=src
python src/validacion/reglas_calidad.py
```

### Cómo saber si la carga funcionó

Después de correr la carga (por Python o por Spoon), tres cosas deberían
cumplirse siempre:

```sql
-- 1. No deberia haber duplicados en fact_nomina
SELECT * FROM v_check_duplicados_fact;   -- debe devolver 0 filas

-- 2. Lo que entro a staging debe coincidir con lo que quedo en fact
SELECT * FROM v_auditoria_carga ORDER BY id_ejecucion DESC LIMIT 1;

-- 3. La ultima corrida debe estar marcada 'ok', sin errores
SELECT * FROM log_ejecucion ORDER BY id_ejecucion DESC LIMIT 1;
```

Si usas Spoon y ves un error `Could not open a browser` /
`SWTError: No more handles` al arrancar: es solo un aviso cosmético de la
interfaz (Spoon intenta detectar un navegador para telemetría/updates y
no lo encuentra en el sistema); no afecta la transformación ni el job.

## Estructura del pipeline

| Capa | Script | Entrada | Salida |
|---|---|---|---|
| Ingesta | `src/ingesta/adaptador.py` | `datos/origen/*.csv` (nomenclatura variable) + `config/mapeo_columnas.json` | `datos/intermedio/nomina_ingesta.jsonl` |
| Validación | `src/validacion/reglas_calidad.py` | el JSONL de ingesta | `datos/intermedio/conformes.csv`, `observados.csv`, `salidas/metricas/informe_calidad.json` |
| Carga | `src/carga/loader_provisional.py` (provisional) / Pentaho Spoon (definitivo, ver `etl_pdi/`) | `conformes.csv` | tablas `staging_nomina`, `dim_*`, `fact_nomina` en PostgreSQL |
| Modelos | `src/modelos/prediccion.py`, `src/modelos/deteccion.py` | vistas `v_features_prediccion`, `v_features_deteccion` | tablas `predicciones`, `resultados_deteccion`; `salidas/metricas/metricas_*.json` |
| Reporte | `src/reporte/generar_reporte.py` | vistas + JSON de métricas | `salidas/reporte/reporte_nomina.html` |

Cada etapa registra su ejecución en `salidas/metricas/log_ejecucion.jsonl`
y, desde la etapa de carga en adelante, también en la tabla
`log_ejecucion` de PostgreSQL — así queda trazabilidad de cuándo corrió
cada cosa, cuántos registros procesó y si terminó bien o con error.

## Sobre la capa de Carga

El diseño final usa Pentaho Data Integration (Spoon): `etl_pdi/t_abrir_log.ktr`,
`etl_pdi/t_carga_nomina.ktr` y `etl_pdi/j_pipeline_nomina.kjb` ya están
construidos (ver `etl_pdi/config/db_connection.md` para el detalle paso a
paso). El job separa "abrir el lote", "cargar", "fusionar a fact" y
"verificar integridad" en pasos distintos, cada uno con salida de éxito y
de error propia, para que un fallo a mitad de camino quede registrado en
vez de dejar la base a medias en silencio.

En paralelo, `src/carga/loader_provisional.py` cumple el mismo contrato
con la base de datos (inserta en `staging_nomina` y llama a la función SQL
`fn_cargar_staging_a_fact`, definida en `sql/02_validaciones.sql`), para
poder probar modelos y reporte de punta a punta sin depender de tener
Spoon abierto.

## Idempotencia

"Idempotente" aquí quiere decir: correr el pipeline varias veces con los
mismos datos de entrada siempre deja la base en el mismo estado, nunca
duplica ni acumula basura de corridas anteriores. Dos mecanismos distintos
lo garantizan, según qué representa cada tabla:

- **Tablas que acumulan estado por clave** (`fact_nomina`, `dim_empleado`,
  `dim_tiempo`, `predicciones`): tienen una restricción `UNIQUE` sobre su
  clave natural y toda escritura usa `INSERT ... ON CONFLICT DO UPDATE`.
  Si una fila ya existe, se actualiza en lugar de duplicarse.
- **`resultados_deteccion`**: no es un historial, es la foto vigente de
  alertas — se recalcula completa en cada corrida de
  `src/modelos/deteccion.py`. Por eso esa tabla se vacía
  (`TRUNCATE ... RESTART IDENTITY`) al inicio de cada corrida, antes de
  insertar el conjunto de alertas actual. Sin este paso, una alerta que
  ya no aplica (por ejemplo, porque se recalibró el modelo) se quedaría
  huérfana en la tabla para siempre en vez de desaparecer.
- `staging_nomina` se trunca al inicio de cada carga: es una zona de
  aterrizaje transitoria para el lote en curso, no un histórico. La
  trazabilidad de cargas pasadas no depende de ella: vive en
  `log_ejecucion` (que sí crece en cada corrida, es la bitácora) y en
  `fact_nomina.id_ejecucion` (qué corrida escribió cada fila por última
  vez).

## Reproducibilidad

Semilla fija `20260826` (`config/config.ini`, sección `[pipeline]`), usada
por el modelo de detección (Isolation Forest). El modelo de predicción usa
regresión lineal, que no tiene aleatoriedad propia. Con los mismos datos
de entrada y la misma semilla, dos corridas del pipeline producen
exactamente las mismas métricas y las mismas alertas.

## Restricciones del proyecto

- Las alertas del modelo de detección son solo para revisión humana; nunca
  se generan conclusiones automáticas sobre una persona (ver aviso
  explícito en el reporte HTML).
- No se usan variables sensibles (género, etnia, u otras) en ningún
  modelo; ni siquiera existen en el modelo de datos.
