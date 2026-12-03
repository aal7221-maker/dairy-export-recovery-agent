"""Deterministic rules: identifiers, certificate lead time, GTIN evidence, business days."""

from datetime import date

from dera.bizdays import add_business_days, make_holidays, subtract_business_days
from dera.models import Record
from dera.rules import Ctx, check_certificate_timing, check_gtin, check_identifiers

HOLIDAYS = make_holidays(["2026-12-25", "2027-01-01"])


def rec(record_type, data, record_id="R", version=1, effective_at="2026-12-01"):
    return Record(record_id, version, record_type, "test", effective_at, {}, data)


def ctx_with(*records, now=date(2026, 12, 3)):
    grouped = {}
    for r in records:
        grouped.setdefault(r.type, []).append(r)
    return Ctx(now=now, holidays=HOLIDAYS, records=grouped)


def test_business_days_skip_weekends_and_holidays():
    assert add_business_days(date(2026, 12, 24), 1, HOLIDAYS) == date(2026, 12, 28)  # skips Christmas + weekend
    assert subtract_business_days(date(2027, 1, 4), 1, HOLIDAYS) == date(2026, 12, 31)


IDENT_RECORDS = dict(
    registry=rec(
        "plant_registry",
        {"plants": {"P-1": {"establishment_number": "EST-1"}, "P-2": {"establishment_number": "EST-2"}}},
        "PLANTS",
        3,
    ),
    label=rec("label_artwork", {"establishment_number": "EST-1"}, "LBL", 4),
    xlist=rec(
        "export_list", {"destination": "CL", "snapshot_date": "2026-11-15", "establishments": ["EST-1"]}, "XL", 1
    ),
)


def test_mismatched_identifiers_are_flagged_with_versioned_evidence():
    prod = rec("production_plan", {"plant_id": "P-2"}, "PP", 2)
    findings = {f.code: f for f in check_identifiers(ctx_with(prod, *IDENT_RECORDS.values()))}
    assert {"LABEL_PLANT_MISMATCH", "PLANT_NOT_ON_EXPORT_LIST"} <= set(findings)
    mismatch = findings["LABEL_PLANT_MISMATCH"]
    assert mismatch.severity == "critical" and mismatch.hold
    refs = {(e.record_id, e.version, e.field) for e in mismatch.evidence}
    assert ("PP", 2, "plant_id") in refs and ("LBL", 4, "establishment_number") in refs


def test_matching_identifiers_raise_nothing():
    prod = rec("production_plan", {"plant_id": "P-1"}, "PP", 1)
    assert check_identifiers(ctx_with(prod, *IDENT_RECORDS.values())) == []


CERT_BASE = (
    rec("shipment_plan", {"etd": "2026-12-15", "sailings": ["2026-12-15"]}, "SHP"),
    rec(
        "lead_times",
        {"cert_prep_bd": 1, "cert_agency_bd": 5, "cert_submit_after_pack": True, "film_to_pack_bd": 2},
        "LT",
    ),
)


def test_insufficient_certificate_lead_time():
    cert = rec("certificate_request", {"status": "not_started", "planned_submit_date": "2026-12-09"}, "CR", 2)
    [finding] = check_certificate_timing(ctx_with(cert, *CERT_BASE))
    assert finding.code == "CERT_LEAD_TIME_INSUFFICIENT"
    assert "2026-12-16" in finding.detail  # Dec 9 + 5 business days
    assert "2026-12-07" in finding.detail  # latest submission for a Dec 15 departure


def test_sufficient_certificate_lead_time_passes():
    cert = rec("certificate_request", {"status": "submitted", "submitted_date": "2026-12-04"}, "CR", 3)
    assert check_certificate_timing(ctx_with(cert, *CERT_BASE)) == []


def test_missing_certificate_date_is_reported_not_guessed():
    cert = rec("certificate_request", {"status": "not_started", "planned_submit_date": None}, "CR", 1)
    [finding] = check_certificate_timing(ctx_with(cert, *CERT_BASE))
    assert finding.code == "MISSING_EVIDENCE" and finding.needs_human


def change(**overrides):
    data = {
        "net_content_changed": False,
        "dimension_change_pct": 0,
        "primary_brand_changed": False,
        "certification_marks_changed": False,
    }
    return rec("change_request", {**data, **overrides}, "CHG")


def test_gtin_unknown_attribute_is_missing_evidence():
    [finding] = check_gtin(ctx_with(change(certification_marks_changed=None)))
    assert finding.code == "GTIN_IMPACT_UNDETERMINED" and finding.needs_human


def test_gtin_rule_triggers_on_certification_mark_or_large_dimension_change():
    assert check_gtin(ctx_with(change(certification_marks_changed=True)))[0].code == "NEW_GTIN_REQUIRED"
    assert check_gtin(ctx_with(change(dimension_change_pct=25)))[0].code == "NEW_GTIN_REQUIRED"
    assert check_gtin(ctx_with(change(dimension_change_pct=20))) == []
