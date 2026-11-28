"""One-time, console-only administrator bootstrap.

Run inside the identity service container after the target user has signed up
and verified their contact. This script deliberately exposes no public endpoint.
"""
import sys
from app import db

def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python bootstrap_admin.py <verified-email-or-phone>")
        return 2
    contact = sys.argv[1].strip().lower()
    with db() as conn:
        user = conn.execute(
            "SELECT id, is_verified FROM users WHERE contact = ?", (contact,)
        ).fetchone()
        if not user:
            print("User not found. Ask the user to sign up first.")
            return 1
        if not user["is_verified"]:
            print("User contact must be verified before admin promotion.")
            return 1
        role = conn.execute("SELECT id FROM roles WHERE name='admin'").fetchone()
        conn.execute(
            "INSERT OR IGNORE INTO user_roles(user_id, role_id) VALUES (?, ?)",
            (user["id"], role["id"]),
        )
    print(f"Administrator role granted to {contact}.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
