"""Which salary to ask for, per job (the same for Pocket's forms and Muse).

Germany: the normal answer (answers.salary_expectation, e.g. "45,000 EUR per year"). The higher one
(answers.salary_expectation_high, e.g. "55,000 EUR per year") when the job pays more: the ad states pay of about
55,000 or more, or the employer is one known to pay above the usual rate for analyst / data roles.
India: answers.salary_expectation_india, as before.
"""
from __future__ import annotations

import re

SALARY_Q = re.compile(r"salary|gehalt|compensation|vergütung|verguetung|pay expectation|ctc|einkommen|"
                      r"remuneration|jahresbrutto|brutto", re.I)

HIGH_FROM = 55_000                    # pay stated in the ad (middle of the range) from here: ask the higher figure

# Employers that pay data / analyst roles clearly above the usual German starting rate (big tech, well-funded
# tech and fintech, top consultancies, large banks and insurers, DAX industry). Kept short and well known.
WELL_PAYING = [
    "google", "alphabet", "amazon", "aws", "microsoft", "meta", "apple", "netflix", "spotify", "uber", "airbnb",
    "booking.com", "salesforce", "oracle", "ibm", "nvidia", "intel", "adobe", "databricks", "snowflake",
    "sap", "siemens", "bosch", "bmw", "mercedes", "volkswagen", "porsche", "audi", "allianz", "munich re",
    "deutsche bank", "commerzbank", "dz bank", "ing", "bayer", "basf", "merck", "boehringer", "infineon",
    "zalando", "delivery hero", "hellofresh", "n26", "trade republic", "celonis", "personio", "getyourguide",
    "sumup", "klarna", "revolut", "wise", "scalable capital", "raisin", "solaris", "auto1", "flix", "contentful",
    "mckinsey", "boston consulting", "bcg", "bain", "oliver wyman", "roland berger", "deloitte", "pwc", "kpmg",
    "ey", "ernst & young", "accenture", "jpmorgan", "j.p. morgan", "goldman sachs", "morgan stanley",
    "blackrock", "bloomberg",
]

_MONEY = re.compile(r"(?:€|eur\b|euro\b)\s*(\d{2,3})[.,]?(\d{3})?\s*(k\b)?|(\d{2,3})[.,]?(\d{3})?\s*(k\b)?\s*(?:€|eur\b|euro\b)"
                    r"|(\d{2,3})\s*k\b", re.I)
INDIA = re.compile(r"\bindia\b|bengaluru|bangalore|hyderabad|chennai|pune|mumbai|delhi|gurugram|gurgaon|noida|"
                   r"kolkata|ahmedabad|kochi|coimbatore", re.I)


def _amounts(text: str) -> list[int]:
    out = []
    for m in _MONEY.finditer(text or ""):
        g = m.groups()
        lead, tail, k = (g[0], g[1], g[2]) if g[0] else (g[3], g[4], g[5]) if g[3] else (g[6], None, "k")
        if not lead:
            continue
        value = int(lead) * 1000 + int(tail) if tail else int(lead) * 1000 if k else int(lead)
        if 20_000 <= value <= 250_000:                       # a yearly salary, not a monthly figure or a bonus
            out.append(value)
    return out


def stated_pay(description: str) -> int | None:
    """The yearly pay the ad states (middle of the first range), or None."""
    text = description or ""
    near = [m.start() for m in re.finditer(r"salary|gehalt|vergütung|pay|compensation|brutto|per year|p\.a\.|"
                                           r"jährlich|jahr|annual", text, re.I)]
    found = _amounts(text)
    if not found or not near:
        return None
    first = found[:2]
    return sum(first) // len(first)


def well_paying(company: str) -> bool:
    name = f" {(company or '').lower()} "
    return any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", name) for w in WELL_PAYING)


def salary_for(job: dict, profile: dict) -> tuple[str, str]:
    """(answer, why) for this job."""
    answers = profile.get("answers") or {}
    if INDIA.search(str(job.get("location") or "")) and answers.get("salary_expectation_india"):
        return str(answers["salary_expectation_india"]), "job in India"
    base = str(answers.get("salary_expectation") or "")
    high = str(answers.get("salary_expectation_high") or "")
    if not base:
        return "", "no salary answer in the profile: ask the user"       # never invent one
    if not high:
        return base, "your salary answer"
    pay = stated_pay(job.get("description") or "")
    if pay and pay >= HIGH_FROM:
        return high, f"the ad states about {pay:,} EUR"
    if pay:
        return base, f"the ad states about {pay:,} EUR"
    if well_paying(job.get("company") or ""):
        return high, f"{job.get('company')} pays above the usual rate"
    return base, "pay not stated: the usual answer"


def for_job(profile: dict, job: dict) -> dict:
    """The profile with this job's salary answer in it (forms then use it everywhere)."""
    answer, _ = salary_for(job, profile)
    if not answer:
        return profile
    return {**profile, "answers": {**(profile.get("answers") or {}), "salary_expectation": answer}}
