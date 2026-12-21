"""docs/reference/wire-protocol.md is the normative v1 reference, held equal to the code both ways.

Three sources are compared, each read authoritatively (no grep):

  - the CODE: the AST of `src/espilon_probe` - every message type constant of `core/wire.py`, every
    field the code puts in a message dict, every key it reads off a message, every `config` key a
    side writes or a medium reads, every capabilities and radio key it builds, every OP verb and
    its arguments built by `protocols/`;
  - the TABLE: `wire.MESSAGES` / `wire.OBJECTS`, the machine-readable form of the reference;
  - the DOCUMENT: its message, object, OP and bounds tables, and its byte vectors.

A message type, field, key, OP verb or argument added to the code and not documented fails here,
and so does one documented and absent from the code. The AST collectors are themselves proven on
planted sources at the end, so this gate cannot go green by collecting nothing.

What the collectors follow: a field added to a message built by a dict literal or by a wire
constructor (`e = wire.error(...); e["code"] = 1`); a read off a message, off a plain alias of it
(`req = msg`), or inside a same-module function it is handed to (`helper(msg)`, `self._f(msg)`); a
`meta` key read off `<x>.meta` or a name bound to it; a number held by a module constant, an
attribute (`self.cap = 1000`) or a parameter default.

What they do not follow, so a change there needs a reviewer's eye: a message stored in a container
or an attribute (`self.req = msg`) and read from there; a message handed to a function of another
module, or through a non-`self` object (`obj.helper(msg)`); a key built at run time (`m.get(k)`,
`getattr`); a message mutated by the function it is handed to; `meta` handed to a helper; and a
number written inline in an expression or bound to a local name (`if n > 1000`, `cap = 1000`).
"""

import ast
import importlib.util
import io
import pathlib
import re
import sys

import pytest

from espilon_probe.backends import virtual
from espilon_probe.bridges import server
from espilon_probe.core import backend, wire

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "espilon_probe"
DOC = ROOT / "docs" / "reference" / "wire-protocol.md"
COMPAT = ROOT / "tests" / "compat"

# wirecheck sends hostile messages on purpose (an invented field, an invented type): it is the one
# module whose message dicts are not a statement of the protocol.
NOT_A_STATEMENT = {SRC / "bridges" / "wirecheck.py"}


# --- the document ---------------------------------------------------------------------------------

def _doc():
    return DOC.read_text(encoding="utf-8")


def _sections(text, heading_re):
    """{name: body} for every `### ...` heading matching `heading_re` (one group: the name)."""
    out = {}
    parts = re.split(r"^(### .*)$", text, flags=re.M)
    for i in range(1, len(parts), 2):
        m = re.fullmatch(heading_re, parts[i])
        if m:
            assert m.group(1) not in out, f"documented twice: {m.group(1)}"
            out[m.group(1)] = parts[i + 1]
    return out


def _table_rows(body):
    """The data rows of the first table in `body`, as lists of stripped cells."""
    rows = []
    for line in body.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if set("".join(cells)) <= set("-: "):
                continue
            rows.append(cells)
        elif rows:
            break
    return rows[1:]


def _field_table(body, what):
    """(required, optional) names from a Field/Type/Presence/Meaning table, or two empty sets when
    the body says it has no field."""
    if "Fields: none besides `t`." in body:
        assert not _table_rows(body), f"{what}: says no field but has a table"
        return set(), set()
    rows = _table_rows(body)
    assert rows, f"{what}: no field table"
    required, optional = set(), set()
    for cells in rows:
        name = re.fullmatch(r"`(\w+)`", cells[0])
        assert name, f"{what}: field cell {cells[0]!r} is not one backticked name"
        presence = cells[2].split()[0]
        assert presence in ("required", "optional"), f"{what}: presence {cells[2]!r}"
        (required if presence == "required" else optional).add(name.group(1))
    return required, optional


def doc_messages(text):
    out = {}
    for t, body in _sections(text, r"### `(\w+)`").items():
        sender = re.search(r"^Sender: (client|server)\.", body, flags=re.M)
        assert sender, f"`{t}`: no 'Sender: client.' or 'Sender: server.' line"
        out[t] = (sender.group(1),) + _field_table(body, t)
    return out


def doc_objects(text):
    return {name: _field_table(body, name)
            for name, body in _sections(text, r"### Object `(\w+)`").items()}


def doc_ops(text):
    """{op verb: set of argument names} from the OP table of section 7.2."""
    body = text.split("### 7.2 OP groups", 1)[1]
    out = {}
    for cells in _table_rows(body):
        verb = re.fullmatch(r"`(\w+\.\w+)`", cells[0])
        assert verb, f"OP cell {cells[0]!r}"
        assert verb.group(1) not in out, f"OP documented twice: {verb.group(1)}"
        out[verb.group(1)] = set(re.findall(r"`(\w+)`", cells[1]))
    return out


