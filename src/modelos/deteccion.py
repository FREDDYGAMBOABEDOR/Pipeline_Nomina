"""
Capa 4b - Modelo de deteccion de anomalias (hibrido, 2 capas).

Las alertas que produce este modulo son EXCLUSIVAMENTE para revision humana.
No se generan ni se registran conclusiones sobre el desempeno o la conducta
de ninguna persona: cada alerta es una senal de "revisar el dato de origen",
no un veredicto. No se usan variables sensibles (genero, etnia, etc.) en
ningun paso -- estas ni siquiera existen en el modelo de datos del proyecto.

Capa 1 - reglas deterministas sobre lo estructural, calculadas sobre TODO lo
que llego de la ingesta (no solo lo que paso validacion), porque un registro
duplicado o con el aporte mal calculado es en si mismo el hallazgo, exista o
no ese registro despues en el almacen depurado:
    - duplicados de empleado_id + periodo
    - pagos con dias_laborados = 0
    - aporte_personal inconsistente con la materia gravada (9.45%, tolerancia $1)

Estas formulas son deliberadamente las mismas que usa la capa de Validacion
(src/validacion/reglas_calidad.py): el CLAUDE.md pide que ambas capas
evaluen lo mismo de forma independiente (validacion decide que se carga al
almacen; deteccion decide que se alerta para revision), asi que no se
reutiliza el archivo de observados de validacion, se vuelve a calcular sobre
la poblacion completa.

Capa 2 - Isolation Forest sobre 3 variables derivadas (ratio de extras sobre
sueldo base, desvio respecto de la media de su categoria, desvio respecto de
su propio historico), leidas de la vista v_features_deteccion (esta si opera
solo sobre fact_nomina, el almacen ya depurado, porque es ahi donde tiene
sentido una comparacion estadistica). contamination se fija por encima de la
tasa de anomalia esperada a proposito, para priorizar sensibilidad sobre
precision como pide el enunciado: es preferible una alerta de mas que un
pago irregular que nadie revisa.

La comparacion contra la verdad fundamental (datos/validacion/nomina_anom.csv)
es un paso de EVALUACION exclusivo de este entorno de tesis con datos
sinteticos; en produccion esa columna no existe y este paso se omite.
"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler
from sqlalchemy import text

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from comun.bitacora import registrar_etapa
from comun.configuracion import cargar_config, obtener_engine, obtener_semilla

RAIZ = Path(__file__).resolve().parents[2]
INGESTA_JSONL = RAIZ / "datos" / "intermedio" / "nomina_ingesta.jsonl"
GROUND_TRUTH_CSV = RAIZ / "datos" / "validacion" / "nomina_anom.csv"
METRICAS_PATH = RAIZ / "salidas" / "metricas" / "metricas_deteccion.json"

TASA_APORTE_PERSONAL = 0.0945
TOLERANCIA_NORMATIVA = 1.00
CONTAMINATION_ISOLATION_FOREST = 0.015  # a proposito por encima de la tasa real, ver docstring


def cargar_poblacion_ingesta() -> pd.DataFrame:
    registros = []
    with INGESTA_JSONL.open(encoding="utf-8") as f:
        for linea in f:
            registros.append(json.loads(linea))
    return pd.DataFrame(registros)


def regla_duplicados(df: pd.DataFrame) -> pd.DataFrame:
    conteo = df.groupby(["empleado_id", "periodo"]).size().rename("n").reset_index()
    duplicados = conteo[conteo["n"] > 1][["empleado_id", "periodo"]]
    alertas = duplicados.copy()
    alertas["regla_o_variable"] = "duplicado_empleado_periodo"
    alertas["motivo"] = "Mas de un registro de nomina para el mismo empleado y periodo."
    return alertas


def regla_dias_cero(df: pd.DataFrame) -> pd.DataFrame:
    filtro = df["dias_laborados"] == 0
    alertas = df.loc[filtro, ["empleado_id", "periodo"]].copy()
    alertas["regla_o_variable"] = "dias_laborados_cero"
    alertas["motivo"] = "Pago registrado con 0 dias laborados en el periodo."
    return alertas


def regla_aporte_inconsistente(df: pd.DataFrame) -> pd.DataFrame:
    materia_gravada = (
        df["sueldo_proporcional"] + df["valor_suplementarias"] + df["valor_extraordinarias"]
    )
    esperado = materia_gravada * TASA_APORTE_PERSONAL
    filtro = (esperado - df["aporte_personal"]).abs() > TOLERANCIA_NORMATIVA
    alertas = df.loc[filtro, ["empleado_id", "periodo"]].copy()
    alertas["regla_o_variable"] = "aporte_personal_inconsistente"
    alertas["motivo"] = "aporte_personal no corresponde al 9.45% de la materia gravada (tolerancia $1)."
    return alertas


def capa_reglas(df_poblacion: pd.DataFrame) -> pd.DataFrame:
    partes = [
        regla_duplicados(df_poblacion),
        regla_dias_cero(df_poblacion),
        regla_aporte_inconsistente(df_poblacion),
    ]
    alertas = pd.concat(partes, ignore_index=True)
    alertas["capa"] = "regla"
    alertas["score_anomalia"] = np.nan
    return alertas


def capa_modelo(engine, semilla: int) -> tuple[pd.DataFrame, int]:
    with engine.begin() as conn:
        df = pd.read_sql(text("SELECT * FROM v_features_deteccion"), conn)

    features = ["ratio_extras_sobre_base", "desvio_categoria", "desvio_historico"]
    df[features] = df[features].fillna(0.0)

    X = StandardScaler().fit_transform(df[features])
    modelo = IsolationForest(
        n_estimators=200,
        contamination=CONTAMINATION_ISOLATION_FOREST,
        random_state=semilla,
    )
    etiquetas = modelo.fit_predict(X)  # -1 = atipico
    scores = modelo.decision_function(X)  # mas negativo = mas atipico

    df["es_atipico"] = etiquetas == -1
    df["score_anomalia"] = scores

    alertas = df.loc[df["es_atipico"], ["empleado_id", "periodo", "score_anomalia"]].copy()
    alertas["regla_o_variable"] = "isolation_forest"
    alertas["motivo"] = "Patron atipico en ratio de extras, desvio de categoria y/o desvio historico propio."
    alertas["capa"] = "modelo"
    return alertas, len(df)


def guardar_resultados(engine, alertas: pd.DataFrame, id_ejecucion: int) -> None:
    # resultados_deteccion representa el conjunto VIGENTE de alertas, no una
    # bitacora historica: se recalcula completo en cada corrida (reglas +
    # modelo sobre la poblacion entera), asi que primero se limpia la tabla
    # y luego se inserta el conjunto actual. Sin este TRUNCATE, una alerta
    # de isolation_forest de una corrida anterior (p.ej. con otra calibracion
    # de contamination) queda huerfana para siempre, porque el ON CONFLICT
    # solo actualiza las claves que la corrida actual vuelve a producir.
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE resultados_deteccion RESTART IDENTITY"))

    upsert = text("""
        INSERT INTO resultados_deteccion
            (empleado_id, periodo, capa, regla_o_variable, score_anomalia, motivo, id_ejecucion)
        VALUES
            (:empleado_id, :periodo, :capa, :regla_o_variable, :score_anomalia, :motivo, :id_ejecucion)
        ON CONFLICT (empleado_id, periodo, capa, regla_o_variable) DO UPDATE SET
            score_anomalia = EXCLUDED.score_anomalia,
            motivo = EXCLUDED.motivo,
            id_ejecucion = EXCLUDED.id_ejecucion,
            fecha_deteccion = now()
    """)
    with engine.begin() as conn:
        for fila in alertas.itertuples():
            conn.execute(upsert, {
                "empleado_id": fila.empleado_id,
                "periodo": fila.periodo,
                "capa": fila.capa,
                "regla_o_variable": fila.regla_o_variable,
                "score_anomalia": None if pd.isna(fila.score_anomalia) else float(fila.score_anomalia),
                "motivo": fila.motivo,
                "id_ejecucion": id_ejecucion,
            })


def evaluar_contra_verdad_fundamental(alertas: pd.DataFrame, df_poblacion: pd.DataFrame) -> dict:
    """Solo para el entorno de tesis: nomina_anom.csv trae la verdad fundamental
    de las 73 anomalias inyectadas. Se compara a nivel de clave
    (empleado_id, periodo) porque un registro duplicado comparte la clave del
    original."""
    verdad = pd.read_csv(GROUND_TRUTH_CSV, dtype={"anio": int, "mes": int})
    claves_anomalas = set(
        map(tuple, verdad.loc[verdad["es_anomalia"] == 1, ["empleado_id", "periodo"]].values)
    )
    tipo_por_clave = {}
    for _, fila in verdad.loc[verdad["es_anomalia"] == 1].iterrows():
        tipo_por_clave.setdefault((fila["empleado_id"], fila["periodo"]), fila["tipo_anomalia"])

    universo = set(map(tuple, df_poblacion[["empleado_id", "periodo"]].drop_duplicates().values))
    claves_alertadas = set(map(tuple, alertas[["empleado_id", "periodo"]].drop_duplicates().values))

    tp = len(claves_alertadas & claves_anomalas)
    fp = len(claves_alertadas - claves_anomalas)
    fn = len(claves_anomalas - claves_alertadas)
    tn = len(universo - claves_alertadas - claves_anomalas)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    sensibilidad = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * sensibilidad / (precision + sensibilidad)) if (precision + sensibilidad) else 0.0

    desglose_tipo = {}
    for clave, tipo in tipo_por_clave.items():
        desglose_tipo.setdefault(tipo, {"total": 0, "detectadas": 0})
        desglose_tipo[tipo]["total"] += 1
        if clave in claves_alertadas:
            desglose_tipo[tipo]["detectadas"] += 1
    for tipo, c in desglose_tipo.items():
        c["sensibilidad"] = round(c["detectadas"] / c["total"], 4) if c["total"] else 0.0

    return {
        "universo_claves": len(universo),
        "claves_anomalas_verdad_fundamental": len(claves_anomalas),
        "claves_alertadas": len(claves_alertadas),
        "matriz_confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "precision": round(precision, 4),
        "sensibilidad": round(sensibilidad, 4),
        "f1": round(f1, 4),
        "desglose_por_tipo_anomalia": desglose_tipo,
    }


def main():
    parser = argparse.ArgumentParser(description="Modelo hibrido de deteccion de anomalias")
    parser.add_argument("--metricas", type=Path, default=METRICAS_PATH)
    parser.add_argument("--evaluar", action="store_true", default=True,
                         help="Comparar contra la verdad fundamental sintetica (solo tesis)")
    args = parser.parse_args()

    config = cargar_config()
    engine = obtener_engine(config)
    semilla = obtener_semilla(config)

    with registrar_etapa("deteccion", engine=engine) as reg:
        df_poblacion = cargar_poblacion_ingesta()
        alertas_regla = capa_reglas(df_poblacion)
        alertas_modelo, n_scored = capa_modelo(engine, semilla)

        alertas = pd.concat([alertas_regla, alertas_modelo], ignore_index=True)
        guardar_resultados(engine, alertas, reg["id_ejecucion"])

        resumen = {
            "poblacion_evaluada_reglas": len(df_poblacion),
            "poblacion_evaluada_modelo": n_scored,
            "alertas_por_capa_y_regla": alertas.groupby(["capa", "regla_o_variable"]).size().to_dict(),
            "total_alertas": len(alertas),
            "claves_unicas_alertadas": alertas[["empleado_id", "periodo"]].drop_duplicates().shape[0],
        }
        resumen["alertas_por_capa_y_regla"] = {
            f"{c}/{r}": n for (c, r), n in resumen["alertas_por_capa_y_regla"].items()
        }

        if args.evaluar and GROUND_TRUTH_CSV.exists():
            resumen["evaluacion_verdad_fundamental"] = evaluar_contra_verdad_fundamental(alertas, df_poblacion)

        args.metricas.parent.mkdir(parents=True, exist_ok=True)
        with args.metricas.open("w", encoding="utf-8") as f:
            json.dump(resumen, f, ensure_ascii=False, indent=2)

        reg["registros_leidos"] = len(df_poblacion)
        reg["registros_procesados"] = len(alertas)
        reg["registros_error"] = 0
        reg["detalle"] = f"claves_unicas_alertadas={resumen['claves_unicas_alertadas']}"

    print(json.dumps(resumen, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
