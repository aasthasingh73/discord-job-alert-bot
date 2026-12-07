"""Owner-requested permanent exclusions, also enforced by persistent database guards."""
import json
from pathlib import Path
import unicodedata

POLICY_PATH=Path(__file__).with_name('data')/'registry_expansion.json'
POLICY=json.loads(POLICY_PATH.read_text())
EXCLUDED_IDS=frozenset(row['company_id'] for row in POLICY['excluded'])
EXCLUDED_NAMES=frozenset(name for row in POLICY['excluded'] for name in row['normalized_names'])


def is_excluded(company_id='',name=''):
    normalized=' '.join(unicodedata.normalize('NFKC',name or '').casefold().split())
    return company_id in EXCLUDED_IDS or normalized in EXCLUDED_NAMES


def permits_company(company):
    return not is_excluded(company.company_id,company.display_name) and not any(is_excluded(name=a.name) for a in company.aliases)


async def seed_exclusions(pool):
    await pool.executemany('''INSERT INTO jobbot_company_exclusions
        (company_id,normalized_names,display_name,reason) VALUES($1,$2,$3,$4)
        ON CONFLICT(company_id) DO NOTHING''',[(r['company_id'],r['normalized_names'],r['display_name'],r['reason']) for r in POLICY['excluded']])


EXCLUSION_SCHEMA='''CREATE TABLE IF NOT EXISTS jobbot_company_exclusions (
 company_id text PRIMARY KEY,normalized_names text[] NOT NULL,display_name text NOT NULL,
 reason text NOT NULL,created_at timestamptz NOT NULL DEFAULT now());
CREATE OR REPLACE FUNCTION jobbot_reject_excluded_company() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT 1 FROM jobbot_company_exclusions e WHERE
   e.company_id=NEW.company_id OR NEW.normalized_name=ANY(e.normalized_names)) THEN
  RAISE EXCEPTION 'Company identity is permanently excluded' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END;$$;
DROP TRIGGER IF EXISTS jobbot_company_exclusion_guard ON jobbot_target_companies;
CREATE TRIGGER jobbot_company_exclusion_guard BEFORE INSERT OR UPDATE ON jobbot_target_companies
 FOR EACH ROW EXECUTE FUNCTION jobbot_reject_excluded_company();
DROP TRIGGER IF EXISTS jobbot_alias_exclusion_guard ON jobbot_company_aliases;
CREATE TRIGGER jobbot_alias_exclusion_guard BEFORE INSERT OR UPDATE ON jobbot_company_aliases
 FOR EACH ROW EXECUTE FUNCTION jobbot_reject_excluded_company();'''
