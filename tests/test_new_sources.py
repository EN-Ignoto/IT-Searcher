"""ADP and PageUp connectors, Workday priority, and rule-version carry-over."""

import asyncio
import json

import pytest

from intern_engine import config, filters_it, paths, pipeline, registry
from intern_engine.connectors import adp, pageup
from intern_engine.models import INCOMPLETE_STALLED, Fetch

TL = {"name": "ThreatLocker", "slug": "threatlocker", "ats": "adp",
      "cid": "abc-123", "cc_id": "19000101_000003"}
UO = {"name": "Universal Orlando Resort", "slug": "851", "ats": "pageup"}


def _row(n, title="SECURITY ANALYST LV.1", place=" Orlando, FL, US"):
    return {"itemID": f"{n}_1", "requisitionTitle": title, "clientRequisitionID": str(n),
            "postDate": "2026-10-30T03:05:00", "workLevelCode": {"shortName": "Full Time"},
            "requisitionLocations": [{"address": {"cityName": "Orlando"},
                                      "nameCode": {"shortName": place}}]}


class PagedNet:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    async def get_json(self, url, params=None, **_):
        self.calls.append((url, dict(params or {})))
        return self.answers[min(len(self.calls), len(self.answers)) - 1]

    async def get_text(self, url, params=None, **_):
        return await self.get_json(url, params)


def run(coro):
    return Fetch.of(asyncio.run(coro))


def test_adp_pages_by_rows_received_and_builds_the_public_link():
    net = PagedNet([
        {"jobRequisitions": [_row(i) for i in range(20)], "meta": {"totalNumber": 22}},
        {"jobRequisitions": [_row(20), _row(21)], "meta": {"totalNumber": 22}}])
    got = run(adp.fetch(TL, net))
    assert got.complete and len(got.jobs) == 22
    assert [c[1]["$skip"] for c in net.calls] == ["1", "21"]
    job = got.jobs[0]
    assert job.location == "Orlando, FL, US"
    assert job.posted_at == "2026-10-30T00:00:00Z"
    assert "cid=abc-123" in job.url and "jobId=0_1" in job.url


def test_adp_short_or_repeating_answers_never_count_as_complete():
    short = run(adp.fetch(TL, PagedNet([
        {"jobRequisitions": [_row(1)], "meta": {"totalNumber": 5}},
        {"jobRequisitions": [], "meta": {"totalNumber": 5}}])))
    assert not short.complete and short.incomplete_reason == INCOMPLETE_STALLED
    same = {"jobRequisitions": [_row(1)], "meta": {}}
    assert not run(adp.fetch(TL, PagedNet([same, same]))).complete
    assert not run(adp.fetch(TL, PagedNet([{"unexpected": 1}]))).complete


def test_adp_description_asks_for_the_same_career_center():
    net = PagedNet([{"jobRequisitions": [_row(7)], "meta": {"totalNumber": 1}},
                    {"itemID": "7_1", "requisitionDescription": "<p>Help</p>"}])
    job = run(adp.fetch(TL, net)).jobs[0]
    assert asyncio.run(adp.description(job, net)) == "<p>Help</p>"
    url, params = net.calls[-1]
    assert url.endswith("/job-requisitions/7_1") and params["ccId"] == "19000101_000003"


PAGE = """<tbody id="recent-jobs-content"><tr><td>
<a class="job-link" href="/851/cw/en-us/job/1/it-support-technician">IT Support &amp; Technician</a>
</td><td><span class="location">Orlando, FL</span></td></tr><tr><td>
<a href="/851/cw/en-us/job/2/cook" class="job-link">Cook</a></td></tr></tbody>"""


def test_pageup_rows_are_read_and_a_missing_place_is_not_borrowed():
    got = run(pageup.fetch(UO, PagedNet([PAGE])))
    assert got.complete
    assert [(j.id, j.title, j.location) for j in got.jobs] == [
        ("pageup:851:1", "IT Support & Technician", "Orlando, FL"),
        ("pageup:851:2", "Cook", "—")]
    assert got.jobs[0].url.startswith("https://careers.pageuppeople.com/851/cw/")


def test_pageup_unrecognized_page_is_a_failure_not_an_empty_board():
    with pytest.raises(pageup.PageUpError):
        run(pageup.fetch(UO, PagedNet(["<html>changed</html>"])))


def test_adp_record_requires_its_career_center():
    with pytest.raises(registry.RegistryCorrupt):
        registry.validate_company({"name": "X", "slug": "x", "ats": "adp"})


def test_priority_tenants_are_read_first_on_every_sweep():
    tenants = [{"name": f"T{i}", "slug": f"t{i}", "ats": "workday", "wd": "wd1", "site": "s"}
               for i in range(6)]
    cursor = 0
    for _ in range(3):
        chosen, cursor = pipeline.workday_slice(
            tenants, set(), cursor, size=2, priority=frozenset({"t5"}))
        assert chosen[0]["slug"] == "t5" and len(chosen) == 3


