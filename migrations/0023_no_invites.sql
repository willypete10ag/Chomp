-- Name + password sign-in (#145): the owner adds people with a starter password, so invite
-- links (0020) go. Sessions and connector tokens are unchanged; only their lifetimes moved,
-- which live in code.
DROP TABLE user_invites;
