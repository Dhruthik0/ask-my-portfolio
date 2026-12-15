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
