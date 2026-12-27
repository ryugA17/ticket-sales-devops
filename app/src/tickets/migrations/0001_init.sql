CREATE TABLE events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    capacity integer NOT NULL,
    reserved integer NOT NULL DEFAULT 0,
    CONSTRAINT never_oversold CHECK (reserved BETWEEN 0 AND capacity)
);

CREATE TABLE orders (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    event_id bigint NOT NULL REFERENCES events (id),
    user_id text NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'failed')),
    idempotency_key text NOT NULL UNIQUE,
    claimed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX orders_pending ON orders (created_at) WHERE status = 'pending';

CREATE TABLE payments (
    order_id uuid PRIMARY KEY REFERENCES orders (id),
    result text NOT NULL CHECK (result IN ('paid', 'declined', 'cancelled'))
);
