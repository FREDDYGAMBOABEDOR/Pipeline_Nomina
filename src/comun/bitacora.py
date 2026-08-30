"""
Registro de ejecucion comun a las 5 capas del pipeline.

Cada etapa escribe siempre una linea en salidas/metricas/log_ejecucion.jsonl
(no depende de la base de datos, por lo que ingesta y validacion pueden
correr y probarse sin PostgreSQL). Las etapas que ya tienen conexion a la
base de datos (carga en adelante) ademas insertan/actualizan la misma
informacion en la tabla log_ejecucion, para que quede en una sola bitacora
consultable con SQL.

Cuando se pasa engine, la fila en log_ejecucion se crea AL INICIO (estado
'en_curso') para que la etapa de carga pueda leer su propio id_ejecucion
(reg["id_ejecucion"]) y usarlo como llave foranea al insertar en
staging_nomina antes de que la etapa termine. Al salir del bloque, esa misma
fila se actualiza con el resultado final.
"""
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
LOG_JSONL = RAIZ / "salidas" / "metricas" / "log_ejecucion.jsonl"

ETAPAS_VALIDAS = {"ingesta", "validacion", "carga", "prediccion", "deteccion", "reporte"}


@contextmanager
def registrar_etapa(etapa: str, engine=None):
    """Uso:
    with registrar_etapa("ingesta") as reg:
        ...
        reg["registros_leidos"] = 100
        reg["registros_procesados"] = 98
        reg["registros_error"] = 2
        reg["detalle"] = "2 filas sin empleado_id"
    """
    if etapa not in ETAPAS_VALIDAS:
        raise ValueError(f"etapa invalida: {etapa}")

    estado_reg = {
        "registros_leidos": 0,
        "registros_procesados": 0,
        "registros_error": 0,
        "detalle": "",
        "hash_lote": None,
        "id_ejecucion": None,
    }
    inicio = datetime.now(timezone.utc)
    estado = "ok"

    conn_ctx = None
    if engine is not None:
        from sqlalchemy import text

        conn_ctx = engine.begin()
        conn = conn_ctx.__enter__()
        fila = conn.execute(
            text(
                """
                INSERT INTO log_ejecucion (etapa, fecha_inicio, estado)
                VALUES (:etapa, :fecha_inicio, 'en_curso')
                RETURNING id_ejecucion
                """
            ),
            {"etapa": etapa, "fecha_inicio": inicio},
        ).first()
        conn_ctx.__exit__(None, None, None)
        estado_reg["id_ejecucion"] = fila[0]

    try:
        yield estado_reg
    except Exception as exc:
        estado = "error"
        estado_reg["detalle"] = f"{estado_reg.get('detalle', '')} | excepcion: {exc}".strip(" |")
        raise
    finally:
        fin = datetime.now(timezone.utc)
        entrada = {
            "etapa": etapa,
            "fecha_inicio": inicio.isoformat(),
            "fecha_fin": fin.isoformat(),
            "registros_leidos": estado_reg["registros_leidos"],
            "registros_procesados": estado_reg["registros_procesados"],
            "registros_error": estado_reg["registros_error"],
            "estado": estado,
            "hash_lote": estado_reg["hash_lote"],
            "detalle": estado_reg["detalle"],
            "id_ejecucion": estado_reg["id_ejecucion"],
        }
        LOG_JSONL.parent.mkdir(parents=True, exist_ok=True)
        with LOG_JSONL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entrada, ensure_ascii=False) + "\n")

        if engine is not None:
            from sqlalchemy import text

            with engine.begin() as conn:
                if estado_reg["id_ejecucion"] is not None:
                    conn.execute(
                        text(
                            """
                            UPDATE log_ejecucion SET
                                fecha_fin = :fecha_fin,
                                registros_leidos = :registros_leidos,
                                registros_procesados = :registros_procesados,
                                registros_error = :registros_error,
                                estado = :estado,
                                hash_lote = :hash_lote,
                                detalle = :detalle
                            WHERE id_ejecucion = :id_ejecucion
                            """
                        ),
                        entrada,
                    )
                else:
                    conn.execute(
                        text(
                            """
                            INSERT INTO log_ejecucion
                                (etapa, fecha_inicio, fecha_fin, registros_leidos,
                                 registros_procesados, registros_error, estado,
                                 hash_lote, detalle)
                            VALUES
                                (:etapa, :fecha_inicio, :fecha_fin, :registros_leidos,
                                 :registros_procesados, :registros_error, :estado,
                                 :hash_lote, :detalle)
                            """
                        ),
                        entrada,
                    )

        print(
            f"[{etapa}] estado={estado} leidos={entrada['registros_leidos']} "
            f"procesados={entrada['registros_procesados']} "
            f"error={entrada['registros_error']}"
        )
