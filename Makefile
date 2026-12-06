.PHONY: test acceptance compile demo

PYTHON ?= python3

test:
	$(PYTHON) -m unittest discover -s tests -v

acceptance:
	$(PYTHON) scripts/run_acceptance.py

compile:
	$(PYTHON) -m compileall -q scoring_room scripts tests

demo:
	@echo "One-bar budget=1 case"
	$(PYTHON) -m scoring_room market add examples/one_bar/market.json --store /tmp/score-room-demo
	$(PYTHON) -m scoring_room declaration add examples/one_bar/declarations.json --store /tmp/score-room-demo
	$(PYTHON) -m scoring_room review run examples/one_bar/batch_budget_1.json --store /tmp/score-room-demo

all: compile test acceptance
