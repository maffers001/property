"""Set Starling legs of same-day 4040 transfer pairs to Interbank in checked files."""

from __future__ import annotations

import csv
import re
import shutil
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

import pandas as pd

ROOT = Path(r"c:\Work\Mat\property")
CHECKED = ROOT / "data" / "property" / "checked"
PAIRS = ROOT / "data" / "property" / "review" / "starling_to_4040_pairs.xlsx"
BACKUP = CHECKED / "backups" / "starling_4040_20261128"

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
EXCEL_EPOCH = datetime(1899, 12, 30)
CELL_RE = re.compile(r'<c r="([A-Z]+\d+)"(?:\s[^>]*)?>.*?</c>|<c r="([A-Z]+\d+)"(?:\s[^>]*)?/>')


def norm(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return re.sub(r"\s+", " ", str(value).strip().lower())


def excel_serial(iso_date: str) -> int:
    return (datetime.strptime(iso_date[:10], "%Y-%m-%d") - EXCEL_EPOCH).days


def shared_strings(xml_bytes: bytes) -> list[str]:
    root = ET.fromstring(xml_bytes)
    strings = []
    for si in root.findall("m:si", NS):
        texts = [t.text or "" for t in si.findall(".//m:t", NS)]
        strings.append("".join(texts))
    return strings


def col_of(ref: str) -> str:
    return "".join(ch for ch in ref if ch.isalpha())


def parse_sheet(xml: str, strings: list[str]):
    root = ET.fromstring(xml.encode("utf-8"))
    rows = []
    for row in root.findall("m:sheetData/m:row", NS):
        values = {}
        refs = {}
        for cell in row.findall("m:c", NS):
            ref = cell.get("r")
            letter = col_of(ref)
            node = cell.find("m:v", NS)
            raw = node.text if node is not None else ""
            if cell.get("t") == "s" and raw != "":
                value = strings[int(raw)]
            else:
                value = raw
            values[letter] = value
            refs[letter] = ref
        rows.append({"n": int(row.get("r")), "values": values, "refs": refs})
    return rows


def header_map(rows) -> dict[str, str]:
    header = rows[0]["values"]
    return {name: letter for letter, name in header.items()}


def sheet_xml_name(zf: zipfile.ZipFile) -> str:
    names = [n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]
    # Data is the first worksheet in these files.
    return sorted(names, key=lambda n: int(re.search(r"(\d+)", n).group(1)))[0]


def plan_month(path: Path, month_pairs: pd.DataFrame) -> list[dict]:
    with zipfile.ZipFile(path) as zf:
        strings = shared_strings(zf.read("xl/sharedStrings.xml"))
        sheet_name = sheet_xml_name(zf)
        xml = zf.read(sheet_name).decode("utf-8")
    if "Interbank" not in strings:
        raise RuntimeError(f"{path.name}: shared string Interbank is missing")
    rows = parse_sheet(xml, strings)
    cols = header_map(rows)
    for needed in ("Date", "Account", "Amount", "Memo", "Cat", "Subcat"):
        if needed not in cols:
            raise RuntimeError(f"{path.name}: missing column {needed}")
    interbank_idx = strings.index("Interbank")
    used = set()
    edits = []
    for _, pair in month_pairs.iterrows():
        serial = excel_serial(str(pair["Date"]))
        amount = round(-float(pair["Amount"]), 2)
        ref = norm(pair["Reference"])
        counterparty = norm(pair["Starling counterparty"]) if "Starling counterparty" in pair.index else ""
        matches = []
        for row in rows[1:]:
            if row["n"] in used:
                continue
            values = row["values"]
            try:
                row_amount = round(float(values.get(cols["Amount"], "")), 2)
                row_serial = int(float(values.get(cols["Date"], "")))
            except ValueError:
                continue
            account = str(values.get(cols["Account"], ""))
            memo = norm(values.get(cols["Memo"], ""))
            if (
                row_serial == serial
                and account.endswith("00558156")
                and row_amount == amount
                and ref in memo
                and (not counterparty or counterparty in memo)
            ):
                matches.append(row)
        personal = [
            row for row in matches
            if str(row["values"].get(cols["Cat"], "")) == "PersonalExpense"
        ]
        match = personal[0] if personal else (matches[0] if matches else None)
        if match is None:
            raise RuntimeError(
                f"{path.name}: no Starling row for {pair['Date']} {pair['Amount']} ref {pair['Reference']}"
            )
        used.add(match["n"])
        cat = str(match["values"].get(cols["Cat"], ""))
        subcat = str(match["values"].get(cols["Subcat"], "") or "")
        if cat == "Interbank" and subcat == "":
            continue
        if cat != "PersonalExpense":
            raise RuntimeError(
                f"{path.name} row {match['n']}: expected PersonalExpense, found {cat!r}"
            )
        edits.append({
            "row": match["n"],
            "cat_ref": match["refs"][cols["Cat"]],
            "subcat_ref": match["refs"].get(cols["Subcat"]),
            "interbank_idx": interbank_idx,
            "old_subcat": subcat,
            "memo": match["values"].get(cols["Memo"], ""),
            "date": str(pair["Date"])[:10],
            "amount": float(pair["Amount"]),
            "reference": pair["Reference"],
        })
    return edits


def apply_edits(xml: str, edits: list[dict]) -> str:
    for edit in edits:
        cat_ref = edit["cat_ref"]
        pattern = re.compile(rf'<c r="{cat_ref}"([^>]*)>(.*?)</c>')
        found = pattern.search(xml)
        if not found:
            raise RuntimeError(f"Cat cell {cat_ref} not found")
        attrs, inner = found.group(1), found.group(2)
        if 't="s"' not in attrs:
            raise RuntimeError(f"Cat cell {cat_ref} is not a shared string")
        new_inner = re.sub(r"<v>\d+</v>", f'<v>{edit["interbank_idx"]}</v>', inner, count=1)
        xml = xml[:found.start()] + f'<c r="{cat_ref}"{attrs}>{new_inner}</c>' + xml[found.end():]
        sub_ref = edit["subcat_ref"]
        if sub_ref and edit["old_subcat"]:
            sub_pattern = re.compile(rf'<c r="{sub_ref}"(?:\s[^>]*)?>.*?</c>')
            xml, n = sub_pattern.subn("", xml, count=1)
            if n != 1:
                raise RuntimeError(f"Subcat cell {sub_ref} not found")
    return xml


def write_sheet(path: Path, sheet_name: str, xml: str) -> None:
    tmp = path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(tmp, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == sheet_name:
                data = xml.encode("utf-8")
            zout.writestr(item, data)
    tmp.replace(path)


def update_csv(path: Path, month_pairs: pd.DataFrame) -> int:
    if not path.exists():
        return 0
    raw = path.read_bytes()
    encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    lineterminator = "\r\n" if b"\r\n" in raw else "\n"
    with path.open(newline="", encoding=encoding) as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        rows = list(reader)
    if not fieldnames or "Cat" not in fieldnames:
        raise RuntimeError(f"{path.name}: unexpected csv headers {fieldnames}")
    used = set()
    changed = 0
    for _, pair in month_pairs.iterrows():
        ref = norm(pair["Reference"])
        amount = round(-float(pair["Amount"]), 2)
        date = str(pair["Date"])[:10]
        match_i = None
        for i, row in enumerate(rows):
            if i in used:
                continue
            try:
                row_amount = round(float(row["Amount"]), 2)
            except ValueError:
                continue
            if (
                str(row["Date"])[:10] == date
                and str(row["Account"]).endswith("00558156")
                and row_amount == amount
                and ref in norm(row["Memo"])
            ):
                match_i = i
                break
        if match_i is None:
            raise RuntimeError(f"{path.name}: csv row missing for {date} {pair['Amount']} {pair['Reference']}")
        used.add(match_i)
        if rows[match_i]["Cat"] != "PersonalExpense":
            raise RuntimeError(f"{path.name}: csv Cat is {rows[match_i]['Cat']!r}")
        rows[match_i]["Cat"] = "Interbank"
        rows[match_i]["Subcat"] = ""
        changed += 1
    with path.open("w", newline="", encoding=encoding) as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator=lineterminator)
        writer.writeheader()
        writer.writerows(rows)
    return changed


def verify(path: Path, edits: list[dict]) -> None:
    with zipfile.ZipFile(path) as zf:
        strings = shared_strings(zf.read("xl/sharedStrings.xml"))
        xml = zf.read(sheet_xml_name(zf)).decode("utf-8")
    rows = {row["n"]: row for row in parse_sheet(xml, strings)}
    for edit in edits:
        row = rows[edit["row"]]
        # Cat column letter is the letters of cat_ref
        cat_letter = col_of(edit["cat_ref"])
        sub_letter = col_of(edit["subcat_ref"]) if edit["subcat_ref"] else None
        cat = row["values"].get(cat_letter, "")
        sub = row["values"].get(sub_letter, "") if sub_letter else ""
        if cat != "Interbank" or sub not in ("", None):
            raise RuntimeError(f"{path.name} row {edit['row']}: after edit Cat={cat!r} Subcat={sub!r}")


def main(sheet: str = "Same-day pairs", backup: Path = BACKUP):
    pairs = pd.read_excel(PAIRS, sheet_name=sheet)
    if "Date" not in pairs.columns and "Starling date" in pairs.columns:
        pairs = pairs.rename(columns={"Starling date": "Date"})
    print(f"{sheet}: {len(pairs)}")
    print("4040 cats", pairs["4040 Cat"].value_counts(dropna=False).to_dict())
    print("4040 subcats nonempty", int(pairs["4040 Subcat"].fillna("").astype(str).str.strip().ne("").sum()))

    planned = {}
    for month, group in pairs.groupby("Month", sort=False):
        path = CHECKED / f"{month}_codedAndCategorised.xlsx"
        planned[month] = (path, plan_month(path, group))
        print(f"planned {month}: {len(planned[month][1])}")

    backup.mkdir(parents=True, exist_ok=True)
    for month, (path, edits) in planned.items():
        if not edits:
            print(f"already updated {month}")
            continue
        shutil.copy2(path, backup / path.name)
        with zipfile.ZipFile(path) as zf:
            sheet_name = sheet_xml_name(zf)
            xml = zf.read(sheet_name).decode("utf-8")
        xml = apply_edits(xml, edits)
        write_sheet(path, sheet_name, xml)
        verify(path, edits)
        print(f"updated {month}: {len(edits)} xlsx rows")

    print("done")


WITHIN_TWO = pd.DataFrame([
    ("JAN2025", "2025-01-18", 100, "food", "Ivana  VALENTINO"),
    ("MAY2025", "2025-05-10", 50, "trf", "Ivana  VALENTINO"),
    ("AUG2025", "2025-08-02", 100, "food", "Ivana  VALENTINO"),
    ("AUG2025", "2025-08-09", 400, "food", "Ivana  VALENTINO"),
    ("OCT2025", "2025-10-18", 100, "food", "Ivana  VALENTINO"),
    ("NOV2025", "2025-11-22", 100, "food", "Ivana  VALENTINO"),
    ("FEB2026", "2026-02-14", 100, "food", "Ivana  VALENTINO"),
    ("AUG2026", "2026-08-15", 100, "admin", "Ivana  VALENTINO"),
    ("AUG2026", "2026-08-15", 100, "admin", "Ivana  VALENTINO"),
], columns=["Month", "Date", "Amount", "Reference", "Starling counterparty"])


def apply_frame(pairs: pd.DataFrame, backup: Path) -> None:
    print(f"pairs {len(pairs)}")
    planned = {}
    for month, group in pairs.groupby("Month", sort=False):
        path = CHECKED / f"{month}_codedAndCategorised.xlsx"
        planned[month] = (path, plan_month(path, group))
        print(f"planned {month}: {len(planned[month][1])}")
    backup.mkdir(parents=True, exist_ok=True)
    for month, (path, edits) in planned.items():
        if not edits:
            print(f"already updated {month}")
            continue
        shutil.copy2(path, backup / path.name)
        with zipfile.ZipFile(path) as zf:
            sheet_name = sheet_xml_name(zf)
            xml = zf.read(sheet_name).decode("utf-8")
        xml = apply_edits(xml, edits)
        write_sheet(path, sheet_name, xml)
        verify(path, edits)
        print(f"updated {month}: {len(edits)} xlsx rows")
    print("done")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "off-by-one":
        main(
            "Off by one day",
            CHECKED / "backups" / "starling_4040_offbyone_20261128",
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "within-2":
        apply_frame(WITHIN_TWO, CHECKED / "backups" / "starling_4040_within2_20261128")
    else:
        main()
