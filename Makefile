.PHONY: setup preflight architecture-plan network-image-plan lint pins test test-postgresql validate ci ci-fixtures sample-repro clean
setup:
	bash scripts/bootstrap/setup.sh
preflight:
	python3 scripts/checks/preflight.py
architecture-plan:
	python3 -B scripts/checks/architecture_plan.py
lint:
	python3 -m compileall -q scripts tests
pins:
	python3 -B scripts/checks/pins.py
network-image-plan:
	python3 -B scripts/checks/network_image_plan.py
validate: lint pins architecture-plan network-image-plan
	python3 scripts/checks/validate.py
	python3 scripts/checks/contracts.py
test:
	python3 -m unittest discover -s tests -v
test-postgresql:
	python3 -B scripts/checks/postgresql.py
ci:
	python3 scripts/checks/ci_gate.py
ci-fixtures:
	python3 scripts/checks/ci_fixtures.py
sample-repro:
	bash scripts/build/reproducible-sample.sh
clean:
	find scripts tests -type d -name __pycache__ -exec rm -rf {} +
