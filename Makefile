.PHONY: install backend frontend dev test build db-schema db-check wake-job wake-status

install:
	python3 -m venv backend/.venv
	backend/.venv/bin/pip install -r backend/requirements.txt
	cd frontend && npm install

backend:
	cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

frontend:
	cd frontend && npm run dev

# Both at once; Ctrl-C stops both.
dev:
	$(MAKE) -j2 backend frontend

test:
	cd backend && .venv/bin/python -m pytest -q

# Build the UI so the backend serves everything on http://127.0.0.1:8000
build:
	cd frontend && npm run build

# Create Cinephile's tables in Supabase (DATABASE_URL in .env). Safe to re-run.
db-schema:
	cd backend && .venv/bin/python scripts/apply_schema.py

# Only report which tables exist in Supabase
db-check:
	cd backend && .venv/bin/python scripts/apply_schema.py --check

# Supabase wakes the hosted app every 5 minutes: make wake-job URL=https://<your-service>.onrender.com
wake-job:
	cd backend && .venv/bin/python scripts/wake_job.py "$(URL)"

wake-status:
	cd backend && .venv/bin/python scripts/wake_job.py --status
