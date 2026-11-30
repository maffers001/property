"""Shared data-loading, summary, and plotting helpers for 3.0 MonthlySummary notebooks."""

from __future__ import annotations

import datetime
import os
import os.path
import shutil
import warnings
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from dateutil.rrule import MONTHLY, rrule

# The checked 2026 workbooks carry Excel dropdown (x14 data validation) lists.
# openpyxl warns that it will ignore them on read. We only read these files,
# so the warning is harmless and is silenced here.
warnings.filterwarnings(
    "ignore",
    message="Data Validation extension is not supported and will be removed",
    category=UserWarning,
    module="openpyxl",
)


def _checked_dir() -> str:
    repo_checked = Path(__file__).resolve().parents[2] / "data" / "property" / "checked"
    if repo_checked.is_dir():
        return str(repo_checked) + os.sep
    here = Path.cwd().resolve()
    for p in [here, *here.parents]:
        c = p / "data" / "property" / "checked"
        if c.is_dir():
            return str(c) + os.sep
    return str(repo_checked) + os.sep


generated_path = _checked_dir()


def sumOf(df: pd.DataFrame, cat: str) -> pd.Series:
    g = pd.Grouper(freq="ME")
    return df.loc[df.Cat == cat, "Amount"].groupby(g).sum()


def sumOfSubcat(df: pd.DataFrame, subcat: str) -> pd.Series:
    g = pd.Grouper(freq="ME")
    return df.loc[df.Subcat == subcat, "Amount"].groupby(g).sum()


def _parse_dates(index: pd.Index) -> pd.DatetimeIndex:
    """Parse a Date index without mixing up day and month.

    ISO text (YYYY-MM-DD) is parsed as ISO. Anything else (e.g. 31/01/2020) is read day first.
    Real Excel dates are passed through unchanged.
    """
    if isinstance(index, pd.DatetimeIndex):
        return index
    text = pd.Series(index.astype(str), index=range(len(index)))
    is_iso = text.str.match(r"^\d{4}-\d{2}-\d{2}")
    parsed = pd.Series(pd.NaT, index=text.index, dtype="datetime64[ns]")
    if is_iso.any():
        parsed[is_iso] = pd.to_datetime(text[is_iso], format="ISO8601", errors="coerce")
    if (~is_iso).any():
        parsed[~is_iso] = pd.to_datetime(text[~is_iso], dayfirst=True, errors="coerce")
    return pd.DatetimeIndex(parsed.values, name=index.name)


def _check_amounts(df: pd.DataFrame, file_name: str) -> pd.DataFrame:
    """Fail loudly (naming the file and rows) if Amount holds text instead of numbers."""
    amounts = pd.to_numeric(df["Amount"], errors="coerce")
    bad = amounts.isna() & df["Amount"].notna()
    if bad.any():
        sample = df.loc[bad, ["Amount", "Memo"]].head(5).to_string()
        raise ValueError(
            f"{file_name}: {int(bad.sum())} non-numeric Amount value(s). First rows:\n{sample}"
        )
    df = df.copy()
    df["Amount"] = amounts
    return df


def load_data(start: str, end: str) -> pd.DataFrame:
    csvext = ".csv"
    xlsext = ".xlsx"
    start_date = datetime.datetime.strptime(start, "%Y-%m-%d")
    end_date = datetime.datetime.strptime(end, "%Y-%m-%d")
    dates = [dt for dt in rrule(MONTHLY, dtstart=start_date, until=end_date)]

    cols = ["Account", "Amount", "Subcategory", "Memo", "Property", "Description", "Cat", "Subcat"]
    frames = []

    for date in dates:
        date_str = date.strftime("%b").upper() + date.strftime("%Y")
        input_file = generated_path + date_str + "_codedAndCategorised"
        csv_exist = os.path.isfile(input_file + csvext)
        xls_exist = os.path.isfile(input_file + xlsext)
        if not csv_exist and not xls_exist:
            print("Warning missing file: " + input_file)
            continue
        if xls_exist:
            print("Reading file: " + input_file + xlsext)
            df_temp = pd.read_excel(input_file + xlsext, index_col=0, engine="openpyxl")
        else:
            print("Reading file: " + input_file + csvext)
            df_temp = pd.read_csv(input_file + csvext, index_col=0, dtype={0: str})
        df_temp.index = _parse_dates(df_temp.index)
        df_temp = _check_amounts(df_temp, date_str + "_codedAndCategorised")
        frames.append(df_temp)

    if not frames:
        return pd.DataFrame(columns=cols)

    df_all = pd.concat(frames)
    for col in cols:
        if col not in df_all.columns:
            df_all[col] = np.nan
    # Keep rows in date order (stable, so same-day rows keep their file order).
    return df_all[cols].sort_index(kind="stable")


