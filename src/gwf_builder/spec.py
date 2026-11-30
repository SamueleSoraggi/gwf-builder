"""Read and write gwf-builder workflow files.

The editor writes plain gwf code: global variables, then one section per target that starts
with a ``# Target: NAME (editor position X, Y)`` comment and holds a ``gwf.target(...)`` call,
inside a ``for`` loop when the target runs in parallel. Reading parses that code with Python's
``ast`` module (nothing is run), so a file can also be edited by hand as long as each target
keeps the shape written here. Older files with a ``SPEC = {...}`` dict are still read and
are converted to the new form on the next save.
"""

import ast
import io
import json
import keyword
import re
import shlex
import tokenize
from pathlib import Path

PLACEHOLDER = re.compile(r"\{(\w+)\}")
MARKER = re.compile(r"#\s*(?:Target|Block):[^(]*(?:\(editor position (-?\d+), (-?\d+)\))?")
RANGE = re.compile(r"range:\s*(\d+)\s*-\s*(\d+)\s*")
EXECUTORS = {"conda": "Conda", "pixi": "Pixi", "apptainer": "Apptainer", "singularity": "Singularity"}
# Names the generated code uses itself, so globals and parameters may not take them.
RESERVED = {"index", "inputs", "outputs", "template", "gwf", "read_lines", "measured", "Path", "Workflow",
            "itertools", "str", "range", "enumerate", *EXECUTORS.values()}
STD_IMPORTS = {"gwf", "gwf.executors", "gwf_builder", "itertools", "pathlib"}

DOCSTRING = '''"""gwf workflow made with gwf-builder.

Run it with gwf as usual. Edit it in the browser with `{command}`, or by hand:
the editor reads this file back as long as each target keeps the shape written here and
starts with its `# Target:` comment.
"""'''

BLOCK_DEFAULTS = {"name": "", "params": {}, "inputs": [], "outputs": [],
                  "options": {}, "command": "", "template": "", "args": {},
                  "environment": ""}


def _check_name(name, what):
    if not str(name).isidentifier() or keyword.iskeyword(name) or name in RESERVED:
        raise ValueError(f"{what} {name!r}: use letters, digits and _, and not one of {sorted(RESERVED)}")


