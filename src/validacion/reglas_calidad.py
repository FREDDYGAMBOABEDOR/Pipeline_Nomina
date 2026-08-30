"""
Capa 2 - Validacion.

Lee el JSON Lines producido por la ingesta y evalua 4 dimensiones de calidad:

    completitud   -> campos obligatorios presentes y no nulos
    exactitud     -> el registro es unico (no duplicado de empleado_id+periodo)
    consistencia  -> aritmetica (sumas cuadran) y normativa (aporte IESS 9.45%)
    oportunidad   -> el periodo no es futuro y la fecha de ingreso no es
                     posterior al periodo

Nota de diseno: el CLAUDE.md nombra "exactitud, completitud, consistencia y
oportunidad" como las 4 dimensiones, pero en las reglas concretas aparece
ademas "unicidad" sin decir a que dimension pertenece. Se asigna unicidad a
"exactitud" (un registro duplicado no es una representacion exacta de un
pago real) porque es la unica dimension de las 4 que queda sin una regla
propia.

Un registro pasa a conformes.csv solo si cumple las 4 dimensiones. Si falla
cualquiera, va a observados.csv con el detalle de que fallo. Los registros de
observados no se pierden: son precisamente los que alimentan la capa de
reglas del modelo de deteccion (capa 5), porque una razon de rechazo de
validacion (aritmetica, normativa, unicidad, oportunidad) es en si misma un
motivo de alerta para revision humana.

Materia gravada (para la regla normativa) = sueldo_proporcional +
valor_suplementarias + valor_extraordinarias. Decimo tercero, decimo cuarto y
fondos de reserva estan exonerados de aporte IESS en la legislacion
ecuatoriana y por eso se excluyen de la base de calculo.
"""
import argparse
import csv
import json
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from comun.bitacora import registrar_etapa

RAIZ = Path(__file__).resolve().parents[2]
ORIGEN_DEFAULT = RAIZ / "datos" / "intermedio" / "nomina_ingesta.jsonl"
CONFORMES_DEFAULT = RAIZ / "datos" / "intermedio" / "conformes.csv"
OBSERVADOS_DEFAULT = RAIZ / "datos" / "intermedio" / "observados.csv"
INFORME_DEFAULT = RAIZ / "salidas" / "metricas" / "informe_calidad.json"

CAMPOS_OBLIGATORIOS = [
    "periodo", "anio", "mes", "empleado_id", "departamento", "categoria",
    "fecha_ingreso", "meses_antiguedad", "dias_laborados", "sueldo_base",
    "sueldo_proporcional", "horas_suplementarias", "horas_extraordinarias",
    "valor_suplementarias", "valor_extraordinarias", "decimo_tercero",
    "decimo_cuarto", "fondos_reserva", "vacaciones", "total_ingresos",
    "aporte_personal", "otros_descuentos", "total_deducciones",
    "neto_a_pagar", "aporte_patronal", "costo_total",
    "componente_determinista", "componente_variable",
]

TOLERANCIA_ARITMETICA = 0.01
TASA_APORTE_PERSONAL = 0.0945
TOLERANCIA_NORMATIVA = 1.00


def _fecha(valor):
    return datetime.strptime(valor, "%Y-%m-%d").date()


def revisar_completitud(reg: dict) -> list[str]:
    faltantes = [c for c in CAMPOS_OBLIGATORIOS if reg.get(c) is None]
    return [f"completitud: campo(s) faltante(s) {faltantes}"] if faltantes else []


def revisar_consistencia(reg: dict) -> list[str]:
    motivos = []
    componentes_ingreso = (
        reg["sueldo_proporcional"] + reg["valor_suplementarias"]
        + reg["valor_extraordinarias"] + reg["decimo_tercero"]
        + reg["decimo_cuarto"] + reg["fondos_reserva"] + reg["vacaciones"]
    )
    if abs(componentes_ingreso - reg["total_ingresos"]) > TOLERANCIA_ARITMETICA:
        motivos.append(
            f"consistencia_aritmetica: total_ingresos={reg['total_ingresos']} "
            f"!= suma_componentes={round(componentes_ingreso, 2)}"
        )

    neto_esperado = reg["total_ingresos"] - reg["total_deducciones"]
    if abs(neto_esperado - reg["neto_a_pagar"]) > TOLERANCIA_ARITMETICA:
        motivos.append(
            f"consistencia_aritmetica: neto_a_pagar={reg['neto_a_pagar']} "
            f"!= ingresos-deducciones={round(neto_esperado, 2)}"
        )

    costo_esperado = reg["total_ingresos"] + reg["aporte_patronal"]
    if abs(costo_esperado - reg["costo_total"]) > TOLERANCIA_ARITMETICA:
        motivos.append(
            f"consistencia_aritmetica: costo_total={reg['costo_total']} "
            f"!= ingresos+aporte_patronal={round(costo_esperado, 2)}"
        )

    materia_gravada = (
        reg["sueldo_proporcional"] + reg["valor_suplementarias"]
        + reg["valor_extraordinarias"]
    )
    aporte_esperado = materia_gravada * TASA_APORTE_PERSONAL
    if abs(aporte_esperado - reg["aporte_personal"]) > TOLERANCIA_NORMATIVA:
        motivos.append(
            f"consistencia_normativa: aporte_personal={reg['aporte_personal']} "
            f"!= 9.45%*materia_gravada={round(aporte_esperado, 2)}"
        )
    return motivos


