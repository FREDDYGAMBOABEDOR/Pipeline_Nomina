"""
Capa 5 - Reporte.

Genera un unico archivo HTML autocontenido (graficos incrustados en base64,
sin dependencias externas) con:
    - el costo laboral proyectado del periodo siguiente
    - la lista de registros senalados como anomalos, con su motivo
    - la evolucion del costo por mes
    - la distribucion de anomalias por tipo de regla/variable

El reporte dice explicitamente, en un bloque visible, que las alertas son
para revision humana y no constituyen ninguna conclusion sobre una persona.
"""
import argparse
import base64
import json
from datetime import datetime
from io import BytesIO
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from sqlalchemy import text

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from comun.bitacora import registrar_etapa
from comun.configuracion import cargar_config, obtener_engine

RAIZ = Path(__file__).resolve().parents[2]
METRICAS_PREDICCION = RAIZ / "salidas" / "metricas" / "metricas_prediccion.json"
METRICAS_DETECCION = RAIZ / "salidas" / "metricas" / "metricas_deteccion.json"
INFORME_CALIDAD = RAIZ / "salidas" / "metricas" / "informe_calidad.json"
REPORTE_HTML = RAIZ / "salidas" / "reporte" / "reporte_nomina.html"

# Paleta validada (skill dataviz): orden categorico fijo, nunca ciclado.
COLOR_PRIMARIO = "#2a78d6"       # azul - serie principal (costo real)
COLOR_PROYECCION = "#1c5cab"     # azul mas oscuro - punto proyectado (misma serie)
COLORES_CATEGORICOS = ["#2a78d6", "#008300", "#e87ba4", "#eda100", "#1baf7a", "#eb6834"]
TEXTO_PRIMARIO = "#0b0b0b"
TEXTO_SECUNDARIO = "#52514e"
TEXTO_MUTED = "#898781"
GRIS_GRID = "#e1e0d9"