def get_pty_summary(df: pd.DataFrame) -> pd.DataFrame:
    df_pty = pd.DataFrame()
    df_pty["Mortgage"] = sumOf(df, "Mortgage")
    df_pty["PropertyExpense"] = sumOf(df, "PropertyExpense")
    df_pty["ServiceCharge"] = sumOf(df, "ServiceCharge")
    df_pty["OurRent"] = sumOf(df, "OurRent")
    df_pty["BealsRent"] = sumOf(df, "BealsRent")

    df_pty = df_pty.fillna(0)

    df_pty["TotalRent"] = df_pty["OurRent"] + df_pty["BealsRent"]
    df_pty["NetProfit"] = (
        df_pty["OurRent"]
        + df_pty["BealsRent"]
        + df_pty["Mortgage"]
        + df_pty["PropertyExpense"]
        + df_pty["ServiceCharge"]
    )
    return df_pty


def plot_properties_income_expenditure(dfPty: pd.DataFrame, start: str, end: str):
    df_bar = pd.DataFrame()
    df_bar["OurRent"] = dfPty.loc[start:end]["OurRent"]
    df_bar["BealsRent"] = dfPty.loc[start:end]["BealsRent"]
    df_bar["Mortgage"] = abs(dfPty.loc[start:end]["Mortgage"])
    df_bar["PropertyExpense"] = abs(dfPty.loc[start:end]["PropertyExpense"])
    df_bar["ServiceCharge"] = abs(dfPty.loc[start:end]["ServiceCharge"])
    df_bar.index = df_bar.index.strftime("%b %y")

    ax = df_bar[["Mortgage", "PropertyExpense", "ServiceCharge"]].plot.bar(
        stacked=True, position=1, width=0.3, color=["red", "blue", "orange"]
    )
    ax.axhline(5000, color="gray", linestyle="--")
    ax.axhline(10000, color="gray", linestyle="--")
    ax.axhline(15000, color="gray", linestyle="--")
    ax.axhline(20000, color="gray", linestyle="--")
    df_bar[["BealsRent", "OurRent"]].plot.bar(
        stacked=True,
        ax=ax,
        position=0,
        width=0.3,
        color=["pink", "darkgreen"],
        figsize=(30, 15),
        fontsize=20,
    ).legend(loc=2, prop={"size": 20})
    return ax


def plot_properties_net_income(dfPty: pd.DataFrame, start: str, end: str):
    df_bar = pd.DataFrame()
    df_bar["NetProfit"] = dfPty.loc[start:end]["NetProfit"]
    df_bar.index = df_bar.index.strftime("%b %y")

    ax = df_bar[["NetProfit"]].plot.bar(
        stacked=True, position=1, width=0.3, color=["blue"], figsize=(30, 15), fontsize=20
    )
    ax.axhline(0, color="gray", linestyle="-")
    ax.axhline(5000, color="gray", linestyle="--")
    ax.axhline(10000, color="gray", linestyle="--")
    ax.axhline(15000, color="gray", linestyle="--")
    ax.axhline(20000, color="gray", linestyle="--")
    ax.legend(loc=2, prop={"size": 20})
    return ax