def test_configured_priority_tenants_exist_in_the_registry():
    known = {c["slug"] for c in registry.load() if c["ats"] == "workday"}
    assert set(config.load_config()["workday_priority"]) <= known


def test_a_rule_change_keeps_roles_whose_board_was_not_read_yet():
    def role(**kw):
        return {"is_open": True, "title": "Help Desk Technician", "section": "Remote",
                "location": "Remote - US", "rules_v": 5, **kw}
    store = {"ok": role(), "old": role(rules_v=4), "au": role(location="-REMOTE, AU-"),
             "local": role(section="Local", location="Orlando, FL")}
    pipeline.close_out_of_scope(store)
    assert {k for k, r in store.items() if r["is_open"]} == {"ok", "local"}


def test_manual_links_are_complete():
    with open(paths.MANUAL_LINKS_PATH, encoding="utf-8") as f:
        links = json.load(f)
    assert links and all(x["url"].startswith("https://") and x["name"] and x["place"]
                         for x in links)


@pytest.mark.parametrize("title,verdict", [
    ("IT Deployment Specialist", "keep"), ("IS Technician", "weak"),
    ("Specialist, IT Security", "keep"), ("IT Field Service Technician I", "keep"),
    ("Site Reliability Engineering Intern, Orlando, FL, Summer 2099", "keep"),
    ("SECURITY ANALYST LV.1", "weak"), ("Application Technician I", "weak"),
    ("Junior Cyber Hero Intern", "keep"),
    ("Regional Leader, Data Center Operations", "reject"),
    ("Technical Support Engineer-Turbine Blades & Vanes", "reject"),
    ("Data & Control Systems Technician (Starship Launch Hardware)", "reject"),
    ("Senior Security Analyst", "reject"),
])
def test_titles_from_the_december_audit(title, verdict):
    assert filters_it.title_verdict(title)[0] == verdict


@pytest.mark.parametrize("location,title,ok", [
    ("-REMOTE, AU-", "Technical Support Specialist", False),
    ("Remote (United States)", "Technical Support Engineer- OH or TX", False),
    ("Remote (United States)", "Technical Support Engineer - FL or TX", True),
    ("Remote", "Help Desk Technician", True), ("Remote, US", "IT Support", True),
    ("US, Remote", "IT Support", True), ("Remote-USA", "IT Support", True),
])
def test_remote_places_from_the_december_audit(location, title, ok):
    assert filters_it.remote_open_to_florida(location, title)[0] is ok


def test_a_degree_or_two_years_is_a_stretch_not_a_rejection():
    text = ("Requirements:\nBachelors degree in the IT field or minimum of 2 years experience "
            "supporting enterprise information systems.\nYou will answer tickets, support "
            "Windows laptops and printers, and help end users with the VPN every day.")
    got = filters_it.assess("System Administrator", text)
    assert got["verdict"] == "keep" and got["fit"] == filters_it.FIT_STRETCH
    both = text.replace("field or minimum", "field and a minimum")
    assert filters_it.assess("System Administrator", both)["verdict"] == "reject"


def test_the_no_degree_figure_applies_when_a_posting_lists_alternatives():
    line = ("Requires a High School Diploma or equivalent and a minimum of 10 years of prior "
            "relevant experience or 2 years post-Secondary/Associates Degree with a minimum of "
            "6 years of prior related experience.")
    duties = "\nYou will support Windows laptops, printers and the VPN for end users every day."
    assert filters_it.assess("IT Support Technician", line + duties)["verdict"] == "reject"
    easy = "High School Diploma and 1 year of help desk experience required." + duties * 2
    assert filters_it.assess("IT Support Technician", easy)["fit"] == filters_it.FIT_STRETCH


def test_quoted_evidence_is_never_cut_mid_word():
    text = "Extraordinary training provided by colleagues. This is an entry level role. " * 4
    quote = filters_it._excerpt(text, 100, 111)
    assert set(quote.split()) <= set(text.split())


def test_a_standing_role_on_a_local_board_does_not_age_out():
    text = "<p>Entry level. " + "Support Windows laptops, printers, tickets and the VPN. " * 5
    job = {**_row(1, "IT Support Technician"), "postDate": "2020-01-01T00:00:00"}
    fetched = run(adp.fetch(TL, PagedNet([
        {"jobRequisitions": [job], "meta": {"totalNumber": 1}}])))
    fetched.jobs[0].description = text
    cfg = config.load_config()
    for ats, kept in (("adp", 1), ("greenhouse", 0)):
        out = asyncio.run(pipeline.classify(
            [({**TL, "ats": ats}, fetched, None)], cfg, {}, None, None))
        assert len(out["kept"]) == kept
