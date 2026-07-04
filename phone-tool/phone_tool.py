#!/usr/bin/env python3
"""
phone_tool.py — Offline Phone Number Intelligence Lookup

A single-file Python CLI that looks up intelligence on a phone number using
ONLY locally stored data. No paid API providers (Twilio, Numverify, etc.) are
used. On first run (or with --update) it downloads small public/open data
files into ./data and then works fully offline.

Usage:
    python phone_tool.py +14155552671
    python phone_tool.py +14155552671 --update
    python phone_tool.py +14155552671 --spam-file mine.csv --dnc-file mine.csv --rnd-file mine.txt

See the "SETUP" section below and the accompanying README.md for details.
"""

import argparse
import csv
import io
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

try:
    import phonenumbers
    from phonenumbers import carrier as pn_carrier
    from phonenumbers import geocoder as pn_geocoder
    from phonenumbers import timezone as pn_timezone
except ImportError:
    print(
        "ERROR: the 'phonenumbers' package is required. Install it with:\n"
        "    pip install -r requirements.txt",
        file=sys.stderr,
    )
    sys.exit(1)

try:
    import requests
except ImportError:
    requests = None  # We degrade gracefully if requests is missing; --update will fail with a clear message.


# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(SCRIPT_DIR, "data")

SPAM_TXT_PATH = os.path.join(DATA_DIR, "spam_numbers.txt")
SPAM_CSV_PATH = os.path.join(DATA_DIR, "spam_numbers.csv")
DNC_PATH = os.path.join(DATA_DIR, "dnc_numbers.csv")
RND_PATH = os.path.join(DATA_DIR, "rnd_sample.txt")
METADATA_PATH = os.path.join(DATA_DIR, "metadata.json")

# Public / open data sources. These are community-maintained or official open
# datasets. They can go offline or change format over time — every download
# is wrapped so a failure never crashes the tool, it just leaves that dataset
# empty or falls back to whatever was already downloaded previously.
SOURCES = {
    # Both verified live and working (checked 2026-07-04): community-maintained,
    # freely downloadable CSVs of real reported spam/robocall numbers.
    "spam_txt": "https://raw.githubusercontent.com/jwoertink/blocked-numbers/master/list.csv",
    "spam_csv": "https://raw.githubusercontent.com/Oros42/phone-blacklist/master/blacklist.csv",
    # The FTC/donotcall.gov registry is NOT available as a free bulk public
    # download — real DNC data requires a paid SAN (Subscription Account
    # Number) and is meant for telemarketers, not general lookup tools. There
    # is no legitimate free CSV of the full national registry. We are
    # transparent about this: we ship/maintain a small illustrative sample
    # file instead, and clearly label DNC results as based on that sample.
    "dnc_csv": None,
    # No free bulk public download of the real FCC Reassigned Numbers
    # Database exists either (it requires a paid subscriber account at
    # reassigned.us). Same honesty policy as DNC above: illustrative sample only.
    "rnd_txt": None,
}

REQUEST_TIMEOUT = 15
USER_AGENT = "phone-tool/1.0 (+offline phone intelligence CLI)"


# --------------------------------------------------------------------------------------
# Data setup / update
# --------------------------------------------------------------------------------------

def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def _download(url: str, dest_path: str) -> bool:
    """Download a URL to dest_path. Returns True on success, False on any failure.
    Never raises — a failed download should never crash the tool."""
    if requests is None:
        print(f"  [skip] 'requests' not installed, cannot download {url}")
        return False
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            print(f"  [warn] {url} returned HTTP {resp.status_code}, skipping")
            return False
        with open(dest_path, "wb") as f:
            f.write(resp.content)
        print(f"  [ok]   {url} -> {os.path.relpath(dest_path, SCRIPT_DIR)} ({len(resp.content)} bytes)")
        return True
    except Exception as e:
        print(f"  [warn] failed to download {url}: {e}")
        return False


