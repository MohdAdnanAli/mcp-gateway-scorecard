.PHONY: reproduce scorecard validate list clean

reproduce:            ## one command: every gateway, both harnesses, rebuild page
	./reproduce.sh

scorecard:            ## rebuild dist/index.html from results/
	python3 -m runner scorecard

validate:             ## check every result file against the schema
	python3 -m runner validate

list:                 ## gateways and harness adapters
	python3 -m runner list

clean:
	rm -rf dist results/raw __pycache__ runner/__pycache__ runner/adapters/__pycache__
