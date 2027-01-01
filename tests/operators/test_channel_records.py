"""apply-channel takes its address from the posting records or makes no attempt."""

from __future__ import annotations

import pytest

from operators.core.channel import from_records


def entry(key, url="https://jobs.example.com/1", ambiguous=False, blockers=()):
    return {"channel_key": key, "url": None if ambiguous else url, "ambiguous": ambiguous, "blockers": list(blockers)}


class Bridge:
    def __init__(self, *channels):
        self.channels = list(channels)

    def job_channels(self, job_id):
        return {"job_id": job_id, "company": "Demo", "title": "Role", "channels": self.channels}


def test_the_only_open_channel_is_taken_with_its_recorded_address():
    found = from_records(Bridge(entry("linkedin", "https://l.example/1"), entry("indeed", blockers=["CV_STALE"])), 1)
    assert (found["target_url"], found["company"], found["title"]) == ("https://l.example/1", "Demo", "Role")


@pytest.mark.parametrize(
    "channels,asked,code",
    [
        ((entry("linkedin"), entry("indeed")), None, "CHOOSE_A_CHANNEL"),
        ((), None, "NO_OPEN_CHANNEL"),
        ((entry("linkedin"),), "kariyer.net", "CHANNEL_NOT_ON_RECORD"),
        ((entry("linkedin", ambiguous=True),), "linkedin", "AMBIGUOUS_TARGET"),
    ],
)
def test_no_address_when_the_records_do_not_name_one(channels, asked, code):
    found = from_records(Bridge(*channels), 1, asked)
    assert found["refused"] == code and "target_url" not in found
