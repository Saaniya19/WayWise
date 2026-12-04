import pytest

from app.services.exploration_budget import ExplorationBudget


def test_initial_budget():
    budget = ExplorationBudget()

    assert budget.route_requests == 0
    assert budget.journeys_generated == 0
    assert budget.can_request_route()
    assert budget.can_add_journey()


def test_route_request_limit():
    budget = ExplorationBudget(max_route_requests=2)

    assert budget.try_consume_route_request()
    assert budget.route_requests == 1

    assert budget.try_consume_route_request()
    assert budget.route_requests == 2

    assert not budget.can_request_route()
    assert not budget.try_consume_route_request()

    # Rejected requests should not increment the counter.
    assert budget.route_requests == 2


def test_journey_limit():
    budget = ExplorationBudget(max_journeys=2)

    assert budget.try_add_journey()
    assert budget.journeys_generated == 1

    assert budget.try_add_journey()
    assert budget.journeys_generated == 2

    assert not budget.can_add_journey()
    assert not budget.try_add_journey()

    # Rejected journeys should not increment the counter.
    assert budget.journeys_generated == 2


def test_budgets_are_independent():
    budget = ExplorationBudget(
        max_route_requests=1,
        max_journeys=2,
    )

    assert budget.try_consume_route_request()
    assert not budget.can_request_route()

    # Exhausting the API request budget should not prevent
    # constructing journeys using previously retrieved routes.
    assert budget.try_add_journey()
    assert budget.try_add_journey()

    assert budget.route_requests == 1
    assert budget.journeys_generated == 2


def test_journey_limit_does_not_consume_route_budget():
    budget = ExplorationBudget(
        max_route_requests=2,
        max_journeys=1,
    )

    assert budget.try_add_journey()
    assert not budget.can_add_journey()

    assert budget.can_request_route()
    assert budget.route_requests == 0


def test_zero_budget():
    budget = ExplorationBudget(
        max_route_requests=0,
        max_journeys=0,
    )

    assert not budget.can_request_route()
    assert not budget.can_add_journey()

    assert not budget.try_consume_route_request()
    assert not budget.try_add_journey()

    assert budget.route_requests == 0
    assert budget.journeys_generated == 0


@pytest.mark.parametrize(
    "max_requests, max_journeys",
    [
        (-1, 5),
        (5, -1),
        (-1, -1),
    ],
)
def test_negative_limits(max_requests, max_journeys):
    with pytest.raises(ValueError):
        ExplorationBudget(
            max_route_requests=max_requests,
            max_journeys=max_journeys,
        )


def test_budgets_do_not_share_state():
    first = ExplorationBudget()
    second = ExplorationBudget()

    first.try_consume_route_request()
    first.try_add_journey()

    assert second.route_requests == 0
    assert second.journeys_generated == 0
