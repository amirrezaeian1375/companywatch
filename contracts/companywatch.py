# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

"""
CompanyWatch - is this company alive, according to the register itself?

The problem
-----------
Before you sign with a company you check that it exists. The official source is
the UK companies register published by Companies House, and every company page
carries the register's own one word answer in a labelled field:

    Company status
    Active

    Company status
    Dissolved

    Company status
    Liquidation

and, when the company has died, the date it died on:

    Dissolved on
    10 July 2018

That field is the answer. What people actually do today is open the page by
hand, or pay a data vendor whose copy may be a day or a month old, or trust a
search engine snippet. A vendor copy is a copy: one operator, one refresh
schedule, no receipt.

This contract reads the register directly, under GenLayer consensus, and stores
what the register said: the status word verbatim, the date if the register
printed one, and the moment it was read.

The design, in one paragraph
---------------------------
One record per company page, ids C1, C2, capped at 2000. A write fetches the
page with a plain HTTP GET, reads the labelled field twice, once in code and
once by a model, and refuses unless the two readings agree. The code reading is
what gets stored, because it is the register's own bytes; the model reading is
the cross check, because a parse that silently matched the wrong element would
otherwise look like a pass. Every validator fetches the page again, repeats both
readings from its own fetch, and certifies the leader only if the whole tuple
matches: state, status, status line, date and reason.

Four statuses, because the register's own vocabulary reduces to four facts a
caller acts on:

    ACTIVE       the register says the company is active, including
                 "Active - Proposal to Strike Off", which is still active today
    DISSOLVED    the company has been dissolved or removed
    INSOLVENCY   liquidation, administration, receivership or a voluntary
                 arrangement: the company is alive but not in its own hands
    OTHER        any other status the register prints, stored verbatim and
                 classified as none of the above

What the validator does
-----------------------
It re-fetches, re-parses the labelled field from its own bytes, re-runs its own
model reading, rebuilds the tuple and compares all of it. It also requires the
stored status line to appear in its own copy of the page, so a leader cannot
store a status word no validator was served. A validator that cannot read the
page at all returns False, except when the leader also could not read it and
said so with the same reason: two readers that failed the same way agree, and
turning that agreement into a disagreement about an exception is what leaves a
transaction undetermined with nothing stored.

Limits, stated up front
-----------------------
Only find-and-update.company-information.service.gov.uk, https, no port, no
credentials, and only paths of the form /company/<number>, because anything
wider is a way to point a reader somewhere else while the URL still looks
official. The status field is read as printed; the contract does not interpret
filing history, accounts or officers, and it does not compute whether a status
is stale, because it does not know today's date. A company the register has not
yet recorded is a fetch failure, not a verdict. This is a report of what the
register declares, not legal or financial advice.
"""

import json
import re
from dataclasses import dataclass

from genlayer import *

ALLOWED_HOSTS = (
    "company-information.service.gov.uk",
    "find-and-update.company-information.service.gov.uk",
)
PATH_RE = r"^/company/[0-9A-Za-z]{2,10}$"

MIN_PAGE_CHARS = 200
MAX_PAGE_CHARS = 400000
MAX_STATUS_CHARS = 60
MAX_DATE_CHARS = 40
MAX_COMPANIES = 2000
MAX_LIST = 20

S_UNRESOLVED = "UNRESOLVED"
S_SETTLED = "SETTLED"

V_ACTIVE = "ACTIVE"
V_DISSOLVED = "DISSOLVED"
V_INSOLVENCY = "INSOLVENCY"
V_OTHER = "OTHER"
VERDICTS = (V_ACTIVE, V_DISSOLVED, V_INSOLVENCY, V_OTHER)

INSOLVENCY_WORDS = ("liquidation", "administration", "receivership",
                    "insolvency", "voluntary arrangement")
OTHER_WORDS = ("converted / closed", "closed", "removed", "registered", "open")

