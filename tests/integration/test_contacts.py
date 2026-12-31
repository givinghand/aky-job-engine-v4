import dataclasses
from base64 import b64encode

import pytest

from aky_job_engine.adapters import hunter
from aky_job_engine.pipelines import company_site, outreach
from aky_job_engine.security.crypto import decrypt

PAGE = "https://ornek.example/kariyer"


def people(*rows):
    return lambda *a, **k: [hunter.Found(f"{n}@ornek.example", n, role, 0.95, PAGE, 3) for n, role in rows]


@pytest.mark.parametrize(
    ("desk", "general", "found", "want"),
    [
        (["ik@ornek.example"], ["info@ornek.example"], [("a", "HR Manager"), ("b", "Project Manager")], ["ik"]),
        ([], ["info@ornek.example"], [("a", "HR Manager"), ("b", "Project Manager")], ["a"]),
        ([], ["info@ornek.example"], [], ["info"]),
        ([], [], [], []),
    ],
)
def test_the_companys_own_mailbox_comes_first(conn, settings, monkeypatch, desk, general, found, want):
    live = dataclasses.replace(settings, dry_run=False, hunter_key="k", data_key=b64encode(b"k" * 32).decode())
    cid = conn.execute(
        "insert into companies (legal_name, name_key) values ('Örnek Yapı', 'ornek yapi') returning id"
    ).fetchone()["id"]
    reads = []

    def look(company, web):
        reads.append(company)
        return company_site.Site("ornek.example", desk, general, dict.fromkeys([*desk, *general], PAGE))

    monkeypatch.setattr(company_site, "look", look)
    monkeypatch.setattr(hunter, "search", people(*found))
    app = {"company_id": cid, "company": "Örnek Yapı", "canonical_domain": None}
    rows = outreach.find_contacts(conn, live, app)
    assert sorted(decrypt(r["work_email_encrypted"], live).split("@")[0] for r in rows) == sorted(want)
    outreach.find_contacts(conn, live, app)
    assert len(reads) == 1
