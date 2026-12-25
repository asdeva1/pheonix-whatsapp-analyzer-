# Phoenix as a Smartclues tool: branding, roles, report

Approved: option A (Smartclues examiners only; no licensing, no client installs).

## Goals
- Smartclues branding on sign-in, screens and report.
- Admin and examiner roles. Examiners see only cases they created or are assigned to.
  Admins see all cases, manage users and read the audit log.
- Users change their own password; an admin-set password must be changed at first sign-in.
- A case report: case, consent, acquisitions, examiner-confirmed findings with cited messages,
  hashes, audit chain head, signature blocks, limitations.

## Non-goals
Licensing, client installation, live monitoring, encryption at rest (later).

## Approaches for the report
1. Print-ready web page, saved as PDF by the browser (chosen: shapes Indian scripts and emoji
   correctly, no new dependency).
2. Server-made PDF (needs fonts and text shaping for every script).

Existing databases are upgraded in place; the oldest account becomes admin.