def get_outgoings(df: pd.DataFrame, split_accounts: bool = True) -> pd.DataFrame:
    df_out = pd.DataFrame()
    if not split_accounts:
        df_out["PersonalExpense"] = sumOf(df, "PersonalExpense")
        df_out["Hilltop"] = sumOf(df, "Hilltop")
        df_out["Car"] = sumOf(df, "Car")
        df_out["RegularPayment"] = sumOf(df, "RegularPayment")
        df_out["SchoolFee"] = sumOf(df, "SchoolFee")
        df_out["HMRCDD"] = sumOf(df, "HMRCDD")
        df_out["HMRC"] = sumOf(df, "HMRC")
        df_out["OtherIncome"] = sumOf(df, "OtherIncome")
        df_out["OtherExpense"] = sumOf(df, "OtherExpense")
        df_out = df_out.fillna(0)
        df_out["TotalOther"] = df_out["OtherIncome"] + df_out["OtherExpense"]
        df_out["TotalOutgoings"] = (
            df_out["SchoolFee"]
            + df_out["Car"]
            + df_out["Hilltop"]
            + df_out["PersonalExpense"]
            + df_out["RegularPayment"]
            + df_out["HMRCDD"]
            + df_out["HMRC"]
            + df_out["TotalOther"]
        )
        df_out["TotalOutgoingsExclSchool"] = (
            df_out["Car"]
            + df_out["Hilltop"]
            + df_out["PersonalExpense"]
            + df_out["RegularPayment"]
            + df_out["HMRCDD"]
            + df_out["HMRC"]
            + df_out["TotalOther"]
        )
        return df_out

    df_out["MTPersonal"] = sumOf(df.loc[(df["Account"] == "20-74-09 60458872")], "PersonalExpense")
    df_out["MTCar"] = (
        sumOfSubcat(df, "MTCar").fillna(0).add(sumOf(df, "Car").fillna(0), fill_value=0)
    )
    df_out["IVPersonal"] = sumOf(df.loc[~(df["Account"] == "20-74-09 60458872")], "PersonalExpense")
    df_out["IVCar"] = sumOfSubcat(df, "IVCar")
    df_out["SFLoan"] = sumOfSubcat(df, "SFLoan")
    df_out["Hilltop"] = sumOf(df, "Hilltop")

    df_out["RegularPayment"] = sumOf(
        df.loc[~df["Subcat"].isin(["MTCar", "IVCar", "SFLoan"])],
        "RegularPayment",
    )

    df_out["SchoolFee"] = sumOf(df, "SchoolFee")
    df_out["HMRCDD"] = sumOf(df, "HMRCDD")
    df_out["HMRCPayment"] = sumOf(df, "HMRCPayment")
    df_out["OtherIncome"] = sumOf(df, "OtherIncome")
    df_out["OtherExpense"] = sumOf(df, "OtherExpense")
    df_out = df_out.fillna(0)

    df_out["HMRC"] = df_out["HMRCDD"] + df_out["HMRCPayment"]
    df_out["TotalOther"] = df_out["OtherIncome"] + df_out["OtherExpense"]
    df_out["TotalOutgoings"] = (
        df_out["IVPersonal"]
        + df_out["IVCar"]
        + df_out["SchoolFee"]
        + df_out["Hilltop"]
        + df_out["RegularPayment"]
        + df_out["HMRCDD"]
        + df_out["HMRCPayment"]
        + df_out["TotalOther"]
    )
    df_out["TotalOutgoingsExclSchool"] = (
        df_out["IVPersonal"]
        + df_out["IVCar"]
        + df_out["Hilltop"]
        + df_out["RegularPayment"]
        + df_out["HMRCDD"]
        + df_out["HMRCPayment"]
        + df_out["TotalOther"]
    )
    return df_out


