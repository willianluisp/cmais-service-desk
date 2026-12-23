"""Prepara e abre o portal local com dados fictícios.

    python dev/iniciar.py              abre em http://localhost:8000
    python dev/iniciar.py --recriar    apaga só o banco local e volta aos dados iniciais
    python dev/iniciar.py --porta 8080
"""

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="Portal local com dados fictícios.")
    parser.add_argument("--recriar", action="store_true", help="volta aos dados iniciais")
    parser.add_argument("--porta", type=int, default=8000)
    opcoes = parser.parse_args()
    if any(importlib.util.find_spec(nome) is None for nome in ("django", "environ", "whitenoise", "celery")):
        sys.exit("Faltam dependências. Siga a seção \"Comece aqui\" do README.md e rode com o Python do .venv.")

    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "dev.settings", "PYTHONUTF8": "1"}

    def manage(*args):
        return subprocess.run([sys.executable, "manage.py", *args], cwd=RAIZ, env=env, check=True)

    dados = RAIZ / ".tmp"
    dados.mkdir(exist_ok=True)
    if opcoes.recriar:
        for arquivo in dados.glob("dev.sqlite3*"):
            arquivo.unlink()
        shutil.rmtree(dados / "dev-anexos", ignore_errors=True)
    try:
        manage("migrate", "--verbosity", "0")
        manage("shell", "--verbosity", "0", "-c", "from dev.dados import criar; criar()")
        base = f"http://localhost:{opcoes.porta}"
        print(f"\nEntre com um clique (sem senha, só neste computador):\n"
              f"  TI            {base}/chamados/quadro/?como=diana   (ou bruno, carla)\n"
              f"  Solicitante   {base}/?como=ana                     (ou olga)\n"
              f"  Administração {base}/?como=eva\n", flush=True)
        manage("runserver", f"127.0.0.1:{opcoes.porta}")
    except subprocess.CalledProcessError as erro:
        sys.exit(erro.returncode)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
