"""
Capa 4a - Modelo de prediccion de costo laboral.

Predice componente_variable (la parte no determinista del costo, ligada a
horas suplementarias/extraordinarias) a nivel empleado + periodo, usando:
    - rezagos individuales propios: rezago_1 (t-1), rezago_2 (t-2)
    - contexto del departamento: promedio del resto del departamento en el
      mismo periodo (excluye al propio empleado para no filtrar el objetivo
      dentro de su propio predictor)
    - estacionalidad: mes codificado como seno/coseno (evita la discontinuidad
      diciembre->enero de una variable ordinal y no infla la dimensionalidad
      como lo haria un one-hot de 12 categorias)

Particion CRONOLOGICA (nunca aleatoria): se entrena con todos los periodos
anteriores al corte y se evalua en los ultimos periodos. Se compara contra
dos baselines ingenuos: el propio rezago_1 (valor del periodo anterior) y la
media_movil_3 (promedio de los 3 periodos previos) -- ambas ya vienen
calculadas en v_features_prediccion con exactamente la misma definicion que
usa el modelo, para que la comparacion sea justa.

No se fija semilla en este script: LinearRegression no tiene aleatoriedad
(no hay inicializacion, submuestreo ni solver estocastico), asi que ya es
100% reproducible sin necesidad de una. La semilla del proyecto (20260826)
se usa en el modelo de deteccion (Isolation Forest), que si es estocastico.
"""
import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sqlalchemy import text

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from comun.bitacora import registrar_etapa
from comun.configuracion import cargar_config, obtener_engine

RAIZ = Path(__file__).resolve().parents[2]
METRICAS_PATH = RAIZ / "salidas" / "metricas" / "metricas_prediccion.json"

COLUMNAS_FEATURES = [
    "rezago_1", "rezago_2", "media_movil_3", "contexto_departamento",
    "mes_seno", "mes_coseno",
]


