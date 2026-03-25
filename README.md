# Kerala Blood Bank Web Platform

Kerala Blood Bank is a location-aware donor discovery platform built for emergency and routine blood requests across Kerala.

## What is included

- Donor registration with demo OTP verification
- Login using phone number and date of birth
- Donor dashboard with donation history and eligibility tracking
- Donor search filtered by blood group and district/taluk/village
- Community blood request board with urgent priority tagging
- Kerala village, taluk, and district hierarchy sourced from the provided `.xls` dataset

## Stack used in this workspace

Node.js was not available in the current environment, so this implementation is built with:

- Flask
- SQLite for local development
- PostgreSQL support for Railway deployment
- HTML, CSS, and vanilla JavaScript

## Run locally

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python run.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000)

## Deploy on Railway

This project is now prepared for Railway with managed PostgreSQL.

### What Railway needs

- `PORT` is provided automatically by Railway
- `DATABASE_URL` should come from a Railway PostgreSQL service
- `SECRET_KEY` should be added as a Railway environment variable

### Recommended Railway setup

1. Push this project to GitHub.
2. In Railway, create a new project from that GitHub repo.
3. Add a PostgreSQL service to the same Railway project.
4. Expose the PostgreSQL `DATABASE_URL` to the web service.
5. Add a strong `SECRET_KEY` variable in Railway.
6. Deploy. Railway will use the included [Procfile](/E:/Kerala blood bank/Procfile) and start:

```bash
gunicorn run:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120
```

### Notes

- Local development still uses `app/data/blood_bank.sqlite3` when `DATABASE_URL` is not set.
- Production should use Railway PostgreSQL, not SQLite.
- A simple health check endpoint is available at `/health`.

## Dataset refresh

If you replace the Kerala location Excel file, regenerate the JSON hierarchy with:

```powershell
.\.venv\Scripts\python scripts\export_locations.py
```
