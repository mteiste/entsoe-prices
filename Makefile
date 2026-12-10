.PHONY: setup test check-api clean devrun

setup:
	uv venv .venv
	uv pip install -r requirements_test.txt -p .venv/bin/python

test:
	.venv/bin/python -m pytest -v

# Live check: one real request for today's prices (key from ./APIKEY).
# Override with: make check-api AREA=<EIC code> KEY_FILE=<path>
AREA ?= 10YFI-1--------U
KEY_FILE ?= APIKEY

check-api:
	.venv/bin/python scripts/check_api.py --area '$(AREA)' --key-file '$(KEY_FILE)'

devrun:
	mkdir -p dev_config/custom_components
	ln -sfn ../../custom_components/entsoe_prices dev_config/custom_components/entsoe_prices
	.venv/bin/hass --config dev_config --open-ui

clean:
	rm -rf .venv
	find . -name '__pycache__' -type d -exec rm -rf {} +
