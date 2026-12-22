PY ?= python3
RUN ?= $(shell ls -td runs/*/ 2>/dev/null | head -1)
export PYTEST_DISABLE_PLUGIN_AUTOLOAD ?= 1

.PHONY: test test-live run replay live standalone screenshots clean

test:            ## unit tests (no Meko needed)
	$(PY) -m pytest tests/ -q -m "not integration"

test-live:       ## integration test against a running local Meko (`meko start`)
	$(PY) -m pytest tests/test_meko_integration.py -q

run:             ## run the shop-api scenario against Meko, then serve the replay
	$(PY) -m tripwire run --serve

replay:          ## replay the latest recorded run at http://127.0.0.1:8787
	$(PY) -m tripwire serve

live:            ## run live against Meko and serve the dashboard
	$(PY) -m tripwire serve --live

standalone:      ## export the latest run to demo.html (self-contained)
	$(PY) -m tripwire standalone --run $(RUN) --out demo.html

screenshots:     ## optional: headless-Chromium screenshots (needs playwright)
	$(PY) scripts/screenshot.py $(RUN) docs/screenshots

clean:
	rm -rf __pycache__ tripwire/__pycache__ tests/__pycache__ .pytest_cache
