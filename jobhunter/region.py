"""Where the job search happens. Default: Germany. `region: india` in config.yaml switches to India:

- only jobs in India (Indian cities, or remote from India),
- with `internships_only: true` only internships,
- company job boards (Bosch, SAP, Siemens, ... and companies with big Indian offices) are filtered to India,
- German sources (job agency, englishjobs.de, Arbeitnow) are switched off; alert emails from Naukri, Internshala,
  foundit, Unstop, Wellfound, LinkedIn, Indeed India and Glassdoor are read.
"""
from __future__ import annotations

import re

INDIA_PLACES = re.compile(
    r"\b(india|bharat|bangalore|bengaluru|hyderabad|secunderabad|pune|chennai|mumbai|delhi|new delhi|ncr|gurgaon|"
    r"gurugram|noida|greater noida|kolkata|ahmedabad|gandhinagar|kochi|cochin|coimbatore|trivandrum|"
    r"thiruvananthapuram|jaipur|indore|chandigarh|mohali|visakhapatnam|vizag|vijayawada|warangal|nagpur|mysore|"
    r"mysuru|bhubaneswar|lucknow|thrissur|kozhikode|calicut|madurai|trichy|tiruchirappalli|vellore|mangalore|"
    r"mangaluru|hubli|surat|vadodara|nashik|thane|navi mumbai|faridabad|ghaziabad|bhopal|raipur|dehradun|"
    r"guntur|tirupati|karnataka|telangana|tamil nadu|maharashtra|kerala|andhra pradesh|gujarat|"
    r"uttar pradesh|west bengal|haryana|rajasthan|odisha)\b", re.I)
COUNTRY_CODE_IN = re.compile(r"(^|,\s*|\s)IN$|\bIND\b")      # "Pune, MH, IN" (capitals only)
OTHER_COUNTRY = re.compile(
    r"\b(united states|usa|u\.s\.|canada|united kingdom|uk|london|germany|deutschland|france|netherlands|"
    r"ireland|spain|poland|singapore|australia|japan|china|brazil|mexico|dubai|uae|emirates|saudi)\b", re.I)

# Words that mark an internship (and student roles that work like one).
INTERNSHIP = re.compile(r"\b(intern|interns|internship|internships|summer (analyst|associate|engineer|intern)|"
                        r"co-?op|apprentice(ship)?|trainee|student (developer|engineer|researcher|analyst|program)|"
                        r"industrial training|project trainee|research (intern|assistant))\b", re.I)
# For internships the exact job title matters less: any tech / data / AI internship counts.
TECH_INTERNSHIP = re.compile(
    r"\b(software|sde|developer|development|engineer|engineering|data|ai|a\.i\.|ml|machine learning|deep learning|"
    r"artificial intelligence|genai|gen ai|llm|nlp|computer vision|cv|analytics|analyst|python|java|web|"
    r"full[- ]?stack|front[- ]?end|back[- ]?end|cloud|devops|it|tech|technology|research|r&d|cyber|security|"
    r"app|android|ios|qa|testing|automation|robotics|iot|embedded|product)\b", re.I)

# Searched on every company job board in India mode.
INDIA_QUERIES = ["intern", "internship", "machine learning", "data science", "software engineer"]

# Companies with large tech / AI teams in India. Their own job systems, filtered to India.
# An address that does not answer is skipped quietly; the list grows by itself from alert-email links.
def _wd(name, host, site):
    tenant = host.split(".")[0]
    return {"name": name, "ats": "workday", "slug": f"{tenant}/{site}", "host": host, "tenant": tenant,
            "site": site}


def _sr(name, slug):
    return {"name": name, "ats": "smartrecruiters", "slug": slug}


INDIA_BOARDS = [
    _wd("NVIDIA", "nvidia.wd5.myworkdayjobs.com", "NVIDIAExternalCareerSite"),
    _wd("Salesforce", "salesforce.wd12.myworkdayjobs.com", "External_Career_Site"),
    _wd("Adobe", "adobe.wd5.myworkdayjobs.com", "external_experienced"),
    _wd("Intel", "intel.wd1.myworkdayjobs.com", "External"),
    _wd("Mastercard", "mastercard.wd1.myworkdayjobs.com", "CorporateCareers"),
    _wd("Thermo Fisher", "thermofisher.wd5.myworkdayjobs.com", "ThermoFisherCareers"),
    _wd("MSD", "msd.wd5.myworkdayjobs.com", "SearchJobs"),
    _sr("Bosch India", "BoschGroup"),
]


def region(config: dict) -> str:
    return str((config.get("search") or {}).get("region") or config.get("region") or "germany").lower()


def board_for_region(company: dict, where: str, internships: bool = False) -> dict:
    """The same company board, filtered to the search region's country (and to internship titles,
    so no job page is opened for roles that would be dropped anyway)."""
    if where != "india":
        return company
    board = {**company, "country_name": "India", "country": "IN", "country_code": "in",
             "country_pattern": INDIA_PLACES.pattern}
    if internships:
        board["title_pattern"] = INTERNSHIP.pattern
    return board


def in_india(location: str, remote: bool = False) -> bool:
    loc = location or ""
    if INDIA_PLACES.search(loc) or COUNTRY_CODE_IN.search(loc.strip()):
        return True
    if not (remote or re.search(r"\b(remote|anywhere|work from home|wfh)\b", loc, re.I)):
        return False
    # remote counts only when no other place is named ("Remote - US" and "Remote in Berlin" do not)
    rest = re.sub(r"\b(remote|work from home|wfh|hybrid|fully|100%|job|position|in|from|only|-|–|,|\(|\))\b|[-–,()/|]",
                  " ", loc, flags=re.I).strip()
    return not rest or bool(re.search(r"\b(apac|asia|global|worldwide|anywhere)\b", rest, re.I))


def is_internship(title: str) -> bool:
    return bool(INTERNSHIP.search(title or ""))


def for_job(profile: dict, job: dict) -> dict:
    """The profile as a job in India should see it: your Indian phone number (personal.phone_india) on the CV,
    the letter and application forms. Jobs elsewhere keep your normal number."""
    me = profile.get("personal") or {}
    india_phone = me.get("phone_india") or (profile.get("answers") or {}).get("phone_india")
    if not india_phone or not INDIA_PLACES.search(f"{job.get('location') or ''} {job.get('country') or ''}"):
        return profile
    return {**profile, "personal": {**me, "phone": str(india_phone)}}
