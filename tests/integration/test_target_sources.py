"""A company of the register becomes a source by itself; its postings are closed, deduplicated and kept apart on failure."""

from aky_job_engine import database as db
from aky_job_engine.models import Batch, Posting
from aky_job_engine.net import SourceError
from aky_job_engine.pipelines import career_source, career_watch, classify, discover, registry, report, sources

TEXT = "Project controls, cost control and budget in an office. " * 12


def posting(source, ident, company="Demo", url=None, title="Project Controls Manager"):
    url = url or f"https://jobs.demo.example/job/{ident}"
    return Posting(source, ident, company, title, url, url, "Istanbul, Türkiye", TEXT)


def found_for(conn, monkeypatch, client=None):
    registry.load(conn)

    def examine(catalog_id, name, entry, client=None, details=15, evidence=()):
        out = sources.Found(catalog_id, sources.company_name(name), "OK", kind="site")
        out.token, out.batch = "https://jobs.demo.example/search", Batch(listed=3)
        out.page = career_source.Source("OK", careers_url="https://demo.example/careers")
        return out

    monkeypatch.setattr(sources, "examine", examine)
    return career_watch.run(conn, 1)


def test_a_found_list_becomes_a_source_and_survives_the_next_registry_sync(conn, monkeypatch):
    assert found_for(conn, monkeypatch)["sources"] == 1
    (src,) = discover.registered(conn)
    assert src["type"] == "site" and src["id"].startswith("site:")
    discover.sync_registry(conn)
    assert len(discover.registered(conn)) == 1
    row = conn.execute("select access, adapter, listed from career_checks").fetchone()
    assert (row["access"], row["adapter"], row["listed"]) == ("OK", "site", 3)


def test_discovery_stores_counts_isolates_failures_and_closes_what_is_gone(conn, monkeypatch):
    found_for(conn, monkeypatch)
    (src,) = discover.registered(conn)
    first = Batch([posting(src["id"], "a"), posting(src["id"], "b", title="Planning Manager")], listed=2)

    def broken(source, client):
        raise SourceError("HTTP_429")

    table = {"site": lambda s, c: first}
    kinds = ("greenhouse", "lever", "ashby", "adzuna", "jobicy", "rss", "smartrecruiters")
    totals = discover.run(conn, force=True, collectors=table | {k: broken for k in kinds})
    assert totals["new"] == 2 and totals["sources_failed"] > 0
    assert db.scalar(conn, "select listed from sources where id = %s", (src["id"],)) == 2
    # "b" is no longer listed; "a" is listed but not opened again.
    later = Batch(present=["a"], listed=1)
    assert discover.run(conn, src["id"], force=True, collectors={"site": lambda s, c: later})["closed"] == 1
    states = {r["external_id"]: r["status"] for r in conn.execute("select external_id, status from job_postings")}
    assert states == {"a": "NORMALIZED", "b": "CLOSED"}
    conn.execute("update job_postings set last_seen = now() - interval '20 days'")
    assert discover.close_stale(conn) == 1


def test_the_same_job_from_two_sources_is_one_job(conn):
    discover.sync_registry(conn)
    one = posting("alert:linkedin", "1", url="https://jobs.demo.example/job/9")
    assert discover.store(conn, one) == "new"
    assert discover.store(conn, posting("manual:owner", "2", url="https://jobs.demo.example/job/9")) == "duplicate"


def test_scoring_writes_the_channel(conn):
    discover.sync_registry(conn)
    discover.store(conn, posting("manual:owner", "1"))
    classify.run(conn)
    row = conn.execute("select channel, channel_reason from job_postings").fetchone()
    assert (row["channel"], row["channel_reason"]) == ("MANUAL", "PORTAL_NOT_CHECKED")


def test_the_panel_shows_source_state_per_company(conn, monkeypatch):
    found_for(conn, monkeypatch)
    (src,) = discover.registered(conn)
    batch = Batch([posting(src["id"], "a", company=src["company"])], listed=5, opened=1)
    discover.run(conn, src["id"], force=True, collectors={"site": lambda s, c: batch})
    classify.run(conn)
    conn.execute("update job_postings set status = 'SHORTLISTED'")
    rows = db.scalar(conn, "select aky.panel_companies(null)")
    row = next(r for r in rows if r["adapter"] == "site")
    assert (row["access"], row["listed"], row["jobs"], row["by_hand"]) == ("OK", 5, 1, 1)


def test_the_report_for_the_log_names_no_company(conn, monkeypatch):
    found_for(conn, monkeypatch)
    numbers = {r["catalog_id"] for r in conn.execute("select catalog_id from company_registry")}
    found = report.register_sources(conn)
    assert found and all(r["id"].split(":")[1] in numbers for r in found)
    rows, totals = report.target_sources(conn)
    names = [r["name"] for r in conn.execute("select name from company_registry")]
    assert len(rows) == len(names) and not [n for n in names if n in str(rows) + str(totals)]
