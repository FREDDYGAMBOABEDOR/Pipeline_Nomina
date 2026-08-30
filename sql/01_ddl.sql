-- ============================================================================
-- 01_ddl.sql
-- Modelo de datos del pipeline de nomina.
--
-- Decisiones de diseno:
--   - Esquema en estrella: dim_empleado y dim_tiempo son dimensiones con
--     clave subrogada (SERIAL); fact_nomina es la tabla de hechos al grano
--     empleado_id + periodo. Esto separa el "quien" y el "cuando" de las
--     medidas monetarias y permite anadir atributos de dimension sin migrar
--     la tabla de hechos.
--   - staging_nomina es la zona de aterrizaje: la carga (hoy un loader
--     Python provisional, a futuro la transformacion de Pentaho Spoon)
--     siempre inserta aqui primero, nunca directo en fact_nomina. Esto
--     desacopla "quien carga" de "como se integra", y permite reprocesar
--     un lote sin tocar los datos ya integrados. Se trunca al inicio de
--     cada carga (zona transitoria del lote en curso, no un historico);
--     la trazabilidad de cargas pasadas vive en log_ejecucion y en
--     fact_nomina.id_ejecucion, no en staging.
--   - Idempotencia: toda tabla de integracion (dim_empleado, dim_tiempo,
--     fact_nomina, resultados_deteccion, predicciones) tiene una restriccion
--     UNIQUE sobre su clave natural. La logica de fusion (02_validaciones.sql)
--     usa INSERT ... ON CONFLICT DO UPDATE, de modo que ejecutar la carga
--     N veces con el mismo lote deja el mismo estado final.
--   - log_ejecucion registra cada corrida de cada etapa (ingesta, validacion,
--     carga, prediccion, deteccion, reporte) con un hash del lote para poder
--     auditar y demostrar que una re-ejecucion no duplica registros.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- log_ejecucion: bitacora transversal a todas las etapas del pipeline
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS log_ejecucion (
    id_ejecucion        BIGSERIAL PRIMARY KEY,
    etapa               VARCHAR(30) NOT NULL
                         CHECK (etapa IN ('ingesta','validacion','carga',
                                           'prediccion','deteccion','reporte')),
    fecha_inicio        TIMESTAMP NOT NULL DEFAULT now(),
    fecha_fin           TIMESTAMP,
    registros_leidos    INTEGER DEFAULT 0,
    registros_procesados INTEGER DEFAULT 0,
    registros_error     INTEGER DEFAULT 0,
    estado              VARCHAR(10) NOT NULL DEFAULT 'en_curso'
                         CHECK (estado IN ('en_curso','ok','error','parcial')),
    hash_lote           VARCHAR(64),
    detalle             TEXT
);

COMMENT ON TABLE log_ejecucion IS
'Bitacora de ejecucion de cada etapa del pipeline. hash_lote identifica el contenido del lote de entrada para poder detectar reprocesos.';