R_SOURCE_FETCH_FAILED = "SOURCE_FETCH_FAILED"
R_SOURCE_EMPTY = "SOURCE_EMPTY_OR_UNREADABLE"
R_SOURCE_TOO_LARGE = "SOURCE_TOO_LARGE"
R_STATUS_MISSING = "STATUS_MISSING"
R_STATUS_TOO_LONG = "STATUS_TOO_LONG"
R_STATUS_UNKNOWN = "STATUS_UNKNOWN"
R_DATE_INVALID = "DATE_INVALID"
R_READINGS_DISAGREE = "READINGS_DISAGREE"
REASONS = (
    R_SOURCE_FETCH_FAILED,
    R_SOURCE_EMPTY,
    R_SOURCE_TOO_LARGE,
    R_STATUS_MISSING,
    R_STATUS_TOO_LONG,
    R_STATUS_UNKNOWN,
    R_DATE_INVALID,
    R_READINGS_DISAGREE,
)

_DATE_RE = r"^\d{1,2} [A-Z][a-z]+ \d{4}$"
_WS_RE = re.compile(r"\s+")


# ------------------------------------------------------------------ record


@allow_storage
@dataclass
class Company:
    id: str
    source_url: str
    owner: Address
    state: str
    status: str
    status_line: str
    status_date: str
    checked_at: str
    version: u256
    reason: str


# ---------------------------------------------------------------- normalising


