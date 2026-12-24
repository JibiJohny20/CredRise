import io
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table
from core import parser

HEAD = ["Lender", "Account Number", "Account Type", "Date Opened", "Status", "Current Balance", "Credit Limit",
        "Amount Overdue", "Days Past Due"]


def pdf(tables):
    b = io.BytesIO()
    SimpleDocTemplate(b, pagesize=A4).build([Table(t, style=[("GRID", (0, 0), (-1, -1), 1, (0, 0, 0))]) for t in tables])
    return b.getvalue()


def test_columnar_table_parses():
    rows = [HEAD, ["HDFC Bank", "XXXX1234", "credit card", "01-01-2024", "active", "Rs. 42,500", "50,000", "0", "0"],
            ["Bajaj Finance", "XXXX7788", "personal loan", "01-06-2025", "active", "96,000", "150,000", "6,200", "30"]]
    r = parser.parse_pdf(pdf([rows]))
    assert len(r["accounts"]) == 2
    a = r["accounts"][1]
    assert (a["lender"], a["last4"], a["type"], a["overdue"], a["dpd"]) == ("Bajaj Finance", "7788", "personal_loan", 6200.0, 30)
    assert r["accounts"][0]["balance"] == 42500


def test_key_value_table_parses():
    kv = [["Lender", "Axis Bank"], ["Account Number", "4455"], ["Account Type", "credit card"], ["Current Balance", "9,000"]]
    assert parser.parse_pdf(pdf([kv]))["accounts"][0]["lender"] == "Axis Bank"


def test_unknown_layout_fails_cleanly():
    with pytest.raises(parser.ParseError):
        parser.parse_pdf(pdf([[["foo", "bar"], ["1", "2"]]]))


def test_non_pdf_rejected():
    with pytest.raises(parser.ParseError):
        parser.parse_pdf(b"hello")
