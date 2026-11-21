.PHONY: setup preflight lint test validate clean
setup:
	bash scripts/bootstrap/setup.sh
preflight:
	python3 scripts/checks/preflight.py
lint:
	python3 -m compileall -q scripts tests
validate: lint
	python3 scripts/checks/validate.py
	python3 scripts/checks/contracts.py
test:
	python3 -m unittest discover -s tests -v
clean:
	find scripts tests -type d -name __pycache__ -exec rm -rf {} +