def _squash(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _as_text(value) -> str:
    """The runner hands a web body over as bytes and a status as an int, and a
    mock can hand either over as either. One decoder for all four shapes, and
    an int that is not a body decodes to its digits so a status check written
    against this helper cannot be silently dead."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return ""
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    return ""


def _status_text(value) -> str:
    return _as_text(value).strip()


def _response_field(response, names: tuple):
    for name in names:
        if isinstance(response, dict):
            if name in response:
                return response[name]
        elif hasattr(response, name):
            return getattr(response, name)
    return None


def _html_to_text(raw: str) -> str:
    """Drop the machinery, keep the words. A status word sitting inside a
    script or a style block is not the register speaking."""
    text = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1>", " ", raw)
    text = re.sub(r"(?s)<!--.*?-->", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&#x27;", "'").replace("&#39;", "'")
                .replace("&nbsp;", " "))
    return _squash(text)


def _host_of(url: str) -> str:
    if not url.startswith("https://"):
        return ""
    rest = url[len("https://"):]
    authority = rest.split("/", 1)[0]
    if ":" in authority or "@" in authority or authority == "":
        # A port or a credential block is a different destination wearing an
        # official looking name.
        return ""
    return authority.lower()


def _url_ok(url: str) -> bool:
    if not isinstance(url, str) or len(url) < 20 or len(url) > 300:
        return False
    if _host_of(url) not in ALLOWED_HOSTS:
        return False
    path = url[len("https://") + len(_host_of(url)):]
    return re.match(PATH_RE, path) is not None


# ------------------------------------------------------------------ reading


def _field_of(raw: str, element_id: str) -> str:
    """The text of one labelled element, read off the markup by its id rather
    than off any line layout, because how the bytes are broken into lines is
    not this contract's business."""
    marker = 'id="%s"' % element_id
    at = raw.find(marker)
    if at < 0:
        return ""
    open_end = raw.find(">", at)
    close = raw.find("</dd>", at)
    if open_end < 0 or close < 0 or open_end > close:
        return ""
    # Start after the closing bracket of the opening tag, or the tag tail,
    # which is markup and not the register's words, rides along in the value.
    inner = raw[open_end + 1:close]
    inner = re.sub(r"(?s)<[^>]+>", " ", inner)
    inner = (inner.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                  .replace("&quot;", '"').replace("&nbsp;", " "))
    return _squash(inner)


def _classify(status_line: str) -> str:
    lowered = status_line.lower()
    if lowered.startswith("active"):
        return V_ACTIVE
    if lowered.startswith("dissolved"):
        return V_DISSOLVED
    for word in INSOLVENCY_WORDS:
        if lowered.startswith(word):
            return V_INSOLVENCY
    for word in OTHER_WORDS:
        if lowered == word:
            return V_OTHER
    return ""


def _read_field(raw: str) -> dict:
    """The code reading of the register's labelled field. Returns the verdict,
    the verbatim line, the printed date and a refusal reason; the reason is
    empty exactly when the reading is worth storing."""
    status_line = _field_of(raw, "company-status")
    if status_line == "":
        return {"status": "", "status_line": "", "status_date": "",
                "reason": R_STATUS_MISSING}
    if len(status_line) > MAX_STATUS_CHARS:
        return {"status": "", "status_line": "", "status_date": "",
                "reason": R_STATUS_TOO_LONG}
    status = _classify(status_line)
    if status == "":
        return {"status": "", "status_line": status_line, "status_date": "",
                "reason": R_STATUS_UNKNOWN}
    status_date = _field_of(raw, "cessation-date")
    if status_date != "" and re.match(_DATE_RE, status_date) is None:
        return {"status": "", "status_line": status_line, "status_date": "",
                "reason": R_DATE_INVALID}
    if len(status_date) > MAX_DATE_CHARS:
        status_date = ""
    return {"status": status, "status_line": status_line,
            "status_date": status_date, "reason": ""}


def _reading_region(text: str) -> str:
    """The slice of the page the model is shown: the register's own status
    block and a little of its surroundings, never the whole page."""
    lowered = text.lower()
    at = lowered.find("company status")
    if at < 0:
        return ""
    start = max(0, at - 200)
    return text[start:at + 400]


def _model_reading(region: str) -> dict:
    """The second, independent reading of the same field. The model is asked to
    transcribe what the register prints, nothing more; the code reading decides
    what gets stored and a model that transcribes something else is a refusal."""
    prompt = (
        "The following text is an extract from a page of the UK companies "
        "register. Report exactly what the register prints in its labelled "
        "status field, and the date printed next to the label 'Dissolved on' "
        "if any. Do not infer, do not correct, do not answer from knowledge. "
        "Answer with a JSON object with the two keys 'status' and 'date'; use "
        "an empty string for a date that is not printed.\n\n" + region
    )
    try:
        raw = gl.nondet.exec_prompt(prompt, response_format="json")
    except Exception:
        raw = None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = None
    if not isinstance(raw, dict):
        return {"status": "", "status_date": ""}
    return {"status": _squash(_as_text(raw.get("status"))),
            "status_date": _squash(_as_text(raw.get("date")))}


def _fetch(url: str) -> tuple:
    """Read the page with a plain HTTP GET.

    Returns the raw text and a refusal reason, empty when the page is worth
    reading. The reason travels inside the result rather than as an exception,
    so a validator that fails the same way can agree with the leader instead of
    leaving the transaction undetermined with nothing stored.
    """
    try:
        response = gl.nondet.web.get(url)
    except Exception:
        return ("", R_SOURCE_FETCH_FAILED)
    if response is None:
        return ("", R_SOURCE_FETCH_FAILED)
    if _status_text(_response_field(response, ("status", "status_code"))) != "200":
        return ("", R_SOURCE_FETCH_FAILED)
    raw = _as_text(_response_field(response, ("body", "text", "content")))
    if len(raw) > MAX_PAGE_CHARS:
        return ("", R_SOURCE_TOO_LARGE)
    if len(_html_to_text(raw)) < MIN_PAGE_CHARS:
        return ("", R_SOURCE_EMPTY)
    return (raw, "")


def _decide(raw: str) -> dict:
    """One reading of one page: the code parse, then the model cross check."""
    reading = _read_field(raw)
    if reading["reason"] != "":
        return {"state": S_UNRESOLVED, "reason": reading["reason"],
                "status": "", "status_line": "", "status_date": ""}
    region = _reading_region(_html_to_text(raw))
    if region == "":
        return {"state": S_UNRESOLVED, "reason": R_STATUS_MISSING,
                "status": "", "status_line": "", "status_date": ""}
    spoken = _model_reading(region)
    if (spoken["status"].lower() != reading["status_line"].lower()
            or spoken["status_date"] != reading["status_date"]):
        return {"state": S_UNRESOLVED, "reason": R_READINGS_DISAGREE,
                "status": "", "status_line": "", "status_date": ""}
    return {"state": S_SETTLED, "reason": "", "status": reading["status"],
            "status_line": reading["status_line"],
            "status_date": reading["status_date"]}


def _fail(reason: str) -> dict:
    return {"state": S_UNRESOLVED, "reason": reason, "status": "",
            "status_line": "", "status_date": ""}


def _same_reading(claimed: dict, own: dict) -> bool:
    for key in ("state", "status", "status_line", "status_date", "reason"):
        if _as_text(claimed.get(key)) != _as_text(own.get(key)):
            return False
    return True


def _certify(claimed: dict, raw: str, failure: str) -> bool:
    """Whether a validator that holds these bytes certifies this leader result."""
    if failure != "":
        # This validator could not read the page. It certifies a leader that
        # reported the same refusal, and refuses one that claims to have read
        # what this validator could not fetch.
        return (_as_text(claimed.get("state")) == S_UNRESOLVED
                and _as_text(claimed.get("reason")) == failure)
    if not isinstance(claimed, dict):
        return False
    if _as_text(claimed.get("state")) == S_UNRESOLVED:
        reason = _as_text(claimed.get("reason"))
        if reason in (R_SOURCE_FETCH_FAILED, R_SOURCE_TOO_LARGE, R_SOURCE_EMPTY):
            # The leader refused on transport grounds this validator does not
            # share: it read the page, so the refusal is not reproducible here.
            return False
        return _same_reading(claimed, _decide(raw))
    own = _decide(raw)
    if not _same_reading(claimed, own):
        return False
    # The stored status line has to be printed in this validator's own copy of
    # the page, so a status word no validator was served cannot be stored.
    page = _html_to_text(raw)
    return _squash(_as_text(claimed.get("status_line"))).lower() in page.lower()


class CompanyWatch(gl.Contract):
    companies: TreeMap[str, Company]
    by_url: TreeMap[str, str]
    next_id: u256

    def __init__(self):
        self.next_id = u256(1)

    def _get(self, company_id: str) -> Company:
        if company_id not in self.companies:
            raise gl.vm.UserError("RECORD_NOT_FOUND")
        return self.companies[company_id]

    def _open(self, source_url: str) -> str:
        """One URL is one record, so two callers checking the same company
        share one record and a re-check refreshes it instead of forking it."""
        if source_url in self.by_url:
            return self.by_url[source_url]
        if int(self.next_id) > MAX_COMPANIES:
            raise gl.vm.UserError("CAPACITY_REACHED")
        company_id = "C" + str(int(self.next_id))
        self.companies[company_id] = Company(
            id=company_id,
            source_url=source_url,
            owner=gl.message.sender_address,
            state=S_UNRESOLVED,
            status="",
            status_line="",
            status_date="",
            checked_at="",
            version=u256(0),
            reason="",
        )
        self.by_url[source_url] = company_id
        self.next_id = u256(int(self.next_id) + 1)
        return company_id

    def _store(self, company: Company, result: dict) -> str:
        """Write one consensus result onto one record.

        A settled reading carries its status, its verbatim line and its date. A
        refused one carries a reason and nothing else: the status, the line and
        the date are cleared rather than left over from an earlier reading, so
        a failure can never wear the evidence of a success.
        """
        company.checked_at = gl.message_raw["datetime"]
        company.version = u256(int(company.version) + 1)
        company.state = _as_text(result.get("state")) or S_UNRESOLVED
        if company.state == S_SETTLED:
            company.status = _as_text(result.get("status"))
            company.status_line = _as_text(result.get("status_line"))
            company.status_date = _as_text(result.get("status_date"))
            company.reason = ""
        else:
            company.status = ""
            company.status_line = ""
            company.status_date = ""
            company.reason = _as_text(result.get("reason"))
        return company.state

    def _check(self, company_id: str) -> str:
        company = self._get(company_id)
        url = company.source_url

        def leader_fn():
            raw, failure = _fetch(url)
            if failure != "":
                return _fail(failure)
            return _decide(raw)

        def validator_fn(leaders_result) -> bool:
            if not isinstance(leaders_result, gl.vm.Return):
                return False
            claimed = leaders_result.calldata
            raw, failure = _fetch(url)
            return _certify(claimed, raw, failure)

        result = gl.vm.run_nondet_unsafe(leader_fn, validator_fn)
        return self._store(company, result)

    @gl.public.write
    def check(self, source_url: str) -> str:
        """Read one company page under consensus and store what the register
        declares. Returns the record id, which is stable across re-checks."""
        if not _url_ok(source_url):
            raise gl.vm.UserError("URL_INVALID")
        company_id = self._open(source_url)
        self._check(company_id)
        return company_id

    @gl.public.write
    def check_all(self, source_urls: list) -> str:
        """Check several company pages in one transaction.

        Each page still gets its own consensus block with its own fetch, its own
        two readings and its own certification, so batching changes the number
        of transactions and nothing about the evidence. At most MAX_LIST urls
        per call, which keeps one transaction inside one budget. Returns the
        states as id:state pairs, comma separated, in the order given.
        """
        if not isinstance(source_urls, list) or len(source_urls) == 0:
            raise gl.vm.UserError("URLS_INVALID")
        if len(source_urls) > MAX_LIST:
            raise gl.vm.UserError("TOO_MANY_URLS")
        # Every url is checked before any record is opened, so a batch with one
        # bad url in it leaves nothing behind: either the whole batch is worth
        # reading or the transaction opens nothing at all.
        for source_url in source_urls:
            if not _url_ok(source_url):
                raise gl.vm.UserError("URL_INVALID")
        pairs = []
        for source_url in source_urls:
            company_id = self._open(source_url)
            # Captured at definition time, not read off the loop variable, so
            # the closure replayed on the validators carries the url of this
            # company and not the one the loop ended on.
            target = company_id

            def one(target=target):
                return self._check(target)

            state = one()
            pairs.append(company_id + ":" + state)
        return ",".join(pairs)

    @gl.public.view
    def rules(self) -> dict:
        return {
            "allowed_hosts": list(ALLOWED_HOSTS),
            "path": PATH_RE,
            "verdicts": list(VERDICTS),
            "reasons": list(REASONS),
            "insolvency_words": list(INSOLVENCY_WORDS),
            "other_words": list(OTHER_WORDS),
            "min_page_chars": MIN_PAGE_CHARS,
            "max_page_chars": MAX_PAGE_CHARS,
            "max_status_chars": MAX_STATUS_CHARS,
            "max_date_chars": MAX_DATE_CHARS,
            "max_companies": MAX_COMPANIES,
            "max_list": MAX_LIST,
        }

    @gl.public.view
    def count(self) -> int:
        return len(self.companies)

    @gl.public.view
    def list_companies(self) -> list:
        out = []
        for company_id in self.companies:
            company = self.companies[company_id]
            out.append({
                "id": company.id,
                "source_url": company.source_url,
                "state": company.state,
                "status": company.status,
            })
            if len(out) >= MAX_LIST:
                break
        return out

    @gl.public.view
    def get_record(self, company_id: str) -> dict:
        company = self._get(company_id)
        return {
            "id": company.id,
            "source_url": company.source_url,
            "owner": company.owner,
            "state": company.state,
            "status": company.status,
            "status_line": company.status_line,
            "status_date": company.status_date,
            "checked_at": company.checked_at,
            "version": int(company.version),
            "reason": company.reason,
        }

    @gl.public.view
    def is_active(self, company_id: str) -> bool:
        company = self._get(company_id)
        return company.state == S_SETTLED and company.status == V_ACTIVE
