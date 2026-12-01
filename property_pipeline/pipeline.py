"""Main pipeline orchestrator: combines import, rule engine, and export."""

import json
import sqlite3
import time
from pathlib import Path

from .config import (
    BANK_DOWNLOAD_DIR, GENERATED_DIR, CHECKED_DIR, REVIEW_DIR, DB_PATH,
)
from .db import init_db, get_db
from .db_backup import MonthAlreadyImported, month_import_counts, snapshot_db
from .importers import load_month_files, month_posted_date_bounds, require_month_files
from .engine import run_engine
from .export import (
    build_output_dataframe, write_xlsx, write_csv,
    write_diagnostic_ddcheck, write_diagnostic_catcheck,
)
from .rules_seed import get_all_rules, get_categories_and_subcategories, PROPERTIES_SEED
from .learned_rules import load_learned_rules


def _backup_if_exists(filepath: Path) -> Path | None:
    """If file exists, rename it to name_bak_YYYYmmdd-HHMMSS.ext before overwrite."""
    filepath = Path(filepath)
    if not filepath.is_file():
        return None
    timestr = time.strftime("%Y%m%d-%H%M%S")
    backup_path = filepath.with_name(f"{filepath.stem}_bak_{timestr}{filepath.suffix}")
    n = 1
    while backup_path.exists():
        backup_path = filepath.with_name(f"{filepath.stem}_bak_{timestr}_{n}{filepath.suffix}")
        n += 1
    try:
        filepath.replace(backup_path)
    except OSError as e:
        raise OSError(
            f"Could not move {filepath.name} aside as {backup_path.name}. "
            "Close the file in Excel if it is open, then retry."
        ) from e
    print(f"Kept previous file as {backup_path}")
    return backup_path


def seed_db(db_path: Path | str | None = None) -> None:
    """Initialise the database and seed rules + properties."""
    db = db_path or DB_PATH
    init_db(db)

    with get_db(db) as conn:
        # Seed properties
        for p in PROPERTIES_SEED:
            conn.execute(
                """INSERT OR REPLACE INTO properties
                   (property_code, property_id, address, block, freehold_entity)
                   VALUES (?, ?, ?, ?, ?)""",
                (p["property_code"], p.get("property_id"), p.get("address"),
                 p.get("block"), p.get("freehold_entity")),
            )

        # Seed rules
        for r in get_all_rules():
            conn.execute(
                """INSERT OR REPLACE INTO rules
                   (rule_id, order_index, phase, pattern, outputs_json,
                    strength, apply_when_json, banks_json, accounts_json, enabled)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (r["rule_id"], r["order_index"], r["phase"], r["pattern"],
                 r["outputs_json"], r["strength"], r["apply_when_json"],
                 r["banks_json"], r["accounts_json"], r["enabled"]),
            )

        # Overlay user-learned rules (wins over seed for the same rule_id)
        for r in load_learned_rules():
            conn.execute(
                """INSERT OR REPLACE INTO rules
                   (rule_id, order_index, phase, pattern, outputs_json,
                    strength, apply_when_json, banks_json, accounts_json, enabled)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (r["rule_id"], r.get("order_index", -1), r["phase"], r["pattern"],
                 r["outputs_json"], r.get("strength", "strong"), r.get("apply_when_json"),
                 r.get("banks_json"), r.get("accounts_json"), r.get("enabled", 1)),
            )

        # Seed default config
        defaults = {
            "confidence_auto_accept": "0.93",
            "confidence_force_review": "0.75",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)",
                (k, v),
            )


def _load_rules_from_db(conn: sqlite3.Connection) -> list[dict]:
    """Load all enabled rules from the database."""
    cursor = conn.execute(
        "SELECT * FROM rules WHERE enabled=1 ORDER BY phase, order_index"
    )
    return [dict(row) for row in cursor.fetchall()]


