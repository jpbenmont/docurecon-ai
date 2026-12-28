"""
DocuRecon — Shipping Document Parser & ISO 6346 Validator
Extracts structured customs, tariff, port, weight, freight, cargo value, currency,
incoterms, and temperature fields from text-selectable PDF (pypdf), TXT, CSV, and JSON
documents in English, Portuguese, and French.

Real-world hardening:
  - Decodes UTF-8-BOM, UTF-8, and Windows-1252/Latin-1 transparently
  - Auto-detects CSV delimiters (comma, semicolon, tab) for EU/BR/FR exports
  - Parses US (6,200.50) and European (6.200,50 / 27,50) numbers & currency codes
  - Converts KG / LBS -> MT and Fahrenheit -> Celsius automatically
  - Accepts 4–10 digit HS/HTS/NCM/HSN codes (normalizing to 6-digit WCO prefix)
  - Detects non-USD currencies and missing fields instead of silently faking zeros
  - Reports clear diagnostic errors for scanned image-only PDFs (no text layer)
"""

import csv
import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from pypdf import PdfReader

# Official ISO 6346 letter-to-number map (multiples of 11 skipped: 11, 22, 33)
_ISO6346_LETTER_VALS = {
    "A": 10, "B": 12, "C": 13, "D": 14, "E": 15, "F": 16, "G": 17, "H": 18, "I": 19,
    "J": 20, "K": 21, "L": 23, "M": 24, "N": 25, "O": 26, "P": 27, "Q": 28, "R": 29,
    "S": 30, "T": 31, "U": 32, "V": 34, "W": 35, "X": 36, "Y": 37, "Z": 38,
}


def decode_text_bytes(content: bytes) -> str:
    """Decodes real-world exports cleanly (UTF-8-BOM, UTF-8, or Windows-1252/Latin-1)."""
    if content.startswith(b"\xef\xbb\xbf"):
        return content.decode("utf-8-sig", errors="replace").strip()
    try:
        return content.decode("utf-8").strip()
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace").strip()


def compute_iso6346_check_digit(prefix10: str) -> Optional[int]:
    """Computes the official ISO 6346 check digit for a 4-letter + 6-digit container prefix."""
    clean = re.sub(r"[^A-Z0-9]", "", (prefix10 or "").upper())
    if len(clean) < 10 or not clean[:4].isalpha() or not clean[4:10].isdigit():
        return None
    total = 0
    for idx, ch in enumerate(clean[:10]):
        val = _ISO6346_LETTER_VALS[ch] if ch.isalpha() else int(ch)
        total += val * (2 ** idx)
    rem = total % 11
    return 0 if rem == 10 else rem


def validate_iso6346_container(container_number: str) -> Dict[str, Any]:
    """Validates a maritime container ID (e.g. MSCU 892341-2 or MSCU8923412) against ISO 6346."""
    clean = re.sub(r"[^A-Z0-9]", "", (container_number or "").upper())
    if len(clean) != 11 or not clean[:4].isalpha() or not clean[4:].isdigit():
        return {
            "normalized": clean or "UNSPECIFIED",
            "valid": False,
            "expected_check_digit": None,
            "actual_check_digit": None,
            "reason": "Non-standard container ID format (expected 4 letters + 7 digits)",
        }
    expected = compute_iso6346_check_digit(clean[:10])
    actual = int(clean[10])
    return {
        "normalized": f"{clean[:4]} {clean[4:10]}-{clean[10]}",
        "valid": expected == actual,
        "expected_check_digit": expected,
        "actual_check_digit": actual,
        "reason": (
            "ISO 6346 check digit verified"
            if expected == actual
            else f"Invalid ISO 6346 check digit (got {actual}, expected {expected})"
        ),
    }


