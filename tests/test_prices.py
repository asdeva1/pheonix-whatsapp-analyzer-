"""What credits cost and what analysis uses: 1,000 credits for ₹200, plus one credit for every 10 files read."""
import pytest

from app import ai, credits
from test_app import csrf, database  # noqa: F401
from test_credits import analyse, balance, cloud, give, ready, site  # noqa: F401


def add_photos(c, count):
    """Synthetic picture files on the first messages of the case."""
    with c.database.connect() as con:
        rows = con.execute("SELECT id, case_id FROM messages ORDER BY id LIMIT ?", (count,)).fetchall()
        for row in rows:
            con.execute("INSERT INTO media (message_id, case_id, name, mime, size, sha256, data) "
                        "VALUES (?,?,'p.jpg','image/jpeg',4,'x',?)", (row["id"], row["case_id"], b"jpeg"))
    return len(rows)


def test_a_thousand_credits_cost_two_hundred_rupees():
    assert credits.pack_credits(200) == 1000 and credits.pack_credits(750) == 3750
    assert all(bought == rupees * 5 for rupees, bought in credits.PACKS)
    assert credits.MIN_TOPUP == 200 and credits.DEEP_REPORT == 150


def test_a_bank_transfer_is_credited_at_the_same_price(site):
    owner, north = site
    owner.post("/platform/users/2/transfer", data={"csrf": csrf(owner), "rupees": 200, "reference": "UPI one"})
    assert balance(north) == 1000


@pytest.mark.parametrize("files, extra", [(0, 0), (1, 1), (10, 1), (100, 10), (2500, 250)])
def test_files_cost_ten_credits_a_hundred(files, extra):
    assert credits.price("full", 5000, files) == credits.FULL + extra
    assert credits.price("quick", 0, files) == credits.QUICK + extra


@pytest.mark.parametrize("mode", ["full", "quick"])
def test_an_analysis_that_reads_photos_shows_and_takes_the_extra(site, cloud, mode):
    owner, north = site
    give(owner, 200)
    url = ready(north)
    assert add_photos(north, 3)
    cloud.vision, plain = True, cloud.ask
    cloud.ask = lambda system, user, schema, attachments=(): (
        {"terms": ["quotation"]} if system == ai.EXPAND else plain(system, user, schema))
    words = {"terms": '["quotation"]'} if mode == "quick" else {}
    base = credits.price(mode, 1)
    seen = north.post(url + "/ai", data={"csrf": csrf(north), "question": "Who sent money?", "engine": "claude",
                                         "mode": mode} | words)
    assert f'<div class="big">{base + 1}</div>' in seen.text
    before = balance(north)
    assert analyse(north, url, mode=mode, **words).status_code == 303
    assert balance(north) == before - base - 1
