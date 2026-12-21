"""The test firmwares under conformance/hardware/ never ask ESP-IDF to burn an eFuse.

An eFuse is one-time programmable: a firmware that sets the wrong option bricks a board for good, or
changes its boot behaviour for good, on its first boot. These boards are flashed by an operator
during the hardware sessions (P6), so the rule is enforced on the build inputs themselves, not left
to a checklist: every `sdkconfig.defaults*` file of every firmware is held to an ALLOWLIST of
options, each one reviewed as eFuse-free. A new option fails this test until someone reviews it and
adds it here; an option from the known eFuse-burning families fails with the reason.

The allowlist is the load-bearing part. A denylist alone could silently pass an eFuse-burning option
nobody thought of; the allowlist fails loud on anything unreviewed.
"""

from __future__ import annotations

import pathlib
import re

import pytest

_HW = pathlib.Path(__file__).resolve().parent.parent / "conformance" / "hardware"

# Reviewed, eFuse-free options, with the only values allowed. None = any value.
_ALLOWED: dict[str, set[str] | None] = {
    "CONFIG_IDF_TARGET": {'"esp32"'},
    "CONFIG_BOOTLOADER_LOG_LEVEL_NONE": {"y"},
    "CONFIG_LOG_DEFAULT_LEVEL_NONE": {"y"},
    "CONFIG_LOG_DEFAULT_LEVEL_INFO": {"y"},
    "CONFIG_ESP_CONSOLE_UART_NONE": {"y"},
    "CONFIG_ESP_CONSOLE_NONE": {"y"},
    "CONFIG_ESP_CONSOLE_SECONDARY_NONE": {"y"},
    "CONFIG_USJ_ENABLE_USB_SERIAL_JTAG": {"y"},
    # The only safe choice of the ROM-log option: every other choice burns an eFuse at first boot.
    "CONFIG_BOOT_ROM_LOG_ALWAYS_ON": {"y"},
    "CONFIG_BT_ENABLED": {"y"},
    "CONFIG_BT_NIMBLE_ENABLED": {"y"},
    "CONFIG_BT_BLUEDROID_ENABLED": {"n"},
    "CONFIG_BT_NIMBLE_ROLE_PERIPHERAL": {"y"},
    "CONFIG_BT_NIMBLE_ROLE_BROADCASTER": {"y"},
    "CONFIG_BT_NIMBLE_ROLE_CENTRAL": {"n"},
    "CONFIG_BT_NIMBLE_ROLE_OBSERVER": {"n"},
    "CONFIG_BT_NIMBLE_MAX_CONNECTIONS": {"1"},
    "CONFIG_BT_NIMBLE_SECURITY_ENABLE": {"n"},
    "CONFIG_BT_NIMBLE_NVS_PERSIST": {"n"},
    "CONFIG_BT_NIMBLE_SVC_GAP_DEVICE_NAME": None,
    "CONFIG_BT_NIMBLE_LOG_LEVEL_WARNING": {"y"},
    "CONFIG_BTDM_CTRL_MODE_BLE_ONLY": {"y"},
    "CONFIG_BTDM_CTRL_MODE_BR_EDR_ONLY": {"n"},
    "CONFIG_BTDM_CTRL_MODE_BTDM": {"n"},
}

# Known eFuse-burning (or eFuse-emulating) families, named so a failure says WHY.
_EFUSE_FAMILIES = (
    "CONFIG_SECURE_",                     # secure boot, flash encryption, ROM download mode, JTAG off
    "CONFIG_EFUSE_",                      # virtual eFuses and custom tables
    "CONFIG_BOOT_ROM_LOG_",               # every choice but ALWAYS_ON burns at first boot
    "CONFIG_BOOTLOADER_APP_ANTI_ROLLBACK",  # burns the secure version
    "CONFIG_ESP_EFUSE_",
)

_LINE = re.compile(r"^(CONFIG_[A-Z0-9_]+)=(.*)$")


def _defaults_files() -> list[pathlib.Path]:
    return sorted(_HW.glob("*/sdkconfig.defaults*"))


def violations(text: str) -> list[str]:
    """Every option line of one sdkconfig.defaults text that is not allowlisted with its value. A
    line that is neither a comment, blank, nor a well-formed `CONFIG_X=value` is refused too: a
    line we cannot interpret is never assumed harmless."""
    out: list[str] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            out.append(f"line {n}: not a CONFIG_X=value line: {line!r}")
            continue
        key, value = m.group(1), m.group(2)
        if key in _ALLOWED:
            allowed = _ALLOWED[key]
            if allowed is not None and value not in allowed:
                out.append(f"line {n}: {key}={value} (reviewed values: {sorted(allowed)})")
            continue
        family = next((f for f in _EFUSE_FAMILIES if key.startswith(f)), None)
        why = f"eFuse family {family}" if family else "not reviewed for eFuse safety"
        out.append(f"line {n}: {key}={value} ({why})")
    return out


def test_the_firmwares_are_found():
    names = {p.parent.name + "/" + p.name for p in _defaults_files()}
    assert {"uart-console-esp32/sdkconfig.defaults",
            "uart-console-esp32/sdkconfig.defaults.esp32c6",
            "gatt-peripheral-esp32/sdkconfig.defaults",
            "gatt-peripheral-esp32/sdkconfig.defaults.esp32",
            "gatt-peripheral-esp32/sdkconfig.defaults.esp32c6"} <= names


@pytest.mark.parametrize("path", _defaults_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_defaults_set_only_reviewed_efuse_free_options(path):
    bad = violations(path.read_text(encoding="utf-8"))
    assert not bad, f"{path}:\n  " + "\n  ".join(bad)


@pytest.mark.parametrize("path", sorted(_HW.glob("*/sdkconfig.defaults.esp32c6")),
                         ids=lambda p: p.parent.name)
def test_c6_defaults_pin_the_rom_log_choice(path):
    # The C6 exposes the eFuse-burning ROM-log choice. Pin the safe one explicitly, so a changed
    # IDF default can never select another.
    assert "CONFIG_BOOT_ROM_LOG_ALWAYS_ON=y" in path.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("line", [
    "CONFIG_BOOT_ROM_LOG_ALWAYS_OFF=y",
    "CONFIG_BOOT_ROM_LOG_ON_GPIO_HIGH=y",
    "CONFIG_SECURE_BOOT=y",
    "CONFIG_SECURE_FLASH_ENC_ENABLED=y",
    "CONFIG_EFUSE_VIRTUAL=y",
    "CONFIG_BOOTLOADER_APP_ANTI_ROLLBACK=y",
    "CONFIG_SOMETHING_NOBODY_REVIEWED=y",
    "CONFIG_BT_NIMBLE_MAX_CONNECTIONS=4",
    "CONFIG_BOOT_ROM_LOG_ALWAYS_ON=n",
    "this is not a config line",
])
def test_the_checker_refuses(line):
    # Negative proof: the checker is not a pass-through.
    assert violations(f"# header\n{line}\n")
