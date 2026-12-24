"""Report ingestion: PDF text (OCR fallback) -> normalised tradeline schema."""
import io, re, datetime as dt
import pdfplumber

MAX_BYTES = 5 * 1024 * 1024
TYPES = ["credit_card", "secured_card", "personal_loan", "home_loan", "auto_loan", "education_loan", "gold_loan", "other"]
STATUSES = ["active", "closed", "settled", "written_off"]
CARDS = ("credit_card", "secured_card")
NUM = ("balance", "limit", "emi", "overdue", "dpd", "due_day", "statement_day", "apr")
FIELDS = ["lender", "last4", "type", "opened", "status", "balance", "limit", "emi", "overdue", "dpd",
          "due_day", "statement_day", "apr", "ownership", "date_reported", "dispute_status"]
LABELS = {
    "lender": "lender", "member name": "lender", "account number": "last4", "account type": "type",
    "date opened": "opened", "status": "status", "current balance": "balance", "credit limit": "limit",
    "sanctioned amount": "limit", "emi": "emi", "amount overdue": "overdue", "days past due": "dpd",
    "due day": "due_day", "statement day": "statement_day", "interest rate": "apr", "ownership": "ownership",
    "date reported": "date_reported", "dispute status": "dispute_status", "payment history": "history",
}

class ParseError(Exception):
    pass

def number(v):
    s = re.sub(r"[^\d.]", "", str(v or "").replace("Rs.", ""))
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0

def iso(v):
    v = str(v or "").strip()
    for f in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y"):
        try:
            return dt.datetime.strptime(v, f).date().isoformat()
        except ValueError:
            pass
    return ""

def normalise(raw, idx=0):
    a = {k: raw.get(k, "") for k in FIELDS}
    a["lender"] = str(a["lender"]).strip() or "Unknown lender"
    a["last4"] = re.sub(r"\W", "", str(a["last4"]))[-4:]
    for key, allowed, default in (("type", TYPES, "other"), ("status", STATUSES, "active"),
                                  ("ownership", ["individual", "joint", "not_mine"], "individual"),
                                  ("dispute_status", ["none", "pending", "resolved"], "none")):
        v = str(a[key]).strip().lower().replace(" ", "_").replace("-", "_")
        a[key] = v if v in allowed else default
    for k in NUM:
        a[k] = max(0.0, number(a[k]))
    for k in ("dpd", "due_day", "statement_day"):
        a[k] = int(a[k])
    a["opened"], a["date_reported"] = iso(a["opened"]), iso(a["date_reported"])
    h = raw.get("history", "")
    a["history"] = [int(x) for x in re.findall(r"\d+", str(h))] if isinstance(h, str) else list(h)
    a["id"] = raw.get("id") or f"TL-{a['lender'][:5].upper().strip()}-{a['last4'] or idx}"
    return a

def extract_text(data: bytes):
    """Returns (text, used_ocr)."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if len(pdf.pages) > 20:
            raise ParseError("PDF has more than 20 pages")
        text = "\n".join(p.extract_text() or "" for p in pdf.pages)
    if len(text.strip()) > 40:
        return text, False
    import pytesseract
    from pdf2image import convert_from_bytes
    return "\n".join(pytesseract.image_to_string(p) for p in convert_from_bytes(data, dpi=200)), True

def parse_text(text):
    report = {"as_of": "", "bureau": "", "score": None, "personal": {}, "accounts": [], "enquiries": []}
    raw, current = [], None
    for line in text.splitlines():
        line = line.strip()
        if re.fullmatch(r"account \d+", line, re.I):
            current = {}
            raw.append(current)
            continue
        key, sep, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep:
            continue
        if key == "report date":
            report["as_of"] = iso(value)
        elif key == "bureau":
            report["bureau"] = value
        elif key == "score":
            report["score"] = int(number(value)) or None
        elif key == "name":
            report["personal"]["name"] = value
        elif key == "enquiry":
            date, _, lender = value.partition(" ")
            if iso(date):
                report["enquiries"].append({"date": iso(date), "lender": lender.strip()})
        elif current is not None and key in LABELS:
            current[LABELS[key]] = value
    report["accounts"] = [normalise(a, i) for i, a in enumerate(raw)]
    return report

def tables_to_raw(tables):
    """Bureau PDFs often hold accounts in tables. A header row with 3+ known labels gives one account per row;
    a two-column table of label/value pairs gives one account."""
    raw = []
    for t in tables:
        rows = [[(c or "").strip() for c in r] for r in t if r and any(r)]
        if len(rows) < 2:
            continue
        head = [h.lower() for h in rows[0]]
        if sum(h in LABELS for h in head) >= 3:
            for r in rows[1:]:
                raw.append({LABELS[h]: v for h, v in zip(head, r) if h in LABELS})
        elif all(len(r) == 2 for r in rows) and sum(r[0].lower() in LABELS for r in rows) >= 3:
            raw.append({LABELS[r[0].lower()]: r[1] for r in rows if r[0].lower() in LABELS})
    return raw

def extract_tables(data: bytes):
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [t for p in pdf.pages[:20] for t in p.extract_tables()]

def parse_pdf(data: bytes):
    if not data.startswith(b"%PDF"):
        raise ParseError("File is not a PDF")
    if len(data) > MAX_BYTES:
        raise ParseError("PDF is larger than 5 MB")
    try:
        text, used_ocr = extract_text(data)
    except ParseError:
        raise
    except Exception as e:
        raise ParseError("Could not read this PDF") from e
    report = parse_text(text)
    if not report["accounts"]:
        try:
            raw = tables_to_raw(extract_tables(data))
        except Exception:
            raw = []
        report["accounts"] = [normalise(a, i) for i, a in enumerate(raw)]
    if not report["accounts"]:
        from . import adapters
        extracted = adapters.llm_extract(text)
        if extracted:
            report = extracted
    if not report["accounts"]:
        raise ParseError("No accounts found in this report layout")
    report["ocr"] = used_ocr
    return report
