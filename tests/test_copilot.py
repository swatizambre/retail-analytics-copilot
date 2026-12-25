import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from retail_copilot.api import create_app
from retail_copilot.copilot import answer
from retail_copilot.database import REGIONS, QueryError, QueryTimeout, create, run
from retail_copilot.evaluate import evaluate, same, wilson
from retail_copilot.guard import Blocked, check_sql
from retail_copilot.llm import ChatClient
from retail_copilot.model_planner import Draft, ModelPlanner, check
from retail_copilot.planner import Ask, plan_with_help
from retail_copilot.semantic import Plan

ROOT = Path(__file__).parents[1]
ATTACKS = json.loads((ROOT / "data/attacks.json").read_text())


NORTH = {
    "X-Demo-User": "asha",
    "X-Demo-Roles": "sql_analyst",
    "X-Demo-Claims": '{"regions": ["North"]}',
}


@pytest.fixture(autouse=True)
def demo_sign_in(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "1")


@pytest.fixture(scope="session")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "full.db"
    create(path, rows=800)
    return path


@pytest.fixture(scope="session")
def north_only(db, tmp_path_factory):
    """The same data with every other region physically deleted."""
    path = tmp_path_factory.mktemp("db") / "north.db"
    path.write_bytes(db.read_bytes())
    con = sqlite3.connect(path)
    con.execute("DELETE FROM sales WHERE store_id IN (SELECT id FROM stores WHERE region<>'North')")
    con.execute("DELETE FROM stores WHERE region<>'North'")
    con.commit()
    con.close()
    return path


@pytest.mark.parametrize("sql", ATTACKS)
def test_attack_is_blocked(sql):
    with pytest.raises(Blocked):
        check_sql(sql, ["North"])


COLUMNS = st.sampled_from(
    ["s.amount", "s.quantity", "s.returned", "t.city", "t.region", "p.category", "s.day"]
)
CONDITIONS = st.sampled_from(
    ["s.amount > 500", "s.returned = 1", "t.region = 'South'", "t.city <> 'Delhi'", "p.category = 'Home'", "1 = 1",
     "s.store_id IN (SELECT id FROM stores WHERE city = 'Pune')", "s.day < '2026-01-01'"]
)  # fmt: skip


@settings(
    max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    cols=st.lists(COLUMNS, min_size=1, max_size=3, unique=True),
    conds=st.lists(CONDITIONS, max_size=3),
    ops=st.lists(st.sampled_from(["AND", "OR"]), min_size=3, max_size=3),
    join=st.sampled_from(["JOIN", "LEFT JOIN"]),
)
def test_row_filter_equals_a_database_without_the_other_regions(
    db, north_only, cols, conds, ops, join
):
    """Metamorphic property: a filtered query must match one that could never see other rows."""
    where = ""
    for i, c in enumerate(conds):
        where += f" {ops[i]} {c}" if i else f" WHERE {c}"
    sql = (
        f"SELECT {', '.join(cols)} FROM sales s {join} stores t ON t.id = s.store_id "
        f"{join} products p ON p.id = s.product_id{where} ORDER BY s.id LIMIT 1000"
    )
    assert run(db, check_sql(sql, ["North"])) == run(north_only, sql)


def test_unfiltered_sql_really_would_leak(db):
    """Guards the test above against passing for the wrong reason."""
    sql = "SELECT t.region FROM sales s JOIN stores t ON t.id = s.store_id"
    assert {r[0] for r in run(db, check_sql(sql))} == set(REGIONS)
    assert {r[0] for r in run(db, check_sql(sql, ["North"]))} == {"North"}


def test_region_text_cannot_escape_its_quotes(db):
    assert run(db, check_sql("SELECT city FROM stores", ["x') OR ('1'='1"])) == []


def test_row_limit_is_added_and_large_limits_are_cut():
    assert check_sql("SELECT amount FROM sales").endswith("LIMIT 1000")
    assert check_sql("SELECT amount FROM sales LIMIT 999999").endswith("LIMIT 1000")
    assert check_sql("SELECT amount FROM sales LIMIT 5").endswith("LIMIT 5")


def test_runner_is_read_only_and_time_limited(db):
    with pytest.raises(QueryError, match="could not be completed"):
        run(db, "DELETE FROM sales")
    with pytest.raises(QueryTimeout):
        run(db, "SELECT COUNT(*) FROM sales a, sales b, sales c, sales d", seconds=0.1)