def extract_text_from_bytes(filename: str, content: bytes) -> Tuple[str, int]:
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else "txt"
    if ext == "pdf":
        try:
            reader = PdfReader(io.BytesIO(content))
        except Exception as exc:
            raise ValueError(f"Could not open PDF '{filename}' (corrupted or password-protected): {exc}") from exc
        if getattr(reader, "is_encrypted", False):
            raise ValueError(f"PDF '{filename}' is encrypted/password-protected and cannot be parsed automatically.")
        page_count = len(reader.pages)
        pages = [(page.extract_text() or "") for page in reader.pages]
        joined = "\n".join(pages).strip()
        if not joined:
            raise ValueError(
                f"PDF '{filename}' ({page_count} page(s)) contains no extractable text layer. "
                "It appears to be a scanned image PDF; OCR is not enabled in this build."
            )
        return joined, page_count
    return decode_text_bytes(content), 1


def _detect_language(text: str) -> str:
    lower = text.lower()
    pt_hits = sum(
        k in lower
        for k in [
            "fatura comercial", "peso bruto", "porto de", "frete maritimo",
            "frete marítimo", "exportador", "conhecimento", "mercadoria", "pedido de compra",
        ]
    )
    fr_hits = sum(
        k in lower
        for k in [
            "bordereau", "poids brut", "port de", "port d'embarquement",
            "fret maritime", "expediteur", "expéditeur", "temperature conteneur",
            "température", "marchandise",
        ]
    )
    if pt_hits >= 2:
        return "Portuguese"
    if fr_hits >= 2:
        return "French"
    return "English"


def _detect_doc_type(text: str, filename: str) -> str:
    combo = f"{filename} {text[:500]}".lower()
    if "bill of lading" in combo or "bol" in combo or "conhecimento" in combo or "b/l" in combo:
        return "Maritime Bill of Lading"
    if "fatura comercial" in combo or "fatura_" in combo or "commercial invoice" in combo or "inv_" in combo or "invoice" in combo:
        return "Commercial Export Invoice"
    if "bordereau" in combo or "packing list" in combo or "colisage" in combo:
        return "Cold-Chain Packing List & Reefer Log"
    return "Maritime Trade Manifest"


def _first_match(patterns, text: str) -> Optional[str]:
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE | re.MULTILINE)
        if m:
            return m.group(1).strip()
    return None


def _detect_currency(text: str) -> str:
    if re.search(r"\b(USD|US\$)\b|\$", text, flags=re.IGNORECASE):
        return "USD"
    if re.search(r"\bEUR\b|€", text, flags=re.IGNORECASE):
        return "EUR"
    if re.search(r"\bGBP\b|£", text, flags=re.IGNORECASE):
        return "GBP"
    if re.search(r"\bINR\b|₹", text, flags=re.IGNORECASE):
        return "INR"
    return "UNKNOWN"


