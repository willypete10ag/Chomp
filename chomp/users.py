"""The people who keep a log in Chomp (#46).

User 1 is the owner: everything logged before users existed is theirs, and they sign in with
their name and AUTH_PASSWORD from the environment. Everyone else is added by the owner, on the
dashboard's People page or with `chomp user add`, with a name and a starter password, stored as
a salted scrypt hash. They can change it on their You page. Sign-in (dashboard and the
connector's consent page) takes a name and a password (#145).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3

from chomp import store
from chomp.db import transaction

OWNER_ID = 1
MIN_PASSWORD_LEN = 8  # people's own; AUTH_PASSWORD needs more (auth.MIN_OWNER_PASSWORD_LEN)
NAME_MAX = 40
# scrypt cost: ~16 MiB and a few tens of ms per check, fine for a handful of users
_N, _R, _P = 2**14, 8, 1


class UserError(ValueError):
    pass


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, key = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(key) // 2,
        )
    except ValueError:
        return False
    return hmac.compare_digest(got.hex(), key)


_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def authenticate(
    conn: sqlite3.Connection, name: str, password: str, owner_password: str
) -> int | None:
    """The id of the user with this name (any case) and password, or None."""
    row = conn.execute(
        "SELECT id, password_hash FROM users WHERE name = ?", (" ".join(name.split()),)
    ).fetchone()
    if row is None:
        verify_password(password, _DUMMY_HASH)  # take as long as a real check
        return None
    if row["id"] == OWNER_ID:
        ok = bool(owner_password) and hmac.compare_digest(
            password.encode(), owner_password.encode()
        )
        return OWNER_ID if ok else None
    if row["password_hash"] and verify_password(password, row["password_hash"]):
        return row["id"]
    return None


def name_of(conn: sqlite3.Connection, user_id: int) -> str | None:
    row = conn.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["name"] if row else None


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every user with how many meals they have logged and whether they have a password."""
    return conn.execute(
        "SELECT u.id, u.name, u.created_at, u.password_hash IS NOT NULL AS has_password,"
        " (SELECT count(*) FROM meals m WHERE m.user_id = u.id) AS meals"
        " FROM users u ORDER BY u.id"
    ).fetchall()


def get(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return next((r for r in list_users(conn) if r["id"] == user_id), None)


def get_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    row = conn.execute("SELECT id, name FROM users WHERE name = ?", (name.strip(),)).fetchone()
    if row is None:
        known = ", ".join(r["name"] for r in list_users(conn))
        raise UserError(f"no user named {name!r} (users: {known})")
    return row


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > NAME_MAX:
        raise UserError(f"a name is 1 to {NAME_MAX} characters")
    return name


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise UserError(f"a password needs at least {MIN_PASSWORD_LEN} characters")


def add_user(conn: sqlite3.Connection, name: str, password: str) -> int:
    name = _clean_name(name)
    _check_password(password)
    with transaction(conn):
        if conn.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone():
            raise UserError(f"there is already someone named {name!r}")
        return conn.execute(
            "INSERT INTO users (name, password_hash) VALUES (?, ?)",
            (name, hash_password(password)),
        ).lastrowid


def set_password(
    conn: sqlite3.Connection, user_id: int, password: str, *, sign_out: bool = True
) -> None:
    """Change a user's password. With sign_out (the owner resetting it, or the command line)
    it also signs them out everywhere, dashboard and connectors; changing your own keeps you
    signed in."""
    if user_id == OWNER_ID:
        raise UserError("the owner's password is AUTH_PASSWORD in .env; change it there")
    _check_password(password)
    with transaction(conn):
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id)
        )
        if sign_out:
            conn.execute("DELETE FROM web_sessions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM oauth_tokens WHERE user_id = ?", (user_id,))


def rename(conn: sqlite3.Connection, user_id: int, name: str) -> None:
    name = _clean_name(name)
    with transaction(conn):
        clash = conn.execute(
            "SELECT 1 FROM users WHERE name = ? AND id != ?", (name, user_id)
        ).fetchone()
        if clash:
            raise UserError(f"there is already someone named {name!r}")
        conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))


def remove_user(conn: sqlite3.Connection, user_id: int) -> None:
    """Delete someone and their whole log (#109). Foods stay, being shared; their recipes'
    food rows are deleted like any food (gone from everyone's saved meals and portions)."""
    if user_id == OWNER_ID:
        raise UserError("the owner can't be removed")
    with transaction(conn):
        recipe_foods = [
            r["food_id"]
            for r in conn.execute(
                "SELECT food_id FROM recipes WHERE user_id = ? AND food_id IS NOT NULL",
                (user_id,),
            )
        ]
        conn.execute("DELETE FROM recipes WHERE user_id = ?", (user_id,))
        for food_id in recipe_foods:
            # As deleting the recipe would: out of everyone's saved meals and portions
            store.delete_food(conn, food_id)
        # These predate ON DELETE CASCADE on user_id (0006); the rest cascade from users
        for table in ("meals", "meal_templates", "targets"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else ""


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    with transaction(conn):
        if value:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        else:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
