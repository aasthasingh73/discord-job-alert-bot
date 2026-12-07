"""Dry-run default; revision/hash guarded expansion in the existing database only."""
import argparse,asyncio,hashlib,json,os
from pathlib import Path
from jobbot.config import _load_dotenv
from jobbot.registry_expansion import migrate_expansion

async def main(args):
    import asyncpg
    policy=Path('src/jobbot/data/registry_expansion.json').read_bytes()
    manifest=Path(args.manifest).read_bytes();digest=hashlib.sha256(policy+manifest).hexdigest()
    if args.apply and (args.expected_revision is None or args.confirm_sha256!=digest):raise ValueError('Apply requires reviewed revision and content hash')
    _load_dotenv()
    conn=await asyncpg.connect(os.environ['DATABASE_URL'],timeout=20,
        server_settings={'default_transaction_read_only':'off' if args.apply else 'on'})
    try:
        result=await migrate_expansion(conn,json.loads(policy),json.loads(manifest),apply=args.apply,expected_revision=args.expected_revision)
        print(json.dumps(dict(result,content_sha256=digest),indent=2))
    finally:await conn.close()
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',default='docs/registry_expansion_mappings.json')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--expected-revision',type=int)
    parser.add_argument('--confirm-sha256')
    try:asyncio.run(main(parser.parse_args()))
    except Exception as exc:raise SystemExit('Registry expansion stopped: '+type(exc).__name__+'; private details redacted') from None
