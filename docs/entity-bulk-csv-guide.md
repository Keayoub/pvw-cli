# Entity Bulk CSV Operations Guide

This page gives practical guidance for running bulk create and bulk update at good speed without triggering heavy throttling.

## Commands

```bash
# Bulk create from CSV
pvw entity bulk-create-csv \
  --csv-file .\\create.csv \
  --batch-size 50 \
  --throttle-ms 200 \
  --max-retries 4 \
  --retry-backoff-ms 1500 \
  --retry-mode exponential \
  --error-csv .\\create_failed.csv

# Bulk update from CSV
pvw entity bulk-update-csv \
  --csv-file .\\update.csv \
  --batch-size 50 \
  --throttle-ms 200 \
  --max-retries 4 \
  --retry-backoff-ms 1500 \
  --retry-mode exponential \
  --error-csv .\\update_failed.csv
```

Use `pvw` to ensure you are running the latest source in this repo.

## Performance Options

Both commands support these options:

- `--batch-size` (default: `100`)
- `--throttle-ms` (default: `0`)
- `--max-retries` (default: `3`)
- `--retry-backoff-ms` (default: `1000`)
- `--retry-mode` (`fixed` or `exponential`, default: `exponential`)
- `--dry-run`
- `--error-csv`
- `--debug`

## Preset Profiles

### Fast

```bash
--batch-size 100 --throttle-ms 50 --max-retries 3 --retry-backoff-ms 1000 --retry-mode fixed
```

Use when API throttling is rare and you need max throughput.

### Balanced

```bash
--batch-size 50 --throttle-ms 200 --max-retries 4 --retry-backoff-ms 1500 --retry-mode exponential
```

Recommended default for most tenants.

### Safe

```bash
--batch-size 25 --throttle-ms 500 --max-retries 5 --retry-backoff-ms 2000 --retry-mode exponential
```

Use when your tenant is sensitive to burst traffic or you see frequent throttling.

The commands use the latest source from this repo when you run `pvw` from a local checkout, or the installed CLI if you already published it.

## Practical Examples

### Balanced bulk create

```bash
pvw entity bulk-create-csv \
  --csv-file .\\create.csv \
  --batch-size 50 \
  --throttle-ms 200 \
  --max-retries 4 \
  --retry-backoff-ms 1500 \
  --retry-mode exponential \
  --error-csv .\\create_failed.csv
```

### Balanced bulk update

```bash
pvw entity bulk-update-csv \
  --csv-file .\\update.csv \
  --batch-size 50 \
  --throttle-ms 200 \
  --max-retries 4 \
  --retry-backoff-ms 1500 \
  --retry-mode exponential \
  --error-csv .\\update_failed.csv
```

## Tuning Rules

- If you get throttled often: lower `--batch-size` and increase `--throttle-ms`.
- If runs are stable and too slow: increase `--batch-size` or reduce `--throttle-ms`.
- Keep `--retry-mode exponential` for unstable environments.

## CSV Notes

- `bulk-create-csv` expects `typeName` and `qualifiedName`.
- `bulk-update-csv` supports GUID-driven rows or `typeName + qualifiedName` rows and now uses bulk payload calls per batch.
- For classifications, use `classification`, `classifications`, or `classificationName`; separate multiple values with `;` or `,` or a JSON array (`["Sensible"]`).
- When a row contains `guid`, `bulk-update-csv` uses the GUID update path. When `qualifiedName` is provided, it is included in attributes and classification headers to fulfill mandatory type constraints.
- Use `--error-csv` to capture failed rows for reprocessing.
- Use `--dry-run` to preview batch behavior without changing Purview.

### Clear a description explicitly

In `bulk-update-csv`, use the exact marker `__EMPTY__` to send an empty string
for an attribute such as `description` or `userDescription`:

```csv
typeName,guid,description
DataSet,550e8400-e29b-41d4-a716-446655440001,__EMPTY__
```

```powershell
pvw entity bulk-update-csv --csv-file .\update.csv
```

- A blank cell or `""` is ignored: the existing attribute is not changed.
- `__EMPTY__` or `"__EMPTY__"` sends `""` in the JSON payload.
- Matching is exact and case-sensitive. Spaces around the marker or a marker
  embedded in other text are preserved as literal text.
- The marker works with GUID-based and qualified-name-based updates. It also
  works in `attrValue` for GUID-based `attrName`/`attrValue` rows.
- Failed rows written with `--error-csv` keep the marker so retries still clear the attribute.
- Identifiers (`guid`, `typeName`, `qualifiedName`), attribute names, and
  classification columns are not converted. This marker does not remove classifications.
- This behavior does not apply to `bulk-create-csv`.
