.PHONY: setup preflight lint test test-postgresql validate clean
setup:
	bash scripts/bootstrap/setup.sh
preflight:
	python3 scripts/checks/preflight.py
lint:
	python3 -m compileall -q scripts tests
validate: lint
	python3 scripts/checks/validate.py
test:
	python3 -m unittest discover -s tests -v
test-postgresql:
	python3 -B scripts/checks/postgresql.py
clean:
	find scripts tests -type d -name __pycache__ -exec rm -rf {} +