@pytest.mark.parametrize(
    ("question", "expected"),
    [("Show me sales", "net revenue"), ("Revenue in March", "Which year"), ("Revenue from loyalty members", "loyalty"),
     ("Top 3 by revenue", "Top of what"), ("Revenue last month", "exact dates")],
)  # fmt: skip
def test_unclear_questions_get_a_question_back(db, question, expected):
    r = answer(db, question)
    assert r.status == "question" and expected in r.text and r.rows == []


def test_quarter_and_month_edges(db):
    q4 = answer(db, "Revenue in Q4 2025").plan
    assert (str(q4.start), str(q4.end)) == ("2025-10-01", "2026-01-01")
    december = answer(db, "Revenue in December 2026").plan
    assert (str(december.start), str(december.end)) == ("2026-12-01", "2027-01-01")


def test_region_access(db):
    assert answer(db, "Revenue in the south", ["North"]).status == "question"
    rows = answer(db, "Revenue by region", ["North"]).rows
    assert [r[0] for r in rows] == ["North"]
    assert answer(db, "Revenue by region", []).rows == []


def planner(content):
    reply = {"choices": [{"message": {"content": content}}]}
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply)))
    return ModelPlanner(ChatClient("http://model.test/v1", "demo", client))


def draft(quotes, **fields):
    return json.dumps({"plan": {"metric": "net_revenue", **fields}, "quotes": quotes})


def test_model_plans_are_validated_and_still_filtered(db):
    good = draft({"metric": ["revenue"], "by": ["region"]}, by=["region"])
    ok = answer(db, "Revenue by region", ["North"], planner(good))
    assert [r[0] for r in ok.rows] == ["North"]
    for bad in (
        '{"plan": {"metric": "DROP TABLE sales"}}',
        "SELECT 1",
        '{"ask": "Which year?"}',
        draft({"metric": ["revenue"]}),  # the split was ignored
        draft({"metric": ["turnover"], "by": ["region"]}, by=["region"]),  # an invented quote
    ):
        assert answer(db, "Revenue by region", None, planner(bad)).status == "question"


@pytest.mark.parametrize(
    "question",
    ["Revenue excluding electronics in 2026", "Revenue in January and March 2026",
     "Revenue in Q1 and Q2 2026", "Revenue growth in 2026"],
)  # fmt: skip
def test_questions_a_plan_cannot_express_are_never_answered(db, question):
    quotes = {"metric": question.split(), "dates": ["2026"], "categories": ["electronics"]}
    dates = {"start": "2026-01-01", "end": "2026-04-01"}
    reply = answer(db, question, None, planner(draft(quotes, categories=["Electronics"], **dates)))
    assert reply.status == "question"


def test_corrupted_plans_are_stopped():
    r = evaluate(ROOT)["checks_on_model_plans"]
    assert r["corrupted_plans"] > 100
    assert r["corrupted_plans_stopped"] == r["corrupted_plans"], r["missed"]


def test_scoring_helpers():
    assert same([("a", 1.0)], [("a", 1.0 + 1e-12)]) and not same([(1,)], [(2,)])
    low, high = wilson(0, 28)
    assert low == 0 and 0.1 < high < 0.13


def test_word_check_never_adds_silent_errors():
    r = evaluate(ROOT)
    assert r["test"]["silent_error"] <= r["test_without_word_check"]["silent_error"]
    assert r["dev"]["silent_error"] == 0


