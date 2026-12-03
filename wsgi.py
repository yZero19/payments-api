"""Ponto de entrada WSGI (gunicorn) e execução local."""
import os

try:  # python-dotenv é opcional em produção/Docker (variáveis já vêm do ambiente)
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
