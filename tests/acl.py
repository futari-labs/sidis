"""The ACLs a database holds, as one comparable list: tables, columns, schemas, defaults, roles."""

import psycopg

ACL_SQL = """
SELECT 'table', n.nspname || '.' || c.relname, a.grantee::regrole::text, a.privilege_type
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
     LATERAL aclexplode(c.relacl) a
WHERE n.nspname IN ('public', 'identity', 'raw', 'langgraph') AND c.relkind IN ('r', 'p')
UNION ALL
SELECT 'column', c.relname || '.' || t.attname, a.grantee::regrole::text, a.privilege_type
FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
     JOIN pg_namespace n ON n.oid = c.relnamespace,
     LATERAL aclexplode(t.attacl) a
WHERE n.nspname IN ('public', 'identity', 'raw', 'langgraph')
UNION ALL
SELECT 'schema', n.nspname, a.grantee::regrole::text, a.privilege_type
FROM pg_namespace n, LATERAL aclexplode(n.nspacl) a
WHERE n.nspname IN ('public', 'identity', 'raw', 'langgraph')
UNION ALL
SELECT 'default', d.defaclnamespace::regnamespace::text, a.grantee::regrole::text,
       a.privilege_type
FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) a
WHERE d.defaclnamespace::regnamespace::text IN ('public', 'identity', 'raw', 'langgraph')
UNION ALL
SELECT 'member', roleid::regrole::text, member::regrole::text, inherit_option::text
FROM pg_auth_members WHERE roleid::regrole::text LIKE 'sidis\\_%'
ORDER BY 1, 2, 3, 4
"""


def acls(name: str) -> list[tuple[str, ...]]:
    with psycopg.connect(f"dbname={name}") as conn:
        return conn.execute(ACL_SQL).fetchall()  # type: ignore[arg-type]
