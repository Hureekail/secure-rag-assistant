-- Stand-in for the existing collections database (synthetic data only).
-- Like the real system, it stores restricted columns next to safe ones: insurance values
-- and lender contacts. The assistant's read-only role is granted the safe columns only
-- (see 03-reader-role.sh), and its queries list columns explicitly as well.

CREATE SCHEMA collections;

CREATE TABLE collections.venues (
    id         text PRIMARY KEY CHECK (id ~ '^[A-Z]$'),
    name       text NOT NULL,
    city       text NOT NULL,
    country    text NOT NULL
);

CREATE TABLE collections.exhibits (
    id                   text PRIMARY KEY CHECK (id ~ '^EX-[0-9]{1,6}$'),
    venue_id             text NOT NULL REFERENCES collections.venues (id),
    title                text NOT NULL,
    artist               text NOT NULL,
    object_type          text NOT NULL,
    materials            text NOT NULL,
    year_created         integer,
    height_cm            numeric(7, 1) NOT NULL,
    width_cm             numeric(7, 1) NOT NULL,
    depth_cm             numeric(7, 1) NOT NULL,
    weight_kg            numeric(7, 1) NOT NULL,
    temp_min_c           numeric(4, 1) NOT NULL,
    temp_max_c           numeric(4, 1) NOT NULL,
    rh_min_pct           numeric(4, 1) NOT NULL,
    rh_max_pct           numeric(4, 1) NOT NULL,
    lux_max              integer NOT NULL,
    handling_notes       text NOT NULL,
    -- Restricted: never granted to the assistant.
    insurance_value_eur  numeric(12, 2) NOT NULL,
    lender_name          text NOT NULL,
    lender_email         text NOT NULL,
    lender_phone         text NOT NULL,
    updated_at           timestamptz NOT NULL DEFAULT now(),
    CHECK (temp_min_c < temp_max_c),
    CHECK (rh_min_pct < rh_max_pct)
);

CREATE INDEX exhibits_venue_idx ON collections.exhibits (venue_id);
