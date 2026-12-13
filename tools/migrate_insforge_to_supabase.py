"""One-off migration: InsForge backup (.sql or .sql.gz)  ->  your new Supabase project.

What it moves
  * accounts   (auth.users)  : e-mail, name, avatar, bcrypt password hash, same user id, e-mail already verified.
                               Google-only accounts get no password; they sign in with Google again (Supabase links them by e-mail).
  * scans      (public.scans): every row, with its original date and photo data, attached to the same user.
The fruit guide tables (fruits, conditions, tips) are NOT copied: supabase_setup.sql already creates them.

Usage (run it on your own computer, never on the server):
    1. Supabase dashboard > SQL Editor: run supabase_setup.sql first.
    2. Supabase dashboard > Project Settings > API Keys: copy the SECRET key (sb_secret_...).
    3. Set two environment variables only for this run:
         Windows PowerShell:  $env:SUPABASE_URL="https://xxxx.supabase.co"; $env:SUPABASE_SECRET_KEY="sb_secret_..."
         macOS / Linux:       export SUPABASE_URL=... SUPABASE_SECRET_KEY=...
    4. Look first, change nothing:   python tools/migrate_insforge_to_supabase.py backup.sql.gz --dry-run
    5. Then for real:                python tools/migrate_insforge_to_supabase.py backup.sql.gz

The secret key bypasses all security rules. Keep it out of .env, out of Git and out of the web server. Never share it.
It is safe to run again: accounts that already exist are skipped, and scans are not imported twice.
"""
import argparse
import gzip
import json
import os
import re
import sys

import requests

TIMEOUT = 30
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "\\": "\\"}


# --------------------------------------------------------------------------- #
# Reading the pg_dump file
# --------------------------------------------------------------------------- #
def _unescape(field):
    """PostgreSQL COPY text format: \\N is NULL, backslash sequences are escapes."""
    if field == "\\N":
        return None
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m.group(1), m.group(1)), field)


def read_table(path, table):
    """Return the rows of one table from a plain-SQL pg_dump as a list of dicts."""
    opener = gzip.open if path.endswith(".gz") else open
    cols, rows = None, []
    with opener(path, "rt", encoding="utf-8", errors="replace", newline="") as f:
        for line in f:
            line = line.rstrip("\n").rstrip("\r")
            if cols is None:
                m = re.match(rf"^COPY {re.escape(table)} \((.*)\) FROM stdin;$", line)
                if m:
                    cols = [c.strip().strip('"') for c in m.group(1).split(",")]
            elif line == "\\.":
                break
            else:
                values = [_unescape(v) for v in line.split("\t")]
                rows.append(dict(zip(cols, values)))
    if cols is None:
        raise SystemExit(f"Table {table} was not found in {path}. Is this the InsForge backup?")
    return rows


def load_users(path):
    providers = {}
    try:
        for p in read_table(path, "auth.user_providers"):
            providers.setdefault(p["user_id"], set()).add(p["provider"])
    except SystemExit:
        pass
    users = []
    for r in read_table(path, "auth.users"):
        if (r.get("is_anonymous") or "f") == "t" or not r.get("email"):
            continue
        try:
            profile = json.loads(r.get("profile") or "{}")
        except ValueError:
            profile = {}
        users.append({
            "id": r["id"], "email": r["email"].strip().lower(),
            "password_hash": r.get("password") or None,
            "name": (profile.get("name") or r["email"].split("@")[0])[:60],
            "avatar_url": profile.get("avatar_url") or None,
            "verified": (r.get("email_verified") or "f") == "t",
            "google": "google" in providers.get(r["id"], set()),
        })
    return users


def load_scans(path):
    scans = []
    for r in read_table(path, "public.scans"):
        scans.append({
            "user_id": r["user_id"], "fruit": r["fruit"], "label": r.get("label"), "condition": r.get("condition"),
            "confidence": float(r["confidence"]) if r.get("confidence") is not None else None,
            "freshness": int(r["freshness"]) if r.get("freshness") is not None else None,
            "stage": int(r["stage"]) if r.get("stage") is not None else None,
            "probabilities": json.loads(r["probabilities"]) if r.get("probabilities") else None,
            "image_file": r.get("image_file"), "created_at": r.get("created_at"),
            "legacy_id": int(r["legacy_id"]) if r.get("legacy_id") is not None else None,
        })
    return scans


def mask(email):
    name, _, domain = email.partition("@")
    return f"{name[:1]}***@{domain}"


