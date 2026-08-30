-- ============================================================================
-- 02_validaciones.sql
-- Fusion idempotente de staging_nomina hacia las dimensiones y la tabla de
-- hechos, mas vistas de auditoria de la carga.
--
-- Decision de diseno: la logica de fusion vive en la base de datos como una
-- funcion PL/pgSQL (fn_cargar_staging_a_fact), no en el codigo Python del
-- loader provisional. Asi, cuando la transformacion de Pentaho Spoon
-- reemplace al loader Python, solo necesita insertar en staging_nomina y
-- llamar a esta misma funcion (via un paso "Execute SQL Script" o un Job
-- Entry) -- la garantia de idempotencia no depende de que herramienta cargo
-- los datos.
-- ============================================================================

CREATE OR REPLACE FUNCTION fn_cargar_staging_a_fact(p_id_ejecucion BIGINT)
RETURNS TABLE (empleados_afectados INTEGER, periodos_afectados INTEGER, hechos_afectados INTEGER)
LANGUAGE plpgsql
AS $$
DECLARE
    v_empleados INTEGER;
    v_periodos INTEGER;
    v_hechos INTEGER;
BEGIN
    -- 1) dim_tiempo: un periodo puede repetirse muchas veces en el lote
    INSERT INTO dim_tiempo (periodo, anio, mes, nombre_mes, trimestre)
    SELECT DISTINCT
        periodo, anio, mes,
        to_char(periodo, 'TMMonth'),
        CEIL(mes / 3.0)::INTEGER
    FROM staging_nomina
    WHERE id_ejecucion = p_id_ejecucion
    ON CONFLICT (periodo) DO NOTHING;
    GET DIAGNOSTICS v_periodos = ROW_COUNT;

    -- 2) dim_empleado tipo 1: el ultimo valor visto en el lote sobreescribe
    INSERT INTO dim_empleado (empleado_id, departamento, categoria, sueldo_base, fecha_ingreso, fecha_actualizacion)
    SELECT DISTINCT ON (empleado_id)
        empleado_id, departamento, categoria, sueldo_base, fecha_ingreso, now()
    FROM staging_nomina
    WHERE id_ejecucion = p_id_ejecucion
    ORDER BY empleado_id, periodo DESC
    ON CONFLICT (empleado_id) DO UPDATE SET
        departamento = EXCLUDED.departamento,
        categoria = EXCLUDED.categoria,
        sueldo_base = EXCLUDED.sueldo_base,
        fecha_ingreso = EXCLUDED.fecha_ingreso,
        fecha_actualizacion = now();
    GET DIAGNOSTICS v_empleados = ROW_COUNT;

    -- 3) fact_nomina: upsert por (empleado_id, periodo) -- clave de idempotencia
    INSERT INTO fact_nomina (
        empleado_sk, tiempo_sk, empleado_id, periodo, meses_antiguedad,
        dias_laborados, sueldo_base, sueldo_proporcional, horas_suplementarias,
        horas_extraordinarias, valor_suplementarias, valor_extraordinarias,
        decimo_tercero, decimo_cuarto, fondos_reserva, vacaciones,
        total_ingresos, aporte_personal, otros_descuentos, total_deducciones,
        neto_a_pagar, aporte_patronal, costo_total, componente_determinista,
        componente_variable, id_ejecucion, fecha_carga
    )
    SELECT
        de.empleado_sk, dt.tiempo_sk, s.empleado_id, s.periodo, s.meses_antiguedad,
        s.dias_laborados, s.sueldo_base, s.sueldo_proporcional, s.horas_suplementarias,
        s.horas_extraordinarias, s.valor_suplementarias, s.valor_extraordinarias,
        s.decimo_tercero, s.decimo_cuarto, s.fondos_reserva, s.vacaciones,
        s.total_ingresos, s.aporte_personal, s.otros_descuentos, s.total_deducciones,
        s.neto_a_pagar, s.aporte_patronal, s.costo_total, s.componente_determinista,
        s.componente_variable, p_id_ejecucion, now()
    FROM staging_nomina s
    JOIN dim_empleado de ON de.empleado_id = s.empleado_id
    JOIN dim_tiempo dt ON dt.periodo = s.periodo
    WHERE s.id_ejecucion = p_id_ejecucion
    ON CONFLICT (empleado_id, periodo) DO UPDATE SET
        empleado_sk = EXCLUDED.empleado_sk,
        tiempo_sk = EXCLUDED.tiempo_sk,
        meses_antiguedad = EXCLUDED.meses_antiguedad,
        dias_laborados = EXCLUDED.dias_laborados,
        sueldo_base = EXCLUDED.sueldo_base,
        sueldo_proporcional = EXCLUDED.sueldo_proporcional,
        horas_suplementarias = EXCLUDED.horas_suplementarias,
        horas_extraordinarias = EXCLUDED.horas_extraordinarias,
        valor_suplementarias = EXCLUDED.valor_suplementarias,
        valor_extraordinarias = EXCLUDED.valor_extraordinarias,
        decimo_tercero = EXCLUDED.decimo_tercero,
        decimo_cuarto = EXCLUDED.decimo_cuarto,
        fondos_reserva = EXCLUDED.fondos_reserva,
        vacaciones = EXCLUDED.vacaciones,
        total_ingresos = EXCLUDED.total_ingresos,
        aporte_personal = EXCLUDED.aporte_personal,
        otros_descuentos = EXCLUDED.otros_descuentos,
        total_deducciones = EXCLUDED.total_deducciones,
        neto_a_pagar = EXCLUDED.neto_a_pagar,
        aporte_patronal = EXCLUDED.aporte_patronal,
        costo_total = EXCLUDED.costo_total,
        componente_determinista = EXCLUDED.componente_determinista,
        componente_variable = EXCLUDED.componente_variable,
        id_ejecucion = EXCLUDED.id_ejecucion,
        fecha_carga = now();
    GET DIAGNOSTICS v_hechos = ROW_COUNT;

    RETURN QUERY SELECT v_empleados, v_periodos, v_hechos;
