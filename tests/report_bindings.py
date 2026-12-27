"""Trace live entry assignments through both report factories without importing Flask."""
import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / 'app'


def report_builders():
    entry = ast.parse((APP / 'app.py').read_bytes())
    stage = ast.parse((APP / 'assembly/report_api.py').read_bytes())
    registry = ast.parse((APP / 'services/report_registry.py').read_bytes())
    wiring, = [n for n in entry.body if isinstance(n, ast.Assign)
               and isinstance(n.value, ast.Call) and ast.unparse(n.value.func) == '_assemble_report']
    assembly, = [n for n in stage.body if isinstance(n, ast.FunctionDef) and n.name == '_assemble_report']
    assert ast.unparse(wiring.targets[0]) == ast.unparse(assembly.body[-1].value)
    result = []
    for public, factory in (('REPORT_BUILDERS', '_build_report_registry'),
                            ('SQL_PAGED_REPORT_BUILDERS', '_build_sql_report_registry')):
        assert public in {item.id for item in wiring.targets[0].elts}
        assert any(n.module == 'services.report_registry' and not n.level and any(
            a.name == factory and not a.asname for a in n.names
        ) for n in stage.body if isinstance(n, ast.ImportFrom))
        mapping, = [n.value for n in assembly.body if isinstance(n, ast.Assign)
                    and ast.unparse(n.targets[0]) == public]
        assert ast.unparse(mapping.func) == factory
        supplied = {k.arg: k.value.id for k in mapping.keywords}
        owner, = [n for n in registry.body if isinstance(n, ast.FunctionDef) and n.name == factory]
        assert set(supplied) == {a.arg for a in owner.args.kwonlyargs + owner.args.args}
        pairs = owner.body[-1].value
        table = {k.value: supplied.get(v.id, v.id) for k, v in zip(pairs.keys, pairs.values)}
        assert len(table) == len(pairs.keys)
        result.append(table)
    return tuple(result)