plt.rcParams.update({
    "font.family": "sans-serif",
    "text.color": TEXTO_PRIMARIO,
    "axes.edgecolor": GRIS_GRID,
    "axes.labelcolor": TEXTO_SECUNDARIO,
    "xtick.color": TEXTO_MUTED,
    "ytick.color": TEXTO_MUTED,
    "axes.grid": True,
    "grid.color": GRIS_GRID,
    "grid.linewidth": 0.8,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def fig_a_base64(fig) -> str:
    buffer = BytesIO()
    fig.savefig(buffer, format="png", dpi=140, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def grafico_evolucion_mensual(df_costo: pd.DataFrame, proyeccion: dict) -> str:
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(df_costo["periodo"], df_costo["costo_total_mes"], color=COLOR_PRIMARIO,
            linewidth=2, marker="o", markersize=4, label="Costo total real")

    if proyeccion:
        ultimo_periodo = df_costo["periodo"].iloc[-1]
        ultimo_valor = df_costo["costo_total_mes"].iloc[-1]
        periodo_proy = pd.Timestamp(proyeccion["periodo"])
        valor_proy = proyeccion["costo_total_proyectado"]
        ax.plot([ultimo_periodo, periodo_proy], [ultimo_valor, valor_proy],
                color=COLOR_PROYECCION, linewidth=2, linestyle="--")
        ax.plot([periodo_proy], [valor_proy], marker="D", markersize=9,
                markerfacecolor="white", markeredgecolor=COLOR_PROYECCION,
                markeredgewidth=2, label="Proyeccion siguiente periodo")
        ax.annotate(f"${valor_proy:,.0f}", (periodo_proy, valor_proy),
                    textcoords="offset points", xytext=(0, 10),
                    ha="center", fontsize=9, color=TEXTO_PRIMARIO)

    ax.set_title("Evolucion del costo laboral total por periodo", loc="left",
                 color=TEXTO_PRIMARIO, fontsize=12, fontweight="bold")
    ax.set_ylabel("Costo total ($)")
    ax.legend(frameon=False, loc="upper left")
    fig.tight_layout()
    return fig_a_base64(fig)


def grafico_distribucion_anomalias(alertas_por_tipo: dict) -> str:
    etiquetas = list(alertas_por_tipo.keys())
    valores = list(alertas_por_tipo.values())
    colores = [COLORES_CATEGORICOS[i % len(COLORES_CATEGORICOS)] for i in range(len(etiquetas))]

    fig, ax = plt.subplots(figsize=(9, 4))
    barras = ax.bar(etiquetas, valores, color=colores, width=0.6)
    for barra, valor in zip(barras, valores):
        ax.annotate(str(valor), (barra.get_x() + barra.get_width() / 2, barra.get_height()),
                    textcoords="offset points", xytext=(0, 4), ha="center",
                    fontsize=9, color=TEXTO_PRIMARIO)
    ax.set_title("Alertas de deteccion por capa y regla/variable", loc="left",
                 color=TEXTO_PRIMARIO, fontsize=12, fontweight="bold")
    ax.set_ylabel("Cantidad de alertas")
    plt.setp(ax.get_xticklabels(), rotation=15, ha="right")
    fig.tight_layout()
    return fig_a_base64(fig)


def tabla_html(df: pd.DataFrame, max_filas: int = None) -> str:
    if max_filas:
        df = df.head(max_filas)
    return df.to_html(index=False, border=0, classes="tabla", na_rep="-")


def construir_html(contexto: dict) -> str:
    return f"""
<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Reporte de Nomina - Pipeline ETL/ML</title>
<style>
  body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif; color:{TEXTO_PRIMARIO};
          background:#f9f9f7; margin:0; padding:0 0 60px 0; }}
  .contenedor {{ max-width: 1000px; margin: 0 auto; padding: 24px; }}
  h1 {{ font-size: 22px; margin-bottom: 4px; }}
  h2 {{ font-size: 17px; margin-top: 40px; border-bottom: 1px solid {GRIS_GRID}; padding-bottom: 6px; }}
  .subtitulo {{ color:{TEXTO_SECUNDARIO}; font-size: 13px; margin-top:0; }}
  .aviso {{ background:#fff7e6; border:1px solid #eda100; border-radius:8px; padding:16px 20px;
            margin: 20px 0; font-size: 14px; }}
  .aviso b {{ display:block; margin-bottom:6px; }}
  .kpis {{ display:flex; gap:16px; flex-wrap:wrap; margin: 16px 0; }}
  .kpi {{ background:white; border:1px solid {GRIS_GRID}; border-radius:10px; padding:16px 20px; min-width:200px; }}
  .kpi .valor {{ font-size: 24px; font-weight:700; color:{COLOR_PRIMARIO}; }}
  .kpi .etiqueta {{ font-size: 12px; color:{TEXTO_SECUNDARIO}; }}
  table.tabla {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
  table.tabla th {{ text-align:left; background:#f0efec; padding:6px 10px; border-bottom:2px solid {GRIS_GRID}; }}
  table.tabla td {{ padding:6px 10px; border-bottom:1px solid {GRIS_GRID}; }}
  .tabla-scroll {{ max-height: 420px; overflow-y: auto; border:1px solid {GRIS_GRID}; border-radius:8px; }}
  img {{ max-width: 100%; }}
  .pie {{ color:{TEXTO_MUTED}; font-size:12px; margin-top:40px; }}
</style>
</head>
<body>
<div class="contenedor">
  <h1>Pipeline ETL con Machine Learning - Nomina</h1>
  <p class="subtitulo">Prediccion de costos laborales y deteccion de pagos anomalos &middot; generado {contexto['fecha_generacion']}</p>

  <div class="aviso">
    <b>Aviso sobre las alertas de deteccion</b>
    Las alertas listadas en este reporte son senales para revision humana de un
    equipo de nomina/auditoria. Ninguna alerta implica, por si sola, una falta o
    una conclusion sobre el desempeno o la conducta de una persona: son
    candidatos a revisar contra el sistema de origen. El modelo no usa variables
    sensibles (genero, etnia, u otras) en ningun calculo.
  </div>

  <h2>Costo laboral proyectado del periodo siguiente</h2>
  <div class="kpis">
    <div class="kpi"><div class="valor">${contexto['proy_costo_total']:,.0f}</div><div class="etiqueta">Costo total proyectado &middot; {contexto['proy_periodo']}</div></div>
    <div class="kpi"><div class="valor">${contexto['proy_componente_variable']:,.0f}</div><div class="etiqueta">Componente variable proyectado</div></div>
    <div class="kpi"><div class="valor">${contexto['proy_componente_determinista']:,.0f}</div><div class="etiqueta">Componente determinista proyectado</div></div>
    <div class="kpi"><div class="valor">{contexto['proy_empleados']}</div><div class="etiqueta">Empleados considerados en la proyeccion</div></div>
  </div>
  <img src="data:image/png;base64,{contexto['grafico_evolucion']}" alt="Evolucion del costo mensual">

  <h2>Desempeno del modelo de prediccion (vs. baselines)</h2>
  <p class="subtitulo">Comparacion en el agregado mensual (lo que interesa a la organizacion), periodo de prueba desde {contexto['periodo_corte']}.</p>
  {contexto['tabla_metricas_prediccion']}

  <h2>Distribucion de anomalias detectadas por tipo</h2>
  <img src="data:image/png;base64,{contexto['grafico_anomalias']}" alt="Distribucion de anomalias por regla">

  <h2>Desempeno del modelo de deteccion</h2>
  <p class="subtitulo">{contexto['nota_evaluacion']}</p>
  {contexto['tabla_metricas_deteccion']}

  <h2>Registros senalados para revision humana ({contexto['total_alertas']})</h2>
  <div class="tabla-scroll">
  {contexto['tabla_alertas']}
  </div>

  <h2>Calidad de datos (capa de validacion)</h2>
  {contexto['tabla_calidad']}

  <p class="pie">
    Pipeline ETL con Machine Learning para Prediccion de Costos Laborales y Deteccion de Pagos Anomalos en Nomina.
    Semilla de reproducibilidad: 20260826. Este reporte no debe usarse como unica fuente para decisiones sobre personas.
  </p>
</div>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="Generar reporte HTML autocontenido")
    parser.add_argument("--salida", type=Path, default=REPORTE_HTML)
    args = parser.parse_args()

    config = cargar_config()
    engine = obtener_engine(config)

    with registrar_etapa("reporte", engine=engine) as reg:
        with engine.begin() as conn:
            df_costo = pd.read_sql(text("SELECT * FROM v_costo_mensual ORDER BY periodo"), conn)
            df_alertas = pd.read_sql(text("""
                SELECT rd.empleado_id, rd.periodo, rd.capa, rd.regla_o_variable,
                       rd.score_anomalia, rd.motivo
                FROM resultados_deteccion rd
                ORDER BY rd.score_anomalia ASC NULLS LAST, rd.periodo DESC
            """), conn)
            df_proyeccion = pd.read_sql(text("""
                WITH agregado AS (
                    SELECT periodo, valor_predicho AS costo_total_proyectado
                    FROM predicciones
                    WHERE nivel = 'agregado_mensual'
                    ORDER BY periodo DESC
                    LIMIT 1
                ),
                empleados AS (
                    SELECT COUNT(*) AS empleados_proyectados,
                           COALESCE(SUM(p.valor_predicho), 0) AS componente_variable_proyectado
                    FROM predicciones p, agregado a
                    WHERE p.nivel = 'empleado' AND p.periodo = a.periodo
                )
                SELECT a.periodo,
                       a.costo_total_proyectado,
                       e.empleados_proyectados,
                       e.componente_variable_proyectado,
                       a.costo_total_proyectado - e.componente_variable_proyectado
                           AS componente_determinista_proyectado
                FROM agregado a, empleados e
            """), conn)
        df_costo["periodo"] = pd.to_datetime(df_costo["periodo"])

        if df_proyeccion.empty:
            raise RuntimeError(
                "La tabla 'predicciones' no tiene ninguna fila con nivel='agregado_mensual'. "
                "Corre src/modelos/prediccion.py antes de generar el reporte."
            )
        fila_proyeccion = df_proyeccion.iloc[0]
        proyeccion = {
            "periodo": str(fila_proyeccion["periodo"]),
            "costo_total_proyectado": float(fila_proyeccion["costo_total_proyectado"]),
            "componente_variable_proyectado": float(fila_proyeccion["componente_variable_proyectado"]),
            "componente_determinista_proyectado": float(fila_proyeccion["componente_determinista_proyectado"]),
            "empleados_proyectados": int(fila_proyeccion["empleados_proyectados"]),
        }

        metricas_pred = json.loads(METRICAS_PREDICCION.read_text(encoding="utf-8"))
        metricas_det = json.loads(METRICAS_DETECCION.read_text(encoding="utf-8"))
        informe_calidad = json.loads(INFORME_CALIDAD.read_text(encoding="utf-8"))

        filas_pred = []
        for nombre, clave in [
            ("Regresion lineal", "modelo_regresion_lineal"),
            ("Baseline: periodo anterior", "baseline_periodo_anterior"),
            ("Baseline: media 3 periodos", "baseline_media_3_periodos"),
        ]:
            m = metricas_pred["agregado_mensual"][clave]
            filas_pred.append({"modelo": nombre, **m})
        tabla_pred = pd.DataFrame(filas_pred)

        ev = metricas_det.get("evaluacion_verdad_fundamental")
        if ev:
            nota_evaluacion = (
                "Evaluado contra la verdad fundamental sintetica de este entorno de tesis "
                "(no disponible en produccion real)."
            )
            mc = ev["matriz_confusion"]
            filas_det = [{
                "precision": ev["precision"], "sensibilidad": ev["sensibilidad"], "f1": ev["f1"],
                "TP": mc["tp"], "FP": mc["fp"], "FN": mc["fn"], "TN": mc["tn"],
            }]
            tabla_det = pd.DataFrame(filas_det)
            tabla_desglose = pd.DataFrame([
                {"tipo_anomalia": t, **v} for t, v in ev["desglose_por_tipo_anomalia"].items()
            ])
            tabla_metricas_deteccion = tabla_html(tabla_det) + "<br>" + tabla_html(tabla_desglose)
        else:
            nota_evaluacion = "Sin verdad fundamental disponible para evaluar en este entorno."
            tabla_metricas_deteccion = "<p>N/D</p>"

        tabla_calidad = tabla_html(pd.DataFrame([informe_calidad["porcentaje_cumplimiento_por_dimension"]]))

        contexto = {
            "fecha_generacion": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "proy_periodo": proyeccion["periodo"],
            "proy_costo_total": proyeccion["costo_total_proyectado"],
            "proy_componente_variable": proyeccion["componente_variable_proyectado"],
            "proy_componente_determinista": proyeccion["componente_determinista_proyectado"],
            "proy_empleados": proyeccion["empleados_proyectados"],
            "grafico_evolucion": grafico_evolucion_mensual(df_costo, proyeccion),
            "grafico_anomalias": grafico_distribucion_anomalias(metricas_det["alertas_por_capa_y_regla"]),
            "tabla_metricas_prediccion": tabla_html(tabla_pred),
            "periodo_corte": metricas_pred["periodo_corte"],
            "nota_evaluacion": nota_evaluacion,
            "tabla_metricas_deteccion": tabla_metricas_deteccion,
            "total_alertas": len(df_alertas),
            "tabla_alertas": tabla_html(df_alertas),
            "tabla_calidad": tabla_calidad,
        }

        args.salida.parent.mkdir(parents=True, exist_ok=True)
        args.salida.write_text(construir_html(contexto), encoding="utf-8")

        reg["registros_leidos"] = len(df_alertas) + len(df_costo)
        reg["registros_procesados"] = 1
        reg["registros_error"] = 0
        reg["detalle"] = f"reporte escrito en {args.salida}"

    print(f"Reporte generado en {args.salida}")


if __name__ == "__main__":
    main()
