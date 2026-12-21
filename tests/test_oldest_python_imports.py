"""Nothing in the tree reaches a standard-library name of NEWER_THAN_OLDEST unguarded: the modules,
module attributes, builtins and syntax listed there, which the oldest supported Python lacks.

The rc5 review (2.5, BLOCKER): tests/test_source_date_epoch.py imported `tomllib` at module level.
`tomllib` is new in 3.11 and pyproject says `requires-python = ">=3.10"`, so on 3.10 the suite
stopped at collection and the release workflow, whose test job runs 3.10 first, could not pass.
Nobody had run 3.10 on that lot. This gate reads every Python file of the tree on whatever version
runs the suite, so the next such use is red on 3.11 as well, not only on the version that lacks it.

What it checks, exactly, in every file of TREES and at every level (functions included): an
`import` or `from ... import` of a listed module or name (`from datetime import UTC`), a literal
`importlib.import_module("...")`, `import_module("...")` (from `from importlib import
import_module`, under any name) or `__import__("...")` of a listed module, the name given as an
argument or as `name=`, a read of a listed attribute written `module.attribute` where `module` is
bound by an `import` or a `from ... import` of that file (`hashlib.file_digest`, and
`path.splitroot` after `from os import path`; a name bound both ways is read both ways), a listed
builtin (`ExceptionGroup`), and `except*`. Every file of TREES is also compiled by
`test_every_file_compiles_on_this_python`, so on the 3.10 job of the CI matrix syntax newer than
3.10 is red in any of them, the files no test imports (demo/demo_bridge.py, demo/render_agg.py)
included. A use is guarded only
inside a `try` that catches the error it raises on the old version (ImportError for an import,
AttributeError for an attribute, NameError for a builtin), or as the argument of
`pytest.importorskip(...)`, which skips the test that needs it, reason given.

What it does not see: a name missing from the list, a newer keyword argument or behaviour of an
old function, a method added to an old class, `getattr` or a computed name, a guard that does not
guard the use (a function defined inside the `try` and called outside it), a guard whose handler
re-raises (`except ImportError: raise` is taken as a guard), syntax newer than 3.10 other than
`except*` when the suite runs on 3.11 or later (the compile test above sees it on 3.10 only), and
in general any code it does not model. The list is kept true by
`test_the_list_is_true_on_this_python`, which every Python of the CI matrix runs; the 3.10 job of
that matrix (.github/workflows/ci.yml, release.yml) is the net for the rest.
"""

import ast
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TREES = ("src", "tests", "scripts", "conformance", "contrib", "demo", ".github")

# Standard-library names added after the oldest Python pyproject supports, with the version that
# added them: modules ("tomllib"), module attributes ("datetime.UTC") and builtins ("builtins.X").
# Add the name of any new API the tree starts to use; test_the_list_is_true_on_this_python checks
# each entry against the Python that runs the suite.
NEWER_THAN_OLDEST = {
    "tomllib": (3, 11), "wsgiref.types": (3, 11),
    "builtins.ExceptionGroup": (3, 11), "builtins.BaseExceptionGroup": (3, 11),
    "datetime.UTC": (3, 11),
    "enum.StrEnum": (3, 11), "enum.ReprEnum": (3, 11), "enum.EnumCheck": (3, 11),
    "enum.FlagBoundary": (3, 11), "enum.verify": (3, 11), "enum.member": (3, 11),
    "enum.nonmember": (3, 11), "enum.global_enum": (3, 11),
    "typing.Self": (3, 11), "typing.LiteralString": (3, 11), "typing.Never": (3, 11),
    "typing.assert_never": (3, 11), "typing.assert_type": (3, 11), "typing.reveal_type": (3, 11),
    "typing.Required": (3, 11), "typing.NotRequired": (3, 11), "typing.TypeVarTuple": (3, 11),
    "typing.Unpack": (3, 11), "typing.dataclass_transform": (3, 11),
    "typing.get_overloads": (3, 11), "typing.clear_overloads": (3, 11),
    "hashlib.file_digest": (3, 11),
    "asyncio.TaskGroup": (3, 11), "asyncio.timeout": (3, 11), "asyncio.timeout_at": (3, 11),
    "asyncio.Runner": (3, 11), "asyncio.Barrier": (3, 11),
    "contextlib.chdir": (3, 11), "operator.call": (3, 11), "math.exp2": (3, 11),
    "math.cbrt": (3, 11), "logging.getLevelNamesMapping": (3, 11), "re.NOFLAG": (3, 11),
    "inspect.getmembers_static": (3, 11), "locale.getencoding": (3, 11),
    "itertools.batched": (3, 12), "typing.override": (3, 12), "typing.TypeAliasType": (3, 12),
    "calendar.Month": (3, 12), "math.sumprod": (3, 12), "os.path.splitroot": (3, 12),
    "warnings.deprecated": (3, 13), "copy.replace": (3, 13), "typing.ReadOnly": (3, 13),
    "typing.TypeIs": (3, 13), "base64.z85encode": (3, 13), "math.fma": (3, 13),
    "os.process_cpu_count": (3, 13), "queue.ShutDown": (3, 13),
}

