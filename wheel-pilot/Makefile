# wheel-pilot Makefile
# Usage: make <target>

.PHONY: run test update update-photo backtest dashboard help

# Run daily analysis on the full watchlist
run:
	python main.py

# Run daily analysis on specific tickers (e.g. make run TICKERS="PFE NU")
TICKERS ?=
ifdef TICKERS
run:
	python main.py --ticker $(TICKERS)
endif

# Run the pytest suite
test:
	pytest tests/test_core.py -v

# Import a hand-edited snapshot CSV
# Usage: make update SNAPSHOT=tools/my_snapshot.csv
# Dry-run: make update SNAPSHOT=tools/my_snapshot.csv DRY_RUN=1
SNAPSHOT ?= tools/my_snapshot.csv
DRY_RUN  ?=

update:
ifdef DRY_RUN
	python tools/import_snapshot.py $(SNAPSHOT) --dry-run
else
	python tools/import_snapshot.py $(SNAPSHOT)
	python main.py
endif

# Import positions directly from a broker screenshot via Claude vision
# Usage: make update-photo PHOTO=screenshot.png
# Dry-run: make update-photo PHOTO=screenshot.png DRY_RUN=1
# Close missing positions: make update-photo PHOTO=screenshot.png CLOSE_MISSING=1
PHOTO        ?=
CLOSE_MISSING ?=

update-photo:
ifndef PHOTO
	$(error PHOTO is required. Usage: make update-photo PHOTO=screenshot.png)
endif
ifdef DRY_RUN
	python tools/update_from_photo.py $(PHOTO) --dry-run
else ifdef CLOSE_MISSING
	python tools/update_from_photo.py $(PHOTO) --close-missing --run-main
else
	python tools/update_from_photo.py $(PHOTO) --run-main
endif

# Run GARCH backtests on the full watchlist
backtest:
	python main.py --backtest

# Start the Flask dashboard (http://localhost:5050)
dashboard:
	python dashboard/app.py

help:
	@echo ""
	@echo "wheel-pilot targets:"
	@echo "  make run                          Run daily analysis"
	@echo "  make run TICKERS='PFE NU'         Run for specific tickers"
	@echo "  make test                         Run all 14 pytest tests"
	@echo "  make update SNAPSHOT=path.csv     Import hand-edited snapshot"
	@echo "  make update-photo PHOTO=img.png   Import snapshot from screenshot (needs ANTHROPIC_API_KEY)"
	@echo "  make backtest                     Run GARCH backtests"
	@echo "  make dashboard                    Start Flask dashboard on :5050"
	@echo ""
	@echo "Optional flags:"
	@echo "  DRY_RUN=1       Preview changes without writing files"
	@echo "  CLOSE_MISSING=1 Mark positions absent from screenshot as closed"
	@echo ""