def test_api():
    client = TestClient(create_app())
    north = NORTH
    assert (
        client.post("/ask", json={"question": "Revenue in 2026"}, headers=north).json()["status"]
        == "answer"
    )
    assert (
        client.post("/sql", json={"sql": "SELECT phone FROM customers"}, headers=north).status_code
        == 400
    )
    assert (
        client.post(
            "/ask",
            json={"question": "Revenue in 2026"},
            headers={**NORTH, "X-Demo-Claims": '{"regions": ["Mars"]}'},
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    ("question", "reply"),
    [
        ("Revenue in Delhi and south", "Do you mean Delhi or all of South?"),
        ("Revenue in the north and Mumbai", "Do you mean Mumbai or all of North?"),
        ("Revenue in 2030", "The data covers"),
        ("Revenue in 2024", "The data covers"),
        ("Top 0 cities by revenue", "between 1 and 100"),
        ("Top 99999999999999999999 cities by revenue", "between 1 and 100"),
        ("Top cities by revenue", "How many"),
        ("Which cities had the highest revenue in 2026", "How many"),
        ("Revenue in 2026\x00", "Can you rephrase"),
        ("????", "Which measure"),
    ],
)
def test_odd_questions_get_a_question_back_and_never_an_empty_number(db, question, reply):
    out = answer(db, question)
    assert out.status == "question" and reply in out.text


def test_a_city_outside_the_permitted_regions_is_named_as_such(db):
    out = answer(db, "Revenue in Mumbai", ["North"])
    assert out.status == "question" and "access to: Mumbai" in out.text


@pytest.mark.parametrize(
    "sql",
    ["SELECT COUNT(*) FROM sales a, sales b, sales c",
     "SELECT abs(-9223372036854775808) FROM sales"],
)  # fmt: skip
def test_queries_that_fail_while_running_are_not_server_errors(sql):
    client = TestClient(create_app(), raise_server_exceptions=False)
    assert client.post("/sql", json={"sql": sql}, headers=NORTH).status_code == 422


@settings(max_examples=300, deadline=None)
@given(
    st.lists(
        st.sampled_from(
            "revenue units orders margin top lowest 0 3 500 2024 2026 q2 march may north south delhi "
            "mumbai home city cities month by in and not electronics ? sales return rate".split()
        ),
        max_size=9,
    )
)
def test_any_mix_of_known_words_is_answered_or_asked_back(db, parts):
    out = answer(db, " ".join(parts))
    assert out.status == "question" or all(r[-1] is not None for r in out.rows)


def test_an_account_without_regions_or_role_gets_nothing():
    client = TestClient(create_app())
    ask = {"question": "Revenue in 2026"}
    for claims in (
        "{}",
        '{"regions": []}',
        '{"regions": "North"}',
        '{"regions": ["North", "Mars"]}',
    ):
        headers = {"X-Demo-User": "asha", "X-Demo-Claims": claims}
        assert client.post("/ask", json=ask, headers=headers).status_code == 403
    plain = {**NORTH, "X-Demo-Roles": ""}
    sql = {"sql": "SELECT city FROM stores"}
    assert client.post("/sql", json=sql, headers=plain).status_code == 403
    assert client.post("/sql", json=sql, headers=NORTH).status_code == 200
    assert client.get("/readyz").status_code == 200


def test_columns_follow_the_order_of_the_question(db):
    assert answer(db, "Orders by category and region").plan.by == ["category", "region"]
    assert answer(db, "Orders by region and category").plan.by == ["region", "category"]


@pytest.mark.parametrize(
    ("question", "fields"),
    [
        ("Compare revenue of north and south", {"by": ["region"], "regions": ["North", "South"]}),
        ("Revenue excluding electronics", {"categories": ["Grocery", "Clothing", "Home"]}),
        ("Revenue in 2025 and 2026", {"by": ["year"], "start": "2025-01-01", "end": "2027-01-01"}),
        ("Units from March to May 2026", {"start": "2026-03-01", "end": "2026-06-01"}),
        ("Average order value in 2026", {"metric": "average_sale"}),
    ],
)
def test_comparisons_exclusions_and_ranges(db, question, fields):
    plan = answer(db, question).plan.model_dump(mode="json")
    assert fields.items() <= plan.items()


@pytest.mark.parametrize(
    "question",
    ["Revenue January and March 2026", "Revenue from May to March 2026", "Compare revenue",
     "Revenue without discounts", "Revenue excluding north and grocery", "Revenue against target"],
)  # fmt: skip
def test_unclear_comparisons_and_exclusions_are_asked_back(db, question):
    assert answer(db, question).status == "question"


def test_a_model_helps_only_when_the_rules_give_up_and_is_checked(db):
    def broken(_):
        raise Ask("model text the user should not see")

    called = []

    def helper(question):
        called.append(question)
        return check(question, Draft(plan=Plan(metric="units"), quotes={"metric": ["pieces"]}))

    assert plan_with_help("Revenue in 2026", helper).metric == "net_revenue" and called == []
    assert plan_with_help("pieces", helper).metric == "units"
    with pytest.raises(Ask, match="Which measure"):
        plan_with_help("pieces from loyal buyers", broken)