def revisar_oportunidad(reg: dict, hoy: date) -> list[str]:
    motivos = []
    periodo = _fecha(reg["periodo"])
    if periodo > hoy:
        motivos.append(f"oportunidad: periodo futuro ({reg['periodo']})")

    fecha_ingreso = _fecha(reg["fecha_ingreso"]) if reg.get("fecha_ingreso") else None
    if fecha_ingreso and fecha_ingreso > periodo:
        motivos.append(
            f"oportunidad: fecha_ingreso ({reg['fecha_ingreso']}) posterior "
            f"al periodo ({reg['periodo']})"
        )
    return motivos


def validar(origen: Path, ruta_conformes: Path, ruta_observados: Path,
            ruta_informe: Path, engine=None) -> dict:
    hoy = datetime.now().date()

    registros = []
    with origen.open(encoding="utf-8") as f:
        for linea in f:
            registros.append(json.loads(linea))

    vistos = set()  # (empleado_id, periodo) ya vistos -> el resto son duplicados
    conformes = []
    observados = []

    conteo_dimension_ok = defaultdict(int)

    with registrar_etapa("validacion", engine=engine) as reg_bitacora:
        for reg in registros:
            motivos = []

            motivos_completitud = revisar_completitud(reg)
            motivos.extend(motivos_completitud)

            # La exactitud (unicidad) y las demas reglas solo se pueden
            # evaluar de forma fiable si el registro esta completo.
            if not motivos_completitud:
                clave = (reg["empleado_id"], reg["periodo"])
                if clave in vistos:
                    motivos.append(
                        f"exactitud: duplicado de empleado_id+periodo {clave}"
                    )
                    es_exacto = False
                else:
                    vistos.add(clave)
                    es_exacto = True

                motivos_consistencia = revisar_consistencia(reg)
                motivos.extend(motivos_consistencia)

                motivos_oportunidad = revisar_oportunidad(reg, hoy)
                motivos.extend(motivos_oportunidad)

                if es_exacto:
                    conteo_dimension_ok["exactitud"] += 1
                if not motivos_consistencia:
                    conteo_dimension_ok["consistencia"] += 1
                if not motivos_oportunidad:
                    conteo_dimension_ok["oportunidad"] += 1
            else:
                # sin completitud no se puede afirmar nada de las otras 3
                pass

            if not motivos_completitud:
                conteo_dimension_ok["completitud"] += 1

            registro_salida = {k: reg.get(k) for k in CAMPOS_OBLIGATORIOS}
            if motivos:
                registro_salida["motivo"] = " | ".join(motivos)
                observados.append(registro_salida)
            else:
                conformes.append(registro_salida)

        ruta_conformes.parent.mkdir(parents=True, exist_ok=True)
        with ruta_conformes.open("w", newline="", encoding="utf-8") as f:
            escritor = csv.DictWriter(f, fieldnames=CAMPOS_OBLIGATORIOS)
            escritor.writeheader()
            escritor.writerows(conformes)

        with ruta_observados.open("w", newline="", encoding="utf-8") as f:
            escritor = csv.DictWriter(f, fieldnames=CAMPOS_OBLIGATORIOS + ["motivo"])
            escritor.writeheader()
            escritor.writerows(observados)

        total = len(registros)
        informe = {
            "total_registros": total,
            "conformes": len(conformes),
            "observados": len(observados),
            "porcentaje_cumplimiento_por_dimension": {
                dim: round(100 * conteo_dimension_ok[dim] / total, 2) if total else 0.0
                for dim in ("completitud", "exactitud", "consistencia", "oportunidad")
            },
        }
        ruta_informe.parent.mkdir(parents=True, exist_ok=True)
        with ruta_informe.open("w", encoding="utf-8") as f:
            json.dump(informe, f, ensure_ascii=False, indent=2)

        reg_bitacora["registros_leidos"] = total
        reg_bitacora["registros_procesados"] = len(conformes)
        reg_bitacora["registros_error"] = len(observados)
        reg_bitacora["detalle"] = json.dumps(informe["porcentaje_cumplimiento_por_dimension"])

    return informe


def main():
    parser = argparse.ArgumentParser(description="Validacion de calidad de nomina")
    parser.add_argument("--origen", type=Path, default=ORIGEN_DEFAULT)
    parser.add_argument("--conformes", type=Path, default=CONFORMES_DEFAULT)
    parser.add_argument("--observados", type=Path, default=OBSERVADOS_DEFAULT)
    parser.add_argument("--informe", type=Path, default=INFORME_DEFAULT)
    args = parser.parse_args()

    informe = validar(args.origen, args.conformes, args.observados, args.informe)
    print(json.dumps(informe, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