_ANY = {"Exception", "BaseException"}
_ERRORS = {"import": {"ImportError", "ModuleNotFoundError"} | _ANY,
           "attribute": {"AttributeError"} | _ANY,
           "builtin": {"NameError"} | _ANY,
           "syntax": set()}                     # `except*` cannot be guarded: it does not parse


def _oldest_supported() -> tuple[int, int]:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^requires-python\s*=\s*">=\s*(\d+)\.(\d+)"', text, re.M)
    assert m, "pyproject.toml has no requires-python of the form >=X.Y"
    return int(m.group(1)), int(m.group(2))


def _caught(handler: ast.ExceptHandler) -> set[str]:
    t = handler.type
    if t is None:
        return set(_ANY)
    return {n.id for n in (t.elts if isinstance(t, ast.Tuple) else [t]) if isinstance(n, ast.Name)}


def _dotted(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


def _module_aliases(tree: ast.AST) -> dict[str, set[str]]:
    """{local name: what it may name} for every `import a.b [as c]` and `from a import b [as c]` of
    the file: `import os.path` binds `os` (and reads of `os.path.x` are then seen through `os`),
    `import os.path as p` binds `p`, `from os import path` binds `path` to `os.path`. A name bound
    more than once keeps every meaning, so that one binding never hides another."""
    aliases: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    aliases.setdefault(a.asname, set()).add(a.name)
                else:
                    top = a.name.split(".")[0]
                    aliases.setdefault(top, set()).add(top)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for a in node.names:
                if a.name != "*":
                    aliases.setdefault(a.asname or a.name, set()).add(f"{node.module}.{a.name}")
    return aliases


def _import_call_target(node: ast.Call, aliases: dict[str, set[str]]):
    """The literal module name a call imports, when it is `__import__`, `importlib.import_module`
    or a name bound to `importlib.import_module` (or `import_module` itself), given as the first
    argument or as `name=`; else None."""
    func = _dotted(node.func)
    if func is None:
        return None
    head, _, rest = func.partition(".")
    meanings = {func} | {m + ("." + rest if rest else "") for m in aliases.get(head, ())}
    if not meanings & {"__import__", "importlib.import_module", "import_module"}:
        return None
    arg = node.args[0] if node.args else next(
        (k.value for k in node.keywords if k.arg == "name"), None)
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    return None


def _unguarded_imports(tree: ast.AST, newer: set[str]) -> list[tuple[int, str]]:
    """(line, name) of every use of a name in `newer` that no enclosing try guards (see the module
    docstring for the uses and the guards)."""
    found = []
    aliases = _module_aliases(tree)
    builtins = {n.split(".", 1)[1] for n in newer if n.startswith("builtins.")}

    def is_newer(name: str) -> bool:
        parts = name.split(".")
        return any(".".join(parts[:i]) in newer for i in range(1, len(parts) + 1))

    def flag(node, name, kind, caught):
        if is_newer(name) and not caught & _ERRORS[kind]:
            found.append((node.lineno, name))

    def visit(node, caught):
        if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            if type(node).__name__ == "TryStar":
                found.append((node.lineno, "except*"))
            inner = set(caught)
            for h in node.handlers:
                inner |= _caught(h)
            for child in node.body:
                visit(child, inner)
            for child in node.handlers + node.orelse + node.finalbody:
                visit(child, caught)
            return
        if isinstance(node, ast.Import):
            for a in node.names:
                flag(node, a.name, "import", caught)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            flag(node, node.module, "import", caught)
            for a in node.names:
                flag(node, f"{node.module}.{a.name}", "import", caught)
        elif isinstance(node, ast.Call) and _dotted(node.func) == "pytest.importorskip":
            for child in node.args[1:] + [k.value for k in node.keywords]:
                visit(child, caught)
            return                              # its first argument is the guarded name
        elif isinstance(node, ast.Call) and _import_call_target(node, aliases) is not None:
            flag(node, _import_call_target(node, aliases), "import", caught)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            dotted = _dotted(node)
            head = dotted.split(".")[0] if dotted else None
            if head in aliases:
                for meaning in sorted(aliases[head]):
                    flag(node, meaning + dotted[len(head):], "attribute", caught)
                return                          # its inner attributes are prefixes, read here
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) \
                and node.id in builtins and node.id not in aliases:
            flag(node, f"builtins.{node.id}", "builtin", caught)
        for child in ast.iter_child_nodes(node):
            visit(child, caught)
    visit(tree, set())
    return found


