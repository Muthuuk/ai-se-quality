#!/usr/bin/env python3
"""
aiqa - quality assessment of AI-generated code against software engineering principles.

The premise of AI-assisted development is that a model produces an artefact quickly.
The problem is that the artefact is *plausible*: it compiles, it reads like code a
person would write, and it is often structurally wrong in ways review does not catch.

This tool measures AI-generated (or any) Python code against the design principles the
discipline actually holds it to, and says where it fails.

    PRINCIPLE                 MEASURE                       FAILS WHEN
    High cohesion             LCOM4, TCC                    a class does several unrelated things
    Low coupling              Ce, Ca, Instability           a module depends on too much
    Low complexity            Cyclomatic, cognitive         a function has too many paths
    Modularity                size, nesting, parameters     a unit is too big to reason about
    Single responsibility     LCOM4 + class size            a class has more than one reason to change
    Maintainability           Maintainability Index         the code is expensive to change

    AI-SPECIFIC RISK          WHY IT MATTERS
    Unresolved imports        the model referenced a library or symbol that does not exist
    Unreferenced code         no requirement demands it; in DO-178C terms it is a finding
    Duplicated blocks         the model re-generated instead of reusing
    Undocumented public API   generated code that nobody can maintain

Pure standard library. No pip, no network.

    python3 aiqa.py analyse src/
    python3 aiqa.py analyse src/ --json report.json
    python3 aiqa.py analyse src/ --fail-on high      # exit 1 -> use as a CI gate
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import sys
import tokenize
from collections import defaultdict
from dataclasses import dataclass, field, asdict

# --------------------------------------------------------------------------- #
# thresholds. Sources: McCabe (1976); Constantine & Yourdon (1979);
# Martin (1994) for instability; Coleman et al. (1994) for MI.
# --------------------------------------------------------------------------- #
@dataclass
class Limits:
    cyclomatic: int = 10          # McCabe: above 10, a function needs restructuring
    cognitive: int = 15           # nesting-weighted difficulty
    func_lines: int = 50
    class_methods: int = 20
    params: int = 5
    nesting: int = 4
    lcom4: int = 1                # 1 = one connected responsibility. >1 = the class splits.
    tcc: float = 0.33             # tight class cohesion floor
    efferent: int = 15            # modules this one depends on
    instability: float = 0.8      # Ce / (Ca + Ce)
    mi: float = 20.0              # MI floor. Coleman scale: >=20 good, 10-19 moderate, <10 poor
    clone_tokens: int = 25        # minimum run length to call it a duplicate


SEVERITY = {"high": 3, "medium": 2, "low": 1}


@dataclass
class Finding:
    severity: str
    principle: str
    rule: str
    where: str
    detail: str
    value: float = 0.0
    limit: float = 0.0


@dataclass
class Report:
    files: int = 0
    loc: int = 0
    findings: list = field(default_factory=list)
    modules: dict = field(default_factory=dict)
    summary: dict = field(default_factory=dict)
    testing: dict = field(default_factory=dict)
    cocomo: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# metrics
# --------------------------------------------------------------------------- #
DECISION = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
            ast.With, ast.AsyncWith, ast.Assert, ast.IfExp)


def cyclomatic(fn: ast.AST) -> int:
    """McCabe: 1 + one per decision point."""
    n = 1
    for node in ast.walk(fn):
        if isinstance(node, DECISION):
            n += 1
        elif isinstance(node, ast.BoolOp):
            n += len(node.values) - 1
        elif isinstance(node, (ast.comprehension,)):
            n += 1 + len(node.ifs)
        elif isinstance(node, ast.Match):
            n += len(node.cases)
    return n


def cognitive(fn: ast.AST) -> int:
    """Cognitive complexity: like McCabe, but nesting costs more.

    A flat function with five branches is readable. Five nested branches are not.
    """
    total = 0

    def walk(node, depth):
        nonlocal total
        for child in ast.iter_child_nodes(node):
            inc = 0
            deeper = depth
            if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                  ast.ExceptHandler, ast.IfExp)):
                inc = 1 + depth
                deeper = depth + 1
            elif isinstance(child, ast.BoolOp):
                inc = len(child.values) - 1
            total += inc
            walk(child, deeper)

    walk(fn, 0)
    return total


def max_nesting(fn: ast.AST) -> int:
    best = 0

    def walk(node, depth):
        nonlocal best
        best = max(best, depth)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                  ast.With, ast.AsyncWith, ast.Try)):
                walk(child, depth + 1)
            else:
                walk(child, depth)

    walk(fn, 0)
    return best


def halstead_volume(node: ast.AST) -> float:
    """V = N * log2(n). Crude but standard, and it is what the MI formula expects."""
    operators, operands = [], []
    for n in ast.walk(node):
        if isinstance(n, ast.BinOp):
            operators.append(type(n.op).__name__)
        elif isinstance(n, ast.BoolOp):
            operators.append(type(n.op).__name__)
        elif isinstance(n, ast.UnaryOp):
            operators.append(type(n.op).__name__)
        elif isinstance(n, ast.Compare):
            operators += [type(o).__name__ for o in n.ops]
        elif isinstance(n, ast.Call):
            operators.append("call")
        elif isinstance(n, ast.Name):
            operands.append(n.id)
        elif isinstance(n, ast.Constant):
            operands.append(repr(n.value))
        elif isinstance(n, ast.Attribute):
            operands.append(n.attr)
    N = len(operators) + len(operands)
    n_distinct = len(set(operators)) + len(set(operands))
    if N == 0 or n_distinct == 0:
        return 0.0
    return N * math.log2(n_distinct)


def maintainability_index(volume: float, cc: int, loc: int, comment_pct: float = 0.0) -> float:
    """Coleman et al., normalised to 0-100.

        MI = 171 - 5.2 ln(V) - 0.23 CC - 16.2 ln(LOC) + 50 sin(sqrt(2.46 * C))

    The final term rewards comment density, and it is not decoration: undocumented
    generated code is the hardest kind to maintain, because nobody knows why it exists.

    Scale (as used by Visual Studio and radon): >= 20 good, 10-19 moderate, < 10 poor.
    """
    if loc <= 0:
        return 100.0
    v = max(volume, 1.0)
    raw = (171
           - 5.2 * math.log(v)
           - 0.23 * cc
           - 16.2 * math.log(max(loc, 1))
           + 50 * math.sin(math.sqrt(2.46 * math.radians(comment_pct))))
    return max(0.0, min(100.0, raw * 100 / 171))


# ---- cohesion --------------------------------------------------------------- #
def class_cohesion(cls: ast.ClassDef):
    """LCOM4 and TCC.

    LCOM4 counts the connected components among a class's methods, where two methods
    are connected if they touch a common attribute or one calls the other.

    LCOM4 = 1  -> the class holds together: one responsibility.
    LCOM4 = 3  -> it is really three classes wearing a trench coat. Split it.
    """
    methods = [n for n in cls.body
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and not n.name.startswith("__")]
    if len(methods) < 2:
        return 1, 1.0, len(methods)

    uses = {}
    calls = {}
    for m in methods:
        attrs, called = set(), set()
        for node in ast.walk(m):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                    and node.value.id == "self":
                attrs.add(node.attr)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
                called.add(node.func.attr)
        uses[m.name] = attrs
        calls[m.name] = called

    names = [m.name for m in methods]
    adj = {n: set() for n in names}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            shared = (uses[a] & uses[b]) - {b, a}
            linked = (b in calls[a]) or (a in calls[b])
            if shared or linked:
                adj[a].add(b)
                adj[b].add(a)

    # connected components -> LCOM4
    seen, comps = set(), 0
    for n in names:
        if n in seen:
            continue
        comps += 1
        stack = [n]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack += [x for x in adj[cur] if x not in seen]

    pairs = len(names) * (len(names) - 1) / 2
    connected = sum(len(v) for v in adj.values()) / 2
    tcc = connected / pairs if pairs else 1.0
    return comps, tcc, len(methods)


# ---- clones ----------------------------------------------------------------- #
def token_runs(path, min_len):
    """Normalised token stream, so a renamed variable does not hide a duplicate."""
    try:
        with open(path, "rb") as fh:
            toks = list(tokenize.tokenize(fh.readline))
    except Exception:
        return []
    seq = []
    for t in toks:
        if t.type in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING):
            seq.append(("V", t.start[0]))          # any identifier/literal is just "a value"
        elif t.type == tokenize.OP:
            seq.append((t.string, t.start[0]))
    return seq


def find_clones(files, min_len):
    """Report blocks repeated verbatim (modulo names) - the model regenerating, not reusing."""
    index = defaultdict(list)
    for f in files:
        seq = token_runs(f, min_len)
        if len(seq) < min_len:
            continue
        for i in range(len(seq) - min_len):
            key = tuple(t[0] for t in seq[i:i + min_len])
            index[key].append((f, seq[i][1]))
    raw = []
    for key, hits in index.items():
        if len(hits) < 2:
            continue
        locs = sorted({(f, ln) for f, ln in hits})
        if len(locs) >= 2:
            raw.append(locs[:4])

    # collapse: a sliding window flags the same block at every offset. Keep one per region.
    raw.sort(key=lambda g: (g[0][0], g[0][1]))
    out, claimed = [], []
    for g in raw:
        (fa, la), (fb, lb) = g[0], g[1]
        if any(fa == ca and fb == cb and abs(la - cla) < min_len // 2
               and abs(lb - clb) < min_len // 2
               for ca, cla, cb, clb in claimed):
            continue
        claimed.append((fa, la, fb, lb))
        out.append(g)
    return out


# --------------------------------------------------------------------------- #
# analysis
# --------------------------------------------------------------------------- #
STDLIB = set(sys.stdlib_module_names)


class Analyser:
    def __init__(self, limits: Limits):
        self.L = limits
        self.report = Report()
        self.imports_by_mod = {}
        self.defined = defaultdict(set)
        self.used = set()
        self.local_modules = set()

    def add(self, sev, principle, rule, where, detail, value=0, limit=0):
        self.report.findings.append(
            Finding(sev, principle, rule, where, detail, float(value), float(limit)))

    # ---------------------------------------------------------------- per file
    def analyse_file(self, path, root):
        try:
            src = open(path, encoding="utf-8", errors="replace").read()
            tree = ast.parse(src, filename=path)
        except SyntaxError as e:
            self.add("high", "Correctness", "syntax",
                     os.path.relpath(path, root),
                     f"file does not parse: {e.msg} (line {e.lineno})")
            return
        rel = os.path.relpath(path, root)
        all_lines = src.splitlines()
        comment_lines = sum(1 for l in all_lines if l.strip().startswith("#"))
        doc_lines = 0
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                d = ast.get_docstring(n, clean=False)
                if d:
                    doc_lines += d.count("\n") + 1
        lines = [l for l in all_lines if l.strip() and not l.strip().startswith("#")]
        loc = len(lines)
        comment_pct = 100.0 * (comment_lines + doc_lines) / max(loc, 1)
        self.report.files += 1
        self.report.loc += loc

        mod = rel[:-3].replace(os.sep, ".")
        self.local_modules.add(mod.split(".")[0])

        # imports -> coupling + hallucination check
        imported = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    imported.add(a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                if n.module and n.level == 0:
                    imported.add(n.module.split(".")[0])
        self.imports_by_mod[mod] = imported

        # module complexity: every decision point, counted once
        file_cc = cyclomatic(tree)

        # ---- functions
        for fn in [n for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            cc = cyclomatic(fn)
            cog = cognitive(fn)
            nest = max_nesting(fn)
            span = (getattr(fn, "end_lineno", fn.lineno) or fn.lineno) - fn.lineno + 1
            nparams = len(fn.args.args) + len(fn.args.kwonlyargs)
            where = f"{rel}:{fn.lineno} {fn.name}()"

            if cc > self.L.cyclomatic:
                self.add("high" if cc > self.L.cyclomatic * 2 else "medium",
                         "Simplicity (KISS)", "cyclomatic", where,
                         f"{cc} independent paths (limit {self.L.cyclomatic}) "
                         f"- needs {cc} tests for full branch coverage", cc, self.L.cyclomatic)
            if cog > self.L.cognitive:
                self.add("medium", "Simplicity (KISS)", "cognitive", where,
                         f"cognitive complexity {cog} (limit {self.L.cognitive}) "
                         f"- deeply nested logic is hard to reason about", cog, self.L.cognitive)
            if nest > self.L.nesting:
                self.add("medium", "Modularity", "nesting", where,
                         f"nested {nest} deep (limit {self.L.nesting})", nest, self.L.nesting)
            if span > self.L.func_lines:
                self.add("medium", "Modularity", "function-size", where,
                         f"{span} lines (limit {self.L.func_lines}) "
                         f"- likely doing more than one thing", span, self.L.func_lines)
            if nparams > self.L.params:
                self.add("low", "Modularity", "parameters", where,
                         f"{nparams} parameters (limit {self.L.params})", nparams, self.L.params)
            if not fn.name.startswith("_") and not ast.get_docstring(fn):
                self.add("low", "Maintainability", "undocumented", where,
                         "public function has no docstring")

        # ---- Security by design: patterns, not a security scanner
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) \
                    and n.func.id in ("eval", "exec"):
                self.add("high", "Security by design", "dynamic-exec",
                         f"{rel}:{n.lineno}",
                         f"{n.func.id}() executes arbitrary code. If any part of the input is "
                         f"untrusted this is remote code execution.")
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                    and n.func.attr in ("system", "popen"):
                self.add("high", "Security by design", "shell", f"{rel}:{n.lineno}",
                         "shells out with a constructed string - command injection risk")
            for kw in getattr(n, "keywords", []) or []:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) \
                        and kw.value.value is True:
                    self.add("high", "Security by design", "shell", f"{rel}:{n.lineno}",
                             "shell=True passes the command to a shell - injection risk")
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    name = getattr(t, "id", "") or getattr(t, "attr", "")
                    if any(k in name.lower() for k in
                           ("password", "passwd", "secret", "api_key", "apikey", "token")):
                        if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str) \
                                and len(n.value.value) > 3:
                            self.add("high", "Security by design", "hardcoded-secret",
                                     f"{rel}:{n.lineno} {name}",
                                     "a credential is hardcoded in the source")

        # ---- Reliability: silently swallowed errors
        for n in ast.walk(tree):
            if isinstance(n, ast.ExceptHandler):
                if n.type is None:
                    self.add("medium", "Reliability", "bare-except", f"{rel}:{n.lineno}",
                             "bare 'except:' catches everything, including bugs you wanted to see")
                if len(n.body) == 1 and isinstance(n.body[0], ast.Pass):
                    self.add("high", "Reliability", "swallowed-error", f"{rel}:{n.lineno}",
                             "the exception is caught and discarded: the failure becomes invisible")

        # ---- Extensibility (open/closed): long type-dispatch chains
        for fn in [n for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            chain = 0
            for n in ast.walk(fn):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) \
                        and n.func.id == "isinstance":
                    chain += 1
            if chain >= 4:
                self.add("medium", "Extensibility", "type-dispatch",
                         f"{rel}:{fn.lineno} {fn.name}()",
                         f"{chain} isinstance() checks: adding a new type means editing this "
                         f"function. Open/closed says it should not.")

        # ---- Abstraction: magic numbers
        magic = defaultdict(int)
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) \
                    and not isinstance(n.value, bool) and abs(n.value) not in (0, 1, 2, 100):
                magic[n.value] += 1
        repeated = [v for v, c in magic.items() if c >= 3]
        if repeated:
            self.add("low", "Abstraction", "magic-number", rel,
                     f"{len(repeated)} literal value(s) repeated 3+ times "
                     f"(e.g. {repeated[0]}) - name them as constants")

        # ---- Traceability: unresolved markers
        for i, line in enumerate(all_lines, 1):
            up = line.upper()
            if "TODO" in up or "FIXME" in up or "HACK" in up or "XXX" in up:
                self.add("low", "Traceability", "marker", f"{rel}:{i}",
                         "an unresolved TODO/FIXME/HACK is in the shipped source")

        # ---- Consistency: naming
        bad_names = []
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not re.match(r"^_?[a-z][a-z0-9_]*$", n.name) and not n.name.startswith("__"):
                    bad_names.append(("function", n.name, n.lineno))
            elif isinstance(n, ast.ClassDef):
                if not re.match(r"^_?[A-Z][A-Za-z0-9]*$", n.name):
                    bad_names.append(("class", n.name, n.lineno))
        for kind, name, line in bad_names[:5]:
            conv = "snake_case" if kind == "function" else "PascalCase"
            self.add("low", "Consistency", "naming", f"{rel}:{line} {name}",
                     f"{kind} name does not follow {conv}")

        # ---- classes: cohesion, encapsulation
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            lcom4, tcc, nmeth = class_cohesion(cls)
            where = f"{rel}:{cls.lineno} class {cls.name}"
            if lcom4 > self.L.lcom4 and nmeth >= 2:
                self.add("high", "High cohesion", "LCOM4", where,
                         f"LCOM4 = {lcom4}: the methods form {lcom4} unconnected groups. "
                         f"This is {lcom4} responsibilities in one class - split it.",
                         lcom4, self.L.lcom4)
            elif tcc < self.L.tcc and nmeth >= 3:
                self.add("medium", "High cohesion", "TCC", where,
                         f"tight class cohesion {tcc:.2f} (floor {self.L.tcc:.2f}) "
                         f"- the methods barely share state", tcc, self.L.tcc)
            if nmeth > self.L.class_methods:
                self.add("medium", "Modularity", "class-size", where,
                         f"{nmeth} methods (limit {self.L.class_methods}) "
                         f"- more than one reason to change", nmeth, self.L.class_methods)

            # Encapsulation: public mutable state that anyone can reach in and change
            public_attrs = set()
            for m in cls.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name == "__init__":
                    for n in ast.walk(m):
                        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) \
                                and n.value.id == "self" and isinstance(n.ctx, ast.Store) \
                                and not n.attr.startswith("_"):
                            public_attrs.add(n.attr)
            if len(public_attrs) > 4:
                self.add("medium", "Encapsulation", "public-state", where,
                         f"{len(public_attrs)} public attributes: internal state is exposed and "
                         f"any caller can corrupt it", len(public_attrs), 4)

            # Separation of concerns: a class that both computes and does I/O
            does_io, does_logic = False, False
            for n in ast.walk(cls):
                if isinstance(n, ast.Call):
                    fname = getattr(n.func, "id", "") or getattr(n.func, "attr", "")
                    if fname in ("open", "print", "write", "execute", "connect",
                                 "get", "post", "send", "recv", "commit"):
                        does_io = True
                if isinstance(n, (ast.BinOp, ast.Compare)):
                    does_logic = True
            if does_io and does_logic and lcom4 > 1:
                self.add("medium", "Separation of concerns", "mixed-io-logic", where,
                         "this class both performs I/O and holds business logic, and its methods "
                         "do not cohere. Split the policy from the plumbing.")

        # ---- maintainability index (per module)
        vol = halstead_volume(tree)
        mi = maintainability_index(vol, file_cc, loc, comment_pct)
        self.report.modules[mod] = {
            "loc": loc, "cyclomatic": file_cc, "mi": round(mi, 1),
            "comment_pct": round(comment_pct, 1),
            "efferent": 0, "afferent": 0, "instability": 0.0,
        }
        if mi < self.L.mi:
            band = "poor" if mi < 10 else "moderate"
            self.add("high" if mi < 10 else "medium",
                     "Maintainability", "MI", rel,
                     f"maintainability index {mi:.0f}/100 ({band}; floor {self.L.mi:.0f}) "
                     f"- {loc} lines at complexity {file_cc} is expensive to change",
                     mi, self.L.mi)

        # ---- names defined / used, for the dead-code check
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not n.name.startswith("_"):
                    self.defined[mod].add((n.name, n.lineno))
        for n in ast.walk(tree):
            if isinstance(n, ast.Name):
                self.used.add(n.id)
            elif isinstance(n, ast.Attribute):
                self.used.add(n.attr)

        # ---- hallucinated imports
        for imp in imported:
            if imp in STDLIB or imp in self.local_modules:
                continue
            if self._resolvable(imp, root):
                continue
            self.add("high", "AI risk", "unresolved-import", rel,
                     f"imports '{imp}', which is neither in the standard library, "
                     f"nor installed, nor part of this project - a model may have invented it")

    @staticmethod
    def _resolvable(name, root):
        if os.path.exists(os.path.join(root, name)) or \
           os.path.exists(os.path.join(root, name + ".py")):
            return True
        try:
            import importlib.util
            return importlib.util.find_spec(name) is not None
        except Exception:
            return False

    # ---------------------------------------------------------------- project
    def finish(self, files, root):
        # coupling: Ce (depends on), Ca (depended on by), Instability
        deps = {m: {d for d in imps if d in self.local_modules or d in self.imports_by_mod}
                for m, imps in self.imports_by_mod.items()}
        afferent = defaultdict(int)
        for m, ds in deps.items():
            for d in ds:
                afferent[d] += 1
        for m in self.report.modules:
            ce = len(deps.get(m, set()))
            ca = afferent.get(m.split(".")[0], 0)
            inst = ce / (ce + ca) if (ce + ca) else 0.0
            self.report.modules[m].update(
                efferent=ce, afferent=ca, instability=round(inst, 2))
            if ce > self.L.efferent:
                self.add("high", "Low coupling", "efferent", m,
                         f"depends on {ce} other modules (limit {self.L.efferent}) "
                         f"- a change anywhere can break it", ce, self.L.efferent)
            elif inst > self.L.instability and ce >= 3:
                self.add("low", "Low coupling", "instability", m,
                         f"instability {inst:.2f}: depends on much, is depended on by little",
                         inst, self.L.instability)

        # Unreferenced code. Careful: in a library, a public function that nothing calls
        # internally is the API, not dead code. Only the *unimported* modules are suspect.
        imported_mods = set()
        for imps in self.imports_by_mod.values():
            imported_mods |= imps
        for mod, names in self.defined.items():
            top = mod.split(".")[0]
            reachable = top in imported_mods or len(self.report.modules) == 1
            for name, line in names:
                if name in self.used:
                    continue
                if reachable:
                    self.add("low", "AI risk", "unreferenced", f"{mod}:{line} {name}",
                             "not called anywhere in this project. If it is public API that is "
                             "expected; if not, it is code no requirement demands.")
                else:
                    self.add("medium", "AI risk", "unreferenced", f"{mod}:{line} {name}",
                             f"defined in '{mod}', which no module imports, and never called. "
                             f"Nothing can reach it. Under DO-178C traceability, code that no "
                             f"requirement demands is a finding.")

        # Testability: does a test suite exist at all?
        test_files = [f for f in files
                      if os.path.basename(f).startswith("test_")
                      or os.path.basename(f).endswith("_test.py")
                      or "test" in f.replace(root, "").lower().split(os.sep)]
        if not test_files and self.report.files > 0:
            self.add("high", "Testability", "no-tests", "(project)",
                     f"no test files found in {self.report.files} module(s). Generated code that "
                     f"nothing tests is generated code nobody has checked.")
        else:
            ratio = len(test_files) / max(self.report.files - len(test_files), 1)
            if ratio < 0.2 and self.report.files > 4:
                self.add("medium", "Testability", "thin-tests", "(project)",
                         f"{len(test_files)} test file(s) for "
                         f"{self.report.files - len(test_files)} source module(s)")

        # Simplicity is reported under Low complexity; alias it so the checklist maps cleanly
        # clones
        for group in find_clones(files, self.L.clone_tokens)[:20]:
            a, b = group[0], group[1]
            self.add("medium", "Reusability", "duplicate",
                     f"{os.path.relpath(a[0], root)}:{a[1]}",
                     f"a block of >= {self.L.clone_tokens} tokens is repeated at "
                     f"{os.path.relpath(b[0], root)}:{b[1]} - regenerated instead of reused")

        # ---- testing quality (McCabe-anchored) and COCOMO II adaptation effort
        total_cc = sum(m["cyclomatic"] for m in self.report.modules.values())
        src_files = [f for f in files
                     if not (os.path.basename(f).startswith("test_")
                             or os.path.basename(f).endswith("_test.py"))]
        self.report.testing = test_quality(files, root, total_cc)

        tq = self.report.testing
        if tq["tests_required_mccabe"] and tq["adequacy"] < 0.5:
            self.add("high" if tq["adequacy"] < 0.2 else "medium",
                     "Testability", "test-adequacy", "(project)",
                     f"{tq['tests']} tests for {tq['tests_required_mccabe']} independent paths "
                     f"(McCabe floor). Adequacy {tq['adequacy']:.2f}: most branches are never "
                     f"executed by any test.", tq["adequacy"], 0.5)
        for t in tq["tests_without_assertion"][:5]:
            self.add("high", "Testability", "no-assertion", t,
                     "a test with no assertion cannot fail. It reports success and checks nothing.")
        if tq["empty_tests"]:
            self.add("high", "Testability", "empty-test", "(project)",
                     f"{tq['empty_tests']} test(s) have an empty body")

        # structure score 0-100: cohesion, coupling and complexity, as measured
        hi = sum(1 for x in self.report.findings if x.severity == "high")
        med = sum(1 for x in self.report.findings if x.severity == "medium")
        nsrc = max(len(src_files), 1)
        penalty = min(100.0, (hi * 12 + med * 5) / nsrc)
        structure_score = max(0.0, 100.0 - penalty)
        mean_comment = (sum(m.get("comment_pct", 0) for m in self.report.modules.values())
                        / max(len(self.report.modules), 1))
        src_loc = sum(m["loc"] for k, m in self.report.modules.items()
                      if not k.startswith("test_") and ".test" not in k)
        self.report.cocomo = cocomo_ai(src_loc, structure_score, mean_comment)
        self.report.cocomo["structure_score"] = round(structure_score, 1)

        f = self.report.findings
        self.report.summary = {
            "files": self.report.files,
            "loc": self.report.loc,
            "findings": len(f),
            "high": sum(1 for x in f if x.severity == "high"),
            "medium": sum(1 for x in f if x.severity == "medium"),
            "low": sum(1 for x in f if x.severity == "low"),
            "mean_mi": round(
                sum(m["mi"] for m in self.report.modules.values())
                / max(len(self.report.modules), 1), 1),
        }
        return self.report


# --------------------------------------------------------------------------- #
# Testing quality
# --------------------------------------------------------------------------- #
def test_quality(files, root, total_cc):
    """Statically measurable testing quality.

    The anchor is McCabe's own result: a function of cyclomatic complexity CC needs at
    least CC test cases to exercise every independent path. So the project's total CC
    is a floor on the number of tests required. Counting the tests that actually exist
    gives a test adequacy ratio that needs no test run at all.

    This is unkind to generated code, and it should be: a model will happily produce a
    complexity-40 function and two tests.
    """
    tests, asserts, empty, no_assert = 0, 0, 0, []
    for f in files:
        base = os.path.basename(f)
        if not (base.startswith("test_") or base.endswith("_test.py")
                or "test" in f.replace(root, "").lower().split(os.sep)):
            continue
        try:
            tree = ast.parse(open(f, encoding="utf-8", errors="replace").read())
        except SyntaxError:
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not fn.name.startswith("test"):
                continue
            tests += 1
            a = sum(1 for n in ast.walk(fn)
                    if isinstance(n, ast.Assert)
                    or (isinstance(n, ast.Call)
                        and getattr(n.func, "attr", "").startswith("assert")))
            asserts += a
            body = [b for b in fn.body if not isinstance(b, ast.Expr)
                    or not isinstance(getattr(b, "value", None), ast.Constant)]
            if not body or all(isinstance(b, ast.Pass) for b in body):
                empty += 1
            elif a == 0:
                no_assert.append(f"{os.path.relpath(f, root)}:{fn.lineno} {fn.name}")
    return {
        "tests": tests,
        "assertions": asserts,
        "assertions_per_test": round(asserts / tests, 1) if tests else 0.0,
        "empty_tests": empty,
        "tests_without_assertion": no_assert,
        "tests_required_mccabe": total_cc,
        "adequacy": round(tests / total_cc, 2) if total_cc else 0.0,
    }


# --------------------------------------------------------------------------- #
# COCOMO II, applied to AI-generated code
# --------------------------------------------------------------------------- #
def cocomo_ai(sloc, structure_score, comment_pct, params=None):
    """Effort for AI-generated code, using COCOMO II's *reuse and adaptation* model.

    This is the point, and it is not a new model. COCOMO II already prices code the
    developer did not write themselves. AI-generated code is exactly that: it must be
    assessed, understood, integrated and verified before it can be trusted, and none of
    that is free.

        AAF  = 0.4 DM + 0.3 CM + 0.3 IM        how much must be changed
        AAM  = [AA + AAF (1 + 0.02 SU x UNFM)] / 100      (AAF <= 50)
        AAM  = [AA + AAF + (SU x UNFM)] / 100             (AAF >  50)
        ESLOC = ASLOC x AAM                    equivalent new lines
        PM    = A x KESLOC^E                   person-months

    SU is Software Understanding, 10 (very easy) to 50 (very hard). COCOMO rates it on
    structure and self-descriptiveness -- which is exactly what this tool has already
    measured. So SU is not guessed here; it is computed from the code.

    UNFM is programmer unfamiliarity, 0 to 1. For code a model wrote and a human is
    seeing for the first time, it is high by definition. That single term is why the
    savings are smaller than they look.
    """
    P = {
        "DM": 0,      # % design modified. Usually 0: the developer accepted the design.
        "CM": 20,     # % code modified after the suggestion landed
        "IM": 40,     # % of the integration and test effort still required
        "AA": 2,      # assessment and assimilation, 0-8
        "UNFM": 0.8,  # the developer did not write it
        "A": 2.94,    # COCOMO II constant
        "E": 1.0997,  # nominal scale exponent
    }
    if params:
        P.update(params)

    # SU from what we measured. Structure: cohesion, coupling, complexity (0-100, higher=better).
    su_structure = 50 - 40 * max(0.0, min(1.0, structure_score / 100))
    # Self-descriptiveness: comment and docstring density.
    su_selfdesc = 50 - 40 * max(0.0, min(1.0, comment_pct / 30))
    su_appclarity = 30.0                      # cannot be read from source: assume nominal
    SU = (su_structure + su_selfdesc + su_appclarity) / 3

    AAF = 0.4 * P["DM"] + 0.3 * P["CM"] + 0.3 * P["IM"]
    if AAF <= 50:
        AAM = (P["AA"] + AAF * (1 + 0.02 * SU * P["UNFM"])) / 100
    else:
        AAM = (P["AA"] + AAF + (SU * P["UNFM"])) / 100

    esloc = sloc * AAM
    pm_adapted = P["A"] * (esloc / 1000) ** P["E"] if esloc > 0 else 0.0
    pm_fresh = P["A"] * (sloc / 1000) ** P["E"] if sloc > 0 else 0.0
    saving = 100 * (1 - pm_adapted / pm_fresh) if pm_fresh > 0 else 0.0

    return {
        "sloc": sloc,
        "SU": round(SU, 1),
        "SU_structure": round(su_structure, 1),
        "SU_self_descriptiveness": round(su_selfdesc, 1),
        "UNFM": P["UNFM"],
        "AAF": round(AAF, 1),
        "AAM": round(AAM, 3),
        "equivalent_sloc": round(esloc),
        "effort_pm_if_written_fresh": round(pm_fresh, 2),
        "effort_pm_to_adopt_ai_code": round(pm_adapted, 2),
        "saving_pct": round(saving, 1),
    }


# --------------------------------------------------------------------------- #
# reporting
# --------------------------------------------------------------------------- #
PRINCIPLES = [
    "Correctness", "Simplicity (KISS)", "Modularity", "Separation of concerns",
    "High cohesion", "Low coupling", "Abstraction", "Encapsulation",
    "Reusability", "Extensibility", "Maintainability", "Reliability",
    "Performance efficiency", "Security by design", "Testability",
    "Consistency", "Traceability", "AI risk",
]

# Principles a static analyser cannot honestly judge. Named here so the report says so
# rather than quietly omitting them.
NOT_STATIC = {
    "Scalability": "a runtime property: measure it under load, not in the AST",
}


def collect(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for r, dirs, names in os.walk(p):
                dirs[:] = [d for d in dirs if d not in
                           {".git", "__pycache__", ".venv", "venv", "node_modules", ".tox"}]
                out += [os.path.join(r, n) for n in sorted(names) if n.endswith(".py")]
        elif p.endswith(".py"):
            out.append(p)
    return out


def show(rep: Report, root, quiet=False):
    s = rep.summary
    by_p = defaultdict(list)
    for f in rep.findings:
        by_p[f.principle].append(f)

    if not quiet:
        for p in PRINCIPLES:
            fs = by_p.get(p)
            if not fs:
                continue
            print(f"\n{p.upper()}")
            fs.sort(key=lambda x: -SEVERITY[x.severity])
            for f in fs[:8]:
                tag = {"high": "HIGH  ", "medium": "MEDIUM", "low": "LOW   "}[f.severity]
                print(f"  {tag} {f.where}")
                print(f"         {f.detail}")
            if len(fs) > 8:
                print(f"         ... and {len(fs) - 8} more")

    print("\n" + "=" * 70)
    print(f"{s['files']} files   {s['loc']} lines   "
          f"mean maintainability index {s['mean_mi']}/100")
    print(f"{s['findings']} findings:  "
          f"{s['high']} high   {s['medium']} medium   {s['low']} low")
    print("-" * 70)
    for p in PRINCIPLES:
        n = len(by_p.get(p, []))
        if n:
            hi = sum(1 for f in by_p[p] if f.severity == "high")
            bar = "#" * min(n, 30)
            print(f"  {p:22} {n:>3}  {bar}" + (f"  ({hi} high)" if hi else ""))
    print("=" * 70)

    t = rep.testing
    if t:
        print("\nTESTING QUALITY")
        print(f"  {t['tests']} test(s), {t['assertions']} assertion(s) "
              f"({t['assertions_per_test']} per test)")
        print(f"  McCabe floor: {t['tests_required_mccabe']} independent paths need "
              f"{t['tests_required_mccabe']} tests for full branch coverage")
        adq = t["adequacy"]
        band = "adequate" if adq >= 0.5 else ("thin" if adq >= 0.2 else "essentially untested")
        print(f"  Test adequacy: {adq:.2f}  ({band})")
        if t["tests_without_assertion"]:
            print(f"  {len(t['tests_without_assertion'])} test(s) assert nothing")

    c = rep.cocomo
    if c and c["sloc"]:
        print("\nEFFORT - COCOMO II reuse model applied to AI-generated code")
        print(f"  Software Understanding (SU)  {c['SU']:>5}   "
              f"(10 easy .. 50 hard; from structure {c['SU_structure']}, "
              f"self-descriptiveness {c['SU_self_descriptiveness']})")
        print(f"  Programmer unfamiliarity     {c['UNFM']:>5}   (a model wrote it; you did not)")
        print(f"  Adaptation adjustment (AAM)  {c['AAM']:>5}")
        print(f"  {c['sloc']} generated lines  ->  {c['equivalent_sloc']} equivalent new lines")
        print(f"  Effort to write fresh        {c['effort_pm_if_written_fresh']:>5} person-months")
        print(f"  Effort to adopt the AI code  {c['effort_pm_to_adopt_ai_code']:>5} person-months")
        print(f"  Real saving                  {c['saving_pct']:>5}%   "
              f"(not 100%: you still have to understand, verify and integrate it)")

    verdict = ("PASS" if s["high"] == 0 else "FAIL")
    print(f"\nSE principles: {verdict}"
          + ("" if verdict == "PASS" else
             f"  - {s['high']} high-severity violation(s) must be addressed"))


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="aiqa",
        description="Assess AI-generated code against software engineering principles.")
    ap.add_argument("mode", choices=["analyse", "analyze"])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", help="write the full report to a JSON file")
    ap.add_argument("--fail-on", choices=["high", "medium", "low", "never"], default="high",
                    help="exit 1 at this severity or above (default: high). Use in CI.")
    ap.add_argument("--quiet", action="store_true")
    # thresholds
    ap.add_argument("--max-cyclomatic", type=int, default=10)
    ap.add_argument("--max-lcom4", type=int, default=1)
    ap.add_argument("--min-mi", type=float, default=20.0)
    a = ap.parse_args(argv if argv is not None else sys.argv[1:])

    limits = Limits(cyclomatic=a.max_cyclomatic, lcom4=a.max_lcom4, mi=a.min_mi)
    files = collect(a.paths)
    if not files:
        print("no .py files found")
        return 1

    root = a.paths[0] if os.path.isdir(a.paths[0]) else os.path.dirname(a.paths[0]) or "."
    an = Analyser(limits)
    for f in files:
        an.analyse_file(f, root)
    rep = an.finish(files, root)

    show(rep, root, quiet=a.quiet)

    if a.json:
        json.dump({"summary": rep.summary,
                   "testing": rep.testing,
                   "cocomo": rep.cocomo,
                   "modules": rep.modules,
                   "findings": [asdict(f) for f in rep.findings]},
                  open(a.json, "w"), indent=1)
        print(f"\njson -> {a.json}")

    if a.fail_on == "never":
        return 0
    floor = SEVERITY[a.fail_on]
    return 1 if any(SEVERITY[f.severity] >= floor for f in rep.findings) else 0


def run(paths, **kw):
    """Notebook API:  import aiqa;  aiqa.run('src/')"""
    if isinstance(paths, str):
        paths = [paths]
    argv = ["analyse", *paths]
    for k, v in kw.items():
        argv += [f"--{k.replace('_', '-')}", str(v)]
    return main(argv)


def _in_notebook():
    try:
        from IPython import get_ipython
        return get_ipython() is not None
    except Exception:
        return False


if __name__ == "__main__" and not _in_notebook():
    sys.exit(main())
