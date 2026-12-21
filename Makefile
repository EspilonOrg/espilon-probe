# espilon-probe developer tasks. Stdlib-only client; the bridges and conformance harness are
# pure-Python too, so nothing here needs hardware - a pty is kernel-provided.

PYTHON ?= python3
export PYTHONPATH := src

.PHONY: test conformance-uart conformance-can conformance-gatt conformance-gatt-real conformance build reproducible check cli-ref docs

# Full unit + integration suite (includes the conformance gate).
test:
	$(PYTHON) -m pytest tests/ -q

# The UART fidelity gate: play the smoke tape against the virtual bridge AND the real (pty) bridge
# and diff. Prints the per-step comparison + the concatenated-RX equality; exits non-zero on drift.
# No hardware required.
conformance-uart:
	$(PYTHON) -m conformance.run conformance/tapes/uart_smoke.json

# Same diff against ACTUAL hardware: virtual (--backend virtual) vs a real board on TARGET, reached
# via the shipped `--backend serial` daemon (opened with --reset-on-open so the boot-only banner is
# captured; the mask-ROM boot log is dropped before comparing). Optionally set GARBLE to assert a
# wrong-baud read is garbled (real silicon only). Requires a flashed board (see
# conformance/hardware/uart-console-esp32/README.md).
#   make conformance-uart-real TARGET=/dev/ttyUSB0
#   make conformance-uart-real TARGET=/dev/ttyUSB0 GARBLE=57600
conformance-uart-real:
	@test -n "$(TARGET)" || { echo "usage: make conformance-uart-real TARGET=/dev/ttyUSB0 [GARBLE=57600]"; exit 2; }
	$(PYTHON) -m conformance.run --real-target $(TARGET) --real-baud $(or $(BAUD),115200) \
		$(if $(GARBLE),--garble-baud $(GARBLE),) conformance/tapes/uart_smoke.json

# The CAN FRAMED fidelity gate: play the UDS smoke tape against the virtual bridge AND the real
# vcan0 bridge (a genuine in-kernel SocketCAN stack + a separate UdsEcu responder) and diff the
# captured frames. vcan0 IS the real medium, so there is no separate `-real` target. Needs the `vcan`
# kernel module + a link; when vcan0 is absent this skips (exit 77, the automake skip code) with a
# setup hint rather than failing:
#   sudo ip link add dev vcan0 type vcan && sudo ip link set up vcan0
conformance-can:
	$(PYTHON) -m conformance.run_can conformance/tapes/can_uds_smoke.json

# The BLE GATT TRANSACTION fidelity gate (CI): play the gatt smoke tape against the VIRTUAL bridge
# (GattServer behind the generic _serve_op path) through the shipped client and assert the tape. BLE
# has no software loopback, so - unlike UART/CAN - the CI gate is virtual-ONLY; needs nothing but
# stdlib (no bleak, no BlueZ, no hardware).
conformance-gatt:
	$(PYTHON) -m conformance.run_gatt --virtual-only conformance/tapes/gatt_smoke.json

# The GATED spot-check: virtual == the real host-adapter<->ESP32 leg, characteristics keyed by uuid.
# Needs the [hci] extra + the flashed reference peripheral
# (conformance/hardware/gatt-peripheral-esp32/); it finds the board by its advertisement, or takes
# TARGET=<BLE address>. Skips (exit 77) with a setup hint when either is absent. NOT in the default
# `conformance` aggregate (it needs the board and the extra).
#   make conformance-gatt-real
#   make conformance-gatt-real TARGET=AA:BB:CC:DD:EE:FF
conformance-gatt-real:
	$(PYTHON) -m conformance.run_gatt $(if $(TARGET),--real-target $(TARGET),) \
		conformance/tapes/gatt_smoke.json

conformance: conformance-uart conformance-can conformance-gatt