def _load_properties_set(conn: sqlite3.Connection) -> set[str]:
    """Load valid property codes from the database."""
    cursor = conn.execute("SELECT property_code FROM properties")
    return {row["property_code"] for row in cursor.fetchall()}


def _load_rule_performance(conn: sqlite3.Connection) -> dict[str, dict]:
    """Load rule_id -> {acc_category, acc_subcategory, acc_property} for confidence."""
    cursor = conn.execute(
        "SELECT rule_id, acc_category, acc_subcategory, acc_property FROM rule_performance"
    )
    return {
        row["rule_id"]: {
            "acc_category": row["acc_category"],
            "acc_subcategory": row["acc_subcategory"],
            "acc_property": row["acc_property"],
        }
        for row in cursor.fetchall()
    }


def _load_canonical_for_month(conn: sqlite3.Connection, month_str: str) -> list[dict]:
    """Load canonical transactions for a given import_batch_id (month).

    Rows whose posted_date falls outside that calendar month are omitted
    (Barclays CSVs often include the last day of the previous month).
    """
    cursor = conn.execute(
        """SELECT * FROM transactions_canonical
           WHERE import_batch_id = ? AND is_superseded = 0
           ORDER BY posted_date, tx_id""",
        (month_str,),
    )
    rows = [dict(row) for row in cursor.fetchall()]
    try:
        start, end = month_posted_date_bounds(month_str)
    except (ValueError, TypeError):
        return rows
    kept = []
    for row in rows:
        d = str(row.get("posted_date") or "")[:10]
        if d and start <= d <= end:
            kept.append(row)
    return kept


def _load_latest_labels_for_tx_ids(conn: sqlite3.Connection, tx_ids: list[str]) -> list[dict]:
    """Load latest label version per tx_id for the given tx_ids. Returns list of label dicts."""
    if not tx_ids:
        return []
    placeholders = ",".join(["?"] * len(tx_ids))
    cursor = conn.execute(
        f"""
        SELECT l.tx_id, l.property_code, l.category, l.subcategory
        FROM transactions_labels l
        INNER JOIN (
            SELECT tx_id, MAX(label_version) AS mv FROM transactions_labels
            WHERE tx_id IN ({placeholders}) GROUP BY tx_id
        ) m ON l.tx_id = m.tx_id AND l.label_version = m.mv
        WHERE l.tx_id IN ({placeholders})
        """,
        tx_ids + tx_ids,
    )
    return [
        {
            "tx_id": row["tx_id"],
            "property_code": row["property_code"] or "",
            "category": row["category"] or "",
            "subcategory": row["subcategory"] or "",
            "description": "",
        }
        for row in cursor.fetchall()
    ]


def _clear_month(conn: sqlite3.Connection, month_str: str) -> None:
    """Remove all stored data for this import_batch_id so re-import replaces it.
    Order: labels (FK to canonical), then canonical, then raw.
    """
    conn.execute(
        "DELETE FROM transactions_labels WHERE tx_id IN "
        "(SELECT tx_id FROM transactions_canonical WHERE import_batch_id = ?)",
        (month_str,),
    )
    conn.execute("DELETE FROM transactions_canonical WHERE import_batch_id = ?", (month_str,))
    conn.execute("DELETE FROM raw_import_rows WHERE import_batch_id = ?", (month_str,))


