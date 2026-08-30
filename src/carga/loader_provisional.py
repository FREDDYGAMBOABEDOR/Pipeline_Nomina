"""
Capa 3 - Carga (stand-in provisional en Python).

En el diseno final esta capa la ejecuta Pentaho Data Integration (Spoon):
una transformacion KTR lee datos/intermedio/conformes.csv e inserta en
staging_nomina, y un job KJB llama a fn_cargar_staging_a_fact() (definida en
sql/02_validaciones.sql) para fusionar ese lote hacia dim/fact de forma
idempotente. Ver etl_pdi/config/db_connection.md.

Este script hace exactamente lo mismo por linea de comandos, para poder
probar de punta a punta (modelos + reporte) mientras la transformacion de
Spoon no esta lista. Es reemplazable 1 a 1: el contrato con la base de datos
(staging_nomina + fn_cargar_staging_a_fact) es el mismo que usara Pentaho.

Nota sobre idempotencia: staging_nomina se trunca al inicio de cada carga
(es una zona de aterrizaje transitoria para el lote en curso, no un
historico). Lo que debe permanecer sin duplicados al repetir la carga es
fact_nomina, y eso lo garantiza fn_cargar_staging_a_fact() vía
ON CONFLICT(empleado_id, periodo). Ejecutar este loader N veces con el mismo
conformes.csv deja fact_nomina con el mismo contenido las N veces. La
trazabilidad de cargas pasadas no depende de staging: vive en log_ejecucion
(conteos por corrida) y en fact_nomina.id_ejecucion (que corrida escribio
cada fila por ultima vez).
"""
import argparse
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from comun.bitacora import registrar_etapa
from comun.configuracion import obtener_engine

RAIZ = Path(__file__).resolve().parents[2]
CONFORMES_DEFAULT = RAIZ / "datos" / "intermedio" / "conformes.csv"

COLUMNAS_STAGING = [
    "periodo", "anio", "mes", "empleado_id", "departamento", "categoria",
    "fecha_ingreso", "meses_antiguedad", "dias_laborados", "sueldo_base",
    "sueldo_proporcional", "horas_suplementarias", "horas_extraordinarias",
    "valor_suplementarias", "valor_extraordinarias", "decimo_tercero",
    "decimo_cuarto", "fondos_reserva", "vacaciones", "total_ingresos",
    "aporte_personal", "otros_descuentos", "total_deducciones",
    "neto_a_pagar", "aporte_patronal", "costo_total",
    "componente_determinista", "componente_variable",
]


def cargar(ruta_conformes: Path, engine) -> dict:
    df = pd.read_csv(ruta_conformes)
    df = df[COLUMNAS_STAGING]

    with registrar_etapa("carga", engine=engine) as reg:
        id_ejecucion = reg["id_ejecucion"]

        # staging_nomina se trunca antes de cada carga: es una zona de
        # aterrizaje transitoria para el lote en curso, no un historico. La
        # trazabilidad de cargas pasadas vive en log_ejecucion (conteos por
        # corrida) y en fact_nomina.id_ejecucion (que corrida escribio cada
        # fila), asi que truncar aqui no pierde auditoria.
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE staging_nomina"))

        df_staging = df.copy()
        df_staging["id_ejecucion"] = id_ejecucion
        df_staging.to_sql("staging_nomina", engine, if_exists="append", index=False)

        with engine.begin() as conn:
            resultado = conn.execute(
                text("SELECT * FROM fn_cargar_staging_a_fact(:id_ejecucion)"),
                {"id_ejecucion": id_ejecucion},
            ).first()

        reg["registros_leidos"] = len(df)
        reg["registros_procesados"] = resultado.hechos_afectados
        reg["registros_error"] = len(df) - resultado.hechos_afectados
        reg["detalle"] = (
            f"empleados_upsert={resultado.empleados_afectados} "
            f"periodos_nuevos={resultado.periodos_afectados} "
            f"hechos_upsert={resultado.hechos_afectados}"
        )

    return {
        "id_ejecucion": id_ejecucion,
        "filas_staging": len(df),
        "empleados_afectados": resultado.empleados_afectados,
        "periodos_afectados": resultado.periodos_afectados,
        "hechos_afectados": resultado.hechos_afectados,
    }


def main():
    parser = argparse.ArgumentParser(description="Carga provisional a PostgreSQL")
    parser.add_argument("--conformes", type=Path, default=CONFORMES_DEFAULT)
    args = parser.parse_args()

    engine = obtener_engine()
    resumen = cargar(args.conformes, engine)
    print(resumen)


if __name__ == "__main__":
    main()