def _newer_modules() -> set[str]:
    oldest = _oldest_supported()
    return {name for name, since in NEWER_THAN_OLDEST.items() if since > oldest}


def _python_files():
    for top in TREES:
        base = ROOT / top
        if base.is_dir():
            for p in sorted(base.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    yield p


def test_no_unguarded_import_of_a_module_the_oldest_python_lacks():
    newer = _newer_modules()
    assert "tomllib" in newer                      # the gate guards something on this pyproject
    bad = []
    files = list(_python_files())
    for p in files:
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        bad += [f"{p.relative_to(ROOT)}:{line}: {name}"
                for line, name in _unguarded_imports(tree, newer)]
    assert len(files) > 200, len(files)
    smoke = ROOT / ".github" / "smoke_session.py"
    if smoke.exists():                             # a checkout; the sdist does not ship it
        assert smoke in files
    assert not bad, "needs Python above requires-python, guard it (pytest.importorskip): " + \
        "; ".join(bad)


def _exists(name: str) -> bool:
    import importlib
    parts = name.split(".")
    for i in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:i]))
        except ImportError:
            continue
        for attr in parts[i:]:
            if not hasattr(obj, attr):
                return False
            obj = getattr(obj, attr)
        return True
    return False


def test_every_file_compiles_on_this_python():
    """Every Python file of TREES, the ones no test imports included, compiles on the Python that
    runs the suite: on the 3.10 job of the CI matrix, syntax newer than 3.10 is red wherever it is,
    with the file and the line. The gate above already stopped on such a file, but only because
    its own `ast.parse` raised; the module docstring said "a SyntaxError at collection", which is
    true only of the files pytest collects or imports, not of demo/demo_bridge.py or
    demo/render_agg.py."""
    bad = []
    files = list(_python_files())
    for p in files:
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec", dont_inherit=True)
        except SyntaxError as e:
            bad.append(f"{p.relative_to(ROOT)}:{e.lineno}: {e.msg}")
    assert len(files) > 200, len(files)
    assert "demo" in TREES
    for script in (ROOT / "demo" / "render_agg.py", ROOT / "demo" / "demo_bridge.py"):
        if script.exists():                        # a checkout; the sdist does not ship demo/
            assert script in files
    assert not bad, f"does not compile on {sys.version_info[:2]}: " + "; ".join(bad)


@pytest.mark.parametrize("name", sorted(NEWER_THAN_OLDEST))
def test_the_list_is_true_on_this_python(name):
    """Each entry exists from its version on and not before, on the Python running the suite: on
    the CI matrix (3.10 to 3.13) every entry is checked on both sides of its version."""
    since = NEWER_THAN_OLDEST[name]
    assert _exists(name) == (sys.version_info[:2] >= since), (name, since, sys.version_info[:2])


def test_the_gate_sees_a_module_level_import_and_accepts_the_guarded_forms():
    """Negative proof: the planted module-level import (the rc5 file's line) is found, the guarded
    forms are not."""
    newer = _newer_modules()
    assert _unguarded_imports(ast.parse("import os\nimport tomllib\n"), newer) == [(2, "tomllib")]
    assert _unguarded_imports(ast.parse("def f():\n    from tomllib import loads\n"), newer) \
        == [(2, "tomllib"), (2, "tomllib.loads")]
    assert _unguarded_imports(ast.parse("from wsgiref import types\n"), newer) \
        == [(1, "wsgiref.types")]
    guarded = ("try:\n    import tomllib\nexcept ModuleNotFoundError:\n    tomllib = None\n"
               "import pytest\ntomllib = pytest.importorskip('tomllib')\n")
    assert _unguarded_imports(ast.parse(guarded), newer) == []
    # an except that does not catch the import's failure guards nothing
    assert _unguarded_imports(ast.parse("try:\n    import tomllib\nexcept KeyError:\n    pass\n"),
                              newer) == [(2, "tomllib")]


