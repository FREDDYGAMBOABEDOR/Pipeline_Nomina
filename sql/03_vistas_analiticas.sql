-- ============================================================================
-- 03_vistas_analiticas.sql
-- Vistas que sirven de insumo directo a los modelos (capa 4). Los modelos en
-- Python no vuelven a calcular rezagos ni promedios de grupo: los leen de aqui,
-- para que la definicion de cada variable derivada este en un solo lugar.
-- ============================================================================

-- ----------------------------------------------------------------------------
-- v_costo_mensual: evolucion del costo laboral agregado por periodo.
-- Insumo del baseline de agregado mensual (prediccion) y del grafico de
-- evolucion mensual (reporte).
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_costo_mensual AS
SELECT
    periodo,
    COUNT(DISTINCT empleado_id) AS empleados_activos,
    SUM(costo_total) AS costo_total_mes,
    SUM(componente_determinista) AS componente_determinista_mes,
    SUM(componente_variable) AS componente_variable_mes
FROM fact_nomina
GROUP BY periodo
ORDER BY periodo;

-- ----------------------------------------------------------------------------
-- v_features_prediccion: variables explicativas para predecir componente_variable
-- a nivel empleado + periodo.
--   - rezago_1 / rezago_2: valor propio de componente_variable en t-1 / t-2
--   - media_movil_3: promedio propio de los 3 periodos anteriores (t-1..t-3)
--     (rezago_1 y media_movil_3 son ademas las dos lineas base a superar)
--   - contexto_departamento: promedio de componente_variable del resto del
--     departamento en el mismo periodo (excluyendo al propio empleado, para
--     no filtrar la variable objetivo dentro de su propio predictor)
--   - mes: estacionalidad
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_features_prediccion AS
WITH base AS (
    SELECT
        f.empleado_id, f.periodo, dt.anio, dt.mes, de.departamento, de.categoria,
        f.meses_antiguedad, f.componente_variable,
        LAG(f.componente_variable, 1) OVER w AS rezago_1,
        LAG(f.componente_variable, 2) OVER w AS rezago_2,
        AVG(f.componente_variable) OVER (
            PARTITION BY f.empleado_id ORDER BY f.periodo
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS media_movil_3,
        SUM(f.componente_variable) OVER (PARTITION BY de.departamento, f.periodo) AS suma_depto_periodo,
        COUNT(*) OVER (PARTITION BY de.departamento, f.periodo) AS n_depto_periodo
    FROM fact_nomina f
    JOIN dim_tiempo dt ON dt.tiempo_sk = f.tiempo_sk
    JOIN dim_empleado de ON de.empleado_sk = f.empleado_sk
    WINDOW w AS (PARTITION BY f.empleado_id ORDER BY f.periodo)
)
SELECT
    empleado_id, periodo, anio, mes, departamento, categoria,
    meses_antiguedad, componente_variable,
    rezago_1, rezago_2, media_movil_3,
    CASE WHEN n_depto_periodo > 1
         THEN (suma_depto_periodo - componente_variable) / (n_depto_periodo - 1)
         ELSE NULL
    END AS contexto_departamento
FROM base;

COMMENT ON VIEW v_features_prediccion IS
'rezago_1 y media_movil_3 duplican a proposito los dos baselines pedidos (periodo anterior y media de 3 periodos), para que el modelo y los baselines se calculen a partir de exactamente la misma definicion.';

-- ----------------------------------------------------------------------------
-- v_features_deteccion: variables derivadas para el modelo de deteccion
-- (capa de reglas + Isolation Forest).
--   - ratio_extras_sobre_base: (suplementarias+extraordinarias) / sueldo_base
--   - desvio_categoria: componente_variable menos el promedio de su categoria
--     en el mismo periodo
--   - desvio_historico: componente_variable menos el promedio historico
--     propio (solo periodos anteriores, no incluye el periodo actual)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_features_deteccion AS
WITH base AS (
    SELECT
        f.empleado_id, f.periodo, de.departamento, de.categoria,
        f.dias_laborados, f.sueldo_base, f.aporte_personal,
        f.valor_suplementarias, f.valor_extraordinarias, f.componente_variable,
        AVG(f.componente_variable) OVER (PARTITION BY de.categoria, f.periodo) AS media_categoria_periodo,
        AVG(f.componente_variable) OVER (
            PARTITION BY f.empleado_id ORDER BY f.periodo
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS media_historica_propia
    FROM fact_nomina f
    JOIN dim_empleado de ON de.empleado_sk = f.empleado_sk
)
SELECT
    empleado_id, periodo, departamento, categoria,
    dias_laborados, sueldo_base, aporte_personal,
    valor_suplementarias, valor_extraordinarias, componente_variable,
    CASE WHEN sueldo_base > 0
         THEN (valor_suplementarias + valor_extraordinarias) / sueldo_base
         ELSE NULL
    END AS ratio_extras_sobre_base,
    componente_variable - media_categoria_periodo AS desvio_categoria,
    CASE WHEN media_historica_propia IS NOT NULL
         THEN componente_variable - media_historica_propia
         ELSE NULL
    END AS desvio_historico
FROM base;

COMMENT ON VIEW v_features_deteccion IS
'desvio_historico es NULL en el primer periodo observado de cada empleado (no hay historia previa); el modelo de deteccion decide como tratar esos casos (p. ej. imputar 0).';
