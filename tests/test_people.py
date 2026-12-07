"""Adding a second person without the command line (#109, #145): People with a name and a
starter password, changing your own password, Connect iPhone, and each person's own Hevy key."""

from __future__ import annotations

import dataclasses
import re
import threading
from contextlib import closing

import pytest
import test_web
from test_auth import PASSWORD
from test_hevy_sync import FakeHevy, api_workout
from test_tools import add_food
from test_web import ORIGIN, client_for, sign_in
from test_web_edits import follow

from chomp import db, health, hevy_sync, store, users, web

HER_PASSWORD = "her very own password"
public_settings = test_web.public_settings
LINK = "https://www.icloud.com/shortcuts/0123456789abcdef0123456789abcdef"


@pytest.fixture
def owner(public_settings):
    with client_for(public_settings) as http:
        sign_in(http)
        yield http


def add_sam(owner, password: str = HER_PASSWORD) -> int:
    r = owner.post("/app/you/people", data={"name": " Sam ", "password": password}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    assert "Tell them their name and password" in r.text
    return int(re.search(r'action="/app/you/people/(\d+)/password"', r.text).group(1))


def her_sign_in(http, password: str = HER_PASSWORD, name: str = "sam"):
    return http.post(
        "/app/login", data={"name": name, "password": password, "next": "/app"}, headers=ORIGIN
    )


def test_owner_adds_someone_with_a_name_and_starter_password(public_settings, owner, conn):
    assert 'href="/app/you/people"' in owner.get("/app/you").text
    page = owner.get("/app/you/people").text
    assert 'name="password"' in page and "Starter password" in page
    r = owner.post("/app/you/people", data={"name": "Sam", "password": "short"}, headers=ORIGIN)
    assert r.status_code == 400 and "at least 8" in r.text
    sam = add_sam(owner)
    page = owner.get("/app/you/people").text
    assert "Sam" in page and "0 meals logged" in page
    assert users.authenticate(conn, "Sam", HER_PASSWORD, PASSWORD) == sam
    with client_for(public_settings) as her:
        r = her_sign_in(her)
        assert r.status_code == 303 and r.headers["location"] == "/app"
        page = her.get("/app/you").text
        assert "Sam" in page and 'href="/app/you/people"' not in page  # not the owner
        assert 'href="/app/you/password"' in page
        assert her.get("/app/you/people").status_code == 404
        r = her.post("/app/you/people", data={"name": "Eve", "password": "x" * 9}, headers=ORIGIN)
        assert r.status_code == 404


def test_owner_sets_a_new_password_which_signs_them_out(public_settings, owner, conn):
    sam = users.add_user(conn, "Sam", HER_PASSWORD)
    with client_for(public_settings) as her:
        assert her_sign_in(her).status_code == 303
        assert her.get("/app/you").status_code == 200
        page = owner.get(f"/app/you/people/{sam}").text
        assert "Set a new password" in page
        r = owner.post(
            f"/app/you/people/{sam}/password", data={"password": "a brand new one"}, headers=ORIGIN
        )
        assert r.status_code == 200 and "Password set." in r.text
        assert her.get("/app/you").status_code == 303  # signed out
        assert her_sign_in(her).status_code == 401
        assert her_sign_in(her, "a brand new one").status_code == 303
    r = owner.post(f"/app/you/people/{sam}/password", data={"password": "short"}, headers=ORIGIN)
    assert r.status_code == 400 and "at least 8" in r.text


def test_people_change_their_own_password(public_settings, owner, conn):
    users.add_user(conn, "Sam", HER_PASSWORD)
    with client_for(public_settings) as her, client_for(public_settings) as laptop:
        assert her_sign_in(her).status_code == 303
        assert her_sign_in(laptop).status_code == 303
        page = her.get("/app/you/password").text
        assert 'name="current"' in page and 'name="again"' in page

        def change(current, new, again=None, headers=ORIGIN):
            data = {"current": current, "password": new, "again": again or new}
            return her.post("/app/you/password", data=data, headers=headers)

        assert her.post("/app/you/password", data={}).status_code == 403  # not from the page
        r = change("not my password", "the new one!")
        assert r.status_code == 400 and "current password isn" in r.text
        r = change(HER_PASSWORD, "the new one!", "a typo one!")
        assert r.status_code == 400 and "match" in r.text
        r = change(HER_PASSWORD, "short")
        assert r.status_code == 400 and "at least 8" in r.text
        r = change(HER_PASSWORD, "the new one!")
        assert r.status_code == 200 and "Password changed." in r.text
        assert her.get("/app/you").status_code == 200  # still signed in here
        assert laptop.get("/app/you").status_code == 303  # other browsers signed out
        assert her_sign_in(laptop, "the new one!").status_code == 303
    page = owner.get("/app/you/password").text
    assert "AUTH_PASSWORD" in page and 'name="current"' not in page


def test_integrations_show_what_claude_needs(public_settings, conn):
    users.add_user(conn, "Sam", HER_PASSWORD)
    with client_for(public_settings) as her:
        her_sign_in(her)
        page = her.get("/app/you/integrations/claude").text
        assert f'value="{public_settings.public_url}/mcp"' in page
        assert f'value="{public_settings.oauth_client_id}"' in page
        assert f'value="{public_settings.oauth_client_secret}"' in page
        assert "<b>Sam</b>" in page


def test_rename_and_remove(public_settings, owner, conn):
    sam = users.add_user(conn, "Sam", HER_PASSWORD)
    with closing(db.connect(public_settings.db_path, sam)) as hers:
        store.add_weights(hers, [("2026-10-13T11:00:00Z", 60.0)], "app")
        store.set_targets(hers, {"kcal": 1800})
        health.new_token(hers, sam)
        hevy_sync.save_key(hers, sam, "her-hevy-key")
        beans = add_food(hers, "Beans", 100, 7, 20, 1)
        recipe, _ = store.save_recipe(hers, "Chili", 2, [(beans, 200)])
    # The owner kept Sam's recipe in a saved meal: removing Sam takes it out, as deleting
    # the recipe would, and drops the meal left empty
    store.save_template(conn, "chili night", [(recipe.food_id, 100)])
    other = users.add_user(conn, "Max", "max's own password")
    r = owner.post(f"/app/you/people/{sam}/rename", data={"name": "Max"}, headers=ORIGIN)
    assert r.status_code == 400 and "already someone named" in r.text
    r = owner.post(f"/app/you/people/{sam}/rename", data={"name": "Samantha"}, headers=ORIGIN)
    assert r.status_code == 303 and users.name_of(conn, sam) == "Samantha"
    r = owner.post(f"/app/you/people/{sam}/remove", data={"confirm": "Sam"}, headers=ORIGIN)
    assert r.status_code == 400 and users.name_of(conn, sam) == "Samantha"
    assert (
        owner.post(f"/app/you/people/{sam}/remove", data={"confirm": "samantha"}).status_code == 403
    )
    r = owner.post(f"/app/you/people/{sam}/remove", data={"confirm": "samantha"}, headers=ORIGIN)
    assert r.status_code == 303 and users.name_of(conn, sam) is None
    for table in ("weights", "targets", "ingest_tokens", "hevy_keys"):
        assert (
            conn.execute(f"SELECT count(*) FROM {table} WHERE user_id = ?", (sam,)).fetchone()[0]
            == 0
        )
    assert users.name_of(conn, other) == "Max"
    gone = conn.execute("SELECT deleted FROM foods WHERE id = ?", (recipe.food_id,)).fetchone()
    assert gone["deleted"] == 1
    assert store.list_templates(conn) == []
    assert owner.get("/app/you/people/1").status_code == 404  # the owner isn't removable here
    assert (
        owner.post(
            "/app/you/people/1/remove", data={"confirm": "owner"}, headers=ORIGIN
        ).status_code
        == 404
    )
    with pytest.raises(users.UserError):
        users.remove_user(conn, users.OWNER_ID)


def test_connect_iphone_makes_a_token_shown_once(public_settings, owner, conn):
    page = owner.get("/app/you/integrations/health").text
    assert 'action="/app/you/integrations/ingest-token"' in page and "Connect iPhone" in page
    assert "Share your Shortcut" in page  # the owner's
    page = owner.post("/app/you/integrations/ingest-token", headers=ORIGIN).text
    token = re.search(r'id="ingest-token" value="([^"]+)"', page).group(1)
    assert "docs/apple-health.md" in page  # no shared Shortcut yet
    r = owner.post(
        health.PATH,
        json={"weight": {"date": "2026-10-13T07:00", "value": 80, "unit": "kg"}},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    page = owner.get("/app/you/integrations/health").text
    assert token not in page and "Replace token" in page
    assert owner.post("/app/you/integrations/ingest-token").status_code == 403

    r = owner.post(
        "/app/you/integrations/shortcut-link", data={"url": "https://evil.example"}, headers=ORIGIN
    )
    assert "problem=shortcut_link" in r.headers["location"]
    r = owner.post("/app/you/integrations/shortcut-link", data={"url": LINK}, headers=ORIGIN)
    assert r.status_code == 303 and users.get_setting(conn, web.SHORTCUT_LINK) == LINK
    sam = users.add_user(conn, "Sam", HER_PASSWORD)
    with client_for(public_settings) as her:
        her_sign_in(her)
        page = her.get("/app/you/integrations/health").text
        assert "Share your Shortcut" not in page
        page = her.post("/app/you/integrations/ingest-token", headers=ORIGIN).text
        assert f'href="{LINK}"' in page and "Add Shortcut" in page
        hers = re.search(r'id="ingest-token" value="([^"]+)"', page).group(1)
        r = her.post("/app/you/integrations/shortcut-link", data={"url": ""}, headers=ORIGIN)
        assert r.status_code == 403 and users.get_setting(conn, web.SHORTCUT_LINK) == LINK
    with closing(db.connect(public_settings.db_path)) as c:
        assert health.user_of_token(c, hers) == sam and health.user_of_token(c, token) == 1


def test_each_person_syncs_with_their_own_hevy_key(public_settings, conn, monkeypatch):
    fake = FakeHevy()
    fake.workouts = [api_workout()]
    keys = []

    def client(key):
        keys.append(key)
        return fake.client()

    monkeypatch.setattr(hevy_sync, "HevyClient", client)
    s = dataclasses.replace(public_settings, hevy_api_key="server-key")
    sam = users.add_user(conn, "Sam", HER_PASSWORD)
    assert hevy_sync.keyed_users(conn, s) == [1]
    assert hevy_sync.key_for(conn, s, sam) == ""
    with client_for(s) as her:
        her_sign_in(her)
        page = her.get("/app/you/integrations/hevy").text
        assert "Sync now" not in page and 'name="key"' in page
        r = her.post("/app/you/integrations/hevy-key", data={"key": "no spaces!"}, headers=ORIGIN)
        assert "problem=hevy_key_bad" in r.headers["location"]
        page = follow(
            her,
            her.post("/app/you/integrations/hevy-key", data={"key": "sam-key-123"}, headers=ORIGIN),
        )
        assert "Synced with Hevy: 1 new workout" in page and "your Hevy API key" in page
        assert keys == ["sam-key-123"]
        fake.status = 401
        r = her.post("/app/you/integrations/hevy-key", data={"key": "wrong-key-1"}, headers=ORIGIN)
        assert "problem=hevy_key" in r.headers["location"]
        assert hevy_sync.saved_key(conn, sam) == ""  # a refused key isn't kept
        fake.status = 200
        her.post("/app/you/integrations/hevy-key", data={"key": "sam-key-123"}, headers=ORIGIN)
        assert hevy_sync.keyed_users(conn, s) == [1, sam]
        keys.clear()
        results = hevy_sync.run_all(s)
        assert keys == ["server-key", "sam-key-123"] and set(results) == {1, sam}
        with closing(db.connect(s.db_path, sam)) as hers:
            assert store.workouts_summary(hers)["count"] == 1
        r = her.post("/app/you/integrations/hevy-key", data={"remove": "1"}, headers=ORIGIN)
        assert r.status_code == 303 and hevy_sync.key_for(conn, s, sam) == ""
    # The owner's own key wins over HEVY_API_KEY
    hevy_sync.save_key(conn, 1, "owner-own-key")
    assert hevy_sync.key_for(conn, s, 1) == "owner-own-key"
    stop = threading.Event()
    assert hevy_sync.start_background(s, stop) is not None  # runs even with no key yet
    stop.set()
