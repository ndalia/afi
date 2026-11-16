PYTHON ?= python

.PHONY: setup dev test demo schema lab
setup:
	$(PYTHON) -m pip install -e .

dev:
	$(PYTHON) -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000 --reload

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) scripts/demo.py

schema:
	$(PYTHON) scripts/export_openapi.py

lab:
	$(PYTHON) scripts/connection_lab.py