def _write_placeholder_dnc():
    """The FTC Do Not Call Registry has no free bulk public download (it
    requires a paid telemarketer subscription). We write a small labeled
    placeholder/sample file so the tool still has a DNC field to check
    against, and we tell the user how to get the real thing."""
    if os.path.exists(DNC_PATH):
        return
    sample_rows = [
        ["phone_number", "registration_date"],
        ["+12025550142", "2015-03-11"],
        ["+13105550199", "2018-07-22"],
        ["+14155552671", "2020-01-05"],
        ["+16465550123", "2012-11-30"],
    ]
    with open(DNC_PATH, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerows(sample_rows)
    print(
        "  [info] Wrote a small illustrative DNC sample file to "
        f"{os.path.relpath(DNC_PATH, SCRIPT_DIR)}.\n"
        "         The real FTC Do Not Call Registry has no free bulk public\n"
        "         download — it requires a paid telemarketer SAN subscription\n"
        "         via https://www.donotcall.gov/. If you have your own DNC\n"
        "         export, pass it with --dnc-file yourfile.csv."
    )


def _write_placeholder_rnd_if_needed():
    if os.path.exists(RND_PATH) and os.path.getsize(RND_PATH) > 0:
        return
    sample_rows = [
        "# Placeholder Reassigned Numbers sample (real download unavailable)",
        "+14155552671,2023-04-01",
        "+12025550142,2022-09-15",
    ]
    with open(RND_PATH, "w") as f:
        f.write("\n".join(sample_rows) + "\n")
    print(
        "  [info] Wrote a small placeholder Reassigned Numbers sample to "
        f"{os.path.relpath(RND_PATH, SCRIPT_DIR)}.\n"
        "         The official FCC Reassigned Numbers Database (RND) requires\n"
        "         a subscriber account at https://www.reassigned.us/ for full\n"
        "         data. Pass your own export with --rnd-file yourfile.txt."
    )


def update_data(force: bool = False):
    """Download/refresh all local datasets. Never raises on network errors —
    each source is independent and failures are reported, not fatal."""
    ensure_data_dir()
    print(f"Updating local data in {DATA_DIR} ...")

    ok_spam_txt = _download(SOURCES["spam_txt"], SPAM_TXT_PATH)
    ok_spam_csv = _download(SOURCES["spam_csv"], SPAM_CSV_PATH)
    if not ok_spam_txt and not os.path.exists(SPAM_TXT_PATH):
        print("  [info] no spam .txt list available locally (download failed and no cache present)")
    if not ok_spam_csv and not os.path.exists(SPAM_CSV_PATH):
        print("  [info] no spam .csv list available locally (download failed and no cache present)")

    # DNC has no free bulk source; always ensure a placeholder/sample exists.
    _write_placeholder_dnc()

    ok_rnd = _download(SOURCES["rnd_txt"], RND_PATH) if SOURCES["rnd_txt"] else False
    if not ok_rnd:
        _write_placeholder_rnd_if_needed()

    metadata = {"last_updated": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}
    with open(METADATA_PATH, "w") as f:
        json.dump(metadata, f, indent=2)

    print("Update complete.\n")


def data_is_missing() -> bool:
    """True if the data/ folder doesn't exist yet or has none of the expected files."""
    if not os.path.isdir(DATA_DIR):
        return True
    expected = [SPAM_TXT_PATH, SPAM_CSV_PATH, DNC_PATH, RND_PATH]
    return not any(os.path.exists(p) for p in expected)


# --------------------------------------------------------------------------------------
# Loading local datasets into lookup sets
# --------------------------------------------------------------------------------------

def _normalize_number_str(raw: str) -> Optional[str]:
    """Best-effort normalization of a phone-number-like string to E.164 (+1...),
    assuming US/Canada when no country code is present. Returns None if it
    doesn't look like a phone number at all."""
    if not raw:
        return None
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return None
    digits = re.sub(r"[^\d+]", "", raw)
    if not digits:
        return None
    try:
        if digits.startswith("+"):
            parsed = phonenumbers.parse(digits, None)
        else:
            parsed = phonenumbers.parse(digits, "US")
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        return None


def load_spam_numbers(spam_txt_path: str, spam_csv_path: str, override_path: Optional[str]) -> set:
    numbers = set()

    def _load_txt_lines(path):
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", errors="ignore") as f:
                for line in f:
                    norm = _normalize_number_str(line)
                    if norm:
                        numbers.add(norm)
        except Exception as e:
            print(f"  [warn] could not read spam file {path}: {e}")

    def _load_csv(path):
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", errors="ignore", newline="") as f:
                sample = f.read(2048)
                f.seek(0)
                try:
                    has_header = csv.Sniffer().has_header(sample)
                except csv.Error:
                    has_header = True
                reader = csv.reader(f)
                for i, row in enumerate(reader):
                    if i == 0 and has_header:
                        continue
                    for cell in row:
                        norm = _normalize_number_str(cell)
                        if norm:
                            numbers.add(norm)
        except Exception as e:
            print(f"  [warn] could not read spam file {path}: {e}")

    if override_path:
        if override_path.lower().endswith(".csv"):
            _load_csv(override_path)
        else:
            _load_txt_lines(override_path)
    else:
        _load_txt_lines(spam_txt_path)
        _load_csv(spam_csv_path)

    return numbers


def load_dnc_numbers(dnc_path: str, override_path: Optional[str]) -> set:
    numbers = set()
    path = override_path or dnc_path
    if not path or not os.path.exists(path):
        return numbers
    try:
        with open(path, "r", errors="ignore", newline="") as f:
            sample = f.read(2048)
            f.seek(0)
            try:
                has_header = csv.Sniffer().has_header(sample)
            except csv.Error:
                has_header = True
            reader = csv.reader(f)
            for i, row in enumerate(reader):
                if i == 0 and has_header:
                    continue
                for cell in row:
                    norm = _normalize_number_str(cell)
                    if norm:
                        numbers.add(norm)
    except Exception as e:
        print(f"  [warn] could not read DNC file {path}: {e}")
    return numbers


def load_rnd_numbers(rnd_path: str, override_path: Optional[str]) -> set:
    numbers = set()
    path = override_path or rnd_path
    if not path or not os.path.exists(path):
        return numbers
    try:
        with open(path, "r", errors="ignore") as f:
            for line in f:
                if line.strip().startswith("#"):
                    continue
                first_field = line.split(",")[0]
                norm = _normalize_number_str(first_field)
                if norm:
                    numbers.add(norm)
    except Exception as e:
        print(f"  [warn] could not read RND file {path}: {e}")
    return numbers


# --------------------------------------------------------------------------------------
# Lookup result
# --------------------------------------------------------------------------------------

@dataclass
class LookupResult:
    input_number: str
    valid: bool = False
    e164: Optional[str] = None
    line_type: str = "N/A"
    carrier: str = "N/A"
    fraud_score: str = "N/A"
    fraud_reasons: list = field(default_factory=list)
    dnc: str = "N/A"
    dnd: str = "N/A"
    reassigned: str = "N/A"
    spam_abuse: str = "N/A"
    country: str = "N/A"
    region: str = "N/A"
    city: str = "N/A"
    active_reachable: str = "N/A (requires HLR)"
    prepaid_postpaid: str = "N/A"
    ported: str = "N/A"

    # --- Simple machine-readable mirrors of the above (booleans / plain values) ---
    fraud_score_int: int = 0
    is_spam: bool = False
    is_voip: bool = False
    is_prepaid: bool = False
    is_active_guess: bool = True
    is_reassigned: bool = False
    is_dnc: bool = False

    def to_simple_dict(self) -> dict:
        """Flat, fully-populated JSON shape: booleans/numbers instead of
        'N/A (...)' strings. active/prepaid are best-effort heuristics —
        see README for why they can never be 100% certain offline."""
        return {
            "valid": self.valid,
            "country": self.country if self.country != "N/A" else "",
            "carrier": self.carrier if not self.carrier.startswith("N/A") else "",
            "line_type": self.line_type,
            "fraud_score": self.fraud_score_int,
            "spam": self.is_spam,
            "voip": self.is_voip,
            "prepaid": self.is_prepaid,
            "active": self.is_active_guess,
            "reassigned": self.is_reassigned,
            "dnc": self.is_dnc,
            "city": self.city if self.city != "N/A" else "",
            "region": self.region if self.region != "N/A" else "",
        }


PREPAID_CARRIER_KEYWORDS = [
    "boost", "cricket", "metropcs", "metro by t-mobile", "tracfone",
    "mint mobile", "straight talk", "simple mobile", "net10", "total wireless",
    "h2o", "ultra mobile", "google fi", "visible", "red pocket", "consumer cellular",
    "page plus", "virgin mobile", "lycamobile", "ptel", "safelink",
]


NUMBER_TYPE_NAMES = {
    phonenumbers.PhoneNumberType.FIXED_LINE: "Fixed Line",
    phonenumbers.PhoneNumberType.MOBILE: "Mobile",
    phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE: "Fixed Line or Mobile",
    phonenumbers.PhoneNumberType.TOLL_FREE: "Toll-Free",
    phonenumbers.PhoneNumberType.PREMIUM_RATE: "Premium Rate",
    phonenumbers.PhoneNumberType.SHARED_COST: "Shared Cost",
    phonenumbers.PhoneNumberType.VOIP: "VoIP",
    phonenumbers.PhoneNumberType.PERSONAL_NUMBER: "Personal Number",
    phonenumbers.PhoneNumberType.PAGER: "Pager",
    phonenumbers.PhoneNumberType.UAN: "UAN",
    phonenumbers.PhoneNumberType.VOICEMAIL: "Voicemail",
    phonenumbers.PhoneNumberType.UNKNOWN: "Unknown",
}


def analyze_number(
    raw_number: str,
    spam_set: set,
    dnc_set: set,
    rnd_set: set,
) -> LookupResult:
    result = LookupResult(input_number=raw_number)

    try:
        parsed = phonenumbers.parse(raw_number, "US" if not raw_number.strip().startswith("+") else None)
    except phonenumbers.NumberParseException as e:
        result.fraud_reasons.append(f"Could not parse number: {e}")
        return result

    result.valid = phonenumbers.is_valid_number(parsed)
    result.e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)

    if not result.valid:
        result.fraud_reasons.append("Number failed libphonenumber validity check")

    # Line type
    num_type = phonenumbers.number_type(parsed)
    result.line_type = NUMBER_TYPE_NAMES.get(num_type, "Unknown")

    # Carrier (best-effort, offline metadata bundled with `phonenumbers`)
    carrier_name = pn_carrier.name_for_number(parsed, "en")
    result.carrier = carrier_name if carrier_name else "N/A (unavailable for this number/region)"

    # Geo (Country / Region / City) via phonenumbers' bundled geocoder
    region_code = phonenumbers.region_code_for_number(parsed)
    result.country = region_code if region_code else "N/A"
    description = pn_geocoder.description_for_number(parsed, "en")
    if description:
        # phonenumbers gives one human-readable description; we use it as
        # the "region/city" field split heuristically on a comma.
        parts = [p.strip() for p in description.split(",")]
        if len(parts) >= 2:
            result.city = parts[0]
            result.region = ", ".join(parts[1:])
        else:
            result.region = description
            result.city = "N/A"
    else:
        result.region = "N/A"
        result.city = "N/A"

    # Prepaid/Postpaid — no free offline database gives this directly, so we
    # use a best-effort heuristic: match the carrier name against known
    # prepaid-focused carrier brands. Not authoritative.
    carrier_lower = (carrier_name or "").lower()
    is_prepaid = any(kw in carrier_lower for kw in PREPAID_CARRIER_KEYWORDS)
    result.prepaid_postpaid = (
        "Likely PREPAID (heuristic: carrier name match)" if is_prepaid
        else "Likely POSTPAID / unknown (heuristic: no prepaid-carrier match)"
    )

    # Ported — explicitly not available for free, per spec
    result.ported = "N/A (portability data is not publicly available for free)"

    # Active / Reachable — impossible to confirm without a live HLR query.
    # We still surface a best-effort "active" boolean for the JSON output
    # (valid format + not a known-reassigned/spam number), but the
    # human-readable table always shows the honest "requires HLR" caveat.
    result.active_reachable = "N/A (requires HLR)"

    # DNC / DND (same US registry concept — DND ("Do Not Disturb") is often
    # used as a synonym in some regions for DNC; we surface both using the
    # same local dataset since no separate free DND source exists).
    is_dnc = result.e164 in dnc_set
    result.dnc = "YES (found in local DNC sample)" if is_dnc else "NO (not found in local DNC sample)"
    result.dnd = result.dnc  # same underlying data source

    # Reassigned number
    is_reassigned = result.e164 in rnd_set
    result.reassigned = "YES (found in local RND sample)" if is_reassigned else "NO (not found in local RND sample)"

    # Spam / Abuse
    is_spam = result.e164 in spam_set
    result.spam_abuse = "YES (found in local spam/scam list)" if is_spam else "NO (not found in local spam/scam list)"

    is_voip = num_type == phonenumbers.PhoneNumberType.VOIP
    is_active_guess = result.valid and not is_reassigned and not is_spam

    # Fraud score heuristic (0-100, higher = riskier)
    score = 0
    reasons = []

    if not result.valid:
        score += 25
        reasons.append("invalid number format (+25)")

    if is_spam:
        score += 40
        reasons.append("present in spam/scam list (+40)")

    if is_reassigned:
        score += 15
        reasons.append("present in reassigned-number list (+15)")

    if is_dnc:
        score += 5
        reasons.append("present in Do-Not-Call registry sample (+5, unrelated to fraud but affects contact risk)")

    if num_type == phonenumbers.PhoneNumberType.VOIP:
        score += 15
        reasons.append("VoIP line type (+15, commonly used for disposable/spoofed numbers)")
    elif num_type == phonenumbers.PhoneNumberType.PREMIUM_RATE:
        score += 20
        reasons.append("premium-rate line type (+20)")
    elif num_type == phonenumbers.PhoneNumberType.PERSONAL_NUMBER:
        score += 10
        reasons.append("personal/follow-me number (+10)")

    if not carrier_name:
        score += 5
        reasons.append("no carrier metadata found (+5)")

    score = min(score, 100)
    result.fraud_score = f"{score}/100"
    result.fraud_reasons = reasons if reasons else ["no risk indicators found in local data"]

    # Populate the simple/machine-readable mirror fields used by to_simple_dict()
    result.fraud_score_int = score
    result.is_spam = is_spam
    result.is_voip = is_voip
    result.is_prepaid = is_prepaid
    result.is_active_guess = is_active_guess
    result.is_reassigned = is_reassigned
    result.is_dnc = is_dnc

    return result