# Build the wheel/sdist. Clean first so a stale wheel from a previous build can never linger in
# dist/ and be uploaded by accident. Needs `pip install build twine` (CI and release.yml install
# the hash-pinned .github/release-requirements.txt and pass BUILD_FLAGS=--no-isolation, so the
# build backend is the pinned one too). The same commit gives the same bytes, and so does any
# later commit that changes no wheel input: SOURCE_DATE_EPOCH is the time of the last commit that
# changed one (scripts/source_date_epoch.py: src/, pyproject.toml, README.md, LICENSE,
# MANIFEST.in), setuptools honours it in the wheel, scripts/reproducible_sdist.py in the sdist. It
# needs the whole history and stops the build in a shallow clone; a SOURCE_DATE_EPOCH given in the
# environment wins (a build from an unpacked sdist, which has no history), and must be a unix
# time both a zip and a gzip header can hold (1980 to 2106-02-07, 315532800 to 4294967295, at
# most ten digits): anything else stops the build before it starts, not halfway with a lone sdist
# or both artifacts left unnormalised. `make check` builds at the last second for real
# (scripts/check_sde_range.py). The file
# modes do not depend on the builder's umask either: scripts/reproducible_wheel.py sets them in the
# wheel as reproducible_sdist.py does in the sdist, and `make reproducible` proves it (two builds
# of HEAD, under umask 022 and 0002, must give the same bytes).
BUILD_FLAGS ?=

build:
	rm -rf dist build src/espilon_probe.egg-info
	SOURCE_DATE_EPOCH="$${SOURCE_DATE_EPOCH:-$$($(PYTHON) scripts/source_date_epoch.py)}" && \
	{ case "$$SOURCE_DATE_EPOCH" in ''|*[!0-9]*) false;; *) \
		[ $${#SOURCE_DATE_EPOCH} -le 10 ] && [ "$$SOURCE_DATE_EPOCH" -ge 315532800 ] && \
		[ "$$SOURCE_DATE_EPOCH" -le 4294967295 ];; esac || { \
		echo "make build: SOURCE_DATE_EPOCH must be a unix time from 1980 to 2106 (what a zip" \
			"and a gzip header can hold), not '$$SOURCE_DATE_EPOCH'" >&2; exit 1; }; } && \
	export SOURCE_DATE_EPOCH && \
	$(PYTHON) -m build $(BUILD_FLAGS) && \
	$(PYTHON) scripts/reproducible_sdist.py dist/*.tar.gz && \
	$(PYTHON) scripts/reproducible_wheel.py dist/*.whl

# The committed HEAD built twice, each in its own fresh clone, under umask 022 and under umask
# 0002: the wheel and the sdist must be byte for byte the same (scripts/check_reproducible.py).
reproducible:
	$(PYTHON) scripts/check_reproducible.py --python="$(PYTHON)" --build-flags="$(BUILD_FLAGS)"

# The package gate, the same locally, in CI and in release.yml: strict metadata check, then the
# wheel installed in a fresh venv (probe --version, probe demo, probe info against the toy target,
# stdlib-only import of every module), then a real build of HEAD at the last SOURCE_DATE_EPOCH
# `make build` takes and one past it (scripts/check_sde_range.py). See scripts/smoke_wheel.py and
# RELEASING.md.
check: build
	$(PYTHON) -m twine check --strict dist/*
	$(PYTHON) scripts/smoke_wheel.py
	$(PYTHON) scripts/check_sde_range.py --python="$(PYTHON)" --build-flags="$(BUILD_FLAGS)"

# The documentation site. cli-ref rewrites docs/reference/cli/ from the parsers (commit the result);
# docs checks that reference is fresh and builds the site with --strict, as the CI `docs` job does.
# Needs `pip install --require-hashes -r docs/requirements.txt` (site build only, never a package
# dependency).
cli-ref:
	$(PYTHON) scripts/gen_cli_ref.py

docs:
	$(PYTHON) scripts/gen_cli_ref.py --check
	NO_MKDOCS_2_WARNING=1 $(PYTHON) -m mkdocs build --strict
