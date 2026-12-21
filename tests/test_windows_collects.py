"""Every test module imports on Windows, as far as the names listed here go: the code a test module
runs when it is imported reaches no POSIX-only module and no POSIX-only attribute, unless a guard
keeps it off Windows.

The rc6 Windows run (W08) stopped at collection: two new test files imported `fcntl` at their top,
so on Windows the whole suite was interrupted before a single test ran, the POSIX skip markers of
those files never reached. A test that needs a POSIX module imports it inside the test (its marker
skips it first), or at the top inside `try ... except ImportError`, as tests/test_console.py does
for termios. This gate reads every test file on any host, so the next such import is red on Linux
too.

What it checks, exactly. The code that runs at import is the module's statements, the bodies of
its classes (a class body runs at import), the decorators and default values of its functions,
and the branches of an `if`, `for`, `while`, `with` or `try` among those; function and lambda
bodies are not entered. In that code it flags an import of a module of POSIX_ONLY (`import`,
`from ... import`, and `__import__("...")`, `importlib.import_module("...")` or a bare
`import_module("...")` with a literal name), an attribute of POSIX_ONLY_ATTRS imported by name
(`from signal import SIGKILL`, `from os import getuid`), and a read of one written
`module.attribute` (`signal.SIGKILL`, `os.getuid`...) or, for a signal, `signal.Signals.NAME`. Guards it accepts: a `try` (or `contextlib.suppress`) that
catches the error the line raises on Windows (ImportError for an import, AttributeError for an
attribute); an `if` whose test it can evaluate for Windows and finds false there, and the `else`
of one it finds true; the same for the arms of `x if c else y`, and for the operands of `and` and
`or` past the one at which Windows stops evaluating. It evaluates `os.name` and `sys.platform`
compared with literals, `sys.platform.startswith(...)`, the tests/_host.py flags HAS_PTY,
HAS_SOCKETCAN and POSIX (imported from `_host`), `hasattr` of a listed attribute,
`__name__ == "__main__"`, and `not`, `and`, `or` of those. A test it cannot evaluate guards
neither branch.

What it does not see: a name missing from the two lists, an attribute reached through an alias,
`getattr` or a computed name, a module imported by a module the test imports, the body of a
function the module calls at import (`def _f(): import fcntl` then `F = _f()`: function bodies are
not entered), a guard whose handler re-raises (`except ImportError: raise` is taken as a guard),
an import statement inside a `match` (its cases are read as an expression, not as statements),
anything that fails on Windows for another reason than a missing name, and in general any code
it does not model. The Windows job of the CI matrix (.github/workflows/ci.yml) is the net for
those; this gate keeps the known ways red on every host.
"""

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Standard-library modules that exist on POSIX only (absent from a Windows CPython).
POSIX_ONLY = {"fcntl", "termios", "tty", "pty", "grp", "pwd", "resource", "posix", "syslog",
              "crypt", "nis", "spwd", "readline", "curses"}

# Attributes of a cross-platform standard-library module that a Windows CPython does not have.
POSIX_ONLY_ATTRS = {
    ("os", a) for a in ("getuid", "geteuid", "getgid", "getegid", "getgroups", "setuid",
                        "setgid", "fork", "forkpty", "setsid", "getsid", "setpgid", "getpgid",
                        "getpgrp", "killpg", "openpty", "WNOHANG", "O_NOCTTY", "O_NONBLOCK",
                        "mkfifo", "sync", "uname", "getloadavg", "sched_getaffinity",
                        "posix_spawn", "pipe2", "wait3", "wait4", "chown", "lchown", "fchown")
} | {
    ("signal", a) for a in ("SIGKILL", "SIGHUP", "SIGQUIT", "SIGUSR1", "SIGUSR2", "SIGALRM",
                            "SIGCHLD", "SIGPIPE", "SIGSTOP", "SIGCONT", "SIGTSTP", "SIGTTIN",
                            "SIGTTOU", "SIGWINCH", "SIGIO", "SIGURG", "SIGXCPU", "SIGPROF",
                            "alarm", "setitimer", "getitimer", "pause", "pthread_kill",
                            "pthread_sigmask", "sigwait", "sigtimedwait", "siginterrupt",
                            "ITIMER_REAL")
} | {
    ("socket", a) for a in ("AF_CAN", "PF_CAN", "CAN_RAW", "AF_PACKET", "AF_NETLINK",
                            "SOL_CAN_RAW", "CAN_RAW_FILTER")
} | {("select", a) for a in ("poll", "epoll", "kqueue", "POLLIN", "POLLOUT", "POLLHUP")}

