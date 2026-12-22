"""The app shell (#105): tabs, the Log sheet, Progress and its ranges, You, Integrations,
and the old addresses that moved."""

from __future__ import annotations

import test_web
from test_web import sign_in

public_settings = test_web.public_settings
http = test_web.http
local = test_web.local


def test_tabs_and_the_log_button(http):
    sign_in(http)
    page = http.get("/app").text
    for href, label in (
        ("/app", "Today"),
        ("/app/progress", "Progress"),
        ("/app/foods", "Foods"),
        ("/app/you", "You"),
    ):
        assert f'href="{href}"' in page and f"<span>{label}</span>" in page
    assert 'class="log" href="/app/actions" data-sheet' in page
    past = http.get("/app", params={"date": "2026-10-01"}).text
    assert 'class="log" href="/app/actions?date=2026-10-01" data-sheet' in past  # logs there
    assert '<script src="/app/static/theme.js' in page  # sets the theme before paint
    assert http.get("/app/static/theme.js").status_code == 200
    assert '<svg class="icon" viewBox="0 0 24 24"' in page


def test_icons_render_on_every_new_page(http):
    sign_in(http)
    for path in (
        "/app/you",
        "/app/you/integrations/health",
        "/app/actions",
        "/app/progress/training",
    ):
        page = http.get(path).text
        assert "<svg" in page and "coroutine" not in page, path


def test_log_sheet_and_its_page(http):
    sign_in(http)
    part = http.get("/app/actions", params={"part": "1"}).text
    assert not part.startswith("<!doctype") and "Log food" in part
    for target in ("/app/foods/new?how=scan", "/app/add?view=meals", "/app/weight/new?back=%2Fapp"):
        assert f'href="{target}"' in part
    whole = http.get("/app/actions").text
    assert whole.startswith("<!doctype") and "Log food" in whole
    day = http.get("/app/actions", params={"part": "1", "date": "2026-10-01"}).text
    assert 'href="/app/add?date=2026-10-01"' in day
    assert 'href="/app/weight/new?back=%2Fapp%3Fdate%3D2026-10-01"' in day


def test_progress_opens_its_overview_and_old_addresses_move(http):
    sign_in(http)
    page = http.get("/app/progress").text
    assert 'href="/app/progress" aria-current=page>Overview<' in page
    assert "Nothing to show yet." in page and 'aria-label="Time range"' in page
    for old, new in (
        ("/app/history?days=30", "/app/progress/nutrition?days=30"),
        ("/app/activity?days=7", "/app/progress/activity?days=7"),
        ("/app/workouts", "/app/progress/training"),
        ("/app/weight?days=60", "/app/progress/weight?days=60"),
    ):
        r = http.get(old)
        assert (r.status_code, r.headers["location"]) == (301, new), old


def test_every_progress_area_has_the_same_ranges(http):
    sign_in(http)
    for area in ("nutrition", "weight", "activity", "training"):
        page = http.get(f"/app/progress/{area}", params={"days": "0"}).text
        assert 'aria-label="Time range"' in page, area
        for n, short in ((1, "Today"), (7, "7D"), (30, "30D"), (182, "6M"), (365, "1Y")):
            assert f'href="/app/progress/{area}?days={n}"' in page and f">{short}<" in page
        assert "?days=90" not in page and "?days=60" not in page
        assert 'aria-label="all time" aria-current=page>All<' in page, area
        assert f'href="/app/progress/{area}" aria-current=page>' in page  # its pill
        # Today and 6M open on every screen
        for n in (1, 182):
            page = http.get(f"/app/progress/{area}", params={"days": n}).text
            assert f'href="/app/progress/{area}?days={n}" aria-label=' in page, (area, n)
            assert "aria-current=page>" + ("Today" if n == 1 else "6M") + "<" in page, (area, n)
    assert "aria-current=page>Today<" in http.get("/app/progress?days=1").text