def doc_bounds(text):
    body = text.split("## 9. Bounds", 1)[1]
    out = {}
    for cells in _table_rows(body):
        name = re.fullmatch(r"`(\w+)\.(\w+)`", cells[0])
        assert name, f"bounds cell {cells[0]!r}"
        out[(name.group(1), name.group(2))] = cells[1]
    return out


def doc_vectors(text):
    out = {}
    for name, length, body in re.findall(
            r"<!-- vector (\w+) -->\n```text\nlength: ([0-9a-f ]+)\nbody: (.*)\n```", text):
        out[name] = bytes.fromhex(length) + body.encode("utf-8")
    return out


# --- the code -------------------------------------------------------------------------------------

def _parse(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _src_files():
    return sorted(p for p in SRC.rglob("*.py") if p not in NOT_A_STATEMENT)


def type_constants(tree):
    """{NAME: value} for every module-level `NAME = "<str>"` of a module (wire.py's types)."""
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                for target in targets:
                    if isinstance(target, ast.Name) and not target.id.startswith("__"):
                        out[target.id] = value.value
    return out


def _const(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _scope_nodes(scope):
    """Every node of one scope (a module or a function body), not descending into nested
    functions: a name bound in one function must not leak into another."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def _assigned_dicts(node):
    """(target, dict) pairs of an `x = {...}` or `x: T = {...}` statement."""
    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
        return [(t, node.value) for t in node.targets]
    if isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Dict):
        return [(node.target, node.value)]
    return []


def _msg_type(dict_node, names, values):
    """The message type a dict literal builds, or None when it carries no known `t`."""
    for k, v in zip(dict_node.keys, dict_node.values):
        if _const(k) == "t":
            if isinstance(v, ast.Attribute) and v.attr in names:
                return names[v.attr]
            if isinstance(v, ast.Name) and v.id in names:
                return names[v.id]
            if _const(v) in values:
                return _const(v)
    return None


def constructor_types(tree, names):
    """{function name: message type} for every function of `tree` (wire.py) that returns a message:
    `return {"t": X, ...}`, or a name bound to such a dict in the same function (`wire.error`,
    `wire.hello`, `Frame.to_msg`, ...)."""
    values = set(names.values())
    out = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        local = {}
        for node in _scope_nodes(fn):
            for target, value in _assigned_dicts(node):
                t = _msg_type(value, names, values)
                if t and isinstance(target, ast.Name):
                    local[target.id] = t
        for node in _scope_nodes(fn):
            if isinstance(node, ast.Return) and node.value is not None:
                if isinstance(node.value, ast.Dict) and _msg_type(node.value, names, values):
                    out[fn.name] = _msg_type(node.value, names, values)
                elif isinstance(node.value, ast.Name) and node.value.id in local:
                    out[fn.name] = local[node.value.id]
    return out


def _constructed(value, ctors):
    """The message type a call to a constructor of `ctors` builds (`wire.error(...)`,
    `error(...)`, `frame.to_msg()`), else None."""
    if not isinstance(value, ast.Call):
        return None
    f = value.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
    return ctors.get(name)


def emitted_fields(trees, names, ctors=None):
    """{type: fields} the code puts on the wire, and a list of message dicts it cannot audit.

    A field is a constant key of a dict literal whose `t` is a message type, or a constant key
    assigned into a variable bound, in the same function, to such a dict or to a message a wire
    constructor built (`m = wire.error(...); m["code"] = 1`). A non-constant key, a `**` expansion
    in a message dict, or an `.update`/`.setdefault` on a message cannot be audited and is
    reported. `ctors` defaults to the constructors of core/wire.py."""
    values = set(names.values())
    if ctors is None:
        ctors = constructor_types(_parse(SRC / "core" / "wire.py"), names)
    fields: dict[str, set] = {t: set() for t in values}
    unauditable = []
    for path, tree in trees:
        scopes = [tree] + [n for n in ast.walk(tree)
                           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for scope in scopes:
            bound = {}
            for node in _scope_nodes(scope):
                for target, value in _assigned_dicts(node):
                    t = _msg_type(value, names, values)
                    if t and isinstance(target, ast.Name):
                        bound[target.id] = t
                if isinstance(node, ast.Assign) and _constructed(node.value, ctors):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            bound[target.id] = _constructed(node.value, ctors)
            for node in _scope_nodes(scope):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                                and target.value.id in bound):
                            key = _const(target.slice)
                            if key is None:
                                unauditable.append(f"{path.name}:{node.lineno}")
                            else:
                                fields[bound[target.value.id]].add(key)
                # `msg.update(...)` / `msg.setdefault(...)` on a message: keys not auditable
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ("update", "setdefault")
                        and isinstance(node.func.value, ast.Name) and node.func.value.id in bound):
                    unauditable.append(f"{path.name}:{node.lineno}")
        for node in ast.walk(tree):
            # `dict(t=..., ...)`: a message built by a call, its keys not auditable
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "dict"
                    and any(kw.arg == "t" for kw in node.keywords)):
                unauditable.append(f"{path.name}:{node.lineno}")
            if isinstance(node, ast.Dict):
                t = _msg_type(node, names, values)
                if t:
                    for k in node.keys:
                        key = _const(k) if k is not None else None
                        if key is None:
                            unauditable.append(f"{path.name}:{node.lineno}")
                        elif key != "t":
                            fields[t].add(key)
    return fields, unauditable


def read_keys(trees):
    """Every constant key the code reads off a mapping: `x.get("k")` and `x["k"]` in a load."""
    out = set()
    for _, tree in trees:
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and node.args and _const(node.args[0])):
                receiver = node.func.value
                if isinstance(receiver, ast.Attribute) and receiver.attr == "environ":
                    continue
                out.add(_const(node.args[0]))
            elif (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                  and _const(node.slice)):
                out.add(_const(node.slice))
    return out


# Where a function reads a message whose type it knows from its role, not from a `t` test: (module,
# function, variable) -> the types that variable holds. A read inside an `if <x>.get("t") ==
# wire.X:` branch (or `t == wire.X` with `t = <x>.get("t")`) is attributed by `typed_reads` itself.
READ_SITES = {
    ("server.py", "_version_refusal", "hello"): {"hello"},
    ("server.py", "_serve_connection", "hello"): {"hello"},
    ("server.py", "_scan_args", "msg"): {"scan"},
    ("server.py", "_packet_inject", "msg"): {"inject"},
    ("server.py", "_packet_sniff", "msg"): {"sniff"},
    ("server.py", "_packet_replay", "msg"): {"replay"},
    ("virtual.py", "_check_wire_version", "msg"): {"welcome"},
    ("virtual.py", "open", "msg"): {"welcome"},
    ("virtual.py", "_require_accepted", "reply"): {"ack", "replayed"},
    ("virtual.py", "replay", "r"): {"replayed"},
    ("wire.py", "from_msg", "m"): {"frame"},
}


def _reads_of(node, var):
    """Constant keys read off the Name `var` inside `node`: `var.get("k")`, `var["k"]` (load) and
    `"k" in var`."""
    out = set()
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == var
                and n.args and _const(n.args[0])):
            out.add(_const(n.args[0]))
        elif (isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load)
              and isinstance(n.value, ast.Name) and n.value.id == var and _const(n.slice)):
            out.add(_const(n.slice))
        elif (isinstance(n, ast.Compare) and _const(n.left) and len(n.ops) == 1
              and isinstance(n.ops[0], (ast.In, ast.NotIn))
              and isinstance(n.comparators[0], ast.Name) and n.comparators[0].id == var):
            out.add(_const(n.left))
    return out


def _aliases(scope, var):
    """`var` and every name bound to it, transitively, by a plain `y = var` (or `y := var`) in
    `scope`: a read off the alias is a read off the message."""
    out = {var}
    grew = True
    while grew:
        grew = False
        for n in _scope_nodes(scope):
            if isinstance(n, (ast.Assign, ast.NamedExpr)) and isinstance(n.value, ast.Name) \
                    and n.value.id in out:
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id not in out:
                        out.add(t.id)
                        grew = True
    return out


def _functions(tree):
    """{name: [function nodes]} of a module, methods included (a name shared by two classes maps
    to both: following both can only attribute more reads, never fewer)."""
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(n.name, []).append(n)
    return out


def _receiving_params(call, fn, names):
    """The parameters of `fn` that `call` hands one of `names` to (positionally or by keyword)."""
    params = [a.arg for a in fn.args.posonlyargs + fn.args.args]
    if isinstance(call.func, ast.Attribute) and params[:1] in (["self"], ["cls"]):
        params = params[1:]
    out = set()
    for i, arg in enumerate(call.args):
        if isinstance(arg, ast.Starred):
            break                       # positions past a *args cannot be mapped
        if isinstance(arg, ast.Name) and arg.id in names and i < len(params):
            out.add(params[i])
    for kw in call.keywords:
        if kw.arg and isinstance(kw.value, ast.Name) and kw.value.id in names:
            out.add(kw.arg)
    return out


def _deep_reads(node, var, scope, funcs, seen=None):
    """Constant keys read off `var` inside `node`: off `var` itself, off a plain alias of it bound
    in `scope`, and inside a function of the same module that `var` is handed to (`helper(msg)`,
    `self._parse(msg)`), followed transitively."""
    seen = set() if seen is None else seen
    names = _aliases(scope, var)
    keys = set()
    for name in names:
        keys |= _reads_of(node, name)
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        f = call.func
        if isinstance(f, ast.Name):
            callee = f.id
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                and f.value.id in ("self", "cls"):
            callee = f.attr
        else:
            continue
        for fn in funcs.get(callee, []):
            for param in _receiving_params(call, fn, names):
                if (id(fn), param) not in seen:
                    seen.add((id(fn), param))
                    keys |= _deep_reads(fn, param, fn, funcs, seen)
    return keys


def _type_test(test, names, t_vars):
    """(variable, type) when `test` is `<var>.get("t") == wire.X` or `<t> == wire.X` with
    `<t> = <var>.get("t")` (t_vars maps the latter), else None."""
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)):
        return None
    left, right = test.left, test.comparators[0]
    if not (isinstance(right, ast.Attribute) and right.attr in names):
        return None
    if (isinstance(left, ast.Call) and isinstance(left.func, ast.Attribute)
            and left.func.attr == "get" and isinstance(left.func.value, ast.Name)
            and left.args and _const(left.args[0]) == "t"):
        return left.func.value.id, names[right.attr]
    if isinstance(left, ast.Name) and left.id in t_vars:
        return t_vars[left.id], names[right.attr]
    return None


def typed_reads(trees, names, sites=None):
    """{type: keys the code reads off a message of that type}, and the READ_SITES entries that
    matched nothing (a stale table must fail, not pass quietly). Reads through a plain alias and
    through a same-module function the message is handed to count (`_deep_reads`)."""
    sites = READ_SITES if sites is None else sites
    out: dict[str, set] = {t: set() for t in names.values()}
    used = set()
    for path, tree in trees:
        funcs = _functions(tree)
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef,
                                                               ast.AsyncFunctionDef))]:
            for (mod, name, var), types in sites.items():
                if mod == path.name and name == fn.name:
                    keys = _deep_reads(fn, var, fn, funcs) - {"t"}
                    if keys:
                        used.add((mod, name, var))
                    for t in types:
                        out[t] |= keys
            t_vars = {}
            for n in _scope_nodes(fn):
                if (isinstance(n, ast.Assign) and len(n.targets) == 1
                        and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Call)
                        and isinstance(n.value.func, ast.Attribute) and n.value.func.attr == "get"
                        and isinstance(n.value.func.value, ast.Name) and n.value.args
                        and _const(n.value.args[0]) == "t"):
                    t_vars[n.targets[0].id] = n.value.func.value.id
            for n in _scope_nodes(fn):
                if isinstance(n, ast.If):
                    hit = _type_test(n.test, names, t_vars)
                    if hit:
                        var, t = hit
                        for stmt in n.body:
                            out[t] |= _deep_reads(stmt, var, fn, funcs) - {"t"}
    stale = sorted(set(sites) - used)
    return out, stale


def _is_meta(expr, aliases):
    """`<x>.meta`, a name in `aliases`, or `<one of those> or {}` / `... if ... else ...`."""
    if isinstance(expr, ast.Attribute) and expr.attr == "meta":
        return True
    if isinstance(expr, ast.Name) and expr.id in aliases:
        return True
    if isinstance(expr, ast.BoolOp):
        return any(_is_meta(v, aliases) for v in expr.values)
    if isinstance(expr, ast.IfExp):
        return _is_meta(expr.body, aliases) or _is_meta(expr.orelse, aliases)
    return False


def _meta_aliases(scope):
    """Names bound to `capabilities.meta` in `scope`, `meta` always included."""
    out = {"meta"}
    grew = True
    while grew:
        grew = False
        for n in _scope_nodes(scope):
            if isinstance(n, (ast.Assign, ast.NamedExpr)) and _is_meta(n.value, out):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id not in out:
                        out.add(t.id)
                        grew = True
    return out


def meta_reads(trees):
    """`capabilities.meta` keys read: `<x>.meta.get("k")`, `meta.get("k")`, `<x>.meta["k"]`, and
    the same off a name bound to the meta object in that function (`md = caps.meta`)."""
    out = set()
    for _, tree in trees:
        scopes = [tree] + [n for n in ast.walk(tree)
                           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for scope in scopes:
            aliases = _meta_aliases(scope)
            for n in _scope_nodes(scope):
                recv = None
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr == "get" and n.args and _const(n.args[0])):
                    recv, key = n.func.value, _const(n.args[0])
                elif (isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load)
                      and _const(n.slice)):
                    recv, key = n.value, _const(n.slice)
                if recv is not None and _is_meta(recv, aliases):
                    out.add(key)
    return out


def numeric_constants(tree):
    """Module-level `NAME = <number or arithmetic of numbers>`."""
    out = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            nums = [n for n in ast.walk(value) if isinstance(n, ast.Constant)] if value else []
            if (value is not None and nums
                    and all(isinstance(n.value, (int, float)) and not isinstance(n.value, bool)
                            for n in nums)
                    and all(isinstance(n, (ast.Constant, ast.BinOp, ast.UnaryOp, ast.operator,
                                           ast.unaryop)) for n in ast.walk(value))):
                for target in targets:
                    if isinstance(target, ast.Name) and target.id.lstrip("_").isupper():
                        out.add(target.id)
    return out


def _pure_number(value):
    """True when `value` is a number or arithmetic of numbers (no name, no bool)."""
    nums = [n for n in ast.walk(value) if isinstance(n, ast.Constant)]
    return (bool(nums)
            and all(isinstance(n.value, (int, float)) and not isinstance(n.value, bool)
                    for n in nums)
            and all(isinstance(n, (ast.Constant, ast.BinOp, ast.UnaryOp, ast.operator,
                                   ast.unaryop)) for n in ast.walk(value)))


def numeric_literals(tree):
    """Numbers a module holds outside a module-level constant, where a bound could hide from the
    bounds table: `self.<attr> = <number>` anywhere (named `self.<attr>`), and a numeric default
    of a function parameter (named `<function>(<parameter>)`)."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None \
                and _pure_number(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Attribute):
                    out.add(f"{ast.unparse(target.value)}.{target.attr}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            positional = a.posonlyargs + a.args
            pairs = list(zip(positional[len(positional) - len(a.defaults):], a.defaults))
            pairs += [(arg, d) for arg, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
            for arg, default in pairs:
                if _pure_number(default):
                    out.add(f"{node.name}({arg.arg})")
    return out


def config_keys(trees):
    """`config` keys a side writes (the HELLO config builders) or a medium reads."""
    out = set()
    for _, tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name == "_hello_config":
                for d in ast.walk(node):
                    if isinstance(d, ast.Dict):
                        out |= {_const(k) for k in d.keys if _const(k)}
            elif (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
                  and any(isinstance(t, ast.Attribute) and t.attr == "link_config"
                          for t in node.targets)):
                out |= {_const(k) for k in node.value.keys if _const(k)}
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                  and node.func.value.id == "config" and node.args and _const(node.args[0])):
                out.add(_const(node.args[0]))
    return out


def capability_dicts(trees):
    """Key sets of every capabilities dict the code builds (a dict literal carrying `verbs` and
    `shape`)."""
    out = []
    for path, tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = [_const(k) if k is not None else None for k in node.keys]
                if "verbs" in keys and "shape" in keys:
                    out.append((f"{path.name}:{node.lineno}", keys))
    return out


def radio_keys(trees):
    """Keys `_radio_params` assigns into the radio dict it returns."""
    out = set()
    for _, tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_radio_params":
                for a in ast.walk(node):
                    if isinstance(a, ast.Assign):
                        for target in a.targets:
                            if isinstance(target, ast.Subscript) and _const(target.slice):
                                out.add(_const(target.slice))
    return out


def op_calls(trees):
    """{op verb: argument names} for every `_result(backend, "<v>", ...)` / `<x>.op("<v>", ...)`.

    Keyword arguments are read directly; a `**name` expansion is resolved to the constant keys of
    the dict literal bound to `name` in the same function plus any `name["k"] = ...`. Anything else
    is unauditable and reported as such."""
    ops: dict[str, set] = {}
    unauditable = []
    for path, tree in trees:
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            local: dict[str, set] = {}
            for node in _scope_nodes(fn):
                for target, value in _assigned_dicts(node):
                    if isinstance(target, ast.Name):
                        local.setdefault(target.id, set()).update(
                            _const(k) for k in value.keys if _const(k))
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (isinstance(target, ast.Subscript)
                                and isinstance(target.value, ast.Name) and _const(target.slice)):
                            local.setdefault(target.value.id, set()).add(_const(target.slice))
            for node in _scope_nodes(fn):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                if isinstance(f, ast.Name) and f.id == "_result" and len(node.args) >= 2:
                    verb = _const(node.args[1])
                elif isinstance(f, ast.Attribute) and f.attr == "op" and node.args:
                    verb = _const(node.args[0])
                else:
                    continue
                if verb is None or "." not in verb:
                    continue                    # a pass-through (`backend.op(verb, ...)`)
                args = ops.setdefault(verb, set())
                for kw in node.keywords:
                    if kw.arg is not None:
                        args.add(kw.arg)
                    elif isinstance(kw.value, ast.Name) and kw.value.id in local:
                        args |= local[kw.value.id]
                    else:
                        unauditable.append(f"{path.name}:{node.lineno}")
    return ops, unauditable


@pytest.fixture(scope="module")
def code():
    trees = [(p, _parse(p)) for p in _src_files()]
    names = type_constants(_parse(SRC / "core" / "wire.py"))
    assert set(NOT_A_TYPE) <= set(names), sorted(set(NOT_A_TYPE) - set(names))   # none stale
    return trees, {k: v for k, v in names.items() if k not in NOT_A_TYPE}


# String constants of wire.py that are not message types, each with its reason. Any other module
# string constant there is read as a type and must be in wire.MESSAGES and the document.
NOT_A_TYPE = {
    "TOKEN_REFUSAL": "the `msg` of the error a token-requiring server answers (section 4), not a "
                     "type; the document states it verbatim, checked below",
    "STREAM_END_CLOSE": "the one value of `capabilities.stream_end` (section 6.3), not a type",
}


# --- message types --------------------------------------------------------------------------------

def test_every_type_constant_is_in_the_table_and_the_document(code):
    _, names = code
    assert set(names.values()) == set(wire.MESSAGES), "wire.py type constants vs wire.MESSAGES"
    assert set(doc_messages(_doc())) == set(wire.MESSAGES), "document vs wire.MESSAGES"


def test_the_token_refusal_is_stated_verbatim():
    assert f"`msg` exactly `{wire.TOKEN_REFUSAL}`" in " ".join(_doc().split())


def test_the_document_states_the_table_for_every_message():
    doc = doc_messages(_doc())
    for t, (sender, required, optional) in wire.MESSAGES.items():
        assert doc[t] == (sender, set(required), set(optional)), t


def test_the_table_has_every_field_the_code_sends_and_no_other(code):
    trees, names = code
    sent, unauditable = emitted_fields(trees, names)
    assert not unauditable, f"message dicts whose keys cannot be audited: {unauditable}"
    read, stale = typed_reads(trees, names)
    assert not stale, f"READ_SITES entries that read nothing (stale table): {stale}"
    for t, (_, required, optional) in wire.MESSAGES.items():
        fields = set(required) | set(optional)
        assert sent[t] <= fields, (t, "sent, undocumented", sent[t] - fields)
        assert read[t] <= fields, (t, "read, undocumented", read[t] - fields)
        # the other way: a field of THIS type is put on the wire, or read off it, by the code
        for name in fields:
            assert name in sent[t] or name in read[t], (t, name, "documented, never sent or read")


def test_every_key_the_wire_code_reads_is_documented(code):
    trees, _ = code
    documented = {"t"}
    for _, required, optional in wire.MESSAGES.values():
        documented |= set(required) | set(optional)
    for required, optional in wire.OBJECTS.values():
        documented |= set(required) | set(optional)
    reads = read_keys([(p, t) for p, t in trees if p.name in ("virtual.py", "server.py")])
    assert reads <= documented, sorted(reads - documented)


def test_the_meta_keys_the_client_reads_are_documented_and_no_other(code):
    required, optional = wire.OBJECTS["meta"]
    readers = [(p, t) for p, t in code[0]
               if p.name == "cli.py" or p.parent.name in ("protocols", "backends")]
    assert meta_reads(readers) == set(required) | set(optional)


# --- nested objects -------------------------------------------------------------------------------

def test_the_document_states_every_nested_object():
    assert doc_objects(_doc()) == {name: (set(r), set(o)) for name, (r, o) in wire.OBJECTS.items()}


def test_config_keys_are_the_ones_the_code_writes_and_reads(code):
    required, optional = wire.OBJECTS["config"]
    assert config_keys(code[0]) == set(required) | set(optional)


# Capabilities keys that no server of this tree builds, only third-party servers may, each with its
# reason. The client must read each one (checked below), or the key documents nothing.
CLIENT_READ_ONLY_CAPS = {
    "stream_end": "a server that ends streams in order on purpose declares it (section 6.3); "
                  "probe-bridge never does, so no in-tree server builds it",
}


def _get_calls_of(trees, key):
    """Where the code calls `<x>.get("<key>")`."""
    out = []
    for path, tree in trees:
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and node.args and _const(node.args[0]) == key):
                out.append(f"{path.name}:{node.lineno}")
    return out


def test_capabilities_built_by_the_code_follow_the_table(code):
    required, optional = wire.OBJECTS["capabilities"]
    built = capability_dicts(code[0])
    assert built, "no capabilities dict found: the collector is blind"
    seen = set()
    for where, keys in built:
        assert None not in keys, f"{where}: a non-constant capabilities key"
        assert set(required) <= set(keys) <= set(required) | set(optional), (where, keys)
        seen |= set(keys)
    assert not seen & set(CLIENT_READ_ONLY_CAPS), "built after all: drop it from the exception"
    assert seen | set(CLIENT_READ_ONLY_CAPS) == set(required) | set(optional)
    for key in CLIENT_READ_ONLY_CAPS:
        assert _get_calls_of(code[0], key), f"capabilities.{key} is never read by the client"


def test_radio_keys_are_the_ones_the_client_sends(code):
    required, optional = wire.OBJECTS["radio"]
    assert radio_keys(code[0]) == set(required) | set(optional)


def test_shapes_are_documented():
    text = _doc()
    for shape in wire.SHAPES:
        assert re.search(rf"^\| `{shape}` \|", text, flags=re.M), shape


# --- OP verbs -------------------------------------------------------------------------------------

def test_every_op_verb_and_argument_is_documented_and_no_other(code):
    ops, unauditable = op_calls([(p, t) for p, t in code[0] if p.parent.name == "protocols"])
    assert not unauditable, f"OP calls whose arguments cannot be audited: {unauditable}"
    assert ops, "no OP call found: the collector is blind"
    assert doc_ops(_doc()) == ops


# --- bounds and vectors ---------------------------------------------------------------------------

_MODULES = {"wire": wire, "server": server, "virtual": virtual, "backend": backend}


_MODULE_FILES = {"wire": SRC / "core" / "wire.py", "server": SRC / "bridges" / "server.py",
                 "virtual": SRC / "backends" / "virtual.py", "backend": SRC / "core" / "backend.py"}

# Numeric constants of those modules that are not bounds a peer can trip, each with its reason.
NOT_A_BOUND = {
    ("server", "_PUMP_POLL"): "poll cadence of the raw pump, not a limit",
    ("server", "_PACKET_SNIFF_SLICE"): "slice length of a packet sniff window, not a limit",
    ("server", "_LISTEN_BACKLOG"): "kernel accept queue depth, not seen on the wire",
    ("backend", "UART_READ_TIMEOUT_DEFAULT"): "the CLI default of `uart read -t`",
    ("backend", "UART_READ_IDLE_GAP"): "drain cadence of a stream read, not a limit",
    ("virtual", "_MAX_SOCKET_WAIT"): "longest single settimeout Windows accepts, re-armed per "
                                     "read; only an operator's own window reaches it",
}


# Numbers those modules hold outside a module constant (see `numeric_literals`), each with why it
# is not a bound a peer can trip. A bound must be a named module constant, documented in section 9.
NOT_A_BOUND_LITERAL = {
    ("server", "__init__(port)"): "listen port default, 0 picks a free port",
    ("virtual", "recv(bufsize)"): "socket read chunk of a raw stream, not a message limit",
    ("virtual", "self.dropped_frames"): "a counter's start value",
}


def test_every_bound_in_the_document_is_the_code_value():
    bounds = doc_bounds(_doc())
    for (module, name), value in bounds.items():
        actual = getattr(_MODULES[module], name)
        assert float(value) == float(actual), (module, name, value, actual)
    assert "MAX_MSG` = 8388608" in _doc() and wire.MAX_MSG == 8388608


def test_every_numeric_constant_is_a_documented_bound_or_a_named_exception():
    in_code = {(m, n) for m, path in _MODULE_FILES.items() for n in numeric_constants(_parse(path))}
    assert in_code, "no constant found: the collector is blind"
    assert set(NOT_A_BOUND) <= in_code, sorted(set(NOT_A_BOUND) - in_code)   # no stale exception
    assert set(doc_bounds(_doc())) == in_code - set(NOT_A_BOUND), (
        sorted(in_code - set(NOT_A_BOUND) - set(doc_bounds(_doc()))),
        sorted(set(doc_bounds(_doc())) - in_code))


def test_no_number_hides_outside_a_module_constant():
    in_code = {(m, n) for m, path in _MODULE_FILES.items() for n in numeric_literals(_parse(path))}
    assert in_code == set(NOT_A_BOUND_LITERAL), (
        "numbers outside a module constant (make a bound a documented constant):",
        sorted(in_code - set(NOT_A_BOUND_LITERAL)),
        "stale exceptions:", sorted(set(NOT_A_BOUND_LITERAL) - in_code))


def _v010():
    spec = importlib.util.spec_from_file_location("wire_v010_doc", COMPAT / "wire_v010.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["wire_v010_doc"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_byte_vectors_are_the_frozen_ones_and_round_trip():
    import test_wire_compat as compat
    vectors = doc_vectors(_doc())
    assert set(vectors) == {"HELLO_V1", "WELCOME_V1", "SNIFF_V1",
                            "HELLO_1_0", "WELCOME_1_0", "SNIFF_1_0"}
    for name in ("HELLO_V1", "WELCOME_V1", "SNIFF_V1"):
        assert vectors[name] == getattr(compat, name), name
    old = _v010()
    for name, raw in vectors.items():
        msg = wire.decode(io.BytesIO(raw))
        assert wire.encode(msg) == raw, name
        assert old.decode(io.BytesIO(raw)) == msg, name


# --- the collectors see a planted addition --------------------------------------------------------

def _trees(source, name="planted.py"):
    return [(pathlib.Path(name), ast.parse(source))]


def test_collectors_catch_planted_additions():
    names = {"INJECT": "inject", "PING": "ping"}
    assert type_constants(ast.parse('PING = "ping"\nX = 1\n')) == {"PING": "ping"}
    sent, bad = emitted_fields(_trees(
        'def f(w):\n'
        '    m = {"t": wire.INJECT, "frame": "", "channel": None}\n'
        '    m["urgent"] = True\n'
        '    send({"t": "ping", "nonce": 1})\n'), names)
    assert sent["inject"] == {"frame", "channel", "urgent"} and sent["ping"] == {"nonce"}
    assert not bad
    _, bad = emitted_fields(_trees('x = {"t": wire.INJECT, **extra}\n'), names)
    assert bad, "a ** expansion in a message dict must be unauditable"
    assert config_keys(_trees('def apply_config(self, config):\n    config.get("parity")\n')) \
        == {"parity"}
    ops, bad = op_calls(_trees(
        'def f(b, x):\n'
        '    a: dict = {"addr": 1}\n'
        '    a["mode"] = 2\n'
        '    return _result(b, "spi.erase", **a, force=x)\n'))
    assert ops == {"spi.erase": {"addr", "mode", "force"}} and not bad
    sent, _ = emitted_fields(_trees(
        'def a():\n    m = {"t": PING}\n    m["late"] = 1\n'
        'def b():\n    m = {"t": INJECT, "frame": ""}\n'), names)
    assert sent["inject"] == {"frame"} and sent["ping"] == {"late"}
    _, bad = op_calls(_trees('def f(b, kw):\n    return _result(b, "spi.erase", **kw())\n'))
    assert bad
    assert read_keys(_trees('m.get("why")\nos.environ.get("HOME")\nm["how"]\n')) == {"why", "how"}
    _, bad = emitted_fields(_trees('send(dict(t=wire.INJECT, sneaky=1))\n'), names)
    assert bad, "a dict(...) call building a message must be unauditable"
    _, bad = emitted_fields(_trees(
        'def f():\n    m = {"t": wire.INJECT, "frame": ""}\n    m.update(prio=1)\n'), names)
    assert bad, "an .update on a message must be unauditable"
    read, stale = typed_reads(_trees(
        'def _packet_inject(w, msg):\n    msg.get("frame"); msg.get("count")\n'
        'def loop(r):\n    m = recv()\n    t = m.get("t")\n'
        '    if t == wire.PING:\n        m.get("nonce")\n'
        '    if m.get("t") == wire.INJECT:\n        m["prio"]\n', "server.py"), names,
        {("server.py", "_packet_inject", "msg"): {"inject"},
         ("server.py", "gone", "msg"): {"inject"}})
    assert read["inject"] == {"frame", "count", "prio"} and read["ping"] == {"nonce"}
    assert stale == [("server.py", "gone", "msg")]
    assert meta_reads(_trees('caps.meta.get("secret")\nmeta["x"]\nother.get("y")\n')) \
        == {"secret", "x"}
    assert numeric_constants(ast.parse('_A = 7\nB = 8 * 1024\nC = "s"\nD = (1, 2)\nx = 1\n')) \
        == {"_A", "B"}


def test_collectors_catch_the_p3_review_plants():
    """The five ways the P3 review slipped a field, a read or a bound past this gate."""
    names = {"INJECT": "inject", "ERROR": "error", "PING": "ping"}
    ctors = constructor_types(ast.parse(
        'def error(message):\n    return {"t": ERROR, "msg": message}\n'
        'def hello(c):\n    msg = {"t": PING}\n    msg["c"] = c\n    return msg\n'
        'class Frame:\n    def to_msg(self):\n        return {"t": INJECT, "frame": ""}\n'
        'def decode(r):\n    return {}\n'), names)
    assert ctors == {"error": "error", "hello": "ping", "to_msg": "inject"}
    # p11: a message built by a constructor call, then given a field
    sent, bad = emitted_fields(_trees(
        'def f(w):\n    e = wire.error("x")\n    e["code"] = 22\n'
        '    fr = Frame().to_msg()\n    fr["prio"] = 1\n'), names, ctors)
    assert sent["error"] == {"code"} and sent["inject"] == {"prio"} and not bad
    _, bad = emitted_fields(_trees('def f():\n    e = error("x")\n    e.update(code=1)\n'),
                            names, ctors)
    assert bad, "an .update on a constructed message must be unauditable"
    # p10: a read through a plain alias; p9: a read inside a helper the message is handed to
    site = {("server.py", "_packet_inject", "msg"): {"inject"}}
    read, _ = typed_reads(_trees(
        'def _packet_inject(w, msg):\n    req = msg\n    alias = req\n    alias.get("a")\n',
        "server.py"), names, site)
    assert read["inject"] == {"a"}
    read, _ = typed_reads(_trees(
        'def _repeat(req):\n    return _deeper(x=req)\n'
        'def _deeper(x):\n    return x["b"]\n'
        'class S:\n'
        '    def _packet_inject(self, w, msg):\n'
        '        _repeat(msg)\n        self._own(1, msg)\n'
        '    def _own(self, n, m):\n        return m.get("c")\n'
        'def loop(m):\n    if m.get("t") == wire.PING:\n        _repeat(m)\n',
        "server.py"), names, site)
    assert read["inject"] == {"b", "c"} and read["ping"] == {"b"}
    # p13: a meta key read through a name bound to the meta object
    assert meta_reads(_trees(
        'def f(caps):\n    md = caps.meta\n    md.get("secret")\n'
        '    m2 = caps.meta or {}\n    m2["other"]\n'
        'def g(md):\n    md.get("not-meta")\n')) == {"secret", "other"}
    # p12: a number held by an attribute or a parameter default, not by a module constant
    assert numeric_literals(ast.parse(
        'class S:\n    def __init__(self, port=0, *, cap=1 << 10, name="x", on=True):\n'
        '        self._max_replay = 1000\n        self.label = "x"\n        self.n = LIMIT\n'
        'def f(a, b=2.5):\n    pass\n')) == {"self._max_replay", "__init__(port)",
                                               "__init__(cap)", "f(b)"}


def test_document_parsers_catch_a_planted_field_and_message():
    text = _doc().replace(
        "| `frames` | array of hex strings | required |",
        "| `frames` | array of hex strings | required | x |\n| `filter` | string | optional |", 1)
    assert "filter" in doc_messages(text)["replay"][2]
    text = _doc() + "\n### `ping`\n\nSender: client.\n\nFields: none besides `t`.\n"
    assert "ping" in doc_messages(text)
