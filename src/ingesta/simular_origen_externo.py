"""
Genera datos/origen/nomina_externa.csv a partir de datos/validacion/nomina_anom.csv,
renombrando columnas y reformateando fechas para simular que la nomina llega
desde un sistema externo (ERP) con nomenclatura propia.

No forma parte de las 5 capas del pipeline: es un utilitario de una sola vez
para tener un archivo de entrada realista. En produccion este archivo lo
entregaria el sistema origen.

Las columnas es_anomalia / tipo_anomalia (verdad fundamental de las anomalias
inyectadas) se excluyen deliberadamente: no son datos de nomina, son la
referencia usada mas adelante solo para evaluar el modelo de deteccion.
"""
import csv
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
ORIGEN_CSV = RAIZ / "datos" / "validacion" / "nomina_anom.csv"
DESTINO_CSV = RAIZ / "datos" / "origen" / "nomina_externa.csv"

# canonico -> nombre del sistema externo
RENOMBRE = {
    "periodo": "FECHA_PERIODO",
    "anio": "ANIO",
    "mes": "MES",
    "empleado_id": "COD_EMPLEADO",
    "departamento": "AREA",
    "categoria": "CARGO",
    "fecha_ingreso": "FEC_INGRESO",
    "meses_antiguedad": "ANTIGUEDAD_MESES",
    "dias_laborados": "DIAS_TRABAJADOS",
    "sueldo_base": "SALARIO_BASE",
    "sueldo_proporcional": "SALARIO_PROPORCIONAL",
    "horas_suplementarias": "HORAS_SUPL",
    "horas_extraordinarias": "HORAS_EXTRA",
    "valor_suplementarias": "VALOR_HORAS_SUPL",
    "valor_extraordinarias": "VALOR_HORAS_EXTRA",
    "decimo_tercero": "XIII_SUELDO",
    "decimo_cuarto": "XIV_SUELDO",
    "fondos_reserva": "FONDO_RESERVA",
    "vacaciones": "VACACIONES",
    "total_ingresos": "TOTAL_INGRESOS",
    "aporte_personal": "APORTE_IESS_PERSONAL",
    "otros_descuentos": "OTROS_DESC",
    "total_deducciones": "TOTAL_DESC",
    "neto_a_pagar": "NETO_PAGAR",
    "aporte_patronal": "APORTE_IESS_PATRONAL",
    "costo_total": "COSTO_EMPRESA",
    "componente_determinista": "COMP_FIJO",
    "componente_variable": "COMP_VARIABLE",
}

COLUMNAS_FECHA = {"periodo", "fecha_ingreso"}


def reformatear_fecha(valor_iso: str) -> str:
    """YYYY-MM-DD -> DD/MM/YYYY, como exportan muchos ERP."""
    if not valor_iso:
        return valor_iso
    anio, mes, dia = valor_iso.split("-")
    return f"{dia}/{mes}/{anio}"


def main() -> None:
    DESTINO_CSV.parent.mkdir(parents=True, exist_ok=True)
    with ORIGEN_CSV.open(newline="", encoding="utf-8") as f_in:
        lector = csv.DictReader(f_in)
        filas = list(lector)

    encabezado_externo = [RENOMBRE[c] for c in RENOMBRE]
    with DESTINO_CSV.open("w", newline="", encoding="utf-8") as f_out:
        escritor = csv.writer(f_out)
        escritor.writerow(encabezado_externo)
        for fila in filas:
            valores = []
            for canonico in RENOMBRE:
                valor = fila[canonico]
                if canonico in COLUMNAS_FECHA:
                    valor = reformatear_fecha(valor)
                valores.append(valor)
            escritor.writerow(valores)

    print(f"Escrito {len(filas)} filas en {DESTINO_CSV}")


if __name__ == "__main__":
    main()