def _store_raw_rows(conn: sqlite3.Connection, raw_rows: list[dict]) -> int:
    """Insert raw rows, skipping duplicates. Returns count inserted."""
    inserted = 0
    for r in raw_rows:
        try:
            conn.execute(
                """INSERT INTO raw_import_rows
                   (raw_row_id, import_batch_id, source_bank, source_file,
                    row_number, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (r["raw_row_id"], r["import_batch_id"], r["source_bank"],
                 r["source_file"], r["row_number"], r["raw_json"]),
            )
            inserted += 1
        except sqlite3.IntegrityError:
            pass
    return inserted


def _store_canonical_rows(conn: sqlite3.Connection, canonical_rows: list[dict]) -> int:
    """Insert canonical rows, skipping duplicates. Returns count inserted."""
    inserted = 0
    cols = [
        "tx_id", "raw_row_id", "import_batch_id", "source_bank",
        "source_account", "posted_date", "amount", "currency",
        "counterparty", "reference", "memo", "type", "balance",
        "bank_txn_number", "bank_category", "bank_subcategory",
        "effective_subcategory", "match_text", "description",
        "parent_tx_id", "is_superseded",
    ]
    placeholders = ", ".join(["?"] * len(cols))
    col_names = ", ".join(cols)

    for r in canonical_rows:
        try:
            conn.execute(
                f"INSERT INTO transactions_canonical ({col_names}) VALUES ({placeholders})",
                tuple(r.get(c) for c in cols),
            )
            inserted += 1
        except sqlite3.IntegrityError:
            pass
    return inserted


def _store_labels(conn: sqlite3.Connection, labels: list[dict], pipeline_version: str = "0.1.0") -> int:
    """Insert label rows (version 1). Returns count inserted."""
    inserted = 0
    for lab in labels:
        try:
            conn.execute(
                """INSERT INTO transactions_labels
                   (tx_id, label_version, property_code, category, subcategory,
                    source, confidence, rule_id, rule_strength, needs_review,
                    reviewed, pipeline_version)
                   VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (lab["tx_id"], lab.get("property_code"), lab.get("category"),
                 lab.get("subcategory"), lab.get("source", "rule"),
                 lab.get("confidence"), lab.get("rule_id"),
                 lab.get("rule_strength"), lab.get("needs_review", 0),
                 pipeline_version),
            )
            inserted += 1
        except sqlite3.IntegrityError:
            pass
    return inserted


# ML override: only apply to catch_all or low-confidence rule labels; threshold for accepting ML
ML_CONFIDENCE_THRESHOLD = 0.9
ML_APPLY_WHEN_RULE_CONFIDENCE_BELOW = 0.85