def test_you_page(http):
    sign_in(http)
    page = http.get("/app/you").text
    assert 'href="/app/targets?back=%2Fapp%2Fyou"' in page
    assert 'href="/app/you/integrations/health"' in page
    assert 'href="/app/you/integrations/hevy"' in page
    assert 'href="/app/you/integrations/claude"' in page  # public: there's a connector URL
    assert 'href="/app/you/integrations/chatgpt"' in page
    assert "data-theme-pick" in page
    assert 'action="/app/logout"' in page and "Sign out" in page


def test_you_page_locally(local):
    page = local.get("/app/you").text
    assert "Sign out" not in page and "/claude" not in page and "/chatgpt" not in page
    assert local.get("/app/you/integrations/claude").status_code == 404


def test_each_integration_has_its_own_page(http):
    sign_in(http)
    r = http.get("/app/you/integrations")  # the old all-in-one page
    assert r.status_code == 303 and r.headers["location"] == "/app/you#integrations"
    ids = ("health", "hevy", "claude", "chatgpt")
    for which in ids:
        page = http.get(f"/app/you/integrations/{which}").text
        assert f'id="{which}"' in page, which
        assert all(f'id="{other}"' not in page for other in ids if other != which), which
        assert 'href="/app/you"' in page  # back to You
    assert "No workouts yet." in http.get("/app/you/integrations/hevy").text
    assert "/mcp" in http.get("/app/you/integrations/claude").text
    page = http.get("/app/you/integrations/chatgpt").text
    assert "User-Defined OAuth Client" in page
    assert "client_secret_post" in page
    assert "https://chatgpt.com/connector/oauth/" in page  # the allowlisted callback


def test_log_button_keeps_the_day_on_breakdown_and_add(http):
    sign_in(http)
    for path in ("/app/breakdown", "/app/add"):
        page = http.get(path, params={"date": "2026-10-01"}).text
        assert 'class="log" href="/app/actions?date=2026-10-01" data-sheet' in page, path


def test_saved_meal_from_a_past_day_logs_to_that_day(http, conn):
    from test_tools import add_food

    from chomp import store

    oats = add_food(conn, "Rolled oats", 380, 13, 68, 7)
    template_id, _ = store.save_template(conn, "oatmeal", [(oats, 80)])
    sign_in(http)
    sheet = http.get("/app/actions", params={"part": "1", "date": "2026-10-01"}).text
    assert 'href="/app/add?date=2026-10-01&amp;view=meals"' in sheet
    logs = http.get("/app/add", params={"date": "2026-10-01", "view": "meals"}).text
    assert "Oatmeal" in logs and "Log this meal" in logs
    meals = http.get("/app/saved-meals", params={"date": "2026-10-01"}).text
    assert f'href="/app/saved-meals/{template_id}?date=2026-10-01"' in meals
    assert '<input type="hidden" name="date" value="2026-10-01">' in meals  # kept by search
    page = http.get(f"/app/saved-meals/{template_id}", params={"date": "2026-10-01"}).text
    assert f'href="/app/saved-meals/{template_id}/log?date=2026-10-01"' in page
    page = http.get(f"/app/saved-meals/{template_id}/log", params={"date": "2026-10-01"}).text
    assert 'name="date" value="2026-10-01"' in page and "Today after this" not in page
    page = http.get(f"/app/saved-meals/{template_id}/log", params={"date": "bad"}).text
    assert "Today after this" in page  # a bad date falls back to today


