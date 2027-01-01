from . import (
    adzuna,
    ashby,
    greenhouse,
    jobicy,
    lever,
    personio,
    recruitee,
    rss,
    site,
    smartrecruiters,
    teamtailor,
    workable,
)
from .base import Collector

COLLECTORS: dict[str, Collector] = {
    "greenhouse": greenhouse.run,
    "lever": lever.run,
    "ashby": ashby.run,
    "adzuna": adzuna.run,
    "jobicy": jobicy.run,
    "rss": rss.run,
    "smartrecruiters": smartrecruiters.run,
    "recruitee": recruitee.run,
    "personio": personio.run,
    "workable": workable.run,
    "teamtailor": teamtailor.run,
    "site": site.run,
}
