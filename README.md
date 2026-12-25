# Phoenix WhatsApp Analyzer

Forensic case tool for consented WhatsApp examinations. **Synthetic test data only** until
it has been validated. Never commit evidence or the `data/` folder.

## Status
Step 1 is built: sign-in, cases, consent record, hash-chained audit log. See `docs/PLAN.md`.

## Run
    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements-dev.txt
    pytest -q
    python -m app.cli create-user yourname
    uvicorn --factory app.main:create_app --host 127.0.0.1 --port 8000

The session cookie is HTTPS-only, so put a TLS reverse proxy (with VPN or allow-list)
in front. The proxy must pass the original Host header. The server needs no outbound access.

## Known limits
- All signed-in users see all cases; there are no roles yet.
- The database and consent files are not encrypted by the application. Use disk encryption.
- The audit chain shows edits, but a database administrator could rebuild it.
  Keep a copy of the latest hash elsewhere.
- Losing `data/` loses the cases. Back it up.
