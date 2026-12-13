-- Checks that the three roles are what 0002_roles.sql creates. Run by the
-- migration runner after the migrations and at every later init; changes
-- nothing.
--
-- Roles belong to the server and outlive an index database, so one may exist
-- that was created or altered by hand. A reader that can log in, that is a
-- superuser, or that is a member of another role (strata_reader_t2,
-- strata_writer, pg_read_all_data, ...) would read Tier 2 whatever the grants
-- in this database say. Such a role is refused, never silently reused.

DO $check$
DECLARE
    expected constant text[] := ARRAY['strata_writer', 'strata_reader', 'strata_reader_t2'];
    found    record;
BEGIN
    FOR found IN
        SELECT name FROM unnest(expected) AS name
        WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = name)
    LOOP
        RAISE EXCEPTION 'role % does not exist', found.name;
    END LOOP;

    FOR found IN
        SELECT rolname FROM pg_roles
        WHERE rolname = ANY (expected)
          AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb
               OR rolbypassrls OR rolreplication)
    LOOP
        RAISE EXCEPTION
            'role % must be a group without login and without special attributes',
            found.rolname;
    END LOOP;

    FOR found IN
        SELECT member.rolname AS member, parent.rolname AS parent
        FROM pg_auth_members m
        JOIN pg_roles member ON member.oid = m.member
        JOIN pg_roles parent ON parent.oid = m.roleid
        WHERE member.rolname = ANY (expected)
          AND NOT (member.rolname = 'strata_reader_t2' AND parent.rolname = 'strata_reader')
    LOOP
        RAISE EXCEPTION 'role % must not be a member of %', found.member, found.parent;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1 FROM pg_auth_members m
        JOIN pg_roles member ON member.oid = m.member
        JOIN pg_roles parent ON parent.oid = m.roleid
        WHERE member.rolname = 'strata_reader_t2' AND parent.rolname = 'strata_reader'
    ) THEN
        RAISE EXCEPTION 'role strata_reader_t2 must be a member of strata_reader';
    END IF;
END
$check$;
