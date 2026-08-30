"""
Carga config/config.ini con posibilidad de sobreescritura por variables de
entorno NOMINA_<SECCION>_<CLAVE> (todo en mayusculas), para no obligar a
tener credenciales en texto plano en ningun entorno (CI, contenedores, etc).
"""
import configparser
import os
from pathlib import Path

from sqlalchemy import create_engine

RAIZ = Path(__file__).resolve().parents[2]
CONFIG_PATH = RAIZ / "config" / "config.ini"
CONFIG_EJEMPLO_PATH = RAIZ / "config" / "config.example.ini"


def cargar_config() -> configparser.ConfigParser:
    config = configparser.ConfigParser()
    ruta = CONFIG_PATH if CONFIG_PATH.exists() else CONFIG_EJEMPLO_PATH
    config.read(ruta)

    for seccion in config.sections():
        for clave in config[seccion]:
            env_var = f"NOMINA_{seccion.upper()}_{clave.upper()}"
            if env_var in os.environ:
                config[seccion][clave] = os.environ[env_var]
    return config


def obtener_engine(config: configparser.ConfigParser = None):
    config = config or cargar_config()
    db = config["db"]
    url = (
        f"postgresql+psycopg2://{db['user']}:{db['password']}"
        f"@{db['host']}:{db['port']}/{db['dbname']}"
    )
    return create_engine(url)


def obtener_semilla(config: configparser.ConfigParser = None) -> int:
    config = config or cargar_config()
    return int(config["pipeline"]["semilla"])
