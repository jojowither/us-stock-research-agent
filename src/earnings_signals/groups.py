"""The Companies whose Earnings Calls are read, by industry (ADR 0008)."""

from enum import StrEnum


class Group(StrEnum):
    VALIDATION = "validation"
    WATCH = "watch"


# A Company's peers are the others of its industry, so an industry here is also a peer group.
VALIDATION_GROUP: dict[str, tuple[str, ...]] = {
    "semiconductors": tuple(
        "NVDA AMD AVGO QCOM TXN INTC MU ADI MRVL NXPI MCHP ON AMAT LRCX KLAC TER MPWR SWKS"
        " CRUS LSCC ENTG ONTO CRDO ALAB AMKR".split()
    ),
    "software": tuple(
        "MSFT ORCL CRM ADBE NOW INTU PLTR SNOW DDOG MDB TEAM WDAY HUBS ADSK CDNS SNPS NET"
        " GTLB TWLO DT CRWD PANW ZS FTNT S".split()
    ),
}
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
