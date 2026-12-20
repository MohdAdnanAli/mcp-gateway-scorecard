.PHONY: reproduce scorecard validate list clean tests pilot

reproduce:            ## one command: every gateway, both harnesses, rebuild page
	./reproduce.sh

pilot:                ## run the twelve pilot tests against every gateway
	./reproduce.sh --pilot

tests:                ## what each pilot test needs, per gateway
	python3 -m runner tests list

scorecard:            ## rebuild dist/index.html from results/
	python3 -m runner scorecard

validate:             ## check every result file against the schema
	python3 -m runner validate

list:                 ## gateways and harness adapters
	python3 -m runner list

clean:
	rm -rf dist results/raw __pycache__ runner/__pycache__ runner/adapters/__pycache__