def plot_outgoings(dfOut: pd.DataFrame, start: str, end: str):
    df_bar = pd.DataFrame()
    if "IVPersonal" in dfOut.columns:
        personal_col, car_col = "IVPersonal", "IVCar"
    else:
        personal_col, car_col = "PersonalExpense", "Car"

    df_bar[personal_col] = abs(dfOut.loc[start:end][personal_col])
    df_bar["Hilltop"] = abs(dfOut.loc[start:end]["Hilltop"])
    df_bar["SchoolFee"] = abs(dfOut.loc[start:end]["SchoolFee"])
    df_bar["RegularPayment"] = abs(dfOut.loc[start:end]["RegularPayment"])
    df_bar["HMRCDD"] = abs(dfOut.loc[start:end]["HMRCDD"])
    df_bar[car_col] = abs(dfOut.loc[start:end][car_col])
    df_bar.index = df_bar.index.strftime("%b %y")

    ax = df_bar[[personal_col, "RegularPayment", "Hilltop", "HMRCDD", car_col, "SchoolFee"]].plot.bar(
        stacked=True,
        position=1,
        width=0.3,
        color=["red", "blue", "orange", "black", "green", "yellow"],
        figsize=(30, 15),
        fontsize=20,
    )
    ax.axhline(5000, color="gray", linestyle="--")
    ax.axhline(10000, color="gray", linestyle="--")
    ax.axhline(15000, color="gray", linestyle="--")
    ax.axhline(20000, color="gray", linestyle="--")
    ax.legend(loc=2, prop={"size": 20})
    return ax


def get_personal_spending_summary(df: pd.DataFrame) -> pd.DataFrame:
    df_ps = pd.DataFrame()
    df_ps["TotalPersonalExpense"] = sumOf(df, "PersonalExpense")
    df_ps["Garage"] = sumOfSubcat(df, "Garage")
    df_ps["Food"] = pd.concat(
        [
            sumOfSubcat(df, "Tesco"),
            sumOfSubcat(df, "Garage"),
            sumOfSubcat(df, "M&S"),
            sumOfSubcat(df, "Waitrose"),
            sumOfSubcat(df, "Morrisons"),
            sumOfSubcat(df, "LIDL"),
            sumOfSubcat(df, "COOP"),
            sumOfSubcat(df, "Budgens"),
            sumOfSubcat(df, "Costco"),
            sumOfSubcat(df, "A1 Foods"),
            sumOfSubcat(df, "Sainsburys"),
            sumOfSubcat(df, "ASDA"),
        ],
        axis=1,
    ).sum(axis=1)

    df_ps["Body"] = sumOfSubcat(df, "Pharmacy/Opticians/Dental")
    df_ps["Beauty"] = sumOfSubcat(df, "Beauty")
    df_ps["EatingOut"] = sumOfSubcat(df, "EatingOut")
    df_ps["Coffee"] = sumOfSubcat(df, "Coffee")
    df_ps["Car"] = sumOfSubcat(df, "Car")
    df_ps["Amazon"] = sumOfSubcat(df, "Amazon")
    df_ps["Clothing"] = sumOfSubcat(df, "Clothing")
    df_ps["Household"] = sumOfSubcat(df, "Household")
    df_ps["Holiday"] = sumOfSubcat(df, "Holiday")
    df_ps["Cash"] = sumOfSubcat(df, "Cash")
    df_ps["Other"] = sumOfSubcat(df, "Other")
    df_ps = df_ps.fillna(0)
    return df_ps


def plot_drawings(df: pd.DataFrame, start: str, end: str, include_starling_spend: bool = True):
    start_ts = pd.to_datetime(start)
    end_ts = pd.to_datetime(end)
    monthly_idx = pd.date_range(start=start_ts, end=end_ts, freq="ME")

    g = pd.Grouper(freq="ME")
    s_draw = sumOf(df, "Drawings").reindex(monthly_idx, fill_value=0)

    if include_starling_spend:
        mask = (df["Account"] == "60-83-71 00558156") & (
            df["Cat"].isin(["PersonalExpense", "RegularPayment"])
        )
        s_acct = df.loc[mask, "Amount"].groupby(g).sum().reindex(monthly_idx, fill_value=0)
        s_total = s_draw.abs().add(s_acct.abs(), fill_value=0)
        df_bar = pd.DataFrame({"TotalDrawings": s_total})
    else:
        df_bar = pd.DataFrame({"Drawings": s_draw.abs()})

    df_bar.index = df_bar.index.strftime("%b %y")

    ax = df_bar.plot.bar(stacked=True, width=0.6, figsize=(30, 15), fontsize=20, legend=False)
    ax.axhline(2500, color="gray", linestyle="--")
    ax.axhline(5000, color="gray", linestyle="--")
    ax.axhline(10000, color="gray", linestyle="--")
    ax.set_title("Total: Drawings", fontsize=22)
    ax.set_ylabel("Amount (£)", fontsize=20)
    return ax