def run_month(
    month_str: str,
    bank_download_dir: Path | str | None = None,
    db_path: Path | str | None = None,
    output_dir: Path | str | None = None,
    use_ml: bool = False,
    model_path: Path | str | None = None,
    yes: bool = False,
) -> dict:
    """Run the full pipeline for a single month.

    Args:
        month_str: e.g. 'OCT2025'
        bank_download_dir: override for bank CSV folder
        db_path: override for database path
        output_dir: override for output folder (generated/)
        use_ml: if True, load ML model and override catch_all / low-confidence labels when ML is confident
        model_path: path to saved ML model (default from config)
        yes: if True, skip the existing-month guard (CLI --yes after confirm)

    Returns:
        Summary dict with counts.
    """
    bd_dir = Path(bank_download_dir) if bank_download_dir else BANK_DOWNLOAD_DIR
    db = db_path or DB_PATH
    gen_dir = Path(output_dir) if output_dir else GENERATED_DIR

    # Fail fast (before the existing-month guard, DB snapshot or any wipe) if a bank file is missing.
    require_month_files(bd_dir, month_str)

    existing = month_import_counts(month_str, db)
    if existing["n_tx"] > 0 and not yes:
        raise MonthAlreadyImported(month_str, existing)

    snap = snapshot_db(db, reason="before-run", month_str=month_str)
    if snap:
        print(f"Database snapshot: {snap}")

    seed_db(db)

    # 1. Import bank CSVs
    raw_rows, canonical_rows = load_month_files(bd_dir, month_str, require_all=True)
    print(f"Loaded {len(canonical_rows)} transactions for {month_str}")

    with get_db(db) as conn:
        # 1b. Clear existing data for this month so re-import replaces it (no duplicate/skip)
        _clear_month(conn, month_str)
        # 2. Store in DB
        n_raw = _store_raw_rows(conn, raw_rows)
        n_canon = _store_canonical_rows(conn, canonical_rows)
        print(f"Stored {n_raw} raw rows, {n_canon} canonical rows (new)")

        # 3. Load rules, properties, and rule_performance (for measured confidence)
        rules = _load_rules_from_db(conn)
        properties_set = _load_properties_set(conn)
        rule_performance = _load_rule_performance(conn)

    # 4. Run engine (with rule_performance for base confidence when available)
    labels = run_engine(canonical_rows, rules, properties_set, rule_performance=rule_performance)
    print(f"Engine produced {len(labels)} labels")

    # 4b. Optional ML: override catch_all or low-confidence labels when ML confidence is high
    if use_ml:
        from .ml_model import load_model, predict_one
        from .config import MODEL_PATH
        path = model_path or MODEL_PATH
        model = load_model(path)
        if model is not None:
            overrides = 0
            for tx, lab in zip(canonical_rows, labels):
                if lab.get("rule_strength") != "catch_all" and (lab.get("confidence") or 0) >= ML_APPLY_WHEN_RULE_CONFIDENCE_BELOW:
                    continue
                cat, subcat, prop, conf = predict_one(tx, model)
                if conf >= ML_CONFIDENCE_THRESHOLD:
                    lab["category"] = cat
                    lab["subcategory"] = subcat
                    lab["property_code"] = prop or lab.get("property_code")
                    lab["confidence"] = conf
                    lab["source"] = "model"
                    overrides += 1
            print(f"ML overrides applied: {overrides}")
        else:
            print("ML enabled but no model found; run train_ml first.")

    with get_db(db) as conn:
        # 5. Store labels
        n_labels = _store_labels(conn, labels)
        print(f"Stored {n_labels} labels")

    # 6. Export (backup existing files before overwriting)
    gen_dir.mkdir(parents=True, exist_ok=True)

    output_df = build_output_dataframe(canonical_rows, labels)

    categories, subcategories = get_categories_and_subcategories()
    property_codes_list = sorted(properties_set) if properties_set else []

    draft_xlsx = gen_dir / f"{month_str}_codedAndCategorised.xlsx"
    draft_csv = gen_dir / f"{month_str}_codedAndCategorised.csv"
    _backup_if_exists(draft_xlsx)
    _backup_if_exists(draft_csv)
    write_xlsx(
        output_df, draft_xlsx,
        property_codes=property_codes_list,
        categories=categories,
        subcategories=subcategories,
    )
    write_csv(output_df, draft_csv)
    print(f"Draft written: {draft_xlsx}")

    n_review = sum(1 for lab in labels if lab.get("needs_review"))
    print(f"{n_review} transactions flagged for review — open the Review App, then finalize_month when done.")

    # Diagnostics
    dd_path = gen_dir / f"DDCheck_{month_str}.csv"
    cat_path = gen_dir / f"CatCheck_{month_str}.csv"
    _backup_if_exists(dd_path)
    _backup_if_exists(cat_path)
    write_diagnostic_ddcheck(canonical_rows, labels, dd_path)
    write_diagnostic_catcheck(canonical_rows, labels, cat_path)
    print(f"Diagnostics: {dd_path}, {cat_path}")

    return {
        "month": month_str,
        "total_transactions": len(canonical_rows),
        "needs_review": n_review,
        "draft_xlsx": str(draft_xlsx),
    }