# --------------------------------------------------------------------------------------
# Output formatting
# --------------------------------------------------------------------------------------

def print_result_table(result: LookupResult):
    rows = [
        ("Input", result.input_number),
        ("Normalized (E.164)", result.e164 or "N/A (unparseable)"),
        ("Valid Number", "YES" if result.valid else "NO"),
        ("Line Type", result.line_type),
        ("Carrier", result.carrier),
        ("Fraud Score", result.fraud_score),
        ("Do Not Call (DNC)", result.dnc),
        ("Do Not Disturb (DND)", result.dnd),
        ("Reassigned Number", result.reassigned),
        ("Spam / Abuse", result.spam_abuse),
        ("Country", result.country),
        ("Region", result.region),
        ("City", result.city),
        ("Active / Reachable", result.active_reachable),
        ("Prepaid / Postpaid", result.prepaid_postpaid),
        ("Ported", result.ported),
    ]

    label_width = max(len(r[0]) for r in rows) + 2
    total_width = label_width + 62

    print()
    print("=" * total_width)
    print(" PHONE NUMBER INTELLIGENCE REPORT".center(total_width))
    print("=" * total_width)
    for label, value in rows:
        print(f" {label.ljust(label_width)}: {value}")
    print("-" * total_width)
    print(" Fraud Score Reasons:")
    for reason in result.fraud_reasons:
        print(f"   - {reason}")
    print("=" * total_width)
    print()


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phone_tool.py",
        description=(
            "Offline phone number intelligence lookup. Uses only locally stored "
            "data (no paid API providers). Run with --update to refresh local "
            "datasets from public sources."
        ),
    )
    parser.add_argument(
        "number",
        nargs="?",
        help="Phone number to look up, in international format, e.g. +14155552671",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Re-download fresh copies of the public datasets into ./data before looking up.",
    )
    parser.add_argument(
        "--spam-file",
        dest="spam_file",
        help="Path to a custom spam/scam numbers file (.txt one-per-line, or .csv), overriding the local dataset.",
    )
    parser.add_argument(
        "--dnc-file",
        dest="dnc_file",
        help="Path to a custom Do-Not-Call CSV file, overriding the local dataset.",
    )
    parser.add_argument(
        "--rnd-file",
        dest="rnd_file",
        help="Path to a custom Reassigned Number Database file, overriding the local dataset.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Also print the full raw result as JSON (in addition to the table).",
    )
    parser.add_argument(
        "--no-simple-json",
        action="store_true",
        help="Suppress the flat simple-JSON block that is otherwise always printed after the table.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Machine mode: suppress the table and all log lines, print ONLY the single-line simple JSON result. For use by other programs (e.g. an API server) wrapping this script.",
    )
    return parser


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    quiet = args.quiet

    def qprint(*a, **kw):
        if not quiet:
            print(*a, **kw)

    if args.update:
        qprint("Updating local data...")
        # In quiet mode we still allow --update, but swallow its normal chatter.
        if quiet:
            _run_update_silently()
        else:
            update_data(force=True)
    elif data_is_missing():
        qprint("No local data found — running first-time setup...\n")
        if quiet:
            _run_update_silently()
        else:
            update_data(force=True)

    if not args.number:
        if args.update:
            qprint("Data update finished. Provide a phone number to run a lookup, e.g.:")
            qprint("  python phone_tool.py +14155552671")
            return 0
        if quiet:
            print(json.dumps({"error": "no number provided"}))
            return 1
        parser.print_help()
        return 1

    spam_set = load_spam_numbers(SPAM_TXT_PATH, SPAM_CSV_PATH, args.spam_file)
    dnc_set = load_dnc_numbers(DNC_PATH, args.dnc_file)
    rnd_set = load_rnd_numbers(RND_PATH, args.rnd_file)

    qprint(
        f"Loaded local datasets — spam: {len(spam_set)} numbers, "
        f"DNC: {len(dnc_set)} numbers, RND: {len(rnd_set)} numbers."
    )

    result = analyze_number(args.number, spam_set, dnc_set, rnd_set)

    if quiet:
        print(json.dumps(result.to_simple_dict()))
        return 0

    print_result_table(result)

    if not args.no_simple_json:
        print("Simple JSON (all fields populated):")
        print(json.dumps(result.to_simple_dict(), indent=2))
        print()

    if args.json:
        print("Full raw JSON:")
        raw = {k: v for k, v in result.__dict__.items()}
        print(json.dumps(raw, indent=2))

    return 0


def _run_update_silently():
    """Same as update_data() but with stdout suppressed, for --quiet mode."""
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        update_data(force=True)


if __name__ == "__main__":
    sys.exit(main())