def test_progress_overview_cards(http, conn):
    from datetime import UTC, datetime, timedelta

    from chomp import logic, store

    def ago(n: int) -> str:
        return logic.format_utc(datetime.now(UTC) - timedelta(days=n))

    store.add_weight(conn, ago(20), logic.to_kg(184, "lb"), "app")
    store.add_weight(conn, ago(2), logic.to_kg(182, "lb"), "app")
    store.add_activity(
        conn,
        [
            (
                "steps",
                "day",
                logic.local_day_bounds(
                    logic.local_date(ago(n), "America/New_York"), "America/New_York"
                )[0],
                8000 + n,
            )
            for n in (1, 2, 3)
        ],
    )
    sign_in(http)
    page = http.get("/app/progress").text.replace("\xa0", " ")
    assert 'class="ov-card tone-protein" href="/app/progress/weight?days=30"' in page
    assert "lb trend" in page and "over 30 days" in page
    assert 'class="heat weight" viewBox' in page and 'aria-label="Weigh-in days"' in page
    # the strip follows the range: 30 days, both weigh-ins in it
    strip = page.split('class="heat weight"')[1].split("</svg>")[0]
    assert strip.count("<rect") == 30 and strip.count('class="lv4"') == 2
    strip = http.get("/app/progress?days=7").text.split('class="heat weight"')[1]
    assert strip.split("</svg>")[0].count("<rect") == 7
    # on Today an area with data but none today still gets its card
    today = http.get("/app/progress?days=1").text
    assert "Activity" in today and "No steps in this period" in today
    assert 'href="/app/progress/activity?days=30"' in page and "steps a day" in page
    assert "Energy balance" not in page  # no food logged to weigh against
    assert "Nothing to show yet." not in page
    assert 'href="/app/progress?days=7"' in page


def test_today_overview_counts_today_so_far(http, conn):
    from chomp import logic, store

    zone = "America/New_York"
    start = logic.local_day_bounds(logic.parse_local_date(None, zone), zone)[0]
    store.add_activity(conn, [("steps", "day", start, 4321)])
    sign_in(http)
    page = http.get("/app/progress?days=1").text.replace("\xa0", " ")
    assert "Nothing to show yet." not in page
    assert "4,321" in page and "steps today" in page


def test_weight_and_step_goals_on_you(http, conn):
    from chomp import store

    store.set_targets(conn, {"kcal": 2200})
    sign_in(http)
    page = http.get("/app/you").text
    assert 'href="/app/you/body-goals"' in page and "Optional: a goal weight" in page
    assert 'name="lb"' in http.get("/app/you/body-goals").text
    origin = test_web.ORIGIN
    r = http.post("/app/you/body-goals", data={"lb": "170", "steps": "9,000"}, headers=origin)
    assert r.headers["location"] == "/app/you?saved=body"
    goals = store.get_body_goals(conn)
    assert round(goals["goal_weight_kg"], 2) == 77.11 and goals["step_goal"] == 9000
    assert store.get_targets(conn)["kcal"] == 2200  # the macro goals stay put
    page = http.get("/app/you?saved=body").text.replace("\xa0", " ")
    assert "Weight and step goals saved." in page and "Goal 170.0 lb · 9,000 steps a day" in page
    r = http.post("/app/you/body-goals", data={"lb": "abc", "steps": ""}, headers=origin)
    assert r.status_code == 400 and "Goal weight must be a number" in r.text
    r = http.post("/app/you/body-goals", data={"lb": "", "steps": "0"}, headers=origin)
    assert r.status_code == 400 and "Step goal must be" in r.text
    http.post("/app/you/body-goals", data={"lb": "", "steps": ""}, headers=origin)
    assert store.get_body_goals(conn) == {"goal_weight_kg": None, "step_goal": None}
    assert http.post("/app/you/body-goals", data={"lb": "170"}).status_code == 403


def test_all_time_overview_starts_at_the_first_weigh_in(http, conn):
    from datetime import UTC, datetime, timedelta

    from chomp import logic, store

    old = logic.format_utc(datetime.now(UTC) - timedelta(days=400))
    store.add_weight(conn, old, logic.to_kg(190, "lb"), "app")
    store.add_weight(conn, logic.format_utc(datetime.now(UTC)), logic.to_kg(180, "lb"), "app")
    sign_in(http)
    page = http.get("/app/progress?days=0").text.replace("\xa0", " ")
    first = logic.local_date(old, "America/New_York")
    assert f"since {first.strftime('%b')} {first.year}" in page and "&minus;" in page


