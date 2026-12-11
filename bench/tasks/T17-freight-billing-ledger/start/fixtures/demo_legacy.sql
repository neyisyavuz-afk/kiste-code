-- Demo data for local exploration.  Safe to run repeatedly on a fresh DB.
INSERT OR IGNORE INTO customers(name, contact_email, created_at) VALUES
  ('Hafenkante Handel GmbH', 'buchhaltung@hafenkante.example', '2026-01-12T09:00:00Z'),
  ('Elbe Frischlogistik KG', 'rechnung@elbe-frisch.example', '2026-02-03T11:30:00Z');

INSERT OR IGNORE INTO invoices(invoice_no, customer, amount_cents, paid_cents, status, issued_at, notes) VALUES
  ('RE-2026-0001', 'Hafenkante Handel GmbH', 125000, 25000, 'partial', '2026-11-20T08:00:00Z', 'Sammelrechnung KW 46'),
  ('RE-2026-0002', 'Elbe Frischlogistik KG', 84000, 0, 'open', '2026-11-21T08:00:00Z', 'Kühltransport');

INSERT OR IGNORE INTO invoice_lines(invoice_no, description, quantity, unit_cents, amount_cents) VALUES
  ('RE-2026-0001', 'Transport Hamburg–Bremen', 1, 90000, 90000),
  ('RE-2026-0001', 'Wartezeit Hub', 3, 10000, 30000),
  ('RE-2026-0001', 'Treibstoffzuschlag', 1, 5000, 5000);

INSERT OR IGNORE INTO payments(invoice_no, amount_cents, paid_at, reference) VALUES
  ('RE-2026-0001', 25000, '2026-11-22T10:15:00Z', 'SEPA-8841');
