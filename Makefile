.PHONY: setup preflight devstack-config lint pins test test-postgresql validate sample-repro clean
setup:
	bash scripts/bootstrap/setup.sh
preflight:
	python3 scripts/checks/preflight.py
devstack-config:
	python3 scripts/checks/devstack_config.py
lint:
	python3 -m compileall -q scripts tests
pins:
	python3 -B scripts/checks/pins.py
validate: lint pins
	python3 scripts/checks/validate.py
	python3 scripts/checks/contracts.py
test:
	python3 -m unittest discover -s tests -v
test-postgresql:
	python3 -B scripts/checks/postgresql.py
sample-repro:
	bash scripts/build/reproducible-sample.sh
clean:
	find scripts tests -type d -name __pycache__ -exec rm -rf {} +
