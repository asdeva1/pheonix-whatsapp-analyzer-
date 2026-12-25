"""Entry point Vercel detects.

Vercel's build reads this file without running it and needs `app = ...` at the top level,
not inside try or if.
"""
from app.db import SetupError
from app.main import create_app, setup_app


def build():
    try:
        return create_app()
    except SetupError as error:
        return setup_app(str(error))


app = build()
