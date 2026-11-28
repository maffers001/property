"""Report Starling -> 4040 same-day transfer pairs for review. Does not edit checked files."""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

ROOT = Path(r"c:\Work\Mat\property")
BANK = ROOT / "data" / "property" / "bank-download"
CHECKED = ROOT / "data" / "property" / "checked"
OUT = ROOT / "data" / "property" / "review" / "starling_to_4040_pairs.xlsx"

STARLING_ACCT = "60-83-71 00558156"
ACCT_4040 = "20-74-09 40406538"

# Barclays truncates the payer and puts the Starling reference before BGC.
COMPANY_REF = re.compile(
    r"rsa\s+capital\s+limit\w*\s+(.+?)\s+bgc",
    re.IGNORECASE,
)


def read_csv(path: Path, **kwargs) -> pd.DataFrame:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return pd.read_csv(path, encoding=encoding, **kwargs)
        except UnicodeDecodeError:
            continue
    return pd.read_csv(path, encoding="latin-1", encoding_errors="replace", **kwargs)


def norm_ref(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def extract_4040_ref(memo: str) -> str:
    match = COMPANY_REF.search(re.sub(r"\s+", " ", str(memo or "")))
    return norm_ref(match.group(1)) if match else ""


def month_keys():
    for ts in pd.date_range("2025-01-01", "2026-10-01", freq="MS"):
        yield ts.strftime("%b").upper() + ts.strftime("%Y"), ts.strftime("%Y-%m")


def load_checked(month_str: str) -> pd.DataFrame:
    xlsx = CHECKED / f"{month_str}_codedAndCategorised.xlsx"
    csv = CHECKED / f"{month_str}_codedAndCategorised.csv"
    if xlsx.exists():
        df = pd.read_excel(xlsx, index_col=0, parse_dates=True, engine="openpyxl")
    elif csv.exists():
        df = pd.read_csv(csv, index_col=0, parse_dates=True)
    else:
        return pd.DataFrame()
    df = df.reset_index(drop=False).copy()
    date_col = df.columns[0]
    df["_date"] = pd.to_datetime(df[date_col], errors="coerce").dt.normalize()
    df["_amount"] = pd.to_numeric(df.get("Amount"), errors="coerce").round(2)
    df["_acct"] = df.get("Account", pd.Series(index=df.index, dtype=str)).astype(str)
    df["_memo"] = df.get("Memo", pd.Series(index=df.index, dtype=str)).astype(str)
    df["_used"] = False
    return df


def take_checked(df: pd.DataFrame, date, amount: float, account_suffix: str, reference: str):
    if df.empty:
        return {}
    ref = norm_ref(reference)
    memo_norm = df["_memo"].map(lambda m: norm_ref(m))
    mask = (
        ~df["_used"]
        & (df["_date"] == pd.Timestamp(date).normalize())
        & (df["_amount"] == round(amount, 2))
        & df["_acct"].str.endswith(account_suffix)
        & memo_norm.map(lambda m: bool(ref) and ref in m)
    )
    hits = df.index[mask].tolist()
    if len(hits) == 0:
        return {}
    idx = hits[0]
    df.at[idx, "_used"] = True
    row = df.loc[idx]
    subcat = row["Subcat"] if "Subcat" in df.columns else ""
    cat = row["Cat"] if "Cat" in df.columns else ""
    return {
        "memo": "" if pd.isna(row["_memo"]) else str(row["_memo"]),
        "cat": "" if pd.isna(cat) else str(cat),
        "subcat": "" if pd.isna(subcat) else str(subcat),
    }


def blank_cat(cat: str, subcat: str) -> bool:
    return norm_ref(cat) == "interbank" and norm_ref(subcat) == ""


def suggested(star_cat, star_sub, a40_cat, a40_sub, found_s, found_a) -> str:
    notes = []
    if not found_s:
        notes.append("Starling row not found in checked file")
    elif not blank_cat(star_cat, star_sub):
        notes.append(f"Starling {star_cat or '(blank)'}/{star_sub or '(blank)'} -> Interbank")
    if not found_a:
        notes.append("4040 row not found in checked file")
    elif not blank_cat(a40_cat, a40_sub):
        notes.append(f"4040 {a40_cat or '(blank)'}/{a40_sub or '(blank)'} -> Interbank")
    return "; ".join(notes) if notes else "No change"


def main():
    pairs = []
    off_by_one = []
    unmatched_4040 = []
    notes = []

    for month_str, ym in month_keys():
        star_path = BANK / f"StarlingStatement_{ym}.csv"
        a40_path = BANK / f"BC_4040_{month_str}.csv"
        if not star_path.exists() or not a40_path.exists():
            notes.append(f"{month_str}: missing raw file (starling={star_path.exists()}, 4040={a40_path.exists()})")
            continue

        star = read_csv(star_path, dtype=str).fillna("")
        a40 = read_csv(
            a40_path,
            names=["Number", "Date", "Account", "Amount", "Subcategory", "Memo"],
            skiprows=1,
            dtype=str,
        ).fillna("")

        star["date"] = pd.to_datetime(star["Date"], dayfirst=True, errors="coerce").dt.normalize()
        star["amount"] = pd.to_numeric(star["Amount (GBP)"], errors="coerce").round(2)
        star["ref"] = star["Reference"].map(norm_ref)
        star = star[(star["amount"] < 0) & (star["ref"] != "") & star["date"].notna()].copy()

        a40["date"] = pd.to_datetime(a40["Date"], dayfirst=True, errors="coerce").dt.normalize()
        a40["amount"] = pd.to_numeric(a40["Amount"], errors="coerce").round(2)
        a40["ref"] = a40["Memo"].map(extract_4040_ref)
        a40 = a40[(a40["amount"] > 0) & (a40["ref"] != "") & a40["date"].notna()].copy()
        a40 = a40[a40["Account"].astype(str).str.contains("40406538", na=False)].copy()

        checked = load_checked(month_str)
        if checked.empty:
            notes.append(f"{month_str}: no checked workbook")

        used_star = set()
        used_a40 = set()

        # Same calendar day, equal amount, identical reference.
        for s_idx, s in star.iterrows():
            candidates = a40.index[
                ~a40.index.isin(used_a40)
                & (a40["date"] == s["date"])
                & (a40["amount"] == round(-s["amount"], 2))
                & (a40["ref"] == s["ref"])
            ]
            if len(candidates) == 0:
                continue
            a_idx = candidates[0]
            a = a40.loc[a_idx]
            used_star.add(s_idx)
            used_a40.add(a_idx)
            s_chk = take_checked(checked, s["date"], s["amount"], "00558156", s["ref"])
            a_chk = take_checked(checked, a["date"], a["amount"], "40406538", a["ref"])
            pairs.append({
                "Month": month_str,
                "Date": pd.Timestamp(s["date"]).strftime("%Y-%m-%d"),
                "Amount": round(-s["amount"], 2),
                "Reference": s["Reference"].strip(),
                "Starling counterparty": s["Counter Party"].strip(),
                "Starling type": s["Type"].strip(),
                "Starling checked memo": s_chk.get("memo", ""),
                "Starling Cat": s_chk.get("cat", ""),
                "Starling Subcat": s_chk.get("subcat", ""),
                "Starling in checked": "Y" if s_chk else "N",
                "4040 bank memo": re.sub(r"\s+", " ", a["Memo"]).strip(),
                "4040 checked memo": a_chk.get("memo", ""),
                "4040 Cat": a_chk.get("cat", ""),
                "4040 Subcat": a_chk.get("subcat", ""),
                "4040 in checked": "Y" if a_chk else "N",
                "Both already Interbank": "Y" if (
                    s_chk and a_chk and blank_cat(s_chk.get("cat", ""), s_chk.get("subcat", ""))
                    and blank_cat(a_chk.get("cat", ""), a_chk.get("subcat", ""))
                ) else "N",
                "Suggested change": suggested(
                    s_chk.get("cat", ""), s_chk.get("subcat", ""),
                    a_chk.get("cat", ""), a_chk.get("subcat", ""),
                    bool(s_chk), bool(a_chk),
                ),
            })

        # Leftovers: same ref and amount, dates one day apart. Not proposed for edit.
        for s_idx, s in star.iterrows():
            if s_idx in used_star:
                continue
            candidates = a40.index[
                ~a40.index.isin(used_a40)
                & (a40["amount"] == round(-s["amount"], 2))
                & (a40["ref"] == s["ref"])
                & ((a40["date"] - s["date"]).abs() == pd.Timedelta(days=1))
            ]
            if len(candidates) == 0:
                continue
            a_idx = candidates[0]
            a = a40.loc[a_idx]
            used_star.add(s_idx)
            used_a40.add(a_idx)
            s_chk = take_checked(checked, s["date"], s["amount"], "00558156", s["ref"])
            a_chk = take_checked(checked, a["date"], a["amount"], "40406538", a["ref"])
            off_by_one.append({
                "Month": month_str,
                "Starling date": pd.Timestamp(s["date"]).strftime("%Y-%m-%d"),
                "4040 date": pd.Timestamp(a["date"]).strftime("%Y-%m-%d"),
                "Amount": round(-s["amount"], 2),
                "Reference": s["Reference"].strip(),
                "Starling counterparty": s["Counter Party"].strip(),
                "Starling Cat": s_chk.get("cat", ""),
                "Starling Subcat": s_chk.get("subcat", ""),
                "4040 bank memo": re.sub(r"\s+", " ", a["Memo"]).strip(),
                "4040 Cat": a_chk.get("cat", ""),
                "4040 Subcat": a_chk.get("subcat", ""),
                "Note": "Same reference and amount, but the credit landed the next or previous calendar day. Not included in the same-day pairs.",
            })

        for a_idx, a in a40.iterrows():
            if a_idx in used_a40:
                continue
            same_ref = star[(star["ref"] == a["ref"]) & (star["amount"] == round(-a["amount"], 2))]
            if same_ref.empty:
                nearest = "No Starling debit with this reference and amount in the month"
            else:
                gaps = (same_ref["date"] - a["date"]).abs()
                nearest_idx = gaps.idxmin()
                nearest_row = same_ref.loc[nearest_idx]
                gap_days = int(abs((nearest_row["date"] - a["date"]).days))
                already = ""
                if nearest_idx in used_star:
                    already = ". That debit is already paired to another credit"
                nearest = (
                    f"{pd.Timestamp(nearest_row['date']).strftime('%Y-%m-%d')} "
                    f"{nearest_row['Counter Party'].strip()} ref {nearest_row['Reference'].strip()} "
                    f"({gap_days} day gap){already}"
                )
            unmatched_4040.append({
                "Month": month_str,
                "Date": pd.Timestamp(a["date"]).strftime("%Y-%m-%d"),
                "Amount": a["amount"],
                "Reference": a["ref"],
                "4040 bank memo": re.sub(r"\s+", " ", a["Memo"]).strip(),
                "Nearest Starling debit with same ref and amount": nearest,
            })

    pairs_df = pd.DataFrame(pairs)
    off_df = pd.DataFrame(off_by_one)
    unmatched_df = pd.DataFrame(unmatched_4040)

    if pairs_df.empty:
        summary = pd.DataFrame()
    else:
        summary = (
            pairs_df.assign(
                needs_change=pairs_df["Suggested change"].ne("No change"),
                amount_to_change=lambda d: d["Amount"].where(d["needs_change"], 0),
            )
            .groupby("Month", sort=False)
            .agg(
                pairs=("Amount", "size"),
                amount=("Amount", "sum"),
                already_both_interbank=("Both already Interbank", lambda s: int((s == "Y").sum())),
                needs_change=("needs_change", "sum"),
                amount_needing_change=("amount_to_change", "sum"),
            )
            .reset_index()
        )
        summary.loc["Total"] = {
            "Month": "Total",
            "pairs": int(summary["pairs"].sum()),
            "amount": round(float(summary["amount"].sum()), 2),
            "already_both_interbank": int(summary["already_both_interbank"].sum()),
            "needs_change": int(summary["needs_change"].sum()),
            "amount_needing_change": round(float(summary["amount_needing_change"].sum()), 2),
        }

    how = pd.DataFrame({
        "Rule": [
            "Direction",
            "Same-day pairs",
            "Reference",
            "4040 side",
            "Excluded",
            "Off by one day",
            "Unmatched 4040 credits",
            "Checked categories",
            "This file does not change any checked workbook",
        ],
        "Detail": [
            f"Debit on {STARLING_ACCT}, credit on {ACCT_4040}.",
            "Same calendar date and the same amount.",
            "Starling Reference equals the text on the 4040 memo between the payer name and BGC (case and spacing ignored).",
            "Only credits whose memo is from Rsa Capital Limited, for example 'Rsa Capital Limite food BGC'.",
            "Transfers to 20-53-97 30728691 are not included. Those stay MortgageRefund.",
            "Listed separately. Same reference and amount, credit posted one day either side. Not proposed as pairs.",
            "Company credits on 4040 that had no same-day Starling debit with that reference and amount.",
            "Cat and Subcat are taken from data/property/checked. Suggested change is Interbank with Subcat cleared, on whichever leg is not already that.",
            "Review this file before any edit.",
        ],
    })

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(OUT, engine="openpyxl") as writer:
        how.to_excel(writer, sheet_name="How to read", index=False)
        summary.to_excel(writer, sheet_name="Summary", index=False)
        pairs_df.to_excel(writer, sheet_name="Same-day pairs", index=False)
        off_df.to_excel(writer, sheet_name="Off by one day", index=False)
        unmatched_df.to_excel(writer, sheet_name="Unmatched 4040 credits", index=False)
        if notes:
            pd.DataFrame({"Note": notes}).to_excel(writer, sheet_name="Missing files", index=False)
        for sheet in writer.sheets.values():
            sheet.auto_filter.ref = sheet.dimensions
            sheet.freeze_panes = "A2"
            for col in sheet.columns:
                letter = col[0].column_letter
                width = min(max(len(str(c.value or "")) for c in col) + 2, 60)
                sheet.column_dimensions[letter].width = width

    print(f"Wrote {OUT}")
    print(f"same-day pairs: {len(pairs_df)}")
    print(f"off by one day: {len(off_df)}")
    print(f"unmatched 4040 credits: {len(unmatched_df)}")
    if not summary.empty:
        print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
