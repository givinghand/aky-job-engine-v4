from . import adzuna, ashby, greenhouse, jobicy, lever, rss, smartrecruiters
from .base import Collector

COLLECTORS: dict[str, Collector] = {
    "greenhouse": greenhouse.run,
    "lever": lever.run,
    "ashby": ashby.run,
    "adzuna": adzuna.run,
    "jobicy": jobicy.run,
    "rss": rss.run,
    "smartrecruiters": smartrecruiters.run,
}
