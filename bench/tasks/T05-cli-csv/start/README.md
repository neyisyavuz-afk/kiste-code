# auditcsv

Scaffold for the streaming audit CLI. The public contract is described in the
ticket. Nothing is implemented yet; `python -m auditcsv` must first be built.

## Layout

- `auditcsv/` – package placeholder
- `pyproject.toml` – project metadata, no runtime dependencies

## Run

Once implemented:

```bash
python -m auditcsv --help
python -m auditcsv audit.csv
python -m auditcsv audit.jsonl --summary
```

## Tests

No visible tests yet. Add focused tests while implementing.
