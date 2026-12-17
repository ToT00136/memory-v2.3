"""Canonical wire data only. Authentication and mutations remain server-owned."""
import json
from importlib.resources import files

SCHEMA = json.loads(files(__package__).joinpath('memory-v2.schema.json').read_text(encoding='utf-8'))
WIRE = SCHEMA['x-memory-wire']
OPERATIONS = WIRE['operations']
LIMITS = WIRE['limits']
AUTHORITY = WIRE['authority']
API_VERSION = WIRE['apiVersion']
AST_PREVIEW = WIRE['astPreview']


def allowed_fields():
    return {operation: set(SCHEMA['$defs'][record['schema']]['properties']) for operation, record in OPERATIONS.items()}
