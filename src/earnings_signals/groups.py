"""The Companies whose Earnings Calls are read, by industry (ADR 0008)."""

from datetime import date
from enum import StrEnum

from earnings_signals.signals import VALIDATED_FROM


class Group(StrEnum):
    VALIDATION = "validation"
    WATCH = "watch"


# Fixed on 2026-12-24. A Company's Peers are the others of its industry, so an industry here is also
# a peer group: this one for every call announced before LARGER_GROUP_FROM.
FIRST_VALIDATION_GROUP: dict[str, tuple[str, ...]] = {
    "semiconductors": tuple(
        "NVDA AMD AVGO QCOM TXN INTC MU ADI MRVL NXPI MCHP ON AMAT LRCX KLAC TER MPWR SWKS"
        " CRUS LSCC ENTG ONTO CRDO ALAB AMKR".split()
    ),
    "software": tuple(
        "MSFT ORCL CRM ADBE NOW INTU PLTR SNOW DDOG MDB TEAM WDAY HUBS ADSK CDNS SNPS NET"
        " GTLB TWLO DT CRWD PANW ZS FTNT S".split()
    ),
}
# Chosen on 2026-12-29 by scripts/choose_validation_group.py from the SEC's data alone; the rule and
# every candidate with its reason are in docs/validation-group/. By public float, the largest first.
ADDED_COMPANIES: dict[str, tuple[str, ...]] = {
    "semiconductors": tuple(
        "Q MTSI RMBS SLAB SITM VIAV OSIS SMTC ALGM KLIC DIOD PLAB POWI AMBA ACLS SYNA FORM"
        " IPGP AAOI ACMR VECO NVTS MXL PENG UCTT LASR AZTA INDI ICHR ERII LPTH".split()
    ),
    "software": tuple(
        "SHOP RBLX TTWO VEEV CRWV XYZ TYL SSNC PTC OKTA GEN DOCU DUOL RBRK PAYC MANH NTNX ESTC"
        " U APPF PCOR CVLT BSY GWRE PCTY TTAN QTWO CCC SPSC BILL KVYO PATH BOX FROG TENB QLYS"
        " SOUN WK ACIW AVPT BL ZETA DBX FRSH GTM BRZE PRGS YOU VERX BBAI INTA ALKT BB MQ NCNO"
        " TDC ALRM MBLY BLKB SAIL RPD CERT NAVN PD ASAN AMPL AI COUR CXM".split()
    ),
}
# From calls announced on this day in New York on, the added Companies are measured and are Peers.
LARGER_GROUP_FROM = date(2027, 1, 1)
VALIDATION_GROUP: dict[str, tuple[str, ...]] = {
    industry: first + ADDED_COMPANIES[industry]
    for industry, first in FIRST_VALIDATION_GROUP.items()
}
# The last Trading Day of each Company that is no longer listed, from its Form 25 at the SEC. It
# stays a Peer until then and is never replaced. Without its line here, every later call of its
# industry waits for its prices.
DELISTED: dict[str, date] = {}
WATCH_GROUP: dict[str, tuple[str, ...]] = {
    "nuclear": ("OKLO", "SMR", "LEU", "NNE", "BWXT"),
    "energy": ("CEG", "VST", "GEV", "BE", "FSLR", "EOSE"),
    "space": ("SPCX", "RKLB", "ASTS", "LUNR", "PL", "RDW", "FLY"),
    "evtol": ("JOBY", "ACHR", "BETA"),
    "quantum": ("IONQ", "RGTI", "QBTS", "QUBT", "INFQ"),
    "defense": ("LMT", "RTX", "NOC", "KTOS", "AVAV"),
    "robotics": ("SYM", "SERV", "ISRG", "RR"),
    "health": ("TEM", "RXRX", "CRSP", "HIMS", "NTLA"),
}


def companies(group: Group) -> list[str]:
    """The group's tickers, industry by industry."""
    industries = VALIDATION_GROUP if group is Group.VALIDATION else WATCH_GROUP
    return [ticker for tickers in industries.values() for ticker in tickers]


def group_of(ticker: str) -> Group | None:
    """The group `ticker` belongs to, or None when its calls are not read."""
    return next((group for group in Group if ticker in companies(group)), None)


def industry_of(ticker: str) -> str | None:
    """The industry `ticker` is listed under, or None when its calls are not read."""
    listed = {**VALIDATION_GROUP, **WATCH_GROUP}
    return next((name for name, tickers in listed.items() if ticker in tickers), None)


def counts_from(ticker: str) -> date:
    """From which announcement on a Company's calls are read and measured. An earlier one serves
    only as the previous call."""
    added = any(ticker in tickers for tickers in ADDED_COMPANIES.values())
    return LARGER_GROUP_FROM if added else VALIDATED_FROM


def peer_group(ticker: str, announced_on: date) -> tuple[str, ...]:
    """The industry that a call announced on that day in New York is compared with, the Company
    itself included. The earlier calls of an added Company, which nothing counts, are shown against
    the larger one."""
    if announced_on < LARGER_GROUP_FROM:
        for tickers in FIRST_VALIDATION_GROUP.values():
            if ticker in tickers:
                return tickers
    listed = {**VALIDATION_GROUP, **WATCH_GROUP}
    return next((tickers for tickers in listed.values() if ticker in tickers), ())