# The rc6 review's counterexamples (its g1_gates_fooled.py): each breaks Python 3.10, the rc6 gate
# passed every one. `except*` is checked where it parses (3.11 and later).
FOOLED_RC6 = {
    "from datetime import UTC": ("from datetime import UTC\n", [(1, "datetime.UTC")]),
    "from enum import StrEnum": ("from enum import StrEnum\n", [(1, "enum.StrEnum")]),
    "from typing import Self": ("from typing import Self\n", [(1, "typing.Self")]),
    "hashlib.file_digest": ("import hashlib\nf = hashlib.file_digest\n",
                            [(2, "hashlib.file_digest")]),
    "importlib.import_module('tomllib')": ("import importlib\n"
                                           "t = importlib.import_module('tomllib')\n",
                                           [(2, "tomllib")]),
    "__import__('tomllib')": ("t = __import__('tomllib')\n", [(1, "tomllib")]),
    "an alias": ("import datetime as dt\nz = dt.UTC\n", [(2, "datetime.UTC")]),
    "a builtin": ("def f():\n    raise ExceptionGroup('x', [])\n",
                  [(2, "builtins.ExceptionGroup")]),
    "a dotted module": ("import os.path\nr = os.path.splitroot('/a')\n",
                        [(2, "os.path.splitroot")]),
}


def test_the_gate_sees_each_counterexample_of_the_rc6_review():
    newer = _newer_modules()
    for label, (src, want) in FOOLED_RC6.items():
        assert _unguarded_imports(ast.parse(src), newer) == want, label
    if sys.version_info >= (3, 11):
        src = "try:\n    pass\nexcept* ValueError:\n    pass\n"
        assert _unguarded_imports(ast.parse(src), newer) == [(1, "except*")]


# The rc7 review's plants (its g2_plant.py) that the rc7 gate passed and this one sees.
FOOLED_RC7 = {
    "from os import path + path.splitroot": ("from os import path\nr = path.splitroot('/a')\n",
                                             [(2, "os.path.splitroot")]),
    "a bare import_module": ("from importlib import import_module\n"
                             "t = import_module('tomllib')\n", [(2, "tomllib")]),
    "import_module under another name": ("from importlib import import_module as im\n"
                                         "t = im('tomllib')\n", [(2, "tomllib")]),
    "the name= keyword": ("import importlib\nt = importlib.import_module(name='tomllib')\n",
                          [(2, "tomllib")]),
    "a name bound twice": ("import datetime\nfrom datetime import datetime\nz = datetime.UTC\n",
                           [(3, "datetime.UTC")]),
}


def test_the_gate_sees_each_counterexample_of_the_rc7_review():
    newer = _newer_modules()
    for label, (src, want) in FOOLED_RC7.items():
        assert _unguarded_imports(ast.parse(src), newer) == want, label
    fine = ("from os import path\nr = path.join('a', 'b')\n"
            "from importlib import import_module\nm = import_module('json')\n")
    assert _unguarded_imports(ast.parse(fine), newer) == []


def test_the_guards_it_accepts_catch_the_right_error():
    newer = _newer_modules()
    accepted = [
        "try:\n    from datetime import UTC\nexcept ImportError:\n    UTC = None\n",
        "import hashlib\ntry:\n    f = hashlib.file_digest\nexcept AttributeError:\n    f = None\n",
        "try:\n    E = ExceptionGroup\nexcept NameError:\n    E = None\n",
        "import pytest\nt = pytest.importorskip('tomllib')\n",
        "UTC = 1\nx = UTC\n",                      # a name of the file, not datetime's
        "class C:\n    UTC = 1\nx = C.UTC\n",
    ]
    for src in accepted:
        assert _unguarded_imports(ast.parse(src), newer) == [], src
    refused = {
        "try:\n    from datetime import UTC\nexcept AttributeError:\n    pass\n":
            [(2, "datetime.UTC")],
        "import hashlib\ntry:\n    f = hashlib.file_digest\nexcept ImportError:\n    pass\n":
            [(3, "hashlib.file_digest")],
        "import pytest\nt = pytest.importorskip('x', reason=str(__import__('tomllib')))\n":
            [(2, "tomllib")],
    }
    for src, want in refused.items():
        assert _unguarded_imports(ast.parse(src), newer) == want, src