STARLING_ACCOUNT = "60-83-71 00558156"
# The property business became a limited company on 1 Aug 2022 and the Starling business
# account was opened then. Business-account figures before this date are not comparable.
INCORPORATION_DATE = pd.Timestamp("2022-08-01")


def get_monthly_net_property_profit(df: pd.DataFrame) -> pd.Series:
    """Monthly net property profit, worked out the same way as the rent statement 'Totals' Net.

    For the properties listed in the rent statement: rent (OurRent + BealsRent) plus
    PropertyExpense plus Mortgage (expenses and mortgage are negative amounts).
    Then all ServiceCharge rows are added. Rows with a blank or unlisted Property are
    left out, exactly as the rent statement leaves them out.
    """
    from mt_rent_statement import property_map

    pids = {p.pid for p in property_map.values()}
    cats = ["OurRent", "BealsRent", "PropertyExpense", "Mortgage"]
    g = pd.Grouper(freq="ME")

    by_property = df[df["Cat"].isin(cats) & df["Property"].isin(pids)].groupby(g)["Amount"].sum()
    service_charges = df[df["Cat"] == "ServiceCharge"].groupby(g)["Amount"].sum()
    return by_property.add(service_charges, fill_value=0).rename("NetPropertyProfit")


def get_personal_out_of_business(df: pd.DataFrame) -> pd.DataFrame:
    """Monthly money taken out of the Starling business account for personal use.

    Only covers the period since the business was incorporated (1 Aug 2022), when the
    Starling account was opened. Amounts are positive (money out). Columns:

    - PersonalExpense: Cat PersonalExpense on Starling.
    - Drawings: Cat Drawings on Starling.
    - TransfersToHousehold: Starling payments to Ivana Valentino categorised Interbank, which
      are transfers into the household 4040 account (the "mortgages" ones go to the mortgage
      account and are business, so they are left out).
    - Salary: Cat Salary on Starling.
    """
    if not isinstance(df.index, pd.DatetimeIndex):
        df = df.copy()
        df.index = pd.to_datetime(df.index, dayfirst=True, errors="coerce")

    on_starling = (df["Account"] == STARLING_ACCOUNT) & (df.index >= INCORPORATION_DATE)

    memo = df["Memo"].astype(str).str.lower()
    to_household = (
        on_starling
        & (df["Cat"] == "Interbank")
        & memo.str.contains("valentino", na=False)
        & ~memo.str.contains("mortgage", na=False)
    )

    g = pd.Grouper(freq="ME")

    def monthly_out(mask: pd.Series) -> pd.Series:
        return -df.loc[mask, "Amount"].groupby(g).sum()

    out = pd.DataFrame(
        {
            "PersonalExpense": monthly_out(on_starling & (df["Cat"] == "PersonalExpense")),
            "Drawings": monthly_out(on_starling & (df["Cat"] == "Drawings")),
            "TransfersToHousehold": monthly_out(to_household),
            "Salary": monthly_out(on_starling & (df["Cat"] == "Salary")),
        }
    )
    return out.fillna(0)


