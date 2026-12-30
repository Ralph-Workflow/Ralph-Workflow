from __future__ import annotations

import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.testing._audit_parse_error import AuditParseError
from ralph.testing._audit_scan_scope import python_files

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "PACKAGE",
    "AuditParseError",
    "Violation",
    "audit_modules",
    "audit_sources",
    "audit_tree",
    "collect_ops",
    "main",
]

PACKAGE = "ralph"


@dataclass(frozen=True)
class Violation:
    entry: str
    importer: str
    lineno: int
    target: str
    name: str
    chain: tuple[str, ...]
    access: str = "from-import"

    def __str__(self) -> str:
        statement = (
            f"`from {self.target} import {self.name}`"
            if self.access == "from-import"
            else f"`{self.target}.{self.name}` (read at module level)"
        )
        return (
            f"importing {self.entry} first fails: {self.importer}:{self.lineno} "
            f"{statement} runs while {self.target} is partially initialised\n"
            f"      chain: {' -> '.join(self.chain)}"
        )


@dataclass(frozen=True)
class _Import:
    module: str
    local: str
    alias: str


@dataclass(frozen=True)
class _FromImport:
    module: str
    names: tuple[tuple[str, str], ...]
    lineno: int
    guarded: bool


@dataclass(frozen=True)
class _Bind:
    name: str


@dataclass(frozen=True)
class _AttrRead:
    local: str
    attrs: tuple[str, ...]
    lineno: int
    guarded: bool


@dataclass(frozen=True)
class _DynamicImport:
    module: str


@dataclass(frozen=True)
class _Call:
    ops: tuple[_Op, ...]


type _Op = _Import | _FromImport | _Bind | _AttrRead | _DynamicImport | _Call


