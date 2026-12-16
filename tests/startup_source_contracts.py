"""Locate controlled dispatches in the explicit startup phase, never strings."""
import ast

def startup_dispatch_positions(source):
    positions={}
    tree = ast.parse(source)
    phases = [n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == '_run_explicit_startup_maintenance']
    if len(phases) > 1:
        raise ValueError('Duplicate startup phase')
    for node in tree.body + (phases[0].body if phases else []):
        if not (isinstance(node,ast.Expr) and isinstance(node.value,ast.Call)):
            continue
        call=node.value
        if not (isinstance(call.func,ast.Name) and call.func.id=='_run_startup_db_maintenance'):
            continue
        if len(call.args)!=1 or call.keywords or not isinstance(call.args[0],ast.Name):
            raise ValueError('Unexpected startup maintenance dispatch shape')
        name=call.args[0].id
        if name in positions:
            raise ValueError('Duplicate startup maintenance dispatch: '+name)
        positions[name]=node.lineno
    return positions
