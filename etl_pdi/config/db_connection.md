# Conexion a PostgreSQL para la transformacion de Pentaho Spoon

`t_abrir_log.ktr`, `t_carga_nomina.ktr` y `j_pipeline_nomina.kjb` ya estan
construidos (no son plantillas vacias) y comparten una conexion embebida
llamada **`nomina_pg`**.

## Datos de conexion: por variable de entorno, no hardcodeados

Siguiendo la misma convencion que usa el resto del pipeline
(`src/comun/configuracion.py`, prefijo `NOMINA_`), la conexion `nomina_pg`
de los tres archivos apunta a variables de Kettle, no a valores fijos:

| Campo de la conexion | Variable |
|---|---|
| Host | `${NOMINA_DB_HOST}` |
| Puerto | `${NOMINA_DB_PORT}` |
| Base de datos | `${NOMINA_DB_DBNAME}` |
| Usuario | `${NOMINA_DB_USER}` |
| Password | `${NOMINA_DB_PASSWORD}` |
| Driver | PostgreSQL (org.postgresql.Driver, ya esta en `lib/postgresql-42.2.5.jar` de la instalacion de Spoon) |

Kettle expone automaticamente las variables de entorno del sistema operativo
como variables `${...}`, asi que basta con **exportarlas antes de abrir
Spoon/Kitchen/Pan** (mismos nombres que usa la parte Python del pipeline):

```bash
export NOMINA_DB_HOST=localhost
export NOMINA_DB_PORT=5432
export NOMINA_DB_DBNAME=nomina_pipeline
export NOMINA_DB_USER=nomina_app
export NOMINA_DB_PASSWORD=nomina_app # el que ya usaste para probar tu conexion

./spoon.sh   # o kitchen.sh / pan.sh para correr en linea de comandos
```

Si ya tenias otra conexion creada a mano en Spoon con otro nombre o con
valores literales: no hace falta reconciliarla, simplemente en el arbol
**View > Database connections** vas a ver `nomina_pg` (la que cargaron estos
archivos). Si prefieres no usar variables de entorno, edita esa conexion y
reemplaza los `${NOMINA_DB_*}` por los valores literales que ya te
funcionaron.

## Entrada de la transformacion (KTR)

El CSV validado y listo para cargar es:

```
datos/intermedio/conformes.csv
```

Columnas (ya en nombres canonicos, ver `sql/01_ddl.sql`): periodo, anio, mes,
empleado_id, departamento, categoria, fecha_ingreso, meses_antiguedad,
dias_laborados, sueldo_base, sueldo_proporcional, horas_suplementarias,
horas_extraordinarias, valor_suplementarias, valor_extraordinarias,
decimo_tercero, decimo_cuarto, fondos_reserva, vacaciones, total_ingresos,
aporte_personal, otros_descuentos, total_deducciones, neto_a_pagar,
aporte_patronal, costo_total, componente_determinista, componente_variable.

## Como quedaron construidos los tres archivos

Se opto por **tres pasos separados** (dos transformaciones + el job que las
orquesta) en lugar de meter la apertura del log dentro de la misma
transformacion de carga. La razon: una variable de Kettle fijada con
**Set Variables** solo queda visible para pasos de *otra* transformacion (o
para el job padre), no para pasos de la misma transformacion donde se
fijo -- Kettle resuelve los `${...}` de la configuracion de cada paso antes
de que corra ninguna fila. Separar "abrir el lote" de "cargar el lote"
evita ese problema sin necesitar trucos.

### `t_abrir_log.ktr`

1. **Table Input** (paso `Abrir lote de carga`, conexion `nomina_pg`):
   ```sql
   INSERT INTO log_ejecucion (etapa, estado)
   VALUES ('carga', 'en_curso')
   RETURNING id_ejecucion;
   ```
2. **Set Variables** (paso `Fijar ID_EJECUCION`): toma el campo
   `id_ejecucion` de la fila anterior y lo publica como variable de Kettle
   `ID_EJECUCION` con alcance *Valid in the parent job* -- por eso queda
   visible en `j_pipeline_nomina.kjb` y en todo lo que corre despues.

### `t_carga_nomina.ktr`

