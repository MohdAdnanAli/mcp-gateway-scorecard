.PHONY: reproduce scorecard validate list clean tests pilot idp-tokens config-selftest control control-selftest

# Python is `python3` on Linux and macOS and usually `python` on Windows. Resolve
# it once so `make` works on all three; override with `make PYTHON=...` if needed.
PYTHON ?= $(shell command -v python3 2>/dev/null || command -v python)

reproduce:            ## one command: every gateway, both harnesses, rebuild page
	./reproduce.sh

pilot:                ## run the twelve pilot tests against every gateway
	./reproduce.sh --pilot

tests:                ## what each pilot test needs, per gateway
	$(PYTHON) -m runner tests list

idp-tokens:           ## show the identity set the pilot's JWT tests will use
	$(PYTHON) tests/idp/mint.py --env-file .env --print-table

scorecard:            ## rebuild dist/index.html from results/
	$(PYTHON) -m runner scorecard

validate:             ## check every result file against the schema
	$(PYTHON) -m runner validate

list:                 ## gateways and harness adapters
	$(PYTHON) -m runner list

config-selftest:      ## check the loaded-config capture against its fixtures (no Docker)
	$(PYTHON) -m runner config --selftest

control:              ## what the positive control is, and how to run it
	$(PYTHON) -m runner control

control-selftest:     ## check the interceptor and the control record (no Docker, no network)
	$(PYTHON) -m runner control --selftest

clean:
	rm -rf dist results/raw __pycache__ runner/__pycache__ runner/adapters/__pycache__
