"""ADP Workforce Now career centers (ThreatLocker in Orlando).

The employer's own careers page loads its list from one public endpoint:

    GET https://workforcenow.adp.com/mascsr/default/careercenter/public/events/
        staffing/v1/job-requisitions?cid={cid}&ccId={ccId}&lang=en_US&locale=en_US

`cid` and `ccId` are in every apply link on that page. ADP answers about 20
rows at a time whatever is asked for, so `$skip` (one-based) advances by the
rows actually received until `meta.totalNumber` is reached.

The same address plus /{itemID} returns the posting text.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from ..models import (
    INCOMPLETE_CAPPED,
    INCOMPLETE_MALFORMED,
    INCOMPLETE_STALLED,
    Fetch,
    Job,
    clean_listing,
    source_board_key,
)
from ..net import Net

API = ("https://workforcenow.adp.com/mascsr/default/careercenter/public/events/"
       "staffing/v1/job-requisitions")
PAGE = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
_MAX_PAGES = 25


def _params(cid: str, cc_id: str) -> dict[str, str]:
    return {"cid": cid, "ccId": cc_id, "lang": "en_US", "locale": "en_US"}


def _location(row: dict) -> str:
    places = []
    for item in row.get("requisitionLocations") or []:
        if not isinstance(item, dict):
            continue
        name = str((item.get("nameCode") or {}).get("shortName") or "").strip()
        if not name:
            address = item.get("address") or {}
            state = (address.get("countrySubdivisionLevel1") or {}).get("codeValue")
            name = ", ".join(str(p) for p in (address.get("cityName"), state) if p)
        if name and name not in places:
            places.append(name)
    return "; ".join(places) or "—"


def _job(row: dict, company: dict) -> Job | None:
    item_id = str(row.get("itemID") or "").strip()
    title = str(row.get("requisitionTitle") or "").strip()
    if not item_id or not title:
        return None
    posted = str(row.get("postDate") or "")
    requisition = row.get("clientRequisitionID")
    link = {"cid": company["cid"], "ccId": company["cc_id"], "jobId": item_id,
            "lang": "en_US", "source": "CC2"}
    return Job(
        id=f"adp:{company['slug']}:{item_id}",
        source="adp",
        company=company["name"],
        company_slug=company["slug"],
        title=title,
        location=_location(row),
        url=f"{PAGE}?{urlencode(link)}",
        # No time zone is published, so only the day is claimed.
        posted_at=f"{posted[:10]}T00:00:00Z" if re.match(r"\d{4}-\d{2}-\d{2}", posted) else None,
        board_key=source_board_key(company, "adp"),
        requisition_id=str(requisition) if requisition else None,
        employment_hint=(row.get("workLevelCode") or {}).get("shortName"),
    )


async def fetch(company: dict, net: Net) -> Fetch:
    jobs: dict[str, Job] = {}
    received = 0
    unreadable = False
    for _ in range(_MAX_PAGES):
        params = {**_params(company["cid"], company["cc_id"]),
                  "$top": "20", "$skip": str(received + 1)}
        data = await net.get_json(API, params=params)
        rows = clean_listing(data, "jobRequisitions")
        if rows is None:
            return Fetch(list(jobs.values()), False, INCOMPLETE_MALFORMED)
        before = len(jobs)
        for row in rows:
            job = _job(row, company)
            if job is None:
                unreadable = True
            else:
                jobs.setdefault(job.id, job)
        received += len(rows)
        total = (data.get("meta") or {}).get("totalNumber")
        if not rows or (isinstance(total, int) and received >= total):
            short = isinstance(total, int) and received < total
            reason = (INCOMPLETE_MALFORMED if unreadable
                      else INCOMPLETE_STALLED if short else None)
            return Fetch(list(jobs.values()), reason is None, reason)
        if len(jobs) == before:
            return Fetch(list(jobs.values()), False, INCOMPLETE_STALLED)
    return Fetch(list(jobs.values()), False, INCOMPLETE_CAPPED)


async def description(job: Job, net: Net) -> str | None:
    cid = re.search(r"[?&]cid=([^&]+)", job.url)
    cc_id = re.search(r"[?&]ccId=([^&]+)", job.url)
    if not cid or not cc_id:
        return None
    data = await net.get_json(f"{API}/{job.id.rsplit(':', 1)[-1]}",
                              params=_params(cid.group(1), cc_id.group(1)))
    return data.get("requisitionDescription") if isinstance(data, dict) else None