def _parse_float(val: Any) -> Optional[float]:
    """Handles US (6,200.50), EU/PT/FR (6.200,50 / 27,50), and unit/currency-decorated values."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = re.sub(r"(?i)(USD|US\$|EUR|GBP|INR|MT|KG|LBS?|°C|°F|\$|€|£|₹)", "", str(val)).strip()
    # Keep only digits, comma, dot, minus, plus
    s = re.sub(r"[^0-9,.\-+]", "", s)
    if not s or s in ("-", "+", ".", ","):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _build_diagnostics(
    po_ref: str,
    hs_code: str,
    origin: str,
    dest: str,
    weight_mt: Optional[float],
    freight_usd: Optional[float],
    cargo_usd: Optional[float],
    currency: str,
    notes: List[str],
) -> Dict[str, Any]:
    missing: List[str] = []
    if not po_ref:
        missing.append("po_reference")
    if not hs_code:
        missing.append("hs_code")
    if not origin:
        missing.append("origin_locode")
    if not dest:
        missing.append("destination_locode")
    if weight_mt is None or weight_mt <= 0:
        missing.append("declared_weight_mt")
    if freight_usd is None:
        missing.append("invoiced_freight_usd")
    if cargo_usd is None:
        missing.append("cargo_value_usd")

    warnings = list(notes)
    if currency not in ("USD", "UNKNOWN"):
        warnings.append(
            f"Detected currency '{currency}' instead of USD — amounts are compared numerically without FX conversion."
        )
    if missing:
        warnings.append(f"Fields not detected automatically: {', '.join(missing)}.")

    total_tracked = 7
    completeness_pct = round(((total_tracked - len(missing)) / total_tracked) * 100.0, 1)
    return {
        "currency_detected": currency,
        "missing_fields": missing,
        "completeness_pct": completeness_pct,
        "warnings": warnings,
    }


def _read_csv_first_row(raw_text: str) -> Dict[str, str]:
    sample = raw_text[:2048]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        if sample.count(";") > sample.count(","):
            delimiter = ";"
        elif sample.count("\t") > sample.count(","):
            delimiter = "\t"
    rows = list(csv.DictReader(io.StringIO(raw_text), delimiter=delimiter))
    if not rows:
        raise ValueError("Uploaded CSV file contains no data rows.")
    return {
        k.lstrip("\ufeff").strip().lower().replace(" ", "_"): (v or "").strip()
        for k, v in rows[0].items()
        if k
    }


def _parse_weight_value(raw_val: Any, unit_hint: str = "") -> Tuple[Optional[float], List[str]]:
    val = _parse_float(raw_val)
    if val is None:
        return None, []
    u = f"{raw_val} {unit_hint}".lower()
    if any(tok in u for tok in ("lb", "pound")):
        return round(val * 0.00045359237, 3), [f"Converted {val:,.2f} lbs to {val * 0.00045359237:.2f} MT."]
    if any(tok in u for tok in ("kg", "kilogram")):
        return round(val / 1000.0, 3), [f"Converted {val:,.2f} kg to {val / 1000.0:.2f} MT."]
    return round(val, 3), []


def parse_document(filename: str, content: bytes) -> Dict[str, Any]:
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else "txt"
    notes: List[str] = []

    if ext == "json":
        text = decode_text_bytes(content)
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in '{filename}': {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError("JSON manifest must be an object (key-value pairs).")
        hs_clean = "".join(ch for ch in str(obj.get("hs_code") or "") if ch.isdigit())[:6]
        container_raw = str(obj.get("container_number") or "").strip().upper()
        currency = str(obj.get("currency") or _detect_currency(text)).upper()
        weight_mt, w_notes = _parse_weight_value(obj.get("declared_weight_mt"), str(obj.get("weight_unit") or ""))
        notes.extend(w_notes)
        freight_usd = _parse_float(obj.get("invoiced_freight_usd"))
        cargo_usd = _parse_float(obj.get("cargo_value_usd"))
        temp_c = _parse_float(obj.get("reefer_temp_celsius"))
        po_ref = str(obj.get("po_reference") or obj.get("po_number") or "").strip().upper()
        origin = str(obj.get("origin_locode") or "").strip().upper()[:5]
        dest = str(obj.get("destination_locode") or "").strip().upper()[:5]
        return {
            "filename": filename,
            "doc_type": str(obj.get("doc_type") or "JSON Manifest"),
            "language": str(obj.get("language") or "Structured JSON"),
            "po_reference": po_ref,
            "container_number": container_raw or "UNSPECIFIED",
            "container_iso6346": validate_iso6346_container(container_raw),
            "carrier": str(obj.get("carrier") or "Unknown Carrier").strip(),
            "vessel_name": str(obj.get("vessel_name") or "N/A").strip(),
            "shipper": str(obj.get("shipper") or "Unknown Shipper").strip(),
            "origin_locode": origin,
            "destination_locode": dest,
            "hs_code": hs_clean,
            "commodity": str(obj.get("commodity") or "").strip(),
            "incoterms": str(obj.get("incoterms") or "").strip().upper() or "N/A",
            "declared_weight_mt": round(weight_mt, 2) if weight_mt is not None else 0.0,
            "invoiced_freight_usd": round(freight_usd, 2) if freight_usd is not None else 0.0,
            "cargo_value_usd": round(cargo_usd, 2) if cargo_usd is not None else 0.0,
            "reefer_temp_celsius": temp_c,
            "parse_diagnostics": _build_diagnostics(
                po_ref, hs_clean, origin, dest, weight_mt, freight_usd, cargo_usd, currency, notes
            ),
            "raw_text": json.dumps(obj, indent=2)[:6000],
        }

    if ext == "csv":
        raw_text = decode_text_bytes(content)
        row = _read_csv_first_row(raw_text)
        hs_clean = "".join(ch for ch in (row.get("hs_code") or row.get("hts_code") or row.get("ncm") or "") if ch.isdigit())[:6]
        temp_val = _parse_float(row.get("reefer_temp_celsius") or row.get("temp_celsius"))
        container_raw = (row.get("container_number") or row.get("container_no") or "").upper()
        po_ref = (row.get("po_reference") or row.get("po_number") or "").upper()
        origin = (row.get("origin_locode") or row.get("pol") or "").upper()[:5]
        dest = (row.get("destination_locode") or row.get("pod") or "").upper()[:5]
        raw_w = row.get("declared_weight_mt") or row.get("gross_weight_mt") or row.get("gross_weight") or row.get("weight_kg")
        unit_hint = "kg" if ("weight_kg" in row and row.get("weight_kg")) else row.get("weight_unit", "")
        weight_mt, w_notes = _parse_weight_value(raw_w, unit_hint)
        notes.extend(w_notes)
        freight_usd = _parse_float(row.get("invoiced_freight_usd") or row.get("ocean_freight_usd") or row.get("freight_usd"))
        cargo_usd = _parse_float(row.get("cargo_value_usd") or row.get("invoice_value_usd"))
        currency = (row.get("currency") or _detect_currency(raw_text)).upper()
        return {
            "filename": filename,
            "doc_type": row.get("doc_type") or "CSV Trade Manifest",
            "language": "Structured CSV",
            "po_reference": po_ref,
            "container_number": container_raw or "UNSPECIFIED",
            "container_iso6346": validate_iso6346_container(container_raw),
            "carrier": row.get("carrier") or "Unknown Carrier",
            "vessel_name": row.get("vessel_name") or "N/A",
            "shipper": row.get("shipper") or row.get("vendor_name") or "Unknown Shipper",
            "origin_locode": origin,
            "destination_locode": dest,
            "hs_code": hs_clean,
            "commodity": row.get("commodity") or row.get("description") or "",
            "incoterms": (row.get("incoterms") or "N/A").upper(),
            "declared_weight_mt": round(weight_mt, 2) if weight_mt is not None else 0.0,
            "invoiced_freight_usd": round(freight_usd, 2) if freight_usd is not None else 0.0,
            "cargo_value_usd": round(cargo_usd, 2) if cargo_usd is not None else 0.0,
            "reefer_temp_celsius": temp_val,
            "parse_diagnostics": _build_diagnostics(
                po_ref, hs_clean, origin, dest, weight_mt, freight_usd, cargo_usd, currency, notes
            ),
            "raw_text": raw_text[:6000],
        }

    # PDF or TXT unstructured extraction
    raw_text, _pages = extract_text_from_bytes(filename, content)
    if not raw_text:
        raise ValueError(f"Could not extract readable text from '{filename}'.")

    language = _detect_language(raw_text)
    doc_type = _detect_doc_type(raw_text, filename)
    currency = _detect_currency(raw_text)

    po_ref = _first_match(
        [
            r"(?:PO\s*(?:Reference|Number|No\.?|Ref)|Purchase\s*Order|Order\s*Ref|Pedido\s*de\s*Compra|Bon\s*de\s*Commande)\s*[:#-]?\s*([A-Z0-9][A-Z0-9-]{4,30})",
            r"\b(PO-[A-Z0-9]{2,6}-\d{4}-\d{2,6})\b",
        ],
        raw_text,
    )

    container = _first_match(
        [
            r"(?:Container\s*(?:No\.?|Number)?|CNTR|Equipment\s*No\.?|Contentor|Conteneur)\s*[:#-]?\s*([A-Z]{4}\s?\d{6}[- ]?\d)",
            r"\b([A-Z]{4}\s?\d{6}[- ]?\d)\b",
        ],
        raw_text,
    )

    carrier = _first_match(
        [r"(?:Carrier|Shipping\s*Line|Transportadora|Armateur)\s*[:\-]\s*([^\n]+)"],
        raw_text,
    )

    vessel = _first_match(
        [r"(?:Vessel\s*(?:/\s*Voyage)?|Navio|Navire)\s*[:\-]\s*([^\n]+)"],
        raw_text,
    )

    shipper = _first_match(
        [r"(?:Shipper|Exporter|Consignor|Seller|Exportador|Exp[eé]diteur)\s*[:\-]\s*([^\n]+)"],
        raw_text,
    )

    origin_locode = _first_match(
        [
            r"(?:Port\s*of\s*Loading|Loading\s*Port|Porto\s*de\s*Embarque|Port\s*d['’\s]*Embarquement|Origin\s*Port|POL)[^\n]*?\(([A-Z]{5})\)",
            r"(?:Origin\s*LOCODE|POL\s*(?:Code)?|Port\s*of\s*Loading)\s*[:\-]\s*(?:[^\n]*?\b)?([A-Z]{5})\b",
        ],
        raw_text,
    )

    dest_locode = _first_match(
        [
            r"(?:Port\s*of\s*Discharge|Discharge\s*Port|Porto\s*de\s*Descarga|Port\s*de\s*D[eé]chargement|Destination\s*Port|POD)[^\n]*?\(([A-Z]{5})\)",
            r"(?:Destination\s*LOCODE|POD\s*(?:Code)?|Port\s*of\s*Discharge)\s*[:\-]\s*(?:[^\n]*?\b)?([A-Z]{5})\b",
        ],
        raw_text,
    )

    hs_raw = _first_match(
        [r"(?:HS\s*(?:Tariff\s*)?Code|HTS(?:\s*Code)?|HSN(?:\s*Code)?|NCM\s*/?\s*HS|NCM|Code\s*SH|Tariff\s*Code)\s*[:#-]?\s*(\d{4}(?:\.?\d{2}){1,3})"],
        raw_text,
    )
    hs_code = "".join(ch for ch in (hs_raw or "") if ch.isdigit())[:6]

    commodity = _first_match(
        [r"(?:Commodity|Description\s*of\s*Goods|Goods\s*Description|Product|Mercadoria|Marchandise)\s*[:\-]\s*([^\n]+)"],
        raw_text,
    )

    incoterms = _first_match(
        [r"(?:Incoterms?)\s*[:\-]\s*(CIF|CFR|FOB|FCA|DDP|EXW|DAP|CPT)"],
        raw_text,
    )

    # Weight extraction (supports MT, KG, and LBS + EU decimals)
    weight_mt: Optional[float] = None
    m_mt = re.search(
        r"(?:Gross\s*Weight|Declared\s*Weight|Total\s*Weight|Peso\s*Bruto|Poids\s*Brut)\s*[:\-]\s*([\d,\.]+)\s*(MT|Metric\s*Tons?|Toneladas|Tonnes?)",
        raw_text,
        flags=re.IGNORECASE,
    )
    if m_mt:
        weight_mt = _parse_float(m_mt.group(1))
    else:
        m_kg = re.search(
            r"(?:Gross\s*Weight|Declared\s*Weight|Total\s*Weight|Peso\s*Bruto|Poids\s*Brut)\s*[:\-]\s*([\d,\.]+)\s*(KG|Kilograms?)",
            raw_text,
            flags=re.IGNORECASE,
        )
        if m_kg:
            weight_mt, w_notes = _parse_weight_value(m_kg.group(1), "kg")
            notes.extend(w_notes)
        else:
            m_lbs = re.search(
                r"(?:Gross\s*Weight|Declared\s*Weight|Total\s*Weight|Peso\s*Bruto|Poids\s*Brut)\s*[:\-]\s*([\d,\.]+)\s*(LBS?|Pounds?)",
                raw_text,
                flags=re.IGNORECASE,
            )
            if m_lbs:
                weight_mt, w_notes = _parse_weight_value(m_lbs.group(1), "lbs")
                notes.extend(w_notes)

    freight_str = _first_match(
        [r"(?:Total\s*Ocean\s*Freight|Ocean\s*Freight\s*(?:Invoiced|Charges?)?|Sea\s*Freight|Freight\s*Charges?|Frete\s*Mar[ií]timo|Fret\s*Maritime)\s*[:\-]\s*(?:US\$|USD|EUR|GBP|INR|\$|€|£|₹)?\s*([\d,\.]+)"],
        raw_text,
    )
    freight_usd = _parse_float(freight_str)

    cargo_str = _first_match(
        [r"(?:Cargo\s*Value|FOB\s*Value|CIF\s*Value|Invoice\s*Value|Total\s*Invoice\s*Amount|Total\s*Amount|Valor\s*(?:FOB|CIF|Mercadoria)|Valeur\s*Marchandise)\s*[:\-]\s*(?:US\$|USD|EUR|GBP|INR|\$|€|£|₹)?\s*([\d,\.]+)"],
        raw_text,
    )
    cargo_usd = _parse_float(cargo_str)

    # Temperature extraction (supports °C and °F -> °C)
    temp_c: Optional[float] = None
    m_tc = re.search(
        r"(?:Reefer\s*Temp(?:erature)?|Container\s*Temp(?:erature)?|Temperatura\s*Reefer|Temp[eé]rature\s*Conteneur)\s*[:\-]\s*([-+]?\d+(?:[.,]\d+)?)\s*(?:°|deg)?\s*C\b",
        raw_text,
        flags=re.IGNORECASE,
    )
    if m_tc:
        temp_c = _parse_float(m_tc.group(1))
    else:
        m_tf = re.search(
            r"(?:Reefer\s*Temp(?:erature)?|Container\s*Temp(?:erature)?)\s*[:\-]\s*([-+]?\d+(?:[.,]\d+)?)\s*(?:°|deg)?\s*F\b",
            raw_text,
            flags=re.IGNORECASE,
        )
        if m_tf:
            tf = _parse_float(m_tf.group(1))
            if tf is not None:
                temp_c = round((tf - 32.0) * 5.0 / 9.0, 1)
                notes.append(f"Converted temperature {tf}°F to {temp_c}°C.")

    container_clean = (container or "UNSPECIFIED").upper()
    return {
        "filename": filename,
        "doc_type": doc_type,
        "language": language,
        "po_reference": (po_ref or "").upper(),
        "container_number": container_clean,
        "container_iso6346": validate_iso6346_container(container_clean),
        "carrier": carrier or "Unspecified Carrier",
        "vessel_name": vessel or "N/A",
        "shipper": shipper or "Unspecified Shipper",
        "origin_locode": (origin_locode or "").upper(),
        "destination_locode": (dest_locode or "").upper(),
        "hs_code": hs_code,
        "commodity": commodity or "Unspecified Cargo",
        "incoterms": (incoterms or "N/A").upper(),
        "declared_weight_mt": round(weight_mt, 2) if weight_mt is not None else 0.0,
        "invoiced_freight_usd": round(freight_usd, 2) if freight_usd is not None else 0.0,
        "cargo_value_usd": round(cargo_usd, 2) if cargo_usd is not None else 0.0,
        "reefer_temp_celsius": temp_c,
        "parse_diagnostics": _build_diagnostics(
            (po_ref or "").upper(),
            hs_code,
            (origin_locode or "").upper(),
            (dest_locode or "").upper(),
            weight_mt,
            freight_usd,
            cargo_usd,
            currency,
            notes,
        ),
        "raw_text": raw_text[:6000],
    }
