.PHONY: reproduce scorecard validate list clean tests pilot idp-tokens config-selftest

reproduce:            ## one command: every gateway, both harnesses, rebuild page
	./reproduce.sh

pilot:                ## run the twelve pilot tests against every gateway
	./reproduce.sh --pilot

tests:                ## what each pilot test needs, per gateway
	python3 -m runner tests list

idp-tokens:           ## show the identity set the pilot's JWT tests will use
	python3 tests/idp/mint.py --env-file .env --print-table

scorecard:            ## rebuild dist/index.html from results/
	python3 -m runner scorecard

validate:             ## check every result file against the schema
	python3 -m runner validate

list:                 ## gateways and harness adapters
	python3 -m runner list

config-selftest:      ## check the loaded-config capture against its fixtures (no Docker)
	python3 -m runner config --selftest

clean:
	rm -rf dist results/raw __pycache__ runner/__pycache__ runner/adapters/__pycache__
