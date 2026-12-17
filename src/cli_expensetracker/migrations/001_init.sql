CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app_users (
    id BIGSERIAL PRIMARY KEY,
    username VARCHAR(32) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    disabled_at TIMESTAMPTZ,
    failed_login_count INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    token_hash CHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS auth_sessions_expiry_idx ON auth_sessions (expires_at);

CREATE TABLE IF NOT EXISTS categories (
    id BIGSERIAL PRIMARY KEY,
    owner_user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    name VARCHAR(64) NOT NULL,
    monthly_limit NUMERIC(12, 2) CHECK (monthly_limit IS NULL OR monthly_limit >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_user_id, name),
    UNIQUE (owner_user_id, id)
);

CREATE TABLE IF NOT EXISTS expenses (
    id BIGSERIAL PRIMARY KEY,
    owner_user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
    currency CHAR(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    category_id BIGINT,
    merchant VARCHAR(128),
    note VARCHAR(1000),
    spent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_user_id, category_id)
        REFERENCES categories(owner_user_id, id) ON DELETE SET NULL (category_id)
);
CREATE INDEX IF NOT EXISTS expenses_spent_at_idx ON expenses (owner_user_id, spent_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS expenses_category_idx ON expenses (owner_user_id, category_id);

ALTER TABLE categories ENABLE ROW LEVEL SECURITY;
ALTER TABLE categories FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS categories_owner_policy ON categories;
CREATE POLICY categories_owner_policy ON categories
    USING (owner_user_id = NULLIF(current_setting('app.user_id', true), '')::BIGINT)
    WITH CHECK (owner_user_id = NULLIF(current_setting('app.user_id', true), '')::BIGINT);

ALTER TABLE expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE expenses FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS expenses_owner_policy ON expenses;
CREATE POLICY expenses_owner_policy ON expenses
    USING (owner_user_id = NULLIF(current_setting('app.user_id', true), '')::BIGINT)
    WITH CHECK (owner_user_id = NULLIF(current_setting('app.user_id', true), '')::BIGINT);
