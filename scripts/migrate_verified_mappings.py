"""Dry-run by default. Never initializes tables or replaces runtime company data."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

from jobbot.config import _load_dotenv
from jobbot.mapping_migration import migrate_mappings


async def main(args):
    import asyncpg
    raw = Path(args.manifest).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if args.apply and (args.expected_revision is None or args.confirm_manifest_sha256 != digest):
        raise SystemExit('Apply requires the reviewed revision and exact manifest SHA-256')
    _load_dotenv()
    dsn = os.environ.get('DATABASE_URL')
    if not dsn:
        raise SystemExit('DATABASE_URL is required in private configuration')
    conn = None
    try:
        conn = await asyncpg.connect(dsn, timeout=20,
            server_settings={'default_transaction_read_only':'off' if args.apply else 'on'})
        result = await migrate_mappings(conn, json.loads(raw), apply=args.apply, expected_revision=args.expected_revision)
        print(json.dumps(dict(result, manifest_sha256=digest), indent=2))
    except Exception as exc:
        raise SystemExit('Mapping migration stopped: '+type(exc).__name__+'; connection details redacted') from None
    finally:
        if conn:
            await conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', default='docs/phase2_mapping_manifest.json')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-revision', type=int)
    parser.add_argument('--confirm-manifest-sha256')
    asyncio.run(main(parser.parse_args()))
