# DocuRecon — Shipping Document & PO Reconciliation API

[![CI](https://github.com/jpbenmont/docurecon-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/jpbenmont/docurecon-ai/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-111315?style=flat-square)](LICENSE)

A local/demo web application and FastAPI service that parses **text-selectable** PDF/TXT/CSV/JSON shipping documents (English, Portuguese, French), looks up reference data against **official WCO HS codes (`6,940`)** and **UN/LOCODE seaports (`17,647`)**, validates **ISO 6346 container check digits**, and checks declared fields against purchase orders stored in SQLite.

---

## What It Actually Does

| Component | Real Implementation |
| :--- | :--- |
| **Document Parser** (`engine/parser.py`) | Text-selectable PDF/TXT/CSV/JSON parser handling UTF-8-BOM/Latin-1, auto CSV delimiter detection (`,`, `;`, `\t`), US/EU decimals, `KG`/`LBS`→`MT` and `°F`→`°C` conversion, `4–10` digit HS/HTS/NCM prefix normalization, ISO 6346 check-digit math, non-USD currency warnings, and explicit missing-field diagnostics. |
| **Reference Lookup & Tariff Suggestion** (`engine/tariff_classifier.py`) | SQLite lookup of `6,940` WCO HS codes and `17,647` UN/LOCODE ports, plus a dual Word (1,2) + Char-WB (3,5) TF-IDF similarity ranker for suggesting candidate HS codes. |
| **PO Reconciliation & Compliance Score** (`engine/reconciler.py`, `engine/risk_scorer.py`) | Compares 8 fields against a stored PO record and calculates a **deterministic 0–100 weighted rule score** whose factor ceilings sum exactly to 100 (`20` freight + `15` cargo valuation + `20` HS tariff + `15` weight + `20` temperature + `10` port/container). |
| **Dispute Notice Drafts** | Generates plain-text discrepancy/debit-note templates in English, Portuguese, or French. |
| **Query Assistant** (`engine/ai_copilot.py`) | Deterministic keyword-routed queries over SQLite audit rows and TF-IDF lookups; optionally calls Gemini 2.5 Flash if `GEMINI_API_KEY` is set in `.env`. |
| **API Hardening & QA** | File extension allowlist, 10 MB upload cap (`413`), per-file batch error isolation, configurable CORS (`ALLOWED_ORIGINS`), `X-Request-ID` logging, non-root `Dockerfile`, `unittest` API suite, headless `Selenium + Pytest` UI suite, Postman v2.1 collection, and GitHub Actions CI. |

---

## Architecture

```mermaid
flowchart LR
    A["Text PDF / TXT / CSV / JSON"] --> B["pypdf + Regex Parser\n+ ISO 6346 Check Digit"]
    C["WCO HS (6,940)\n& UN/LOCODE (17,647)"] --> D[("SQLite DB\n+ PO Records")]
    B --> E["TF-IDF HS Lookup"]
    D --> E
    B --> F["8-Field PO Checker\n+ Weighted Rule Score (0-100)"]
    D --> F
    E --> F
    F --> G["Web UI · Audit CSV\n· ERP-Format JSON Export"]
```

---

## Honest Limitations (What This Does NOT Do)

- **No OCR:** Works on text-selectable PDFs/text files only. Scanned image PDFs are not supported yet.
- **Synthetic sample documents:** Files under `sample_docs/` are cleanly generated via `scripts/generate_sample_docs.py` for repeatable testing, not messy real-world scans.
- **Not an ML fraud detector:** The 0–100 compliance score is a transparent, hardcoded rule checklist — not a trained fraud classifier.
- **No live SAP integration:** The `/api/audits/{audit_ref}/sap-json` endpoint exports a *schema-compatible JSON payload* (`INVOIC02_CUSTOMS_RECON` shape); there is no live SAP RFC, OData, or IDoc connection.
- **No user authentication:** Intended as a single-tenant local/portfolio application (SQLite backend). Use PostgreSQL, auth, and object storage before deploying multi-tenant in production.
- **No hosted demo URL:** Run locally or via Docker below.

---

## Quick Start

### Local (Python 3.11+)
```bash
pip install -r requirements.txt
python scripts/download_reference_data.py   # builds SQLite WCO HS & UN/LOCODE tables
python scripts/generate_sample_docs.py      # generates sample PDFs/TXT in sample_docs/
uvicorn app:app --host 127.0.0.1 --port 8001
# UI: http://127.0.0.1:8001 | OpenAPI docs: http://127.0.0.1:8001/docs
```

### Docker
```bash
docker build -t docurecon .
docker run --rm -p 8001:8001 -e ALLOWED_ORIGINS=http://localhost:8001 docurecon
```

### Environment Variables
| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `PORT` | `8001` | HTTP bind port |
| `HOST` | `127.0.0.1` | Bind interface |
| `ALLOWED_ORIGINS` | `http://127.0.0.1:8001,http://localhost:8001` | Comma-separated CORS origins |
| `MAX_UPLOAD_MB` | `10` | Per-file upload cap (returns HTTP `413` above limit) |
| `MAX_BATCH_FILES` | `20` | Max files per `/api/reconcile/batch` request |
| `GEMINI_API_KEY` | *(optional)* | Enables optional LLM synthesis in `/api/copilot` |

### Run Tests
```bash
# API & validation tests
python -m unittest discover -s tests -p "test_docurecon.py" -v

# Headless Selenium + Pytest UI tests (requires Chrome/Chromium)
pytest tests/test_ui_selenium.py -v --html=reports/selenium_report.html --self-contained-html
```