def anadir_estacionalidad(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["mes_seno"] = np.sin(2 * np.pi * df["mes"] / 12)
    df["mes_coseno"] = np.cos(2 * np.pi * df["mes"] / 12)
    return df


def mape(y_real, y_pred) -> float:
    y_real = np.asarray(y_real, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    mask = y_real != 0
    if mask.sum() == 0:
        return float("nan")
    return float(np.mean(np.abs((y_real[mask] - y_pred[mask]) / y_real[mask])) * 100)


def calcular_metricas(y_real, y_pred) -> dict:
    return {
        "mae": round(mean_absolute_error(y_real, y_pred), 4),
        "rmse": round(math.sqrt(mean_squared_error(y_real, y_pred)), 4),
        "mape_pct": round(mape(y_real, y_pred), 4),
        "r2": round(r2_score(y_real, y_pred), 4),
    }


def determinar_corte(periodos_ordenados: list, periodo_corte_cfg: str | None) -> str:
    if periodo_corte_cfg:
        return periodo_corte_cfg
    # sin corte explicito: los ultimos 3 periodos distintos son la prueba
    return periodos_ordenados[-3]


def entrenar_y_evaluar(df: pd.DataFrame, periodo_corte: str) -> dict:
    df = anadir_estacionalidad(df)

    # imputacion de contexto_departamento (nulo cuando el empleado es el
    # unico de su departamento en ese periodo): se imputa con la media del
    # propio conjunto de entrenamiento, nunca con informacion del futuro.
    entrenamiento = df[df["periodo"] < periodo_corte]
    prueba = df[df["periodo"] >= periodo_corte]

    media_contexto_train = entrenamiento["contexto_departamento"].mean()
    df["contexto_departamento"] = df["contexto_departamento"].fillna(media_contexto_train)
    entrenamiento = df[df["periodo"] < periodo_corte]
    prueba = df[df["periodo"] >= periodo_corte]

    X_train, y_train = entrenamiento[COLUMNAS_FEATURES], entrenamiento["componente_variable"]
    X_test, y_test = prueba[COLUMNAS_FEATURES], prueba["componente_variable"]

    modelo = LinearRegression()
    modelo.fit(X_train, y_train)
    pred_modelo = modelo.predict(X_test)

    pred_base_rezago = prueba["rezago_1"].values
    pred_base_media3 = prueba["media_movil_3"].values

    metricas = {
        "n_entrenamiento": len(entrenamiento),
        "n_prueba": len(prueba),
        "periodo_corte": periodo_corte,
        "individual": {
            "modelo_regresion_lineal": calcular_metricas(y_test, pred_modelo),
            "baseline_periodo_anterior": calcular_metricas(y_test, pred_base_rezago),
            "baseline_media_3_periodos": calcular_metricas(y_test, pred_base_media3),
        },
    }

    # error sobre el agregado mensual: se compara el total predicho vs el
    # total real por periodo de prueba, que es la magnitud que le interesa
    # a la organizacion (no el error individual empleado por empleado).
    agregados = prueba[["periodo"]].copy()
    agregados["real"] = y_test.values
    agregados["pred_modelo"] = pred_modelo
    agregados["pred_base_rezago"] = pred_base_rezago
    agregados["pred_base_media3"] = pred_base_media3
    agregados_mes = agregados.groupby("periodo").sum(numeric_only=True).reset_index()

    metricas["agregado_mensual"] = {
        "detalle_por_periodo": agregados_mes.round(2).to_dict(orient="records"),
        "modelo_regresion_lineal": calcular_metricas(agregados_mes["real"], agregados_mes["pred_modelo"]),
        "baseline_periodo_anterior": calcular_metricas(agregados_mes["real"], agregados_mes["pred_base_rezago"]),
        "baseline_media_3_periodos": calcular_metricas(agregados_mes["real"], agregados_mes["pred_base_media3"]),
    }

    return {"modelo": modelo, "media_contexto_train": media_contexto_train, "metricas": metricas}


def proyectar_siguiente_periodo(engine, modelo, media_contexto_train: float) -> pd.DataFrame:
    """Construye las features del periodo siguiente al ultimo disponible a
    partir del historial de cada empleado activo, y aplica el modelo."""
    with engine.begin() as conn:
        ultimo_periodo = conn.execute(
            text("SELECT MAX(periodo) FROM fact_nomina")
        ).scalar()

    ultimo_periodo = pd.Timestamp(ultimo_periodo)
    siguiente_periodo = (ultimo_periodo + pd.DateOffset(months=1)).date()

    query = text("""
        SELECT f.empleado_id, f.periodo, de.departamento, f.componente_variable,
               f.componente_determinista
        FROM fact_nomina f
        JOIN dim_empleado de ON de.empleado_sk = f.empleado_sk
        WHERE de.fecha_salida IS NULL OR de.fecha_salida > :ultimo_periodo
        ORDER BY f.empleado_id, f.periodo
    """)
    with engine.begin() as conn:
        historia = pd.read_sql(query, conn, params={"ultimo_periodo": ultimo_periodo.date()})
    historia["periodo"] = pd.to_datetime(historia["periodo"])

    filas = []
    for empleado_id, grupo in historia.groupby("empleado_id"):
        grupo = grupo.sort_values("periodo")
        if grupo["periodo"].max() != ultimo_periodo:
            continue  # el empleado no tiene registro en el ultimo periodo cargado
        ultimos = grupo.tail(3)["componente_variable"].values
        rezago_1 = grupo.iloc[-1]["componente_variable"]
        rezago_2 = grupo.iloc[-2]["componente_variable"] if len(grupo) >= 2 else np.nan
        media_movil_3 = np.mean(ultimos)
        componente_determinista_proy = grupo.iloc[-1]["componente_determinista"]
        filas.append({
            "empleado_id": empleado_id,
            "departamento": grupo.iloc[-1]["departamento"],
            "rezago_1": rezago_1,
            "rezago_2": rezago_2,
            "media_movil_3": media_movil_3,
            "componente_determinista_proyectado": componente_determinista_proy,
        })

    df_proy = pd.DataFrame(filas)
    df_proy["rezago_2"] = df_proy["rezago_2"].fillna(df_proy["rezago_1"])

    # contexto de departamento con el ultimo periodo real (leave-one-out)
    suma_depto = df_proy.groupby("departamento")["rezago_1"].transform("sum")
    n_depto = df_proy.groupby("departamento")["rezago_1"].transform("count")
    df_proy["contexto_departamento"] = np.where(
        n_depto > 1, (suma_depto - df_proy["rezago_1"]) / (n_depto - 1), np.nan
    )
    df_proy["contexto_departamento"] = df_proy["contexto_departamento"].fillna(media_contexto_train)

    df_proy["mes"] = siguiente_periodo.month
    df_proy = anadir_estacionalidad(df_proy)

    df_proy["componente_variable_proyectado"] = modelo.predict(df_proy[COLUMNAS_FEATURES])
    df_proy["costo_total_proyectado"] = (
        df_proy["componente_variable_proyectado"] + df_proy["componente_determinista_proyectado"]
    )
    df_proy["periodo_proyectado"] = siguiente_periodo
    return df_proy


def guardar_predicciones(engine, df_proy: pd.DataFrame, id_ejecucion: int) -> None:
    periodo = df_proy["periodo_proyectado"].iloc[0]
    filas_empleado = [
        {
            "empleado_id": r.empleado_id,
            "periodo": periodo,
            "nivel": "empleado",
            "modelo": "regresion_lineal_v1",
            "valor_predicho": round(float(r.componente_variable_proyectado), 2),
            "id_ejecucion": id_ejecucion,
        }
        for r in df_proy.itertuples()
    ]
    total_proyectado = float(df_proy["costo_total_proyectado"].sum())
    fila_agregado = {
        "empleado_id": "AGREGADO",
        "periodo": periodo,
        "nivel": "agregado_mensual",
        "modelo": "regresion_lineal_v1",
        "valor_predicho": round(total_proyectado, 2),
        "id_ejecucion": id_ejecucion,
    }

    upsert = text("""
        INSERT INTO predicciones (empleado_id, periodo, nivel, modelo, valor_predicho, id_ejecucion)
        VALUES (:empleado_id, :periodo, :nivel, :modelo, :valor_predicho, :id_ejecucion)
        ON CONFLICT (empleado_id, periodo, nivel, modelo) DO UPDATE SET
            valor_predicho = EXCLUDED.valor_predicho,
            id_ejecucion = EXCLUDED.id_ejecucion,
            fecha_prediccion = now()
    """)
    with engine.begin() as conn:
        for fila in filas_empleado + [fila_agregado]:
            conn.execute(upsert, fila)


def main():
    parser = argparse.ArgumentParser(description="Modelo de prediccion de costo laboral")
    parser.add_argument("--metricas", type=Path, default=METRICAS_PATH)
    args = parser.parse_args()

    config = cargar_config()
    engine = obtener_engine(config)
    periodo_corte_cfg = config["pipeline"].get("periodo_corte_prueba", "").strip() or None

    with engine.begin() as conn:
        df = pd.read_sql(text("SELECT * FROM v_features_prediccion"), conn)
    df["periodo"] = pd.to_datetime(df["periodo"]).dt.strftime("%Y-%m-%d")
    df = df.dropna(subset=["rezago_1", "rezago_2"]).reset_index(drop=True)

    periodos_ordenados = sorted(df["periodo"].unique())
    periodo_corte = determinar_corte(periodos_ordenados, periodo_corte_cfg)

    with registrar_etapa("prediccion", engine=engine) as reg:
        resultado = entrenar_y_evaluar(df, periodo_corte)
        df_proy = proyectar_siguiente_periodo(engine, resultado["modelo"], resultado["media_contexto_train"])
        guardar_predicciones(engine, df_proy, reg["id_ejecucion"])

        periodo_proyectado = str(df_proy["periodo_proyectado"].iloc[0])
        costo_total_proyectado = float(df_proy["costo_total_proyectado"].sum())

        args.metricas.parent.mkdir(parents=True, exist_ok=True)
        with args.metricas.open("w", encoding="utf-8") as f:
            json.dump(resultado["metricas"], f, ensure_ascii=False, indent=2)

        reg["registros_leidos"] = len(df)
        reg["registros_procesados"] = resultado["metricas"]["n_entrenamiento"] + resultado["metricas"]["n_prueba"]
        reg["registros_error"] = 0
        reg["detalle"] = (
            f"periodo_corte={periodo_corte} "
            f"r2_modelo={resultado['metricas']['individual']['modelo_regresion_lineal']['r2']} "
            f"proyeccion_{periodo_proyectado}={costo_total_proyectado:.2f}"
        )

    print(json.dumps(resultado["metricas"], ensure_ascii=False, indent=2))
    print(
        f"Proyeccion guardada en la tabla 'predicciones' para {periodo_proyectado}: "
        f"costo total ${costo_total_proyectado:,.2f} ({len(df_proy)} empleados). "
        "El reporte (generar_reporte.py) la lee de ahi, no de este JSON."
    )


if __name__ == "__main__":
    main()