def test_desktop_shell_shortcuts_and_skip_link(http):
    sign_in(http)
    page = http.get("/app/progress/nutrition").text
    assert '<a class="skip" href="#main">' in page and '<main id="main"' in page
    # The sidebar nests Progress's areas and Foods' sides; the script marks the open one
    assert '<div class="subnav"><a href="/app/progress">Overview</a>' in page
    assert '<a href="/app/recipes">Recipes</a></div>' in page
    assert 'aria-keyshortcuts="g p"' in page and 'data-shortcuts="/app/shortcuts"' in page
    # Two columns past 64rem: Today's summary beside its meals
    today = http.get("/app").text
    assert '<div class="cols"><div class="col-main">' in today and 'class="col-side"' in today
    assert "<!--cols:" not in today + page
    sheet = http.get("/app/shortcuts", params={"part": 1}).text
    assert sheet.startswith('<h2 id="keys-title">') and "<kbd>?</kbd>" in sheet
    assert "<kbd>g</kbd><kbd>t</kbd>" in sheet
    assert '<main id="main"' in http.get("/app/shortcuts").text  # a page without the script
    assert 'href="/app/shortcuts" data-sheet' in http.get("/app/you").text


def test_export_downloads(http, conn):
    sign_in(http)
    r = http.get("/app/you/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"].startswith('attachment; filename="chomp-')
    r = http.get("/app/you/export.json")
    assert r.status_code == 200 and r.json() is not None
    assert http.get("/app/you/export.xml").status_code == 404
    assert 'href="/app/you/export.csv" download' in http.get("/app/you").text


def test_overview_nutrition_days_logged_and_on_target(http, conn):
    """Nutrition's card on Overview has the training-style calendar: a box for each day with
    food logged, gold for a day scoring 85 or more (#150)."""
    from datetime import UTC, datetime, timedelta

    from test_tools import add_food

    from chomp import logic, store

    def ago(n: int) -> str:
        return logic.format_utc(datetime.now(UTC) - timedelta(days=n))

    store.set_targets(conn, {"kcal": 2000})  # macros default to a third of the calories each
    day = add_food(conn, "Whole day", 2000, 2000 / 12, 2000 / 12, 2000 / 27)
    store.log_meal(conn, [(day, 100)], ago(3), None)  # scores 100
    store.log_meal(conn, [(day, 50)], ago(8), None)  # logged, half the goals
    sign_in(http)
    page = http.get("/app/progress").text.replace("\xa0", " ")
    card = page.split('class="ov-card tone-kcal"')[1].split("</a>")[0]
    assert "kcal a day of 2,000" in card  # the headline stays
    strip = card.split('class="heat kcal"')[1].split("</svg>")[0]
    assert strip.count("<rect") == 30 and 'aria-label="Days logged"' in card
    assert strip.count('class="mark"') == 1 and strip.count('class="lv4"') == 1
    assert ", score 100</title>" in strip
    assert "scored 85+ on 1 of 2 days" in card and "2 of 29 days logged" in card


def test_progress_scores_look_back_before_the_range(http, conn):
    """Carbs and fat in the day score (#150) average the days before the range too, so a
    one-day range scores today as Today does."""
    from datetime import UTC, datetime, timedelta

    from test_tools import add_food

    from chomp import logic, store

    store.set_targets(conn, {"kcal": 2000})
    day = add_food(conn, "Whole day", 2000, 2000 / 12, 2000 / 12, 2000 / 27)
    lean = add_food(conn, "Lean", 0, 0, 0, 0)
    now = datetime.now(UTC)
    store.log_meal(conn, [(day, 150)], logic.format_utc(now), None)  # 50% over on carbs and fat
    store.log_meal(conn, [(lean, 100)], logic.format_utc(now - timedelta(days=2)), None)
    sign_in(http)
    # Today alone: 0 for calories (1,000 over), 30 for protein, 0 for carbs and fat (50% over).
    # With an empty day two days ago in the average they're 25% under: 7 each, so 44 in all.
    today = http.get("/app").text
    assert '<div class="score-rings low">' in today and "<b>44</b><span>Off</span>" in today
    page = http.get("/app/progress/nutrition?days=1").text
    assert ">44<" in page and "Day score" in page