def plot_net_profit_vs_personal_spend(df: pd.DataFrame, start: str, end: str):
    """Per month: net property profit (blue) beside personal money out of the business account.

    - Blue: net property profit (rent less mortgage less property expenses, as per the
      rent statement notebooks).
    - Red: PersonalExpense, Drawings and transfers to the household 4040 account.
    - Yellow, stacked on the red: Salary.

    Only shows months since the business was incorporated (1 Aug 2022, when the Starling
    account was opened). An earlier start date is moved forward to that date. Amounts are
    shown positive (money out).
    """
    from matplotlib.patches import Patch

    chart_start = max(pd.to_datetime(start), INCORPORATION_DATE)
    monthly_idx = pd.date_range(start=chart_start, end=pd.to_datetime(end), freq="ME")

    if not isinstance(df.index, pd.DatetimeIndex):
        df = df.copy()
        df.index = pd.to_datetime(df.index, dayfirst=True, errors="coerce")

    net = get_monthly_net_property_profit(df).reindex(monthly_idx, fill_value=0)
    personal = get_personal_out_of_business(df).reindex(monthly_idx, fill_value=0)

    df_bar = pd.DataFrame(
        {
            "NetPropertyProfit": net,
            "PersonalSpend": personal["PersonalExpense"] + personal["Drawings"] + personal["TransfersToHousehold"],
            "Salary": personal["Salary"],
        }
    )
    df_bar.index = df_bar.index.strftime("%b %y")

    ax = df_bar[["NetPropertyProfit"]].plot.bar(
        position=1, width=0.4, color=["blue"], figsize=(30, 15), fontsize=20, legend=False
    )
    df_bar[["PersonalSpend", "Salary"]].plot.bar(
        stacked=True,
        ax=ax,
        position=0,
        width=0.4,
        color=["red", "yellow"],
        edgecolor="gray",
        linewidth=0.5,
        legend=False,
    )

    ax.axhline(0, linewidth=1, color="gray")
    ax.set_title(
        "Net property profit vs personal spending out of the business account\n"
        "Only since the business was incorporated as a limited company (1 Aug 2022)",
        fontsize=22,
    )
    ax.set_ylabel("Amount (\u00a3)", fontsize=20)
    ax.set_xlabel("Month", fontsize=20)
    ax.legend(
        handles=[
            Patch(facecolor="blue", label="Net property profit"),
            Patch(facecolor="red", label="Personal expense, drawings and transfers to household"),
            Patch(facecolor="yellow", edgecolor="gray", label="Salary"),
        ],
        loc="upper center",
        ncol=3,
        prop={"size": 18},
    )
    # Margin on the left so the first bar is not clipped, and headroom so the legend
    # does not sit on top of the tallest bars.
    ax.set_xlim(-1, len(df_bar))
    ax.set_ylim(top=ax.get_ylim()[1] * 1.12)
    ax.grid(axis="y", linestyle="--", alpha=0.5)

    plt.show()
    return ax


def get_monthly_personal_debt(
    df: pd.DataFrame,
    start: str | None = None,
    end: str | None = None,
    spend_positive: bool = True,
    pretty_months: bool = True,
) -> pd.DataFrame:
    """Return a monthly summary table of PayPal payments and Bank interest (OtherExpense/Bank)."""
    df = df.copy()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index, errors="coerce", dayfirst=True)

    paypal_mask = df["Memo"].str.contains("PAYPAL", case=False, na=False)
    bank_mask = (df["Cat"] == "OtherExpense") & (df["Subcat"] == "Bank")

    if spend_positive:
        agg_func = lambda s: s[s < 0].abs().sum()
    else:
        agg_func = "sum"

    paypal = (
        df.loc[paypal_mask, "Amount"]
        .groupby(pd.Grouper(freq="ME"))
        .apply(agg_func)
        .rename("PayPal")
    )
    bank_interest = (
        df.loc[bank_mask, "Amount"]
        .groupby(pd.Grouper(freq="ME"))
        .apply(agg_func)
        .rename("BankInterest")
    )

    monthly_table = pd.concat([paypal, bank_interest], axis=1).fillna(0)

    if start or end:
        monthly_table = monthly_table.loc[start:end]

    if pretty_months:
        monthly_table.index = monthly_table.index.strftime("%b %y")

    monthly_table["Total"] = monthly_table["PayPal"] + monthly_table["BankInterest"]
    return monthly_table


def get_monthly_mt_contribution(
    df: pd.DataFrame,
    account: str = "20-74-09 40406538",
    cat: str = "MTPayment",
    start: str | None = None,
    end: str | None = None,
    inflow_positive_only: bool = True,
    pretty_months: bool = True,
) -> pd.DataFrame:
    """Monthly personal contribution totals."""
    df = df.copy()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index, dayfirst=True, errors="coerce")

    mask = (df["Account"] == account) & (df["Cat"] == cat)
    series = df.loc[mask, "Amount"].groupby(pd.Grouper(freq="ME"))
    if inflow_positive_only:
        s = series.apply(lambda s: s[s > 0].sum()).rename("MTContribution")
    else:
        s = series.sum().rename("MTContribution")

    if start or end:
        s = s.loc[start:end]

    if pretty_months:
        s.index = s.index.strftime("%b %y")

    return s.to_frame()


