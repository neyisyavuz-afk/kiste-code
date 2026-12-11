"""SQL schema definitions for the billing database.

The field installations still ship schema version 1.  It contains the raw
values produced by several generations of the old billing program.
"""

V1_SCHEMA = """
CREATE TABLE schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE customers (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    email      TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE invoices (
    id           INTEGER PRIMARY KEY,
    customer_id  INTEGER NOT NULL REFERENCES customers(id),
    number       TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    status       TEXT NOT NULL,
    issued_on    TEXT NOT NULL,
    due_on       TEXT
);

CREATE TABLE notes (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""
