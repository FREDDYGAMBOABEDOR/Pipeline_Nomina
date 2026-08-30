"""
Capa 1 - Ingesta.

Lee un CSV de nomina proveniente de un origen externo (nomenclatura de
columnas propia de ese sistema) y lo normaliza a JSON Lines con nombres de
campo canonicos, usando un diccionario de mapeo configurable
(config/mapeo_columnas.json). Las columnas del origen que no aparecen en el
mapeo se conservan tal cual bajo su nombre original (estructura flexible),
en vez de descartarse: la capa de ingesta no decide que es valido, solo
normaliza nombres.

Un registro "falla" en esta capa solo por motivos estructurales (no se puede
parsear la fila, o faltan las claves minimas empleado_id/periodo para poder
identificarlo). Todo lo demas -- reglas de negocio, consistencia aritmetica,
normativa, unicidad, oportunidad -- se evalua en la capa de Validacion.
"""
import argparse
import csv
import json
import re
from datetime import datetime
from pathlib import Path

from comun.bitacora import registrar_etapa

RAIZ = Path(__file__).resolve().parents[2]
MAPEO_DEFAULT = RAIZ / "config" / "mapeo_columnas.json"
ORIGEN_DEFAULT = RAIZ / "datos" / "origen" / "nomina_externa.csv"
DESTINO_DEFAULT = RAIZ / "datos" / "intermedio" / "nomina_ingesta.jsonl"

CLAVES_MINIMAS = {"empleado_id", "periodo"}

CAMPOS_NUMERICOS = {
    "anio", "mes", "meses_antiguedad", "dias_laborados",
    "sueldo_base", "sueldo_proporcional", "horas_suplementarias",
    "horas_extraordinarias", "valor_suplementarias", "valor_extraordinarias",
    "decimo_tercero", "decimo_cuarto", "fondos_reserva", "vacaciones",
    "total_ingresos", "aporte_personal", "otros_descuentos",
    "total_deducciones", "neto_a_pagar", "aporte_patronal", "costo_total",
    "componente_determinista", "componente_variable",
}
CAMPOS_FECHA = {"periodo", "fecha_ingreso"}


def cargar_mapeo(ruta_mapeo: Path) -> dict:
    with ruta_mapeo.open(encoding="utf-8") as f:
        crudo = json.load(f)
    return {k.strip().lower(): v for k, v in crudo.items() if not k.startswith("_")}


def normalizar_fecha(valor: str):
    """Acepta AAAA-MM-DD o DD/MM/AAAA (variabilidad tipica entre origenes)."""
    valor = (valor or "").strip()
    if not valor:
        return None
    for patron, fmt in (
        (r"^\d{4}-\d{2}-\d{2}$", "%Y-%m-%d"),
        (r"^\d{2}/\d{2}/\d{4}$", "%d/%m/%Y"),
    ):
        if re.match(patron, valor):
            return datetime.strptime(valor, fmt).strftime("%Y-%m-%d")
    return None  # formato no reconocido -> queda como fallo de parseo de esa columna


def normalizar_numero(valor: str):
    valor = (valor or "").strip()
    if valor == "":
        return None
    try:
        return float(valor)
    except ValueError:
        return None


def normalizar_fila(fila_cruda: dict, mapeo: dict) -> tuple[dict, list[str]]:
    """Devuelve (registro_normalizado, columnas_no_mapeadas)."""
    registro = {}
    sin_mapear = []
    for columna_externa, valor in fila_cruda.items():
        if columna_externa is None:
            continue
        clave = mapeo.get(columna_externa.strip().lower())
        if clave is None:
            # estructura flexible: se conserva bajo su nombre original
            registro[columna_externa] = valor
            sin_mapear.append(columna_externa)
            continue
        if clave in CAMPOS_FECHA:
            registro[clave] = normalizar_fecha(valor)
        elif clave in CAMPOS_NUMERICOS:
            registro[clave] = normalizar_numero(valor)
        else:
            registro[clave] = (valor or "").strip()
    return registro, sin_mapear


def ingestar(origen: Path, destino: Path, ruta_mapeo: Path, engine=None) -> dict:
    mapeo = cargar_mapeo(ruta_mapeo)
    destino.parent.mkdir(parents=True, exist_ok=True)

    leidos = 0
    procesados = 0
    fallidos = 0
    columnas_no_mapeadas = set()
    motivos_fallo = []

    with registrar_etapa("ingesta", engine=engine) as reg:
        with origen.open(newline="", encoding="utf-8") as f_in, \
             destino.open("w", encoding="utf-8") as f_out:
            lector = csv.DictReader(f_in)
            for numero_fila, fila_cruda in enumerate(lector, start=2):  # 1 = encabezado
                leidos += 1
                registro, sin_mapear = normalizar_fila(fila_cruda, mapeo)
                columnas_no_mapeadas.update(sin_mapear)

                faltantes = [c for c in CLAVES_MINIMAS if not registro.get(c)]
                if faltantes:
                    fallidos += 1
                    motivos_fallo.append(f"fila {numero_fila}: falta {faltantes}")
                    continue

                registro["_fila_origen"] = numero_fila
                registro["_archivo_origen"] = origen.name
                f_out.write(json.dumps(registro, ensure_ascii=False) + "\n")
                procesados += 1

        reg["registros_leidos"] = leidos
        reg["registros_procesados"] = procesados
        reg["registros_error"] = fallidos
        detalle = f"columnas sin mapeo: {sorted(columnas_no_mapeadas)}"
        if motivos_fallo:
            detalle += f" | fallos: {motivos_fallo[:5]}"
        reg["detalle"] = detalle

    return {
        "leidos": leidos,
        "procesados": procesados,
        "fallidos": fallidos,
        "columnas_no_mapeadas": sorted(columnas_no_mapeadas),
    }


def main():
    parser = argparse.ArgumentParser(description="Ingesta de nomina externa a JSON Lines")
    parser.add_argument("--origen", type=Path, default=ORIGEN_DEFAULT)
    parser.add_argument("--destino", type=Path, default=DESTINO_DEFAULT)
    parser.add_argument("--mapeo", type=Path, default=MAPEO_DEFAULT)
    args = parser.parse_args()

    resumen = ingestar(args.origen, args.destino, args.mapeo)
    print(json.dumps(resumen, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
