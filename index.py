"""Entry point Vercel detects."""
from app.db import SetupError
from app.main import create_app, setup_app

try:
    app = create_app()
except SetupError as error:
    app = setup_app(str(error))
