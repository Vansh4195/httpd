.PHONY: help run static test smoke load clean venv

PYTHON ?= python3
PORT   ?= 8000

help:
	@echo "httpd — from-scratch HTTP/1.1 server"
	@echo ""
	@echo "  make run            run the demo app on :$(PORT)"
	@echo "  make static DIR=...  serve a directory as a static site"
	@echo "  make test           run the unit + e2e + concurrency test suite"
	@echo "  make smoke          curl smoke test against a fresh server"
	@echo "  make load           quick concurrent load against :$(PORT)"
	@echo "  make venv           create .venv and install pytest"
	@echo "  make clean          remove caches and the venv"

run:
	$(PYTHON) -m httpd --port $(PORT)

static:
	$(PYTHON) -m httpd --port $(PORT) --static $(DIR)

venv:
	$(PYTHON) -m venv .venv
	./.venv/bin/pip install -q -r requirements.txt

test:
	HTTPD_QUIET=1 $(PYTHON) -m pytest

smoke:
	bash scripts/smoke.sh

load:
	@echo "Sending 500 requests, 50 in parallel, to :$(PORT)/health"
	@seq 500 | xargs -P50 -I{} curl -sS -o /dev/null -w '%{http_code}\n' \
		http://127.0.0.1:$(PORT)/health | sort | uniq -c

clean:
	rm -rf .venv .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
