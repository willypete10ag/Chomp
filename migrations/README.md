# Migrations

`SCHEMA.sql` in the repo root is baseline version 1. Each later change is a file here named
`NNNN_<short_name>.sql` (starting at `0002_`), applied in order by `chomp/db.py` inside a
transaction and recorded in `PRAGMA user_version`. Foreign keys are off while a migration runs,
so it can rebuild a table (create new, copy, drop old, rename), and `PRAGMA foreign_key_check`
must pass before it commits. Never edit a migration that has run against
a real database; add a new one. Update `SCHEMA.sql`'s comments or ARCHITECTURE.md in the same
commit when a migration changes the design.

| File | Change |
|---|---|
| `0002_foods_saved.sql` | `foods.saved` for barcode-scanned foods |
| `0003_oauth_tokens.sql` | `oauth_tokens`: hashed OAuth tokens for the connector (#24) |
| `0004_web_sessions.sql` | `web_sessions`: hashed browser sign-ins for the dashboard |
| `0005_undo_actions.sql` | `undo_actions`: before/after rows of dashboard edits, for Undo (#54) |
| `0006_users.sql` | `users`; `user_id` on meals, targets, aliases, templates, undo, sessions, tokens (#46) |
| `0007_micronutrients.sql` | 17 vitamin and mineral columns on `foods` and `entries` (#53) |
| `0008_foods_deleted.sql` | `foods.deleted`: foods deleted from the dashboard, kept for past entries |
| `0009_label_details.sql` | Fat subtypes, cholesterol, added sugars, sugar alcohols on `foods` and `entries` (#63) |
| `0010_portions.sql` | `portions` replace `aliases` (nicknames with grams carried over); `entries.estimated` (#75) |
| `0011_off_saved.sql` | Open Food Facts foods so far marked saved: OFF search hits (#88) are a lookup cache like FDC's |
| `0012_recipes.sql` | `recipes` and `recipe_ingredients`; each recipe backed by a food row for logging (#82) |
| `0013_weights.sql` | `weights`: each person's weigh-ins in kg; `ingest_tokens`: hashed phone tokens for `/ingest/health` (#94, #101) |
| `0014_workouts.sql` | `workouts` and `workout_sets`: each person's workouts imported from Hevy's CSV export (#94) |
| `0015_activity.sql` | `activity`: each person's steps, energy, distance, exercise minutes and flights from Apple Health (#94) |
| `0016_activity_source.sql` | `activity.source`: `phone` or `export` (Health's export.zip), so imports don't date the phone's last send and can be refreshed (#94) |
| `0017_body_goals.sql` | `targets.goal_weight_kg` and `targets.step_goal`: optional body goals drawn as reference lines on Weight and Activity (#105) |
| `0018_weight_edits.sql` | `weights.edited`: weigh-ins changed on the dashboard, which the phone's resends leave as edited (#105) |
| `0019_hevy_sync.sql` | `workouts.hevy_id` (Hevy's workout id, unique per person) and `hevy_sync`: each person's Hevy API sync cursor and last result (#113) |
| `0020_people.sql` | `user_invites` (hashed one-time invite links), `hevy_keys` (each person's Hevy API key) and `app_settings` (the shared Shortcut's link) (#109) |
| `0021_gym_goal.sql` | `targets.gym_days_goal`: each person's weekly gym-day goal (1-7), tracked on Training, Today and `get_workouts` |
| `0022_serving_only.sql` | Foods with no gram weight (`serving_only`), logged in servings (#141) |
| `0023_no_invites.sql` | Drops `user_invites`: the owner adds people with a name and starter password (#145) |
