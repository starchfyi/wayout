.PHONY: test run snapshot cli clean

test:
	python3 -m unittest discover -s tests -v

run:
	python3 -m wayout.serve

snapshot:
	python3 -m wayout.snapshot

cli:
	python3 -m wayout.cli BONK --amount 2000

clean:
	rm -rf data/cache __pycache__ wayout/__pycache__ tests/__pycache__