-- ----------------------------------------------------------------------------
-- staging_nomina: zona de aterrizaje del CSV validado (carga PDI / provisional)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS staging_nomina (
    staging_id           BIGSERIAL PRIMARY KEY,
    periodo              DATE NOT NULL,
    anio                 INTEGER NOT NULL,
    mes                  INTEGER NOT NULL,
    empleado_id          VARCHAR(20) NOT NULL,
    departamento         VARCHAR(50),
    categoria            VARCHAR(50),
    fecha_ingreso        DATE,
    meses_antiguedad     INTEGER,
    dias_laborados       INTEGER,
    sueldo_base          NUMERIC(12,2),
    sueldo_proporcional  NUMERIC(12,2),
    horas_suplementarias NUMERIC(10,2),
    horas_extraordinarias NUMERIC(10,2),
    valor_suplementarias NUMERIC(12,2),
    valor_extraordinarias NUMERIC(12,2),
    decimo_tercero       NUMERIC(12,2),
    decimo_cuarto        NUMERIC(12,2),
    fondos_reserva       NUMERIC(12,2),
    vacaciones           NUMERIC(12,2),
    total_ingresos       NUMERIC(12,2),
    aporte_personal      NUMERIC(12,2),
    otros_descuentos     NUMERIC(12,2),
    total_deducciones    NUMERIC(12,2),
    neto_a_pagar         NUMERIC(12,2),
    aporte_patronal      NUMERIC(12,2),
    costo_total          NUMERIC(12,2),
    componente_determinista NUMERIC(12,2),
    componente_variable  NUMERIC(12,2),
    id_ejecucion         BIGINT REFERENCES log_ejecucion(id_ejecucion),
    fecha_carga          TIMESTAMP NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_staging_empleado_periodo
    ON staging_nomina (empleado_id, periodo);

COMMENT ON TABLE staging_nomina IS
'Zona de aterrizaje del CSV validado. Se trunca al inicio de cada carga y solo contiene el lote en curso; la fusion idempotente hacia dim/fact se hace por empleado_id+periodo en fn_cargar_staging_a_fact().';

-- ----------------------------------------------------------------------------
-- dim_empleado
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_empleado (
    empleado_sk       SERIAL PRIMARY KEY,
    empleado_id       VARCHAR(20) NOT NULL UNIQUE,
    departamento      VARCHAR(50),
    categoria         VARCHAR(50),
    sueldo_base       NUMERIC(12,2),
    fecha_ingreso     DATE,
    fecha_salida      DATE,
    fecha_actualizacion TIMESTAMP NOT NULL DEFAULT now()
);

COMMENT ON TABLE dim_empleado IS
'Dimension de empleado, tipo 1 (se sobreescribe el atributo vigente). No incluye variables sensibles (genero, etnia) conforme a la restriccion del proyecto.';

-- ----------------------------------------------------------------------------
-- dim_tiempo
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_tiempo (
    tiempo_sk    SERIAL PRIMARY KEY,
    periodo      DATE NOT NULL UNIQUE,
    anio         INTEGER NOT NULL,
    mes          INTEGER NOT NULL CHECK (mes BETWEEN 1 AND 12),
    nombre_mes   VARCHAR(15) NOT NULL,
    trimestre    INTEGER NOT NULL CHECK (trimestre BETWEEN 1 AND 4)
);

COMMENT ON TABLE dim_tiempo IS
'Dimension de tiempo a nivel de periodo mensual (primer dia del mes).';

-- ----------------------------------------------------------------------------
-- fact_nomina
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fact_nomina (
    fact_id              BIGSERIAL PRIMARY KEY,
    empleado_sk          INTEGER NOT NULL REFERENCES dim_empleado(empleado_sk),
    tiempo_sk            INTEGER NOT NULL REFERENCES dim_tiempo(tiempo_sk),
    empleado_id          VARCHAR(20) NOT NULL,
    periodo              DATE NOT NULL,
    meses_antiguedad     INTEGER,
    dias_laborados       INTEGER CHECK (dias_laborados >= 0),
    sueldo_base          NUMERIC(12,2),
    sueldo_proporcional  NUMERIC(12,2),
    horas_suplementarias NUMERIC(10,2),
    horas_extraordinarias NUMERIC(10,2),
    valor_suplementarias NUMERIC(12,2),
    valor_extraordinarias NUMERIC(12,2),
    decimo_tercero       NUMERIC(12,2),
    decimo_cuarto        NUMERIC(12,2),
    fondos_reserva       NUMERIC(12,2),
    vacaciones           NUMERIC(12,2),
    total_ingresos       NUMERIC(12,2),
    aporte_personal      NUMERIC(12,2),
    otros_descuentos     NUMERIC(12,2),
    total_deducciones    NUMERIC(12,2),
    neto_a_pagar         NUMERIC(12,2),
    aporte_patronal      NUMERIC(12,2),
    costo_total          NUMERIC(12,2),
    componente_determinista NUMERIC(12,2),
    componente_variable  NUMERIC(12,2),
    id_ejecucion         BIGINT REFERENCES log_ejecucion(id_ejecucion),
    fecha_carga          TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_fact_empleado_periodo UNIQUE (empleado_id, periodo)
);

CREATE INDEX IF NOT EXISTS ix_fact_periodo ON fact_nomina (periodo);
CREATE INDEX IF NOT EXISTS ix_fact_empleado ON fact_nomina (empleado_id);

COMMENT ON TABLE fact_nomina IS
'Tabla de hechos al grano empleado_id + periodo. uq_fact_empleado_periodo es la clave de idempotencia usada por ON CONFLICT en la fusion desde staging.';

-- ----------------------------------------------------------------------------
-- resultados_deteccion: salida del modelo hibrido de deteccion de anomalias
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS resultados_deteccion (
    deteccion_id      BIGSERIAL PRIMARY KEY,
    empleado_id       VARCHAR(20) NOT NULL,
    periodo           DATE NOT NULL,
    capa              VARCHAR(10) NOT NULL CHECK (capa IN ('regla','modelo')),
    regla_o_variable  VARCHAR(60) NOT NULL,
    score_anomalia    NUMERIC(10,4),
    motivo            TEXT NOT NULL,
    id_ejecucion      BIGINT REFERENCES log_ejecucion(id_ejecucion),
    fecha_deteccion   TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_deteccion UNIQUE (empleado_id, periodo, capa, regla_o_variable)
);

COMMENT ON TABLE resultados_deteccion IS
'Alertas para revision humana, nunca conclusiones automaticas sobre una persona. Una fila por (empleado, periodo, capa, regla/variable) que disparo la alerta; la union de las dos capas se resuelve leyendo todas las filas del periodo.';

-- ----------------------------------------------------------------------------
-- predicciones: salida del modelo de prediccion de costo laboral
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS predicciones (
    prediccion_id     BIGSERIAL PRIMARY KEY,
    empleado_id       VARCHAR(20) NOT NULL DEFAULT 'AGREGADO',
    periodo           DATE NOT NULL,
    nivel             VARCHAR(20) NOT NULL CHECK (nivel IN ('empleado','agregado_mensual')),
    modelo            VARCHAR(40) NOT NULL,
    valor_predicho    NUMERIC(14,2) NOT NULL,
    valor_real        NUMERIC(14,2),
    id_ejecucion      BIGINT REFERENCES log_ejecucion(id_ejecucion),
    fecha_prediccion  TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_prediccion UNIQUE (empleado_id, periodo, nivel, modelo)
);

COMMENT ON TABLE predicciones IS
'valor_real se completa a posteriori (cuando el periodo real ya se cargo) para poder auditar el error fuera de muestra. empleado_id usa el centinela ''AGREGADO'' cuando nivel = agregado_mensual, porque NULL no es comparable en la restriccion UNIQUE usada para el upsert idempotente.';
