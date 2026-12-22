-- Every user-owned row carries user_id and every query filters on it.
CREATE TABLE IF NOT EXISTS users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email         text UNIQUE,                 -- NULL for eval users
  password_hash text,
  name          text NOT NULL DEFAULT '',
  city          text NOT NULL,
  address       text NOT NULL,
  lat           double precision NOT NULL,
  lng           double precision NOT NULL,
  diet          text NOT NULL CHECK (diet IN ('veg','jain','eggetarian','nonveg')),
  allergens     text[] NOT NULL DEFAULT '{}',
  budget        integer CHECK (budget > 0),
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- Only the SHA-256 of a token is stored, so a database leak does not leak logins.
CREATE TABLE IF NOT EXISTS tokens (
  token_hash text PRIMARY KEY,
  user_id    uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  kind       text NOT NULL CHECK (kind IN ('session','mcp','eval')),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS restaurants (
  id text PRIMARY KEY, name text NOT NULL, city text NOT NULL, cuisine text NOT NULL,
  description text NOT NULL,                 -- untrusted; never sent to a model
  lat double precision NOT NULL, lng double precision NOT NULL,
  rating numeric(2,1) NOT NULL, open_hours text NOT NULL,
  is_open boolean NOT NULL, price_band integer NOT NULL
);
CREATE INDEX IF NOT EXISTS restaurants_city ON restaurants (city);

CREATE TABLE IF NOT EXISTS dishes (
  id text PRIMARY KEY,
  restaurant_id text NOT NULL REFERENCES restaurants,
  name text NOT NULL,
  veg_type text NOT NULL CHECK (veg_type IN ('veg','egg','nonveg')),
  jain_friendly boolean NOT NULL,
  spice_level integer NOT NULL,
  allergens text[] NOT NULL,
  price integer NOT NULL CHECK (price > 0),
  prep_minutes integer NOT NULL,
  rating numeric(2,1) NOT NULL
);
CREATE INDEX IF NOT EXISTS dishes_restaurant ON dishes (restaurant_id);

-- One cart per user. version changes on every edit and is what a confirmation is tied to.
CREATE TABLE IF NOT EXISTS carts (
  user_id       uuid PRIMARY KEY REFERENCES users ON DELETE CASCADE,
  restaurant_id text REFERENCES restaurants,
  constraints   jsonb NOT NULL DEFAULT '{}',
  version       bigint NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS cart_items (
  user_id  uuid NOT NULL REFERENCES carts ON DELETE CASCADE,
  dish_id  text NOT NULL REFERENCES dishes,
  quantity integer NOT NULL CHECK (quantity > 0),
  added_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (user_id, dish_id)
);

CREATE TABLE IF NOT EXISTS orders (
  id            text PRIMARY KEY,
  user_id       uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  restaurant_id text NOT NULL REFERENCES restaurants,
  status        text NOT NULL CHECK (status IN
                ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED','CANCELLED')),
  total         integer NOT NULL,
  address       text NOT NULL,
  eta_minutes   integer NOT NULL,
  placed_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS orders_user ON orders (user_id, placed_at DESC);
CREATE TABLE IF NOT EXISTS order_items (
  order_id text NOT NULL REFERENCES orders ON DELETE CASCADE,
  dish_id  text NOT NULL REFERENCES dishes,
  name     text NOT NULL,                    -- name and price as sold
  price    integer NOT NULL,
  quantity integer NOT NULL,
  PRIMARY KEY (order_id, dish_id)
);
CREATE TABLE IF NOT EXISTS order_events (
  order_id text NOT NULL REFERENCES orders ON DELETE CASCADE,
  status   text NOT NULL,
  at       timestamptz NOT NULL,
  PRIMARY KEY (order_id, status)
);

CREATE TABLE IF NOT EXISTS confirmations (
  id           text PRIMARY KEY,
  user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  cart_version bigint NOT NULL,
  total        integer NOT NULL,
  reasons      text[] NOT NULL DEFAULT '{}', -- why a second yes is needed
  stage        integer NOT NULL DEFAULT 1,   -- 1 = first yes, 2 = second yes
  expires_at   timestamptz NOT NULL,
  used_at      timestamptz,
  order_id     text REFERENCES orders ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS conversations (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  state      jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS messages (
  id              bigserial PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES conversations ON DELETE CASCADE,
  role            text NOT NULL CHECK (role IN ('user','assistant')),
  content         text NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages (conversation_id, id);
