# CredRise
CredRise: a Flask prototype that turns credit report problems into tracked cases and closes them only when a newer report confirms the change.
# CredRise

Most credit apps give advice. CredRise tracks each action and checks whether it shows up in your next credit report.

## How it works
Get report → Diagnose → Create cases → Act → Verify against a newer report

## Features
- Consent capture and OTP sign-up (simulated)
- One-click sample report, PDF upload or manual entry
- Plain-language diagnosis: overdue payments, card usage, enquiries, report errors
- Case tracking with deadlines, proof upload and dispute letters
- Verification by comparing old and new reports
- Repayment planner, progress graphs, streaks and alerts
- Privacy controls and admin console

## Tech stack
Python, Flask, Jinja, SQLite, Chart.js. Stored reports and uploaded files are encrypted.

## Run locally
```bash
pip install flask cryptography pdfplumber reportlab pytesseract pdf2image
CP_DEMO=1 CP_INSECURE_COOKIES=1 CP_ADMIN_PASSWORD=yourpass python app.py
```
Windows PowerShell:
```powershell
$env:CP_DEMO="1"; $env:CP_INSECURE_COOKIES="1"; $env:CP_ADMIN_PASSWORD="yourpass"; python app.py
```
Open http://127.0.0.1:5000. Scanned PDFs also need Tesseract and Poppler installed.

## Demo
Try the demo → Demo tab: Complete actions → Skip 35 days → Load improved report → Progress

## Limitations
- Bureau, payment and messaging integrations are simulated; demo data is synthetic
- Diagnosis and ranking are rule-based; no ML model is active
- CredRise does not calculate an official credit score or guarantee improvement

## Roadmap
Bureau partner integration, Account Aggregator, email and SMS reminders, ML ranking from real outcomes
