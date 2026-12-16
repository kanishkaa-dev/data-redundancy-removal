# Data Redundancy Removal System

A validation, classification, and deduplication pipeline that prevents duplicate records from entering a cloud database, distinguishes true redundancies from false positives, appends only unique and verified entries, and scrubs pre-existing redundancies.

## Architecture & Classification Pipeline

Every incoming record passes through four stages before reaching the database:

1. **Canonical Normalization & Integrity Validation (`app/normalizer.py`)**
   - Normalizes Unicode, whitespace, casing, punctuation, email addresses, and phone numbers.
   - Generates a deterministic SHA-256 `content_hash` over canonical fields.
   - Rejects malformed records as `INVALID`.
2. **Candidate Retrieval (`app/database.py`)**
   - Queries indexed exact keys (`content_hash`, `normalized_email`, `normalized_phone`, `external_id`) plus blocked fuzzy-match candidates (`normalized_name` token prefixes and `category`).
3. **Redundant vs. False-Positive Classification (`app/classifier.py`)**
   - `REDUNDANT_EXACT`: Exact `content_hash` or `external_id` match -> **Blocked**.
   - `REDUNDANT_NEAR`: High weighted multi-field similarity (`>= 0.82`) with no conflicting unique identifiers, or matching normalized email -> **Blocked**.
   - `FALSE_POSITIVE`: Candidate match triggered (e.g., identical name or partial overlap `>= 0.45`), but distinct differentiating identifiers (different email, phone, or `external_id`) prove it is a unique entity -> **Verified & Appended**.
   - `UNIQUE`: Novel entry with no matching candidate -> **Verified & Appended**.
4. **Database Guard & Scrubbing (`app/database.py`, `app/models.py`)**
   - `verified_records` enforces a database-level `UNIQUE(content_hash)` constraint against concurrent race conditions.
   - `validation_logs` records every classification decision, similarity score, matched record ID, and latency.
   - `scrub_redundancies()` scans existing rows to remove any pre-existing near/key duplicates while preserving the earliest canonical entry.

## Cloud Database Support

Set `DATABASE_URL` to connect to any SQLAlchemy-supported cloud database (PostgreSQL, MySQL, Cloud SQL, Supabase, Neon):

```bash
set DATABASE_URL=postgresql+psycopg2://user:password@host:5432/dbname
```

If `DATABASE_URL` is unset, it defaults to a local SQLite database at `data/cloud_database.db` for zero-config operation.

## Quick Start

### Run the Web Dashboard & REST API
```bash
python cli.py serve
```
Open `http://127.0.0.1:5000` in your browser.

### Run CLI Commands
```bash
# Run the built-in demo batch (unique, exact duplicate, near duplicate, false positive)
python cli.py demo

# Ingest a JSON or CSV batch file
python cli.py ingest sample.json

# Scrub pre-existing redundant entries
python cli.py scrub

# View database accuracy & efficiency metrics
python cli.py metrics
```

### Run Automated Tests
```bash
python -m unittest discover -s tests -v
```
