.PHONY: help test test-ui doctor validate sync link unlink enable disable clean

PLUGIN_DIR := ops
DEV_LINK   := $(HOME)/.hermes/plugins/$(PLUGIN_DIR)
REPO       := $(shell pwd)

help:
	@echo "make test      run the test suite (pytest; uv fallback pulls ruamel/pytest)"
	@echo "make doctor    validate manifest + register(ctx) via hermes plugins doctor"
	@echo "make validate  catalog admission checks (hermes plugins validate)"
	@echo "make sync      copy this repo into ~/.hermes/plugins/ops  <-- use this"
	@echo "make link      symlink instead of copying (CLI/tools only: the desktop scanner"
	@echo "               skips symlinked plugin dirs)"
	@echo "make unlink    remove that symlink"
	@echo "make enable    enable the plugin for the active profile"
	@echo "make disable   disable it again"

test:
	@if python3 -c "import pytest, ruamel.yaml, fastapi, httpx" 2>/dev/null; then python3 -m pytest tests -q; \
	else env -u VIRTUAL_ENV -u PYTHONPATH uv run --no-project --with pytest \
		--with "ruamel.yaml>=0.18,<0.19" --with fastapi --with httpx \
		--python 3.12 python -m pytest tests -q; fi

test-ui:
	node --test tests/ui/core.test.mjs && node --test tests/ui/dialog.test.mjs && node --test tests/ui/commands.test.mjs && node tests/ui/esm-render.mjs

doctor:
	hermes plugins doctor $(REPO)

validate:
	hermes plugins validate $(REPO)

# Copy, not symlink: the desktop plugin scanner keeps only real directories, so a
# symlinked plugin dir never gets its desktop half materialized. The product documents
# (docs/) must NOT ride along: the plugin copy is code only.
sync:
	@mkdir -p $(DEV_LINK)
	rsync -a --delete --exclude 'docs' --exclude '.git' --exclude '__pycache__' \
		--exclude '.pytest_cache' --exclude 'node_modules' $(REPO)/ $(DEV_LINK)/
	@echo "synced $(REPO) -> $(DEV_LINK)"

link:
	@test ! -e $(DEV_LINK) || { echo "$(DEV_LINK) already exists (run make unlink)"; exit 1; }
	ln -s $(REPO) $(DEV_LINK)
	@echo "linked $(DEV_LINK) -> $(REPO)"

unlink:
	@if [ -L "$(DEV_LINK)" ]; then rm $(DEV_LINK); echo "unlinked $(DEV_LINK)"; \
	else echo "no symlink at $(DEV_LINK)"; fi

enable:
	hermes plugins enable $(PLUGIN_DIR)

disable:
	hermes plugins disable $(PLUGIN_DIR)

clean:
	rm -rf .pytest_cache __pycache__ tests/__pycache__
