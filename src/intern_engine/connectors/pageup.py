"""PageUp career sites (Universal Orlando Resort).

The public list is server-rendered HTML, one table row per job:

    GET https://careers.pageuppeople.com/{tenant}/cw/en-us/listing/?page=N&page-items=100

    <a class="job-link" href="/851/cw/en-us/job/644091/voip-engineer">VOIP Engineer</a>
    <span class="location">Orlando, FL</span>

Only the /cw/ (external careers) pages are read; the site's robots.txt closes
/ci/ and others to automated readers. The list carries no publish date.
"""

from __future__ import annotations

import html as _html
import re

from ..models import INCOMPLETE_CAPPED, INCOMPLETE_STALLED, Fetch, Job, source_board_key
from ..net import Net

BASE = "https://careers.pageuppeople.com"
_PAGE_ITEMS = 100
_MAX_PAGES = 15
_LINK_RE = re.compile(r"<a\b(?=[^>]*\bjob-link\b)[^>]*>(.*?)</a>", re.I | re.S)
_HREF_RE = re.compile(r"href=[\"']([^\"']*/job/(\d+)[^\"']*)[\"']", re.I)
_LOCATION_RE = re.compile(
    r"<span\b[^>]*class=[\"'][^\"']*\blocation\b[^\"']*[\"'][^>]*>(.*?)</span>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")


class PageUpError(RuntimeError):
    pass


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(_TAG_RE.sub(" ", fragment or ""))).strip()


def parse(page: str, company: dict) -> list[Job]:
    tenant = company["slug"]
    links = list(_LINK_RE.finditer(page))
    jobs = []
    for i, link in enumerate(links):
        href = _HREF_RE.search(link.group(0))
        title = _clean(link.group(1))
        if not href or not title:
            continue
        end = links[i + 1].start() if i + 1 < len(links) else len(page)
        place = _LOCATION_RE.search(page, link.end(), end)
        path = _html.unescape(href.group(1)).split("?")[0]
        jobs.append(Job(
            id=f"pageup:{tenant}:{href.group(2)}",
            source="pageup",
            company=company["name"],
            company_slug=tenant,
            title=title,
            location=(_clean(place.group(1)) if place else "") or "—",
            url=path if path.startswith("http") else BASE + path,
            board_key=source_board_key(company, "pageup"),
        ))
    return jobs


async def fetch(company: dict, net: Net) -> Fetch:
    jobs: dict[str, Job] = {}
    for number in range(1, _MAX_PAGES + 1):
        page = await net.get_text(
            f"{BASE}/{company['slug']}/cw/en-us/listing/",
            params={"page": str(number), "page-items": str(_PAGE_ITEMS)})
        found = parse(page, company)
        if not found and number == 1:
            # An empty first page looks the same as a changed layout, so it is
            # reported as a failure and never as "no openings".
            raise PageUpError(f"no jobs recognized for tenant {company['slug']}")
        before = len(jobs)
        for job in found:
            jobs.setdefault(job.id, job)
        if len(found) < _PAGE_ITEMS:
            return Fetch(list(jobs.values()))
        if len(jobs) == before:
            return Fetch(list(jobs.values()), False, INCOMPLETE_STALLED)
    return Fetch(list(jobs.values()), False, INCOMPLETE_CAPPED)


async def description(job: Job, net: Net) -> str | None:
    from .. import pagetext
    text, posted = pagetext.extract(await net.get_text(job.url))
    if posted and not job.posted_at:
        job.posted_at = posted
    return text
