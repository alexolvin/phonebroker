.PHONY: install uninstall token platforms platform run test gates acceptance acceptance-diag clean pb1-7-test pb2-probe

VENV := .venv
PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip

$(VENV):
	python3 -m venv $(VENV)
	$(PIP) install -e ".[dev]"

# Run scripts directly when already root (sudo make …) to preserve SUDO_USER
# from the owner's outer sudo; a nested sudo would re-attribute the run.
install:
	@if [ "$$(id -u)" = "0" ]; then scripts/install.sh; else sudo scripts/install.sh; fi

uninstall:
	@if [ "$$(id -u)" = "0" ]; then scripts/uninstall.sh; else sudo scripts/uninstall.sh; fi

token:
	@test -n "$(PROJECT)" || (echo "Usage: make token PROJECT=<name>" && exit 1)
	@if [ "$$(id -u)" = "0" ]; then scripts/make_token.sh "$(PROJECT)"; else sudo scripts/make_token.sh "$(PROJECT)"; fi

platforms:
	@if [ "$$(id -u)" = "0" ]; then scripts/make_platforms.sh; else sudo scripts/make_platforms.sh; fi

platform:
	@test -n "$(ID)" || (echo "Usage: make platform ID=<name> PACKAGE=<package>" && exit 1)
	@test -n "$(PACKAGE)" || (echo "Usage: make platform ID=<name> PACKAGE=<package> (or - to unbind)" && exit 1)
	@if [ "$$(id -u)" = "0" ]; then scripts/make_platform.sh "$(ID)" "$(PACKAGE)"; else sudo scripts/make_platform.sh "$(ID)" "$(PACKAGE)"; fi

platform-remove:
	@test -n "$(ID)" || (echo "Usage: make platform-remove ID=<name>" && exit 1)
	@if [ "$$(id -u)" = "0" ]; then scripts/make_platform_remove.sh "$(ID)"; else sudo scripts/make_platform_remove.sh "$(ID)"; fi

BROKER_PORT := $(shell python3 -c "import yaml; print(yaml.safe_load(open('config/broker.yaml'))['port'])")

run: $(VENV)
	$(PYTHON) -m uvicorn phonebroker.main:app --host 127.0.0.1 --port $(BROKER_PORT) --workers 1

test: $(VENV)
	$(VENV)/bin/pytest

gates:
	python3 scripts/check_hardcode.py
	python3 scripts/check_secrets.py
	python3 scripts/check_powershell.py
	python3 scripts/check_adb_usage.py
	python3 scripts/check_adb_shell.py
	python3 scripts/check_adb_subcommands.py
	python3 scripts/check_build_broker_yaml.py
	$(VENV)/bin/shellcheck -S warning scripts/*.sh scripts/phonebroker-maintenance tests/acceptance/*.sh tests/test_mask_auth.sh
	@bash tests/test_mask_auth.sh
	@PWSH=$$(command -v pwsh 2>/dev/null || echo "$$HOME/.local/opt/pwsh/pwsh"); \
	if [ -x "$$PWSH" ]; then $$PWSH -NoProfile -File tests/test_adb_check.ps1; \
	else echo "ERROR: pwsh not found — install to ~/.local/opt/pwsh"; exit 1; fi

acceptance:
	bash tests/acceptance/run_all.sh

# Media-registration diagnostic (owner runs separately, not in every acceptance run).
acceptance-diag:
	bash tests/acceptance/run_diag.sh

export-history:
	@if [ "$$(id -u)" = "0" ]; then python3 scripts/export_lease_history.py $$@; else sudo python3 scripts/export_lease_history.py $$@; fi

pb1-7-test:
	@if [ "$$(id -u)" = "0" ]; then python3 scripts/pb1_7_test.py; else sudo python3 scripts/pb1_7_test.py; fi

pbu6-test:
	@if [ "$$(id -u)" = "0" ]; then python3 scripts/pbu6_test.py; else sudo python3 scripts/pbu6_test.py; fi

pb2-probe:
	@if [ "$$(id -u)" = "0" ]; then python3 scripts/pb2_device_probe.py; else sudo python3 scripts/pb2_device_probe.py; fi

clean:
	rm -rf .venv __pycache__ .pytest_cache .mypy_cache .ruff_cache