def finalize_month(
    month_str: str,
    db_path: Path | str | None = None,
    source_dir: Path | str | None = None,
) -> Path:
    """Build the finalized output from the DB (canonical + latest labels) and write to checked/.

    Uses the database so that corrections from the Review App are included.
    Also updates the draft in generated/ so it stays in sync.
    """
    db = db_path or DB_PATH
    gen_dir = Path(source_dir) if source_dir else GENERATED_DIR
    checked_dir = CHECKED_DIR
    checked_dir.mkdir(parents=True, exist_ok=True)
    gen_dir.mkdir(parents=True, exist_ok=True)

    with get_db(db) as conn:
        canonical_rows = _load_canonical_for_month(conn, month_str)
    if not canonical_rows:
        raise FileNotFoundError(
            f"No canonical transactions for {month_str}. Run 'python -m property_pipeline run_month {month_str}' first."
        )

    tx_ids = [r["tx_id"] for r in canonical_rows]
    with get_db(db) as conn:
        labels = _load_latest_labels_for_tx_ids(conn, tx_ids)
    # Map by tx_id so we can preserve order and handle any missing labels
    labels_by_tx = {lab["tx_id"]: lab for lab in labels}
    ordered_labels = [
        labels_by_tx.get(tx_id, {"tx_id": tx_id, "property_code": "", "category": "", "subcategory": "", "description": ""})
        for tx_id in tx_ids
    ]

    output_df = build_output_dataframe(canonical_rows, ordered_labels)

    with get_db(db) as conn:
        properties_set = _load_properties_set(conn)
    property_codes_list = sorted(properties_set) if properties_set else []
    categories, subcategories = get_categories_and_subcategories()

    dest_xlsx = checked_dir / f"{month_str}_codedAndCategorised.xlsx"
    dest_csv = checked_dir / f"{month_str}_codedAndCategorised.csv"
    _backup_if_exists(dest_xlsx)
    _backup_if_exists(dest_csv)
    write_xlsx(
        output_df, dest_xlsx,
        property_codes=property_codes_list,
        categories=categories,
        subcategories=subcategories,
    )
    write_csv(output_df, dest_csv)

    # Update draft in generated/ so it matches what we finalized
    draft_xlsx = gen_dir / f"{month_str}_codedAndCategorised.xlsx"
    draft_csv = gen_dir / f"{month_str}_codedAndCategorised.csv"
    _backup_if_exists(draft_xlsx)
    _backup_if_exists(draft_csv)
    write_xlsx(
        output_df, draft_xlsx,
        property_codes=property_codes_list,
        categories=categories,
        subcategories=subcategories,
    )
    write_csv(output_df, draft_csv)

    return dest_xlsx


def review_month(
    month_str: str,
    db_path: Path | str | None = None,
) -> None:
    """Apply corrections from the review queue file back to the database.

    Reads the review queue XLSX (which the user may have edited) and updates
    transactions_labels with new versions for any changed rows.
    """
    db = db_path or DB_PATH
    review_path = REVIEW_DIR / f"review_queue_{month_str}.xlsx"

    if not review_path.exists():
        print(f"No review queue found at {review_path}")
        return

    import pandas as pd
    df = pd.read_excel(review_path, engine="openpyxl", index_col=0)

    if df.empty:
        print("Review queue is empty.")
        return

    with get_db(db) as conn:
        for _, row in df.iterrows():
            tx_id = row.get("tx_id")
            if not tx_id:
                continue

            # Get current max version
            cur = conn.execute(
                "SELECT MAX(label_version) as mv FROM transactions_labels WHERE tx_id=?",
                (tx_id,),
            )
            max_ver = cur.fetchone()["mv"] or 0
            new_ver = max_ver + 1

            conn.execute(
                """INSERT INTO transactions_labels
                   (tx_id, label_version, property_code, category, subcategory,
                    source, confidence, rule_id, rule_strength, needs_review,
                    reviewed, reviewed_at)
                   VALUES (?, ?, ?, ?, ?, 'manual', 1.0, NULL, NULL, 0, 1,
                           strftime('%Y-%m-%dT%H:%M:%S','now'))""",
                (tx_id, new_ver,
                 row.get("property_code", ""),
                 row.get("category", ""),
                 row.get("subcategory", "")),
            )

    print(f"Applied {len(df)} review corrections for {month_str}")
