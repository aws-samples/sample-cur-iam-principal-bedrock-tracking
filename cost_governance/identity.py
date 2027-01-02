"""Identity mapping: IAM principal / Claude Code user ID -> developer, team, project.

Identity map CSV columns: principal_id, team, project, and optional developer.

Keys are matched case-insensitively, most specific first:

1. ``exact``    the full principal string (ARN, email, user ID)
2. ``session``  the role session name of an assumed-role ARN
                (``arn:aws:sts::<acct>:assumed-role/<Role>/<session>``), which
                is typically the developer's SSO user name or email
3. ``user``     an IAM user: ``arn:aws:iam::<acct>:user/<name>`` (any path),
                or ``user/<name>`` in any account
4. ``role``     an IAM role, for role and assumed-role principals:
                ``arn:aws:iam::<acct>:role/<RoleName>`` (any path, as copied
                from the IAM console), or ``role/<RoleName>`` in any account.
                Team-level mapping; the developer is the session name.

Bare names only match exact principal strings and role session names, so a
key meant for an IAM user can never capture a role session with the same
name. Anything unmatched lands in team "(unattributed)" — it is never
silently spread across teams.
"""
from contextlib import closing

from .adapters import InputError, read_csv_rows

UNATTRIBUTED = "(unattributed)"
NO_PRINCIPAL = "(no principal)"


def parse_principal(principal_id):
    """Split an IAM principal string into parts.

    Returns dict with kind ("assumed-role" | "role" | "user" | "other"),
    partition, account, role, session, user. Non-ARN strings return "other".
    """
    out = {"kind": "other", "partition": "", "account": "", "role": "", "session": "",
           "user": ""}
    if not principal_id.startswith("arn:"):
        return out
    parts = principal_id.split(":", 5)
    if len(parts) != 6:
        return out
    partition, service, account, resource = parts[1], parts[2], parts[4], parts[5]
    out["partition"], out["account"] = partition, account
    segments = resource.split("/")
    head = segments[0]
    if service == "sts" and head == "assumed-role" and len(segments) >= 3:
        out.update(kind="assumed-role", role=segments[1], session="/".join(segments[2:]))
    elif service == "iam" and head == "role" and len(segments) >= 2:
        out.update(kind="role", role=segments[-1])
    elif service == "iam" and head == "user" and len(segments) >= 2:
        out.update(kind="user", user=segments[-1])
    return out


def normalize_key(key):
    """Lowercase; IAM user/role ARNs lose their path so console copies match."""
    key = key.strip()
    p = parse_principal(key)
    if p["kind"] == "role":
        key = "arn:%s:iam::%s:role/%s" % (p["partition"], p["account"], p["role"])
    elif p["kind"] == "user":
        key = "arn:%s:iam::%s:user/%s" % (p["partition"], p["account"], p["user"])
    return key.lower()


def candidate_keys(principal_id):
    """Ordered (normalized key, method) pairs to try against the identity map."""
    p = parse_principal(principal_id)
    keys = [(principal_id, "exact")]
    if p["kind"] == "assumed-role":
        role_arn = "arn:%s:iam::%s:role/%s" % (p["partition"], p["account"], p["role"])
        keys += [(p["session"], "session"), (role_arn, "role"), ("role/" + p["role"], "role")]
    elif p["kind"] == "role":
        keys += [("role/" + p["role"], "role")]
    elif p["kind"] == "user":
        keys += [("user/" + p["user"], "user")]
    out = []
    for key, method in keys:
        if key:
            norm = normalize_key(key)
            # An exact role or user ARN is reported under its principal kind.
            kind = p["kind"] if method == "exact" and p["kind"] in ("role", "user") else method
            out.append((norm, kind))
    return out


def derived_developer(principal_id):
    """Best human-readable developer label from the principal alone."""
    if not principal_id:
        return NO_PRINCIPAL
    p = parse_principal(principal_id)
    if p["kind"] == "assumed-role":
        return p["session"]
    if p["kind"] == "user":
        return p["user"]
    if p["kind"] == "role":
        return "role/" + p["role"]
    return principal_id


def load_identity_map(path):
    """Read the identity map CSV into {normalized key: entry}."""
    mapping = {}
    if not path:
        return mapping
    with closing(read_csv_rows(path)) as rows:
        _, _, fieldnames = next(rows)
        missing = [c for c in ("principal_id", "team", "project") if c not in (fieldnames or [])]
        if missing:
            raise InputError("%s: missing required column(s): %s" % (path, ", ".join(missing)))
        for line, row, _ in rows:
            key = (row.get("principal_id") or "").strip()
            if not key:
                continue
            if not (row.get("team") or "").strip():
                raise InputError("%s:%d: team is required for principal_id %r" % (path, line, key))
            norm = normalize_key(key)
            if norm in mapping:
                raise InputError("%s:%d: duplicate principal_id %r" % (path, line, key))
            mapping[norm] = {
                "team": (row.get("team") or "").strip(),
                "project": (row.get("project") or "").strip(),
                "developer": (row.get("developer") or "").strip(),
            }
        return mapping


def resolve(principal_id, identity_map):
    """Return dict(team, project, developer, mapped_by) for one principal."""
    if principal_id:
        for key, method in candidate_keys(principal_id):
            entry = identity_map.get(key)
            if entry and entry["team"]:
                developer = entry["developer"]
                if not developer:
                    # Role-level mapping identifies the team, not the person.
                    developer = derived_developer(principal_id)
                return {"team": entry["team"], "project": entry["project"] or UNATTRIBUTED,
                        "developer": developer, "mapped_by": method}
    return {"team": UNATTRIBUTED, "project": UNATTRIBUTED,
            "developer": derived_developer(principal_id), "mapped_by": "unmapped"}


def apply_identity(records, identity_map):
    """Annotate records in place with team/project/developer/mapped_by."""
    cache = {}
    for rec in records:
        pid = rec["principal_id"]
        if pid not in cache:
            cache[pid] = resolve(pid, identity_map)
        rec.update(cache[pid])
    return records
