.PHONY: setup test dev eval

PY := .venv/bin/python

setup:
	python3 -m venv .venv
	$(PY) -m pip install -q -r requirements.txt
	[ ! -d web ] || npm --prefix web install

test:
	$(PY) -m pytest -q

eval:
	$(PY) -m evals.expected
	$(PY) -m evals.run

# API on :8000 and the page on :5173; Ctrl-C stops both.
dev:
	trap 'kill 0' EXIT; $(PY) -m uvicorn api:app --port 8000 & npm --prefix web run dev