def normalize(spec):
    """Fill missing keys and reject what the generated code cannot express."""
    spec = dict(spec or {})
    spec.setdefault("globals", {})
    spec.setdefault("templates", [])
    spec.setdefault("measure", True)
    spec.setdefault("defaults", {"cores": 1, "memory": "4g", "walltime": "01:00:00"})
    # Targets without a position get their own grid cell instead of all piling up at one spot.
    spec["blocks"] = [{**BLOCK_DEFAULTS, "pos": [40 + i % 5 * 260, 40 + i // 5 * 160], **b}
                      for i, b in enumerate(spec.get("blocks", []))]
    for k, v in spec["globals"].items():
        _check_name(k, "global")
        if str(v).strip().startswith("range:") and not RANGE.fullmatch(str(v).strip()):
            raise ValueError(f"global {k!r}: write ranges as range:1-22")
    for k in [*spec["defaults"], *(o for b in spec["blocks"] for o in b["options"])]:
        if not str(k).isidentifier() or keyword.iskeyword(k):
            raise ValueError(f"job option {k!r}: use letters, digits and _")
    for b in spec["blocks"]:
        if not str(b["name"]).isidentifier():
            raise ValueError(f"invalid target name {b['name']!r}: use letters, digits and _")
        for p, v in b["params"].items():
            _check_name(p, f"target {b['name']!r}: parameter")
            if p in spec["globals"]:
                raise ValueError(f"target {b['name']!r}: parameter {p!r} has the name of a global")
            v = str(v).strip()
            m = re.fullmatch(r"\{(\w+)\}", v)
            if (m and m.group(1) not in spec["globals"]) or (not m and PLACEHOLDER.search(v)):
                raise ValueError(f"target {b['name']!r}: parameter {p!r} must be {{global}}, A,B,C, file:PATH or range:A-B")
            if v.startswith("range:") and not RANGE.fullmatch(v):
                raise ValueError(f"target {b['name']!r}: write ranges as range:1-22")
        if '"""' in b["command"]:
            raise ValueError(f'target {b["name"]!r}: the command may not contain """')
        if b["template"] and b["template"].rsplit(":", 1)[0] not in spec["templates"]:
            raise ValueError(f"target {b['name']!r} uses {b['template']!r}, but that file is not selected as a template file")
        env = b["environment"].strip()
        if env and not re.match(r"(conda:\s*\S|pixi:|(apptainer|singularity):\s*\S)", env, re.I):
            raise ValueError(f"target {b['name']!r}: environment {env!r} must be conda:ENV, pixi:[ENV][@PROJECT], apptainer:IMAGE or singularity:IMAGE")
    for f in spec["templates"]:
        parts = Path(f).with_suffix("").parts
        if not f.endswith(".py") or Path(f).is_absolute() or not all(p.isidentifier() for p in parts):
            raise ValueError(f"template file {f!r} must be a .py file inside the workflow folder, "
                             "with a name (and folders) made of letters, digits and _")
    names = [b["name"] for b in spec["blocks"]]
    if len(names) != len(set(names)):
        raise ValueError("target names must be unique")
    return spec


# ---------------------------------------------------------------- writing


def _q(text):
    return json.dumps(str(text), ensure_ascii=False)


def _option(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return _q(value)


def _is_list(text):
    text = str(text).strip()
    return text.startswith(("file:", "range:")) or "," in text


def _list_expr(text):
    text = str(text).strip()
    if text.startswith("file:"):
        return f"read_lines({_q(text[5:].strip())})"
    if text.startswith("range:"):
        a, b = RANGE.fullmatch(text).groups()
        return f"[str(n) for n in range({int(a)}, {int(b) + 1})]"
    return "[" + ", ".join(_q(x.strip()) for x in text.split(",") if x.strip()) + "]"


def _string(text, exprs, command=False):
    """A Python string literal for text, with each {name} in exprs replaced by that expression."""
    found = [m for m in PLACEHOLDER.finditer(text) if m.group(1) in exprs]
    if not command and len(found) == 1 and found[0].group(0) == text and exprs[text[1:-1]].isidentifier():
        return exprs[text[1:-1]]
    if command and not found:
        return 'r"""\n' + text + '\n"""'
    if not found:
        return _q(text)

    def literal(s):
        s = s.replace("{", "{{").replace("}", "}}")
        return s if command else json.dumps(s, ensure_ascii=False)[1:-1]

    out, last = [], 0
    for m in found:
        out += [literal(text[last:m.start()]), "{" + exprs[m.group(1)] + "}"]
        last = m.end()
    body = "".join(out) + literal(text[last:])
    return 'rf"""\n' + body + '\n"""' if command else 'f"' + body + '"'


def _line(text, params, lists, scalars):
    """Expression for an input/output/argument line; a list global gathers over its values."""
    exprs = {k: k for k in [*params, *scalars]}
    taken = set(params) | set(lists) | set(scalars) | RESERVED
    loops = []
    for k in dict.fromkeys(PLACEHOLDER.findall(text)):
        if k in lists and k not in params:
            var = k[:-1] if k.endswith("s") and len(k) > 1 else k + "_item"
            while var in taken or keyword.iskeyword(var):
                var += "_"
            taken.add(var)
            exprs[k] = var
            loops.append(f"for {var} in {k}")
    body = _string(text, exprs)
    return (f"[{body} {' '.join(loops)}]", True) if loops else (body, False)


def _files(lines, params, lists, scalars):
    parts, plain = [], []
    for line in lines:
        expr, gathered = _line(line, params, lists, scalars)
        if gathered:
            if plain:
                parts.append("[" + ", ".join(plain) + "]")
                plain = []
            parts.append(expr)
        else:
            plain.append(expr)
    if plain or not parts:
        parts.append("[" + ", ".join(plain) + "]")
    return " + ".join(parts)


def _literal(text):
    try:
        return ast.literal_eval(text)
    except Exception:
        return text


def _arg(text, params, lists, scalars):
    if any(k in params or k in lists or k in scalars for k in PLACEHOLDER.findall(text)):
        return _line(text, params, lists, scalars)[0]
    value = _literal(text)
    return _q(value) if isinstance(value, str) else repr(value)


def _executor(env):
    kind, _, value = env.partition(":")
    kind, value = kind.strip().lower(), value.strip()
    if kind == "conda":
        return f"Conda({_q(value)})"
    if kind == "pixi":
        name, _, project = value.partition("@")
        args = [f"env={_q(name.strip())}"] if name.strip() else []
        if project.strip():
            # gwf wants an absolute project folder; this one is relative to the workflow file
            args.append(f"project=str(Path(__file__).parent.resolve() / {_q(project.strip())})")
        return f"Pixi({', '.join(args)})"
    image, *flags = shlex.split(value)
    flags = f", flags=[{', '.join(map(_q, flags))}]" if flags else ""
    return f"{EXECUTORS[kind]}({_q(image)}{flags})"


def _block(b, spec, lists, scalars):
    params = list(b["params"])
    env = b["environment"].strip()
    kind = env.partition(":")[0].strip().lower()
    container = ", container=True" if kind in ("apptainer", "singularity") else ""
    opts = "".join(f", {k}={_option(v)}" for k, v in b["options"].items())
    name = f'f"{b["name"]}_{{index}}"' if params else _q(b["name"])
    body = []
    if b["template"]:
        func = b["template"].rsplit(":", 1)[1]
        args = ", ".join(f"{k}={_arg(v, params, lists, scalars)}" for k, v in b["args"].items() if v != "")
        body.append(f"template = {func}({args})")
        if spec["measure"]:
            body.append(f"template.spec = measured(template.spec{container})")
        if env:
            body.append(f"template.executor = {_executor(env)}")
        body.append(f"gwf.target_from_template({name}, template{opts})")
    else:
        body.append(f"inputs = {_files(b['inputs'], params, lists, scalars)}")
        body.append(f"outputs = {_files(b['outputs'], params, lists, scalars)}")
        exprs = {**{k: k for k in [*params, *scalars]},
                 **{k: f"' '.join({k})" for k in [*lists, "inputs", "outputs"] if k not in params}}
        command = _string(b["command"], exprs, command=True)
        if spec["measure"]:
            command = f"measured({command}{container})"
        executor = f", executor={_executor(env)}" if env else ""
        body.append(f"gwf.target({name}, inputs=inputs, outputs=outputs{executor}{opts}) << {command}")
    x, y = (int(round(float(v))) for v in b["pos"])
    head = [f"# Target: {b['name']} (editor position {x}, {y})"]
    if not params:
        return "\n".join(head + body)
    values = []
    for p in params:
        v = str(b["params"][p]).strip()
        m = re.fullmatch(r"\{(\w+)\}", v)
        values.append((m.group(1) if m.group(1) in lists else f"[{m.group(1)}]") if m else _list_expr(v))
    if len(params) == 1:
        head.append(f"for index, {params[0]} in enumerate({values[0]}):")
    else:
        head.append(f"for index, ({', '.join(params)}) in enumerate(itertools.product({', '.join(values)})):")
    # Only a statement's first line is indented: the rest may be the inside of a command string.
    return "\n".join(head + ["    " + s for s in body])


def render(spec, name="workflow.py"):
    """The workflow file for a spec, as plain gwf code."""
    spec = normalize(spec)
    lists = [k for k, v in spec["globals"].items() if _is_list(v)]
    scalars = [k for k in spec["globals"] if k not in lists]
    funcs = {}
    for b in spec["blocks"]:
        if b["template"]:
            file, func = b["template"].rsplit(":", 1)
            if funcs.setdefault(func, file) != file or func in spec["globals"] or func in RESERVED:
                raise ValueError(f"template function {func!r} clashes with another name in the workflow")
    envs = [b["environment"].strip() for b in spec["blocks"] if b["environment"].strip()]
    kinds = sorted({EXECUTORS[e.partition(":")[0].strip().lower()] for e in envs})
    texts = [*spec["globals"].values(), *(v for b in spec["blocks"] for v in b["params"].values())]
    uses_files = any(str(v).strip().startswith("file:") for v in texts)
    uses_path = any(e.lower().startswith("pixi:") and "@" in e for e in envs)

    imports = []
    if any(len(b["params"]) > 1 for b in spec["blocks"]):
        imports.append("import itertools")
    if uses_path:
        imports.append("from pathlib import Path")
    helpers = [h for h, used in (("measured", spec["measure"]), ("read_lines", uses_files)) if used]
    gwf_imports = ["from gwf import Workflow"] + ([f"from gwf.executors import {', '.join(kinds)}"] if kinds else [])
    gwf_imports += [f"from gwf_builder import {', '.join(helpers)}"] if helpers else []
    templates = []
    for f in spec["templates"]:
        module = ".".join(Path(f).with_suffix("").parts)
        used = [fn for fn, file in funcs.items() if file == f]
        templates.append(f"from {module} import {', '.join(used)}" if used else f"import {module}")

    out = [DOCSTRING.format(command="gwf builder edit" if name == "workflow.py" else f"gwf -f {name} builder edit"), "\n".join(imports), "\n".join(gwf_imports), "\n".join(templates)]
    out = ["\n".join(p for p in out[:2] if p)] + out[2:]  # docstring and stdlib imports together
    out = "\n\n".join(p for p in out if p) + "\n"
    out += "\n\n"
    if spec["globals"]:
        out += "# Globals: use them as {name} in any target. A list in an input or output line\n"
        out += "# (one that is not a parameter of the target) gives one file per value.\n"
        for k, v in spec["globals"].items():
            out += f"{k} = {_list_expr(v) if k in lists else _q(str(v).strip())}\n"
        out += "\n"
    defaults = ", ".join(f"{_q(k)}: {_option(v)}" for k, v in spec["defaults"].items())
    out += f"gwf = Workflow(defaults={{{defaults}}})\n"
    for b in spec["blocks"]:
        out += "\n\n" + _block(b, spec, lists, scalars) + "\n"
    return out


def write_spec(path, spec):
    path = Path(path)
    spec = normalize(spec)
    text = render(spec, path.name)
    compile(text, str(path), "exec")  # never save a file Python cannot read
    path.write_text(text)
    return spec


# ---------------------------------------------------------------- reading


def _err(node, message):
    return ValueError(f"line {getattr(node, 'lineno', '?')}: {message} "
                      "(gwf-builder edits only the shape it writes; `gwf builder view` shows any workflow)")


def _placeholder(node, rename):
    if isinstance(node, ast.Name):
        return rename.get(node.id, node.id)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join"
            and isinstance(node.func.value, ast.Constant) and node.func.value.value == " "
            and len(node.args) == 1 and isinstance(node.args[0], ast.Name)):
        return node.args[0].id
    raise _err(node, "only {name} and {' '.join(name)} can be used inside f-strings")


def _text(node, rename=None):
    rename = rename or {}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return "{" + _placeholder(node, rename) + "}"
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{" + _placeholder(v.value, rename) + "}"
                       for v in node.values)
    raise _err(node, "expected a string")


def _gathered(node):
    rename = {}
    for gen in node.generators:
        if gen.ifs or not isinstance(gen.target, ast.Name) or not isinstance(gen.iter, ast.Name):
            raise _err(node, "expected [f\"...{x}...\" for x in LIST]")
        rename[gen.target.id] = gen.iter.id
    return _text(node.elt, rename)


def _read_files(node):
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _read_files(node.left) + _read_files(node.right)
    if isinstance(node, ast.List):
        return [_text(e) for e in node.elts]
    if isinstance(node, ast.ListComp):
        return [_gathered(node)]
    raise _err(node, "expected a list of files")


def _read_values(node, is_global=False):
    """file:/range:/comma list/{global} text for a global's or a parameter's value."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and is_global:
        return node.value
    if isinstance(node, ast.Name):
        return "{" + node.id + "}"
    if isinstance(node, ast.List) and len(node.elts) == 1 and isinstance(node.elts[0], ast.Name):
        return "{" + node.elts[0].id + "}"
    if isinstance(node, ast.List) and all(isinstance(e, ast.Constant) for e in node.elts):
        text = ",".join(str(e.value) for e in node.elts)
        return text + "," if is_global and len(node.elts) == 1 else text
    if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "read_lines"
            and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)):
        return "file:" + node.args[0].value
    if isinstance(node, ast.ListComp) and len(node.generators) == 1:
        it = node.generators[0].iter
        if (isinstance(it, ast.Call) and getattr(it.func, "id", None) == "range" and len(it.args) == 2
                and all(isinstance(a, ast.Constant) and isinstance(a.value, int) for a in it.args)):
            return f"range:{it.args[0].value}-{it.args[1].value - 1}"
    raise _err(node, "expected a value, a list, read_lines(PATH) or [str(n) for n in range(A, B)]")


def _read_scalar(node):
    if not isinstance(node, ast.Constant):
        raise _err(node, "expected a number or a string")
    return str(node.value)


def _read_arg(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        # keep strings that would otherwise be read as Python values (e.g. "8") quoted
        return repr(node.value) if _literal(node.value) != node.value else node.value
    if isinstance(node, (ast.Name, ast.JoinedStr)):
        return _text(node)
    if isinstance(node, ast.ListComp):
        return _gathered(node)
    return ast.unparse(node)


def _read_executor(node):
    kind = getattr(getattr(node, "func", None), "id", None)
    if kind not in EXECUTORS.values():
        raise _err(node, f"expected one of {', '.join(EXECUTORS.values())}")
    kw = {k.arg: k.value for k in node.keywords}
    if kind == "Conda":
        return "conda:" + node.args[0].value
    if kind == "Pixi":
        env = kw["env"].value if "env" in kw else "default"
        project = [n.value for n in ast.walk(kw["project"]) if isinstance(n, ast.Constant)
                   and isinstance(n.value, str)][-1:] if "project" in kw else []
        return "pixi:" + ("" if env == "default" else env) + "".join("@" + p for p in project)
    flags = [e.value for e in kw["flags"].elts] if "flags" in kw else []
    return kind.lower() + ":" + shlex.join([node.args[0].value, *flags])


def _read_block(stmts, funcs):
    block = {**BLOCK_DEFAULTS, "params": {}, "inputs": [], "outputs": [], "options": {}, "args": {}}
    body = stmts
    if len(stmts) == 1 and isinstance(stmts[0], ast.For):
        loop = stmts[0]
        target, it = loop.target, loop.iter
        if not (isinstance(target, ast.Tuple) and len(target.elts) == 2 and isinstance(it, ast.Call)
                and getattr(it.func, "id", None) == "enumerate"):
            raise _err(loop, "expected `for index, NAME in enumerate(VALUES):`")
        names = target.elts[1].elts if isinstance(target.elts[1], ast.Tuple) else [target.elts[1]]
        values = it.args[0].args if len(names) > 1 else [it.args[0]]
        block["params"] = {n.id: _read_values(v) for n, v in zip(names, values)}
        body = loop.body
    files = {}
    for s in body:
        if isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Name) and s.targets[0].id in ("inputs", "outputs"):
            files[s.targets[0].id] = s.value
        elif isinstance(s, ast.Assign) and getattr(s.targets[0], "id", None) == "template":
            call = s.value
            func = getattr(call.func, "id", None)
            if func not in funcs:
                raise _err(s, f"{func!r} is not imported from a template file")
            block["template"] = f"{funcs[func]}:{func}"
            block["args"] = {k.arg: _read_arg(k.value) for k in call.keywords}
        elif isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Attribute):
            if s.targets[0].attr == "executor":
                block["environment"] = _read_executor(s.value)
        elif isinstance(s, ast.Expr) and isinstance(s.value, (ast.BinOp, ast.Call)):
            call, command = s.value, None
            if isinstance(call, ast.BinOp) and isinstance(call.op, ast.LShift):
                call, command = call.left, call.right
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in ("target", "target_from_template")):
                raise _err(s, "expected gwf.target(...) << COMMAND or gwf.target_from_template(...)")
            block["name"] = re.sub(r"_\{\w+\}$", "", _text(call.args[0]))
            for k in call.keywords:
                if k.arg in ("inputs", "outputs"):
                    value = files.get(k.value.id) if isinstance(k.value, ast.Name) else k.value
                    block[k.arg] = _read_files(value)
                elif k.arg == "executor":
                    block["environment"] = _read_executor(k.value)
                else:
                    block["options"][k.arg] = _read_scalar(k.value)
            if command is not None:
                if isinstance(command, ast.Call) and getattr(command.func, "id", None) == "measured":
                    command = command.args[0]
                text = _text(command, {})
                block["command"] = text[1:] if text.startswith("\n") else text
                block["command"] = block["command"][:-1] if block["command"].endswith("\n") else block["command"]
        else:
            raise _err(s, "unexpected statement in a target")
    if not block["name"]:
        raise _err(stmts[0], "a target needs a gwf.target(...) call")
    return block


def _is_target_call(node):
    value = node.value if isinstance(node, ast.Expr) else None
    value = value.left if isinstance(value, ast.BinOp) else value
    return isinstance(value, ast.Call) and getattr(value.func, "attr", None) in ("target", "target_from_template")


def parse(source):
    """The spec of a workflow file written by gwf-builder (old SPEC files included)."""
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "SPEC" for t in node.targets):
            return normalize(ast.literal_eval(node.value))
    # Target markers are comments, so find them with the tokenizer (not inside strings).
    markers = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        m = MARKER.match(tok.string) if tok.type == tokenize.COMMENT else None
        if m:
            markers.append((tok.start[0], [int(m.group(1)), int(m.group(2))] if m.group(1) else None))
    sections = [[] for _ in markers]
    spec = {"globals": {}, "templates": [], "measure": False, "blocks": []}
    funcs = {}
    loose = []  # gwf.target(...) lines without a # Target: comment, e.g. from `gwf init`
    for node in tree.body:
        index = sum(line < node.lineno for line, _ in markers) - 1
        if index >= 0:
            sections[index].append(node)
        elif _is_target_call(node):
            loose.append([node])
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # docstring
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            module = node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
            if module == "gwf_builder":
                spec["measure"] |= any(a.name == "measured" for a in node.names)
            elif module not in STD_IMPORTS:
                file = module.replace(".", "/") + ".py"
                spec["templates"].append(file)
                if isinstance(node, ast.ImportFrom):
                    funcs.update({a.name: file for a in node.names})
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == "gwf":
                kw = {k.arg: k.value for k in node.value.keywords}
                if "defaults" in kw:
                    spec["defaults"] = {k.value: _read_scalar(v) for k, v in zip(kw["defaults"].keys, kw["defaults"].values)}
                else:
                    spec["defaults"] = {}
            else:
                spec["globals"][name] = _read_values(node.value, is_global=True)
        else:
            raise _err(node, "unexpected statement before the first # Target: comment")
    spec["blocks"] += [_read_block(nodes, funcs) for nodes in loose]
    for (_, pos), nodes in zip(markers, sections):
        if nodes:
            block = _read_block(nodes, funcs)
            if pos:
                block["pos"] = pos
            spec["blocks"].append(block)
    return normalize(spec)


def read_spec(path):
    path = Path(path)
    if not path.exists():
        return normalize({})
    try:
        return parse(path.read_text())
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        raise ValueError(f"{path} does not have the shape gwf-builder writes ({type(e).__name__}: {e}); "
                         "use `gwf builder view` to look at it") from e
