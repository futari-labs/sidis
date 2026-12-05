"""The ACLs a database holds, as one comparable list, and the role state that surrounds them.

Roles are cluster-wide, so the list also holds every `sidis_*` role's attributes and settings, and
every membership with a `sidis_*` role on either side (a built-in role such as `pg_read_all_data`
included). A change to any of them shows up as a different list.
"""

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
SELECT 'member', roleid::regrole::text, member::regrole::text,
       inherit_option::text || ',' || set_option::text || ',' || admin_option::text
FROM pg_auth_members
WHERE roleid::regrole::text LIKE 'sidis\\_%' OR member::regrole::text LIKE 'sidis\\_%'
UNION ALL
SELECT 'attribute', rolname, a.name, a.value
FROM pg_roles r, LATERAL (VALUES
    ('rolsuper', rolsuper::text), ('rolinherit', rolinherit::text),
    ('rolcreaterole', rolcreaterole::text), ('rolcreatedb', rolcreatedb::text),
    ('rolcanlogin', rolcanlogin::text), ('rolreplication', rolreplication::text),
    ('rolbypassrls', rolbypassrls::text), ('rolconnlimit', rolconnlimit::text),
    ('rolvaliduntil', coalesce(rolvaliduntil::text, ''))
) AS a(name, value)
WHERE rolname LIKE 'sidis\\_%'
UNION ALL
SELECT 'setting', r.rolname, coalesce(d.datname, 'all databases'), c
FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole
     LEFT JOIN pg_database d ON d.oid = s.setdatabase, unnest(s.setconfig) AS c
WHERE r.rolname LIKE 'sidis\\_%'
ORDER BY 1, 2, 3, 4
"""


def acl_rows(conn: psycopg.Connection) -> list[tuple[str, ...]]:
    return conn.execute(ACL_SQL).fetchall()  # type: ignore[arg-type]


def acls(name: str) -> list[tuple[str, ...]]:
    with psycopg.connect(f"dbname={name}") as conn:
        return acl_rows(conn)


def acl_changes(before: list[tuple[str, ...]], after: list[tuple[str, ...]]) -> str:
    """The rows a run removed and added, for the failure message."""
    return f"removed {sorted(set(before) - set(after))}, added {sorted(set(after) - set(before))}"
