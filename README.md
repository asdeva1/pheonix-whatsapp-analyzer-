# Phoenix WhatsApp Analyzer

Forensic case tool for consented WhatsApp examinations. **Synthetic test data only** until
it has been validated. Never commit evidence or the `data/` folder.

## Status
Built: sign-in, cases, consent record, hash-chained audit log, "Export chat" import,
conversation viewer and search, and linked-device (QR) acquisition for your own server
and AI analysis with a local model or, optionally, Claude, with watch triggers
and copied photos, voice notes and documents. Claude has not been tried with a real key. See `docs/PLAN.md`.

## Users and reports
The first account is the admin. Admins add examiners under **Users** and assign them to cases;
examiners see only cases they created or were assigned. A temporary password must be changed at
first sign-in. On a case, **Case report** gives a print-ready page: save it as PDF from the browser.

## Monthly limit, queue and Sonnet report

- Each person can start 90 Claude analyses per calendar month (UTC). Set `PHOENIX_MONTHLY_LIMIT` to change it; 0 means no limit. A run that fails or is cancelled before anything is read is not counted.
- One analysis runs at a time. Others wait in line and start by themselves, also after a restart.
- Reports are written by the low-cost model. A Sonnet report is a button showing `PHOENIX_SONNET_PRICE` rupees (default 20). Phoenix records it under Users and in the audit log; it does not collect money.
- Only an admin can have the dearer model read a whole analysis.

## Importing a chat
Record consent first, then open the case and choose Chats. Upload the `.txt` or `.zip` from
WhatsApp's Export chat (4 MB at most; export without media). Only messages inside the
consented date range are stored. The original file is **not** kept, only its SHA-256, so keep
the original with your case evidence. Times are shown as written by the phone.

## Deploy on Vercel
1. In Vercel, import this repository. No build settings are needed.
2. Add a Postgres database (Storage, then Neon) and connect it to the project, so that
   `DATABASE_URL` is set.
3. Add environment variables `ADMIN_USERNAME` and `ADMIN_PASSWORD` (12+ characters, mark it
   sensitive). They create the first account while there are no users.
4. Redeploy, sign in, then delete `ADMIN_PASSWORD` from Vercel.

Vercel is a public cloud host. Use it for synthetic data only, not real evidence.

## Run locally
    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements-dev.txt
    pytest -q
    python -m app.cli create-user yourname
    uvicorn index:app --port 8000 --ssl-keyfile key.pem --ssl-certfile cert.pem

The session cookie is HTTPS-only, so use TLS (your own certificate or a reverse proxy).

## Known limits
- The application does not itself encrypt records or consent forms.
- The audit chain shows edits, but a database administrator could rebuild it.
  Keep a copy of the latest hash elsewhere.
- Back up the database. Consent forms are limited to 4 MB.

## Windows desktop app
Runs without Docker. See [docs/DESKTOP.md](docs/DESKTOP.md).

## Device linking

Runs only on your own server, not on Vercel. See [docs/SERVER.md](docs/SERVER.md).

To run on AWS with nothing on your computer, see [docs/AWS.md](docs/AWS.md).
For Azure, see [docs/AZURE.md](docs/AZURE.md).