END;
$$;

COMMENT ON FUNCTION fn_cargar_staging_a_fact IS
'Fusiona un lote de staging_nomina (identificado por id_ejecucion) hacia dim_empleado, dim_tiempo y fact_nomina usando ON CONFLICT. Ejecutarla dos veces con el mismo id_ejecucion deja fact_nomina en el mismo estado (idempotente).';

-- ----------------------------------------------------------------------------
-- Vistas de auditoria de la carga (para el log de la etapa "carga")
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_auditoria_carga AS
SELECT
    s.id_ejecucion,
    COUNT(*) AS filas_staging,
    COUNT(*) FILTER (WHERE f.fact_id IS NOT NULL) AS filas_conciliadas_en_fact
FROM staging_nomina s
LEFT JOIN fact_nomina f
    ON f.empleado_id = s.empleado_id AND f.periodo = s.periodo
GROUP BY s.id_ejecucion
ORDER BY s.id_ejecucion;

COMMENT ON VIEW v_auditoria_carga IS
'Como staging_nomina se trunca al inicio de cada carga, esta vista solo muestra el lote mas reciente: cuantas filas llegaron a staging vs cuantas quedaron conciliadas en fact_nomina (deben coincidir). El historico de cargas anteriores esta en log_ejecucion, no aqui.';

CREATE OR REPLACE VIEW v_check_duplicados_fact AS
SELECT empleado_id, periodo, COUNT(*) AS ocurrencias
FROM fact_nomina
GROUP BY empleado_id, periodo
HAVING COUNT(*) > 1;

COMMENT ON VIEW v_check_duplicados_fact IS
'Debe devolver siempre 0 filas: fact_nomina tiene una restriccion UNIQUE(empleado_id, periodo), esta vista es una verificacion de sanidad explicita para el informe de auditoria.';