# The tests/_host.py flags that are false on Windows (no pty, no SocketCAN, not POSIX).
HOST_FLAGS_FALSE_ON_WINDOWS = {"HAS_PTY", "HAS_SOCKETCAN", "POSIX"}

_ANY = {"Exception", "BaseException"}
_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError"} | _ANY
_ATTRIBUTE_ERRORS = {"AttributeError"} | _ANY


def _caught(handler: ast.ExceptHandler) -> set[str]:
    t = handler.type
    if t is None:
        return set(_ANY)
    return {n.id for n in (t.elts if isinstance(t, ast.Tuple) else [t]) if isinstance(n, ast.Name)}


def _suppressed(item: ast.withitem) -> set[str]:
    """What `with contextlib.suppress(E...)` (or a bare `suppress(...)`) swallows; else nothing."""
    call = item.context_expr
    if isinstance(call, ast.Call):
        f = call.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if name == "suppress":
            return {a.id for a in call.args if isinstance(a, ast.Name)}
    return set()


def _dotted(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


_PLATFORM = {"os.name": "nt", "sys.platform": "win32"}


def _compare_on_windows(test: ast.Compare):
    left, op, right = test.left, test.ops[0], test.comparators[0]
    if _dotted(right) in (*_PLATFORM, "__name__") and isinstance(op, (ast.Eq, ast.NotEq)):
        left, right = right, left
    if _dotted(left) == "__name__":
        # pytest imports a test file under its module name: a `__main__` block never runs then
        if isinstance(right, ast.Constant) and right.value == "__main__":
            return {ast.Eq: False, ast.NotEq: True}.get(type(op))
        return None
    value = _PLATFORM.get(_dotted(left) or "")
    if value is None:
        return None
    if isinstance(right, ast.Constant) and isinstance(right.value, str):
        others = [right.value]
    elif isinstance(right, (ast.Tuple, ast.List, ast.Set)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in right.elts):
        others = [e.value for e in right.elts]
    else:
        return None
    if isinstance(op, (ast.Eq, ast.NotEq)) and len(others) == 1:
        return (value == others[0]) == isinstance(op, ast.Eq)
    if isinstance(op, (ast.In, ast.NotIn)) and not isinstance(right, ast.Constant):
        return (value in others) == isinstance(op, ast.In)
    return None


def _on_windows(test, host_flags: set[str]):
    """The value of `test` on Windows, True or False, or None when the source cannot tell. Never a
    guess: a form the module docstring does not list is None."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        v = _on_windows(test.operand, host_flags)
        return None if v is None else not v
    if isinstance(test, ast.BoolOp):
        vals = [_on_windows(v, host_flags) for v in test.values]
        if isinstance(test.op, ast.And):
            return False if False in vals else (None if None in vals else True)
        return True if True in vals else (None if None in vals else False)
    if isinstance(test, ast.Name) and test.id in host_flags:
        return False
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        return _compare_on_windows(test)
    if isinstance(test, ast.Call) and not test.keywords and len(test.args) in (1, 2):
        f, args = test.func, test.args
        if isinstance(f, ast.Attribute) and f.attr == "startswith" and len(args) == 1 \
                and _dotted(f.value) == "sys.platform" and isinstance(args[0], ast.Constant) \
                and isinstance(args[0].value, str):
            return _PLATFORM["sys.platform"].startswith(args[0].value)
        if _dotted(f) == "hasattr" and len(args) == 2 and isinstance(args[0], ast.Name) \
                and isinstance(args[1], ast.Constant) \
                and (args[0].id, args[1].value) in POSIX_ONLY_ATTRS:
            return False
    return None


def _expression_findings(node, caught: set[str], host_flags: set[str]) -> list[tuple[int, str]]:
    """The POSIX-only names an expression evaluated at import reaches. A lambda's body runs later:
    only its default values are read. `and`, `or` and `x if c else y` stop where Windows would:
    the operands after one whose value on Windows ends the expression are not read."""
    found = []

    def walk(n):
        if n is None:
            return
        if isinstance(n, ast.Lambda):
            for d in n.args.defaults + n.args.kw_defaults:
                walk(d)
            return
        if isinstance(n, ast.BoolOp):
            stop = isinstance(n.op, ast.Or)         # `or` stops at a true value, `and` at a false
            for v in n.values:
                walk(v)
                if _on_windows(v, host_flags) is stop:
                    break
            return
        if isinstance(n, ast.IfExp):
            walk(n.test)
            on_windows = _on_windows(n.test, host_flags)
            if on_windows is not False:
                walk(n.body)
            if on_windows is not True:
                walk(n.orelse)
            return
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str) \
                and _dotted(n.func) in ("__import__", "importlib.import_module", "import_module") \
                and n.args[0].value.split(".")[0] in POSIX_ONLY and not caught & _IMPORT_ERRORS:
            found.append((n.lineno, n.args[0].value))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) \
                and (n.value.id, n.attr) in POSIX_ONLY_ATTRS and not caught & _ATTRIBUTE_ERRORS:
            found.append((n.lineno, f"{n.value.id}.{n.attr}"))
        if isinstance(n, ast.Attribute) and _dotted(n.value) == "signal.Signals" \
                and ("signal", n.attr) in POSIX_ONLY_ATTRS and not caught & _ATTRIBUTE_ERRORS:
            found.append((n.lineno, f"signal.Signals.{n.attr}"))
        for child in ast.iter_child_nodes(n):
            walk(child)
    walk(node)
    return found


def module_level_posix_imports(tree: ast.Module) -> list[tuple[int, str]]:
    """(line, name) of each POSIX-only module or attribute that the code run at import reaches,
    unless a guard keeps it off Windows (the module docstring lists the code and the guards)."""
    host_flags = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "_host":
            host_flags |= {a.asname or a.name for a in node.names
                           if a.name in HOST_FLAGS_FALSE_ON_WINDOWS}
    found = []

    def exprs(nodes, caught):
        for n in nodes:
            found.extend(_expression_findings(n, caught, host_flags))

    def visit(stmts, caught):
        for node in stmts:
            if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
                inner = set(caught)
                for h in node.handlers:
                    inner |= _caught(h)
                visit(node.body, inner)
                visit(node.orelse + node.finalbody, caught)
                for h in node.handlers:
                    exprs([h.type], caught)
                    visit(h.body, caught)
            elif isinstance(node, ast.If):
                exprs([node.test], caught)
                on_windows = _on_windows(node.test, host_flags)
                if on_windows is not False:
                    visit(node.body, caught)
                if on_windows is not True:
                    visit(node.orelse, caught)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                inner = set(caught)
                for item in node.items:
                    exprs([item.context_expr, item.optional_vars], caught)
                    inner |= _suppressed(item)
                visit(node.body, inner)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                exprs([getattr(node, "iter", None), getattr(node, "test", None)], caught)
                visit(node.body + node.orelse, caught)
            elif isinstance(node, ast.ClassDef):
                exprs(node.decorator_list + node.bases + [k.value for k in node.keywords], caught)
                visit(node.body, caught)            # a class body runs at import
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                exprs(node.decorator_list + node.args.defaults + node.args.kw_defaults, caught)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif node.module and node.level == 0:
                    names = [node.module]
                if not caught & _IMPORT_ERRORS:
                    found.extend((node.lineno, n) for n in names
                                 if n.split(".")[0] in POSIX_ONLY)
                    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                        # `from os import getuid` is an ImportError on Windows
                        found.extend((node.lineno, f"{node.module}.{a.name}") for a in node.names
                                     if (node.module, a.name) in POSIX_ONLY_ATTRS)
            else:
                exprs([node], caught)
    visit(tree.body, set())
    return found


def test_no_test_module_imports_a_posix_only_module_at_its_top():
    files = sorted((ROOT / "tests").rglob("*.py"))
    assert len(files) > 100, len(files)
    bad = []
    for p in files:
        if "__pycache__" in p.parts:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        bad += [f"{p.relative_to(ROOT)}:{line}: {name}"
                for line, name in module_level_posix_imports(tree)]
    assert not bad, "would stop the Windows collection, reach it inside the test: " + \
        "; ".join(bad)


def test_the_gate_sees_a_top_level_import_and_accepts_the_guarded_forms():
    """Negative proof: the line that stopped the Windows run is found; the guarded forms are not."""
    assert module_level_posix_imports(ast.parse("import os\nimport fcntl\n")) == [(2, "fcntl")]
    assert module_level_posix_imports(ast.parse("from termios import TCSANOW\n")) \
        == [(1, "termios")]
    guarded = ("try:\n    import termios\nexcept ImportError:\n    termios = None\n"
               "def test_x():\n    import fcntl\n    fcntl.flock\n    os.getuid()\n")
    assert module_level_posix_imports(ast.parse(guarded)) == []
    assert module_level_posix_imports(
        ast.parse("try:\n    import pty\nexcept KeyError:\n    pass\n")) == [(2, "pty")]
    host = "from _host import HAS_PTY, POSIX\n"
    assert module_level_posix_imports(ast.parse(host + "if HAS_PTY:\n    import termios\n")) == []
    assert module_level_posix_imports(ast.parse("if os.name != 'nt':\n    import grp\n")) == []
    assert module_level_posix_imports(ast.parse("if os.name == 'posix':\n    import grp\n")) == []
    assert module_level_posix_imports(
        ast.parse("if sys.platform == 'win32':\n    pass\nelse:\n    import pwd\n")) == []
    assert module_level_posix_imports(ast.parse("if DEBUG:\n    import fcntl\n")) \
        == [(2, "fcntl")]


# The rc6 review's counterexamples (its g1_gates_fooled.py) and two more of the same kind: each
# stops a Windows collection; the rc6 gate passed every one.
FOOLED_RC6 = {
    "an import in a class body": ("class TestPlanted:\n    import fcntl\n", [(2, "fcntl")]),
    "an inverted os.name guard": ("import os\nif os.name == 'nt':\n    import fcntl\n",
                                  [(3, "fcntl")]),
    "a HAS_ name not from _host": ("HAS_COFFEE = True\nif HAS_COFFEE:\n    import termios\n",
                                   [(3, "termios")]),
    "an import in a with block": ("import contextlib\nwith contextlib.suppress(KeyError):\n"
                                  "    import fcntl\n", [(3, "fcntl")]),
    "a decorator argument": ("import pytest\n@pytest.mark.skipif(not __import__('fcntl'), "
                             "reason='x')\ndef test_a():\n    pass\n", [(2, "fcntl")]),
    "signal.SIGKILL at the top": ("import signal\nK = signal.SIGKILL\n", [(2, "signal.SIGKILL")]),
    "os.getuid() at the top": ("import os\nUID = os.getuid()\n", [(2, "os.getuid")]),
    "importlib at the top": ("import importlib\nf = importlib.import_module('fcntl')\n",
                             [(2, "fcntl")]),
    "a default value": ("import os\ndef f(uid=os.getuid()):\n    pass\n", [(2, "os.getuid")]),
    "a class attribute": ("import signal\nclass T:\n    SIG = signal.SIGHUP\n",
                          [(3, "signal.SIGHUP")]),
}


def test_the_gate_sees_each_counterexample_of_the_rc6_review():
    for label, (src, want) in FOOLED_RC6.items():
        assert module_level_posix_imports(ast.parse(src)) == want, label


# The rc7 review's plants (its g2_plant.py) that the rc7 gate passed and this one sees.
FOOLED_RC7 = {
    "from signal import SIGKILL": ("from signal import SIGKILL\n", [(1, "signal.SIGKILL")]),
    "from os import getuid": ("from os import getuid as uid\n", [(1, "os.getuid")]),
    "signal.Signals.SIGKILL": ("import signal\nK = signal.Signals.SIGKILL\n",
                               [(2, "signal.Signals.SIGKILL")]),
    "a bare import_module": ("from importlib import import_module\nf = import_module('fcntl')\n",
                             [(2, "fcntl")]),
}


def test_the_gate_sees_each_counterexample_of_the_rc7_review():
    for label, (src, want) in FOOLED_RC7.items():
        assert module_level_posix_imports(ast.parse(src)) == want, label
    guarded = ("try:\n    from signal import SIGKILL\nexcept ImportError:\n    SIGKILL = 9\n"
               "from os import getpid\nfrom signal import SIGTERM\n")
    assert module_level_posix_imports(ast.parse(guarded)) == []


def test_the_guards_it_accepts_point_the_right_way():
    accepted = {
        "except ImportError": "try:\n    import fcntl\nexcept ImportError:\n    fcntl = None\n",
        "suppress(ImportError)": "import contextlib\nwith contextlib.suppress(ImportError):\n"
                                 "    import fcntl\n",
        "except AttributeError": ("try:\n    K = signal.SIGKILL\nexcept AttributeError:\n"
                                  "    K = 9\n"),
        "a hasattr test": "if hasattr(os, 'getuid'):\n    UID = os.getuid()\n",
        "the else of not POSIX": "from _host import POSIX\nif not POSIX:\n    pass\nelse:\n"
                                 "    import pwd\n",
        "a lambda body": "import os\nUID = lambda: os.getuid()\n",
        "a __main__ block": "if __name__ == '__main__':\n    import fcntl\n",
        "posix and anything": "if os.name == 'posix' and DEBUG:\n    import fcntl\n",
        "a platform in a tuple": "if sys.platform in ('linux', 'darwin'):\n    import fcntl\n",
        "a short-circuit and": "import os\nR = hasattr(os, 'geteuid') and os.geteuid() == 0\n",
        "a short-circuit or": "R = os.name == 'nt' or os.geteuid() == 0\n",
        "a conditional expression": "S = signal.SIGKILL if os.name == 'posix' else None\n",
    }
    for label, src in accepted.items():
        assert module_level_posix_imports(ast.parse(src)) == [], label
    refused = {
        "except ImportError around an attribute":
            ("try:\n    K = signal.SIGKILL\nexcept ImportError:\n    pass\n",
             [(2, "signal.SIGKILL")]),
        "posix or anything": ("if os.name == 'posix' or DEBUG:\n    import fcntl\n",
                              [(2, "fcntl")]),
        "the else of a posix test": ("if os.name == 'posix':\n    pass\nelse:\n    import fcntl\n",
                                     [(4, "fcntl")]),
        "a HAS_PTY not from _host": ("HAS_PTY = True\nif HAS_PTY:\n    import pty\n",
                                     [(3, "pty")]),
        "a platform in a string": ("if sys.platform in 'linux':\n    import fcntl\n",
                                   [(2, "fcntl")]),
        "an and that goes on on Windows": ("R = os.name == 'nt' and os.geteuid() == 0\n",
                                           [(1, "os.geteuid")]),
        "the wrong arm of a conditional": ("S = signal.SIGKILL if os.name == 'nt' else None\n",
                                           [(1, "signal.SIGKILL")]),
    }
    for label, (src, want) in refused.items():
        assert module_level_posix_imports(ast.parse(src)) == want, label