1. **CSV file input** (`Leer conformes.csv`) apuntando a
   `${Internal.Transformation.Filename.Directory}/../datos/intermedio/conformes.csv`
   (ruta relativa al propio archivo `.ktr`, no a donde se lance Spoon).
2. **Get Variable** (`Adjuntar id_ejecucion`): agrega a cada fila el campo
   `id_ejecucion = ${ID_EJECUCION}` publicado por `t_abrir_log.ktr`.
3. **Table output** (`Cargar staging_nomina`) hacia `staging_nomina`, con
   **Truncate table = Y** (staging_nomina es una zona de aterrizaje
   transitoria del lote en curso, no un historico; ver comentario en
   `sql/01_ddl.sql`), mapeo explicito de los 28 campos del CSV mas
   `id_ejecucion`.

### `j_pipeline_nomina.kjb`

Camino feliz: `START` -> `Abrir log de ejecucion` (corre `t_abrir_log.ktr`)
-> `Cargar staging_nomina` (corre `t_carga_nomina.ktr`) -> `Fusionar
staging a fact` (Execute SQL Script: `SELECT * FROM
fn_cargar_staging_a_fact(${ID_EJECUCION});`, la fusion idempotente
definida en `sql/02_validaciones.sql`) -> `Verificar integridad` ->
`Cerrar log de ejecucion` (`UPDATE log_ejecucion SET fecha_fin = now(),
estado = 'ok', registros_leidos = ..., registros_procesados = ... WHERE
id_ejecucion = ${ID_EJECUCION}`, mismo patron que usa
`src/comun/bitacora.py` en el resto del pipeline).

**Manejo de errores:** cada uno de los tres pasos que puede fallar --
`Cargar staging_nomina`, `Fusionar staging a fact` y `Verificar
integridad` -- tiene dos salidas (hop verde = exito, hop rojo = fallo,
visibles en Spoon). Cualquier fallo converge en `Registrar ERROR` (deja
`log_ejecucion.estado = 'error'` con `fecha_fin` y `detalle`) y de ahi en
`Abortar` (Job Entry tipo `ABORT`, detiene el job con un mensaje). Esto
evita el problema mas comun de estas migraciones: que la transformacion
falle a mitad de camino y el job siga "exitosamente" con datos a medias
sin dejar rastro. `Verificar integridad` es un Job Entry `Evaluate rows in
a table` que corre `SELECT * FROM v_check_duplicados_fact;` (la vista de
`sql/02_validaciones.sql` que debe devolver siempre 0 filas) y solo sigue
por la rama de exito si el conteo es exactamente 0 -- es la misma
comprobacion de idempotencia que se sugiere correr a mano en la seccion
final de este documento, pero ahora automatizada dentro del job.

Puede reemplazar por completo a `src/carga/loader_provisional.py` en
`run_all.sh` -- el contrato con la base de datos (staging_nomina + la
funcion) es identico, asi que los resultados en `fact_nomina` son
equivalentes venga de uno u otro.

### Antes de correrlo en Spoon

- Exporta las variables `NOMINA_DB_*` (ver seccion anterior) o edita a mano
  la conexion `nomina_pg` en **View > Database connections**.
- Abre primero `j_pipeline_nomina.kjb` (no las `.ktr` sueltas) para que el
  flujo completo corra en orden; correr `t_carga_nomina.ktr` solo, sin antes
  correr `t_abrir_log.ktr`, deja `${ID_EJECUCION}` vacio y el `Table Output`
  fallara al insertar `NULL` en una columna `NOT NULL`... en realidad
  `id_ejecucion` de `staging_nomina` si acepta NULL, pero el paso
  `Fusionar staging a fact` fallara porque no hay ninguna fila con ese
  `id_ejecucion` en `log_ejecucion`.
- Ejecutar el job varias veces es seguro: cada corrida crea una fila nueva
  en `log_ejecucion` (bitacora que crece), pero `fact_nomina` se actualiza
  por `ON CONFLICT (empleado_id, periodo)`, asi que no duplica filas.

## Verificacion rapida tras correr la transformacion

```sql
SELECT * FROM v_auditoria_carga ORDER BY id_ejecucion DESC LIMIT 1;
SELECT * FROM v_check_duplicados_fact;  -- debe devolver 0 filas
```
