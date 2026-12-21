"""The package gate's own checks go red on the defects they exist for.

`scripts/smoke_wheel.py` is what stands between a build and an upload (`make check`, the CI
`package` job, release.yml). Its installed-wheel half runs in CI on the real build; this file
proves its metadata half on synthetic wheels: a good one passes, and each defect fails loud.
"""

import importlib.util
import pathlib
import tarfile
import zipfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("smoke_wheel", ROOT / "scripts" / "smoke_wheel.py")
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

V = "9.9.9rc1"
GOOD_META = [
    "Metadata-Version: 2.4",
    "Name: espilon-probe",
    f"Version: {V}",
    "License-Expression: GPL-3.0-or-later",
    "License-File: LICENSE",
    "Requires-Python: >=3.10",
    "Provides-Extra: hci",
    'Requires-Dist: bleak>=0.21; extra == "hci"',
    "Provides-Extra: ftdi",
    'Requires-Dist: pyftdi>=0.55; extra == "ftdi"',
    "Provides-Extra: dev",
    'Requires-Dist: pytest; extra == "dev"',
]
ENTRY_POINTS = ("[console_scripts]\nprobe = espilon_probe.cli:main\n"
                "probe-bridge = espilon_probe.bridges.cli:main\n")


def _wheel(tmp_path, meta=GOOD_META, extra_files=(), version=V):
    path = tmp_path / f"espilon_probe-{version}-py3-none-any.whl"
    info = f"espilon_probe-{version}.dist-info/"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("espilon_probe/__init__.py", f'__version__ = "{version}"\n')
        zf.writestr(info + "METADATA", "\n".join(meta) + "\n\nlong description\n")
        zf.writestr(info + "WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n"
                                    "Tag: py3-none-any\n")
        zf.writestr(info + "entry_points.txt", ENTRY_POINTS)
        for name in extra_files:
            zf.writestr(name, "")
    return str(path)


def test_a_good_wheel_passes(tmp_path):
    smoke.check_wheel(_wheel(tmp_path), V)


@pytest.mark.parametrize("defect, meta, files", [
    ("a stray top-level file", GOOD_META, ["tests/test_x.py"]),
    ("a full-text License", GOOD_META + ["License: GNU GPL v3 ..."], []),
    ("a licence classifier", GOOD_META + ["Classifier: License :: OSI Approved"], []),
    ("an unconditional dependency", GOOD_META + ["Requires-Dist: requests"], []),
    ("a dependency on a platform marker", GOOD_META + ['Requires-Dist: pyserial; '
                                                       'sys_platform == "linux"'], []),
    ("an extra pulling more", GOOD_META + ['Requires-Dist: dbus-fast; extra == "hci"'], []),
    ("a missing extra", [m for m in GOOD_META if "ftdi" not in m], []),
    ("an extra extra", GOOD_META + ["Provides-Extra: sdr"], []),
    ("another version", [m.replace(V, "9.9.9") for m in GOOD_META], []),
    ("another name", [m.replace("Name: espilon-probe", "Name: espilon") for m in GOOD_META], []),
])
def test_each_defect_is_red(tmp_path, defect, meta, files):
    with pytest.raises(smoke.SmokeError):
        smoke.check_wheel(_wheel(tmp_path, meta, files), V)


@pytest.mark.parametrize("line, ok", [
    ('bleak>=0.21; extra == "hci"', ("bleak", "hci")),
    ('Py_Ftdi >= 0.55 ; extra=="ftdi"', ("py-ftdi", "ftdi")),
    ("bleak>=0.21", None),
    ('bleak; extra == "hci" or python_version < "3.11"', None),
    ('bleak; extra != "hci"', None),
])
def test_only_an_extra_marker_is_understood(line, ok):
    if ok is None:
        with pytest.raises(smoke.SmokeError):
            smoke.requirement(line)
    else:
        assert smoke.requirement(line) == ok


def _sdist(tmp_path, version=V, names=("PKG-INFO", "pyproject.toml", "LICENSE", "README.md",
                                       "src/espilon_probe/__init__.py")):
    path = tmp_path / f"espilon_probe-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        for name in names:
            tf.addfile(tarfile.TarInfo(f"espilon_probe-{version}/{name}"))   # empty member
    return str(path)


def test_the_artifact_set_is_exactly_one_wheel_and_one_sdist(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    _wheel(dist)
    _sdist(dist)
    wheel, sdist = smoke.artifacts(str(dist), V)
    smoke.check_sdist(sdist, V)
    (dist / "espilon_probe-0.1.0-py3-none-any.whl").write_bytes(b"")     # a stale build
    with pytest.raises(smoke.SmokeError):
        smoke.artifacts(str(dist), V)
    with pytest.raises(smoke.SmokeError):
        smoke.artifacts(str(tmp_path / "absent"), V)


def test_an_sdist_without_its_licence_is_red(tmp_path):
    with pytest.raises(smoke.SmokeError):
        smoke.check_sdist(_sdist(tmp_path, names=("PKG-INFO", "pyproject.toml", "README.md",
                                                  "src/espilon_probe/__init__.py")), V)


def test_the_expected_version_is_the_source_version():
    import espilon_probe
    assert smoke.source_version() == espilon_probe.__version__