# --------------------------------------------------------------------------- #
# Talking to Supabase with the SECRET key
# --------------------------------------------------------------------------- #
class Supabase:
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.headers = {"apikey": key, "Content-Type": "application/json"}
        if key.startswith("eyJ"):  # legacy service_role keys are JWTs; the new sb_secret_ keys go in "apikey" only
            self.headers["Authorization"] = f"Bearer {key}"

    def request(self, method, path, **kw):
        headers = {**self.headers, **kw.pop("headers", {})}
        return requests.request(method, self.url + path, headers=headers, timeout=TIMEOUT, **kw)

    def create_user(self, u):
        body = {"id": u["id"], "email": u["email"], "email_confirm": u["verified"],
                "user_metadata": {"name": u["name"], **({"avatar_url": u["avatar_url"]} if u["avatar_url"] else {})}}
        if u["password_hash"]:
            body["password_hash"] = u["password_hash"]
        return self.request("POST", "/auth/v1/admin/users", json=body)

    def find_user_id(self, email):
        """Id of an existing account with this e-mail (scans through the admin user list)."""
        page = 1
        while True:
            r = self.request("GET", "/auth/v1/admin/users", params={"page": page, "per_page": 200})
            if r.status_code != 200:
                return None
            users = r.json().get("users", [])
            for x in users:
                if (x.get("email") or "").lower() == email:
                    return x["id"]
            if len(users) < 200:
                return None
            page += 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("backup", help="the InsForge backup file (.sql or .sql.gz)")
    ap.add_argument("--dry-run", action="store_true", help="only read the backup and print what would happen")
    ap.add_argument("--force-scans", action="store_true", help="import scans even if the scans table is not empty")
    args = ap.parse_args()

    users, scans = load_users(args.backup), load_scans(args.backup)
    with_pw = [u for u in users if u["password_hash"]]
    google_only = [u for u in users if not u["password_hash"]]
    ids = {u["id"] for u in users}
    orphans = [s for s in scans if s["user_id"] not in ids]
    file_photos = [s for s in scans if s["image_file"] and not s["image_file"].startswith("data:")]
    print(f"Backup: {len(users)} accounts ({len(with_pw)} with a password, {len(google_only)} Google-only), "
          f"{len(scans)} scans.")
    for u in users:
        print(f"  - {mask(u['email']):<28} {'password' if u['password_hash'] else 'google  '}"
              f"{' + google' if u['password_hash'] and u['google'] else ''}{'' if u['verified'] else '  (e-mail NOT verified)'}")
    if orphans:
        print(f"Warning: {len(orphans)} scans belong to accounts that are not in the backup and will be skipped.")
    if file_photos:
        print(f"Note: {len(file_photos)} old scans keep only a photo file name (the file lived on the old server); "
              "they will show without a picture.")
    if args.dry_run:
        print("\nDry run: nothing was sent. Run again without --dry-run to migrate.")
        return

    url, key = os.environ.get("SUPABASE_URL", ""), os.environ.get("SUPABASE_SECRET_KEY", "")
    if not url.startswith("http") or not key:
        raise SystemExit("Set SUPABASE_URL and SUPABASE_SECRET_KEY first (see the top of this file).")
    if key.startswith("sb_publishable_"):
        raise SystemExit("That is the publishable key. This script needs the SECRET key (sb_secret_...).")
    sb = Supabase(url, key)

    # ---- accounts ----
    idmap, created, skipped, failed = {}, 0, 0, 0
    for u in users:
        r = sb.create_user(u)
        if r.status_code in (200, 201):
            idmap[u["id"]] = r.json().get("id", u["id"])
            created += 1
        elif r.status_code in (409, 422) and ("exist" in r.text.lower() or "registered" in r.text.lower()):
            existing = sb.find_user_id(u["email"])
            if existing:
                idmap[u["id"]] = existing
                skipped += 1
            else:
                print(f"  ! {mask(u['email'])}: already exists but its id could not be read"); failed += 1
        else:
            print(f"  ! {mask(u['email'])}: HTTP {r.status_code} {r.text[:200]}"); failed += 1
    print(f"Accounts: {created} created, {skipped} already existed, {failed} failed.")
    changed = sum(1 for old, new in idmap.items() if old != new)
    if changed:
        print(f"  ({changed} accounts got a new id; their scans are re-attached automatically.)")

    # ---- scans ----
    r = sb.request("GET", "/rest/v1/scans", params={"select": "id", "limit": 1})
    if r.status_code != 200:
        raise SystemExit(f"Cannot read the scans table (HTTP {r.status_code}): {r.text[:200]}\n"
                         "Did you run supabase_setup.sql in the SQL Editor?")
    if r.json() and not args.force_scans:
        print("Scans: the table already has rows, so nothing was imported (use --force-scans to add anyway).")
        return
    rows = []
    for s in scans:
        if s["user_id"] in idmap:
            rows.append({**s, "user_id": idmap[s["user_id"]]})
    sent = 0
    for i in range(0, len(rows), 50):
        batch = rows[i:i + 50]
        r = sb.request("POST", "/rest/v1/scans", json=batch, headers={"Prefer": "return=minimal"})
        if r.status_code not in (200, 201, 204):
            raise SystemExit(f"Scans batch {i // 50 + 1} failed (HTTP {r.status_code}): {r.text[:300]}")
        sent += len(batch)
    print(f"Scans: {sent} imported.")
    print("\nDone. Next: test a password login and a Google login, then delete the secret key from your terminal history.")


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as e:
        sys.exit(f"Network problem: {e}")
