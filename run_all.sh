#!/usr/bin/env bash
# Ejecuta el pipeline completo en orden: ingesta -> validacion -> carga ->
# modelos -> reporte. Rutas relativas al directorio de este script, para que
# funcione sin importar desde donde se invoque.
set -euo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$RAIZ"

if [ ! -d ".venv" ]; then
    echo "No existe .venv. Crearlo con: python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements/requirements.txt" >&2
    exit 1
fi

# shellcheck disable=SC1091
source .venv/bin/activate
export PYTHONPATH="$RAIZ/src"

echo "== 0/5 Simulando origen externo (nomenclatura variable) =="
python src/ingesta/simular_origen_externo.py

echo "== 1/5 Ingesta =="
python src/ingesta/adaptador.py

echo "== 2/5 Validacion =="
python src/validacion/reglas_calidad.py

echo "== 3/5 Carga (loader provisional Python; reemplazar por el job de Pentaho Spoon cuando este listo) =="
python src/carga/loader_provisional.py

echo "== 4/5 Modelos =="
python src/modelos/prediccion.py
python src/modelos/deteccion.py

echo "== 5/5 Reporte =="
python src/reporte/generar_reporte.py

echo
echo "Pipeline completo. Reporte: salidas/reporte/reporte_nomina.html"
echo "Bitacora de ejecucion: salidas/metricas/log_ejecucion.jsonl (y tabla log_ejecucion en PostgreSQL)"
