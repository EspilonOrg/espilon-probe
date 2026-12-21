"""The package version shown in the site's footer, read from the one place it is written.

pyproject.toml takes the version from `espilon_probe.__version__` (src/espilon_probe/__init__.py),
so the site reads the same line, as text: importing the package is not needed and the image build
copies only that file. The value lands in `config.extra.probe_version`, which
overrides/partials/footer.html prints. A file without exactly one `__version__ = "..."` line stops
the build: a footer with no version, or a guessed one, is worse than no site.
"""

import pathlib
import re

from mkdocs.exceptions import PluginError

SOURCE = pathlib.Path("src") / "espilon_probe" / "__init__.py"
LINE = re.compile(r'^__version__\s*=\s*"([^"\s]+)"\s*$', re.M)


def read_version(path: pathlib.Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginError(f"probe_version hook: cannot read {path}: {exc}") from exc
    found = LINE.findall(text)
    if len(found) != 1:
        raise PluginError(f"probe_version hook: {path} has {len(found)} __version__ line(s), "
                          "expected one")
    return found[0]


def on_config(config):
    root = pathlib.Path(config.config_file_path).resolve().parent
    config.extra["probe_version"] = read_version(root / SOURCE)
    return config
