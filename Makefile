.PHONY: setup preflight lint pins network-image-plan test test-postgresql validate ci ci-fixtures sample-repro clean \
	up-data up-events up-full down smoke-data smoke-events smoke-full check-kafka-host
setup:
	bash scripts/bootstrap/setup.sh
preflight:
	python3 scripts/checks/preflight.py
lint:
	python3 -m compileall -q scripts tests
pins:
	python3 -B scripts/checks/pins.py
network-image-plan:
	python3 -B scripts/checks/network_image_plan.py
validate: lint pins network-image-plan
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
up-data up-events up-full:
	bash scripts/compose/profile.sh up $(@:up-%=%)
down:
	bash scripts/compose/profile.sh down
smoke-data smoke-events smoke-full:
	bash scripts/compose/profile.sh smoke $(@:smoke-%=%)
check-kafka-host:
	bash scripts/compose/profile.sh check-kafka-host
clean:
	find scripts tests -type d -name __pycache__ -exec rm -rf {} +