def _is_type_checking_guard(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _is_negated_type_checking_guard(test: ast.expr) -> bool:
    return (
        isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and _is_type_checking_guard(test.operand)
    )


_IMPORT_ERROR_CATCHERS: frozenset[str] = frozenset({"ImportError", "Exception", "BaseException"})

_ATTRIBUTE_ERROR_CATCHERS: frozenset[str] = frozenset(
    {"AttributeError", "Exception", "BaseException"}
)


def _catches(handler_type: ast.expr | None, catchers: frozenset[str]) -> bool:
    if handler_type is None:
        return True
    if isinstance(handler_type, ast.Tuple):
        return any(_catches(element, catchers) for element in handler_type.elts)
    if isinstance(handler_type, ast.Name):
        return handler_type.id in catchers
    return isinstance(handler_type, ast.Attribute) and handler_type.attr in catchers


def _as_assign_value_stmt(
    node: ast.stmt,
) -> ast.Assign | ast.AugAssign | ast.Expr | ast.AnnAssign | None:
    if isinstance(node, ast.Assign):
        return node
    if isinstance(node, ast.AugAssign):
        return node
    if isinstance(node, ast.Expr):
        return node
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return node
    return None


def _as_function_stmt(node: ast.stmt) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    if isinstance(node, ast.FunctionDef):
        return node
    if isinstance(node, ast.AsyncFunctionDef):
        return node
    return None


def _as_bool_test_stmt(node: ast.stmt) -> ast.If | ast.While | None:
    if isinstance(node, ast.If):
        return node
    if isinstance(node, ast.While):
        return node
    return None


def _as_for_stmt(node: ast.stmt) -> ast.For | ast.AsyncFor | None:
    if isinstance(node, ast.For):
        return node
    if isinstance(node, ast.AsyncFor):
        return node
    return None


def _as_with_stmt(node: ast.stmt) -> ast.With | ast.AsyncWith | None:
    if isinstance(node, ast.With):
        return node
    if isinstance(node, ast.AsyncWith):
        return node
    return None


def _as_sequence_target(target: ast.expr) -> ast.Tuple | ast.List | None:
    if isinstance(target, ast.Tuple):
        return target
    if isinstance(target, ast.List):
        return target
    return None


def _as_try_stmt(node: ast.stmt) -> ast.Try | ast.TryStar | None:
    if isinstance(node, ast.Try):
        return node
    if isinstance(node, ast.TryStar):
        return node
    return None


def _as_decorated_stmt(
    node: ast.stmt,
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
    if isinstance(node, ast.FunctionDef):
        return node
    if isinstance(node, ast.AsyncFunctionDef):
        return node
    if isinstance(node, ast.ClassDef):
        return node
    return None


def _as_bind_target_stmt(
    node: ast.stmt,
) -> ast.AugAssign | ast.For | ast.AsyncFor | ast.AnnAssign | None:
    if isinstance(node, ast.AugAssign):
        return node
    if isinstance(node, ast.For):
        return node
    if isinstance(node, ast.AsyncFor):
        return node
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return node
    return None


def _as_loop_stmt(node: ast.stmt) -> ast.For | ast.AsyncFor | ast.While | None:
    if isinstance(node, ast.For):
        return node
    if isinstance(node, ast.AsyncFor):
        return node
    if isinstance(node, ast.While):
        return node
    return None


def _evaluated_expressions(node: ast.stmt) -> list[ast.expr]:
    evaluated: list[ast.expr] = []
    value_stmt = _as_assign_value_stmt(node)
    function_stmt = _as_function_stmt(node)
    bool_test_stmt = _as_bool_test_stmt(node)
    for_stmt = _as_for_stmt(node)
    with_stmt = _as_with_stmt(node)
    match True:
        case _ if value_stmt is not None:
            evaluated = [value_stmt.value] if value_stmt.value is not None else []
        case _ if function_stmt is not None:
            defaults = [
                *function_stmt.args.defaults,
                *(d for d in function_stmt.args.kw_defaults if d is not None),
            ]
            evaluated = [*function_stmt.decorator_list, *defaults]
        case _ if isinstance(node, ast.ClassDef):
            evaluated = [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]
        case _ if isinstance(node, ast.Return) and node.value is not None:
            evaluated = [node.value]
        case _ if bool_test_stmt is not None:
            evaluated = [bool_test_stmt.test]
        case _ if for_stmt is not None:
            evaluated = [for_stmt.iter]
        case _ if with_stmt is not None:
            evaluated = [item.context_expr for item in with_stmt.items]
        case _ if isinstance(node, ast.Match):
            evaluated = [node.subject]
    return evaluated


def _attribute_chains(node: ast.AST) -> list[tuple[str, tuple[str, ...], int]]:
    if isinstance(node, ast.Lambda):
        return []
    if isinstance(node, ast.Attribute):
        attrs: list[str] = []
        current: ast.expr = node
        while isinstance(current, ast.Attribute):
            attrs.append(current.attr)
            current = current.value
        if isinstance(current, ast.Name):
            return [(current.id, tuple(reversed(attrs)), node.lineno)]
        return _attribute_chains(current)
    return [chain for child in ast.iter_child_nodes(node) for chain in _attribute_chains(child)]


def _calls(node: ast.AST) -> list[ast.Call]:
    if isinstance(node, ast.Lambda):
        return []
    found = [call for child in ast.iter_child_nodes(node) for call in _calls(child)]
    if isinstance(node, ast.Call):
        found.append(node)
    return found


def _literal_module_name(call: ast.Call) -> str | None:
    if len(call.args) != 1 or call.keywords:
        return None
    argument = call.args[0]
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return None if argument.value.startswith(".") else argument.value
    return None


def _is_main_guard(test: ast.expr) -> bool:
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    sequence = _as_sequence_target(target)
    if sequence is not None:
        return [name for element in sequence.elts for name in _target_names(element)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _resolve_relative(module: str, *, is_package: bool, level: int, name: str | None) -> str:
    package_parts = module.split(".") if is_package else module.split(".")[:-1]
    base = package_parts[: len(package_parts) - (level - 1)]
    return ".".join([*base, name] if name else base)


class _OpCollector:
    __slots__ = (
        "attribute_guarded",
        "calling",
        "functions",
        "guarded",
        "import_module_names",
        "importlib_names",
        "is_package",
        "module",
        "ops",
    )

    def __init__(
        self,
        module: str,
        *,
        is_package: bool,
        ops: list[_Op] | None = None,
        guarded: bool = False,
        attribute_guarded: bool = False,
        functions: dict[str, ast.FunctionDef] | None = None,
        importlib_names: set[str] | None = None,
        import_module_names: set[str] | None = None,
        calling: frozenset[str] = frozenset(),
    ) -> None:
        self.module = module
        self.is_package = is_package
        self.ops = [] if ops is None else ops
        self.guarded = guarded
        self.attribute_guarded = attribute_guarded
        self.functions = {} if functions is None else functions
        self.importlib_names = set() if importlib_names is None else importlib_names
        self.import_module_names = set() if import_module_names is None else import_module_names
        self.calling = calling

    def statements(self, body: Iterable[ast.stmt]) -> None:
        for statement in body:
            self.statement(statement)

    def statement(self, node: ast.stmt) -> None:
        try_stmt = _as_try_stmt(node)
        if try_stmt is None:
            self.reads(node)
        match True:
            case _ if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.ops.append(_Import(alias.name, alias.asname, alias.name))
                        self.rebind(alias.asname, importlib=alias.name == "importlib")
                    else:
                        root = alias.name.split(".")[0]
                        self.ops.append(_Import(alias.name, root, root))
                        self.rebind(root, importlib=root == "importlib")
            case _ if isinstance(node, ast.ImportFrom):
                self.from_import(node)
            case _ if isinstance(node, ast.If):
                self.conditional(node)
            case _ if try_stmt is not None:
                self.try_block(try_stmt)
            case _ if isinstance(node, ast.ClassDef):
                self.class_body(node)
            case _:
                self.binds(node)
                self.nested(node)

    def rebind(self, name: str, *, importlib: bool = False, import_module: bool = False) -> None:
        self.functions.pop(name, None)
        self.importlib_names.discard(name)
        self.import_module_names.discard(name)
        if importlib:
            self.importlib_names.add(name)
        if import_module:
            self.import_module_names.add(name)

    def reads(self, node: ast.stmt) -> None:
        expressions = _evaluated_expressions(node)
        for expression in expressions:
            self.ops.extend(
                _AttrRead(local, attrs, lineno, self.attribute_guarded)
                for local, attrs, lineno in _attribute_chains(expression)
            )
        for expression in expressions:
            for call in _calls(expression):
                self.call(call.func, call)
        decorated = _as_decorated_stmt(node)
        if decorated is not None:
            for decorator in reversed(decorated.decorator_list):
                if isinstance(decorator, ast.Name):
                    self.call(decorator, None)

    def call(self, func: ast.expr, call: ast.Call | None) -> None:
        is_import_module = (isinstance(func, ast.Name) and func.id in self.import_module_names) or (
            isinstance(func, ast.Attribute)
            and func.attr == "import_module"
            and isinstance(func.value, ast.Name)
            and func.value.id in self.importlib_names
        )
        if is_import_module:
            module = _literal_module_name(call) if call is not None else None
            if module is not None:
                self.ops.append(_DynamicImport(module))
            return
        if not isinstance(func, ast.Name) or func.id in self.calling:
            return
        function = self.functions.get(func.id)
        if function is None:
            return
        body = _OpCollector(
            self.module,
            is_package=self.is_package,
            guarded=self.guarded,
            attribute_guarded=self.attribute_guarded,
            functions=dict(self.functions),
            importlib_names=set(self.importlib_names),
            import_module_names=set(self.import_module_names),
            calling=self.calling | {func.id},
        )
        body.statements(function.body)
        self.ops.append(_Call(tuple(body.ops)))

    def binds(self, node: ast.stmt) -> None:
        targets: list[ast.expr] = []
        function_stmt = _as_function_stmt(node)
        bind_target = _as_bind_target_stmt(node)
        with_stmt = _as_with_stmt(node)
        match True:
            case _ if function_stmt is not None:
                self.ops.append(_Bind(function_stmt.name))
                self.rebind(function_stmt.name)
                if isinstance(function_stmt, ast.FunctionDef):
                    self.functions[function_stmt.name] = function_stmt
            case _ if isinstance(node, ast.TypeAlias):
                targets.append(node.name)
            case _ if isinstance(node, ast.Assign):
                targets.extend(node.targets)
            case _ if bind_target is not None:
                targets.append(bind_target.target)
            case _ if with_stmt is not None:
                targets.extend(item.optional_vars for item in with_stmt.items if item.optional_vars)
        for name in [name for target in targets for name in _target_names(target)]:
            self.ops.append(_Bind(name))
            self.rebind(name)

    def nested(self, node: ast.stmt) -> None:
        loop_stmt = _as_loop_stmt(node)
        with_stmt = _as_with_stmt(node)
        match True:
            case _ if loop_stmt is not None:
                self.statements(loop_stmt.body)
                self.statements(loop_stmt.orelse)
            case _ if with_stmt is not None:
                self.statements(with_stmt.body)
            case _ if isinstance(node, ast.Match):
                for case in node.cases:
                    self.statements(case.body)

    def class_body(self, node: ast.ClassDef) -> None:
        body = _OpCollector(
            self.module,
            is_package=self.is_package,
            guarded=self.guarded,
            attribute_guarded=self.attribute_guarded,
            functions=dict(self.functions),
            importlib_names=set(self.importlib_names),
            import_module_names=set(self.import_module_names),
            calling=self.calling,
        )
        body.statements(node.body)
        self.ops.extend(op for op in body.ops if not isinstance(op, _Bind))
        self.ops.append(_Bind(node.name))
        self.rebind(node.name)

    def conditional(self, node: ast.If) -> None:
        if _is_type_checking_guard(node.test) or _is_main_guard(node.test):
            self.statements(node.orelse)
        elif _is_negated_type_checking_guard(node.test):
            self.statements(node.body)
        else:
            self.statements(node.body)
            self.statements(node.orelse)

    def try_block(self, node: ast.Try | ast.TryStar) -> None:
        outer = (self.guarded, self.attribute_guarded)
        self.guarded = outer[0] or any(
            _catches(h.type, _IMPORT_ERROR_CATCHERS) for h in node.handlers
        )
        self.attribute_guarded = outer[1] or any(
            _catches(h.type, _ATTRIBUTE_ERROR_CATCHERS) for h in node.handlers
        )
        self.statements(node.body)
        self.guarded, self.attribute_guarded = outer
        for handler in node.handlers:
            if handler.name:
                self.ops.append(_Bind(handler.name))
                self.rebind(handler.name)
            self.statements(handler.body)
        self.statements(node.orelse)
        self.statements(node.finalbody)

    def from_import(self, node: ast.ImportFrom) -> None:
        if node.level:
            target = _resolve_relative(
                self.module, is_package=self.is_package, level=node.level, name=node.module
            )
        else:
            target = node.module or ""
        if target == "__future__":
            return
        names = tuple((alias.name, alias.asname or alias.name) for alias in node.names)
        self.ops.append(_FromImport(target, names, node.lineno, self.guarded))
        for name, bound in names:
            self.rebind(
                bound,
                importlib=target == "importlib" and name == "importlib",
                import_module=target == "importlib" and name == "import_module",
            )


def collect_ops(source: str, module: str, *, is_package: bool, label: str) -> tuple[_Op, ...]:
    try:
        tree = ast.parse(source, filename=label)
    except SyntaxError as exc:
        raise AuditParseError(label, exc) from exc
    collector = _OpCollector(module, is_package=is_package)
    collector.statements(tree.body)
    return tuple(collector.ops)


@dataclass
class _Simulation:
    modules: Mapping[str, tuple[_Op, ...]]
    entry: str
    bound: dict[str, set[str]] = field(default_factory=dict)
    aliases: dict[str, dict[str, str]] = field(default_factory=dict)
    executing: list[str] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)
    frames: list[dict[str, str | None] | None] = field(default_factory=list)

    def import_module(self, name: str) -> None:
        if name in self.bound or name not in self.modules:
            return
        parent, _, child = name.rpartition(".")
        if parent:
            self.import_module(parent)
            if name in self.bound:
                return
        self.bound[name] = set()
        self.aliases[name] = {}
        self.executing.append(name)
        self.frames.append(None)
        for op in self.modules[name]:
            self.run(name, op)
        self.frames.pop()
        self.executing.pop()
        if parent in self.bound:
            self.bound[parent].add(child)

    def bind(self, module: str, name: str, alias: str | None = None) -> None:
        frame = self.frames[-1] if self.frames else None
        if frame is not None:
            frame[name] = alias
            return
        self.bound[module].add(name)
        if alias is None:
            self.aliases[module].pop(name, None)
        else:
            self.aliases[module][name] = alias

    def run(self, module: str, op: _Op) -> None:
        match True:
            case _ if isinstance(op, _Bind):
                self.bind(module, op.name)
            case _ if isinstance(op, _Import):
                parts = op.module.split(".")
                for depth in range(1, len(parts) + 1):
                    self.import_module(".".join(parts[:depth]))
                self.bind(module, op.local, op.alias)
            case _ if isinstance(op, _AttrRead):
                self.read(module, op)
            case _ if isinstance(op, _DynamicImport):
                parts = op.module.split(".")
                for depth in range(1, len(parts) + 1):
                    self.import_module(".".join(parts[:depth]))
            case _ if isinstance(op, _Call):
                self.frames.append({})
                for nested in op.ops:
                    self.run(module, nested)
                self.frames.pop()
            case _:
                self.from_import(module, op)

    def from_import(self, module: str, op: _FromImport) -> None:
        self.import_module(op.module)
        target_names = self.bound.get(op.module)
        for name, bound in op.names:
            submodule = f"{op.module}.{name}"
            if name == "*":
                exported = target_names or set()
                for star in [n for n in exported if not n.startswith("_")]:
                    self.bind(module, star)
                continue
            if submodule in self.modules:
                if name not in self.bound[op.module]:
                    self.import_module(submodule)
                self.bind(module, bound, submodule)
                continue
            self.bind(module, bound)
            if target_names is None or op.guarded or op.module not in self.executing:
                continue
            if name not in target_names and "__getattr__" not in target_names:
                self.report(module, op.lineno, op.module, name, "from-import")

    def read(self, module: str, op: _AttrRead) -> None:
        frame = self.frames[-1] if self.frames else None
        if frame is not None and op.local in frame:
            target = frame[op.local]
        else:
            target = self.aliases[module].get(op.local)
        for attr in op.attrs:
            names = self.bound.get(target) if target is not None else None
            if target is None or names is None:
                return
            submodule = f"{target}.{attr}"
            if attr not in names:
                partial = target in self.executing or submodule in self.executing
                if partial and "__getattr__" not in names and not op.guarded:
                    self.report(module, op.lineno, target, attr, "attribute")
                return
            target = submodule if submodule in self.modules else None

    def report(self, module: str, lineno: int, target: str, name: str, access: str) -> None:
        self.violations.append(
            Violation(
                entry=self.entry,
                importer=module,
                lineno=lineno,
                target=target,
                name=name,
                chain=tuple(self.executing),
                access=access,
            )
        )


def audit_modules(modules: Mapping[str, tuple[_Op, ...]]) -> list[Violation]:
    seen: set[tuple[str, int, str, str]] = set()
    violations: list[Violation] = []
    for entry in sorted(modules):
        simulation = _Simulation(modules, entry)
        simulation.import_module(entry)
        for violation in simulation.violations:
            key = (violation.importer, violation.lineno, violation.target, violation.name)
            if key not in seen:
                seen.add(key)
                violations.append(violation)
    return violations


def audit_sources(sources: Mapping[str, str]) -> list[Violation]:
    modules: dict[str, tuple[_Op, ...]] = {}
    for label, source in sources.items():
        parts = Path(label).with_suffix("").parts
        is_package = parts[-1] == "__init__"
        dotted = ".".join(parts[:-1] if is_package else parts)
        for depth in range(1, dotted.count(".") + 1):
            modules.setdefault(".".join(dotted.split(".")[:depth]), ())
        modules[dotted] = collect_ops(source, dotted, is_package=is_package, label=label)
    return audit_modules(modules)


def audit_tree(package_root: Path) -> tuple[list[Violation], int]:
    base = package_root / PACKAGE
    if not base.is_dir():
        raise FileNotFoundError(f"audit root is not a directory: {base}")
    sources = {
        str(path.relative_to(package_root)): path.read_text(encoding="utf-8")
        for path in python_files(base)
    }
    return audit_sources(sources), len(sources)


def main(argv: list[str] | None = None) -> int:
    del argv
    try:
        violations, scanned = audit_tree(Path.cwd())
    except FileNotFoundError as exc:
        sys.stdout.write(str(exc) + "\n")
        return 1
    except AuditParseError as exc:
        sys.stdout.write(f"Could not parse a file under audit: {exc}\n")
        return 1
    if not violations:
        sys.stdout.write(
            f"All {scanned} module(s) under {PACKAGE}/ import cleanly when imported first.\n"
        )
        return 0
    sys.stdout.write(f"IMPORT-ORDER VIOLATIONS: {len(violations)} in {scanned} module(s)\n")
    sys.stdout.write(str("=" * 72) + "\n")
    for violation in violations:
        sys.stdout.write(f"  {violation}\n")
    sys.stdout.write(
        "\nBreak the cycle at the edge that points the wrong way between layers, or bind the module (`from pkg import mod`) and read the name at call time.\n"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
