"""Validate the authoritative input and write a seed. Never touches runtime PostgreSQL.

Usage: PYTHONPATH=src python scripts/build_company_registry.py
Existing verified metadata is preserved only for identical canonical IDs and names.
"""
import json
from dataclasses import asdict, replace
from pathlib import Path

from jobbot.company_registry import load_approved, load_bootstrap

approved = load_approved('approved_companies.json')
path = Path('target_companies.json')
previous = {c.company_id: c for c in load_bootstrap(path)} if path.exists() else {}
result = []
for company in approved:
    old = previous.get(company.company_id)
    if old is not None and old.display_name == company.display_name:
        company = replace(old, original_priority=company.original_priority,
                          priority_category=old.priority_category if old.current_priority else company.priority_category, enabled=True)
    result.append(asdict(company))
path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'Validated {len(result)} bootstrap companies; runtime registry unchanged.')
