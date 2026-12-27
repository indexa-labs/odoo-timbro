"""Reject removed source patterns not covered by the pinned OCA checks.

This is a syntax-level guard, not Odoo import, access or schema validation.
docs/development/quality.md describes what it checks and what it does not.
"""

import ast
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

LEGACY_ACCESS = {"ir.model.access", "ir.rule"}


def check(path: Path) -> list[str]:
    errors = []
    if path.name in {"ir.model.access.csv", "ir.rule.csv"}:
        errors.append("O20-ACL: use ir.access and review permission/restriction semantics")
    if path.suffix == ".py":
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeError) as error:
            return [f"O20-PARSE: {error}"]
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for statement in node.body:
                    if isinstance(statement, ast.Assign):
                        targets = statement.targets
                    elif isinstance(statement, ast.AnnAssign):
                        targets = [statement.target]
                    else:
                        continue
                    if any(isinstance(target, ast.Name) and target.id == "_sql_constraints" for target in targets):
                        errors.append(
                            f"{statement.lineno}: O20-CONSTRAINT: _sql_constraints is ignored; "
                            "use models.Constraint and test the invariant"
                        )
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "env"
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
                and node.slice.value in LEGACY_ACCESS
            ):
                errors.append(f"{node.lineno}: O20-ACL: replace legacy access model lookup")
    elif path.suffix == ".xml":
        try:
            tree = ET.parse(path)
        except (ET.ParseError, UnicodeError) as error:
            return [f"O20-PARSE: {error}"]
        if any(element.get("model") in LEGACY_ACCESS for element in tree.iter("record")):
            errors.append("O20-ACL: replace legacy access records with ir.access semantics")
    return errors


def main(paths: list[str]) -> int:
    failed = False
    for filename in paths:
        for error in check(Path(filename)):
            print(f"{filename}: {error}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
