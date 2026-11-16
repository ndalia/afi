PYTHON ?= python

.PHONY: setup dev test demo schema lab provision-demo-grants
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

provision-demo-grants:
	@test -n "$(TENANT)" || (echo "usage: make provision-demo-grants TENANT=<tenant_id>" >&2; exit 2)
	$(PYTHON) scripts/provision_demo_grants.py --tenant $(TENANT)
