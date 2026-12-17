"""The database session must not import or name any native request policy module."""
import ast
from pathlib import Path


def test_database_session_has_no_native_request_policy_import():
    path = Path(__file__).resolve().parents[1] / 'app/db.py'
    tree = ast.parse(path.read_bytes(), filename=str(path))
    imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imports.update(alias.name for node in ast.walk(tree)
                   if isinstance(node, ast.Import) for alias in node.names)
    assert 'services.native_request_idempotency' not in imports


def test_native_api_bindings():
    from dataclasses import fields
    from unittest.mock import Mock
    from flask import Flask
    from services.native_api_bindings import NATIVE_API_BINDINGS_KEY, NativeApiBindings, native_api_bindings

    first = Flask('native_binding_first')
    second = Flask('native_binding_second')
    first_scope = NativeApiBindings(**{entry.name: Mock() for entry in fields(NativeApiBindings)})
    second_scope = NativeApiBindings(**{entry.name: Mock() for entry in fields(NativeApiBindings)})
    first.extensions[NATIVE_API_BINDINGS_KEY] = first_scope
    second.extensions[NATIVE_API_BINDINGS_KEY] = second_scope
    with first.app_context():
        assert native_api_bindings() is first_scope
    with second.app_context():
        assert native_api_bindings() is second_scope
