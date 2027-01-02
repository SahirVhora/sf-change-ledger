from unittest.mock import patch

import pytest
from sapsf_shared.exceptions import SFClientError
from sf_audit.pull import _fetch_all_pages


@pytest.mark.parametrize(
    "links",
    [
        ["https://other.example/odata/v2/X"],
        ["?cursor=2", "/outside"],
    ],
)
def test_checks_every_link(links):
    pages = [{"d": {"__next": link}} for link in links]
    with patch("sf_audit.pull._request_json", side_effect=pages) as request:
        with pytest.raises(SFClientError):
            _fetch_all_pages("https://tenant.example", "X", {}, verbose=False)
        assert request.call_count == len(links)
        if len(links) > 1:
            assert (
                request.call_args.args[0]
                == "https://tenant.example/odata/v2/X?cursor=2"
            )
