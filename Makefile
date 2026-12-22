.PHONY: setup check check-commit check-push

setup:
	bash scripts/setup-hooks.sh

check:
	python3 scripts/local_ci.py all

check-commit:
	python3 scripts/local_ci.py staged

check-push:
	python3 scripts/local_ci.py upstream