def format_summary_table(
    df: pd.DataFrame,
    date_format: str = "%Y-%m-%d",
    include_footer: bool = True,
    round_dp: int = 0,
):
    """Format a monthly summary DataFrame for Jupyter with optional Average/Total footers."""
    df_display = df.copy()

    if isinstance(df_display.index, pd.DatetimeIndex):
        df_display.index = df_display.index.strftime(date_format)

    if include_footer:
        avg_row = df_display.mean(numeric_only=True)
        sum_row = df_display.sum(numeric_only=True)
        avg_row.name = "Average"
        sum_row.name = "Total"

        df_display = pd.concat([df_display, avg_row.to_frame().T, sum_row.to_frame().T])
        df_display.index = list(df_display.index[:-2]) + ["Average", "Total"]

    styler = df_display.style.format(f"{{:,.{round_dp}f}}")

    if include_footer:
        def highlight_average(row):
            if row.name == "Average":
                return ["border-top: 3px solid black"] * len(row)
            return [""] * len(row)

        styler = styler.apply(highlight_average, axis=1)

    return styler


def format_with_year_footers(
    df: pd.DataFrame,
    date_format: str = "%b %y",
    include_overall_footer: bool = True,
    round_dp: int = 0,
):
    """Format a DatetimeIndex DataFrame with per-year and overall Average/Total footers."""
    df_work = df.copy()
    if not isinstance(df_work.index, pd.DatetimeIndex):
        df_work.index = pd.to_datetime(df_work.index, errors="coerce", dayfirst=True)
    df_work = df_work.sort_index()

    # A heading row (the column names) is repeated before each year after the first.
    # Its index label is zero-width spaces, unique per heading, so it stays distinct
    # from the month rows and can be styled.
    heading_marker = "\u200b"

    def _heading_row(n: int) -> pd.DataFrame:
        cells = {c: c for c in df_work.columns}
        row = pd.DataFrame([cells], index=[heading_marker * n], columns=df_work.columns)
        return row.astype(object)

    pieces = []
    for i, (year, g) in enumerate(df_work.groupby(df_work.index.year, sort=True)):
        if i > 0:
            pieces.append(_heading_row(i))

        g_disp = g.copy()
        g_disp.index = g_disp.index.strftime(date_format)
        pieces.append(g_disp)

        yr_avg = g.mean(numeric_only=True).to_frame().T
        yr_tot = g.sum(numeric_only=True).to_frame().T
        yr_avg.index = [f"{year} Average"]
        yr_tot.index = [f"{year} Total"]
        pieces.extend([yr_avg, yr_tot])

    out = pd.concat(pieces, axis=0)

    if include_overall_footer:
        overall_avg = df_work.mean(numeric_only=True).to_frame().T
        overall_tot = df_work.sum(numeric_only=True).to_frame().T
        overall_avg.index = ["Average"]
        overall_tot.index = ["Total"]
        out = pd.concat([out, overall_avg, overall_tot], axis=0)

    def _fmt(v):
        if isinstance(v, str):
            return v
        return f"{v:,.{round_dp}f}"

    styler = out.style.format(_fmt)

    def _is_heading(name) -> bool:
        return isinstance(name, str) and name != "" and set(name) == {heading_marker}

    def _row_style(row):
        name = row.name
        rules = []
        if _is_heading(name):
            rules.append("font-weight: bold")
            rules.append("text-align: right")
            rules.append("border-bottom: 1px solid black")
            return ["; ".join(rules)] * len(row)
        name = str(name)
        if name.endswith("Average") or name == "Average":
            rules.append("border-top: 3px solid black")
            rules.append("font-weight: bold")
        if name.endswith("Total") or name == "Total":
            rules.append("font-weight: bold")
            rules.append("background-color: #fff8b3")
        return ["; ".join(rules)] * len(row)

    styler = styler.apply(_row_style, axis=1)
    return styler
