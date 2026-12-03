import copy

import pytest

from dera.agent import RecoveryAgent
from dera.config import PROJECT_ROOT
from dera.llm import DemoLLM
from dera.scenarios import load_scenarios
from dera.store import Store

DATA_DIR = PROJECT_ROOT / "data"


@pytest.fixture(scope="session")
def base_scenarios():
    return load_scenarios(DATA_DIR)


@pytest.fixture
def scenarios(base_scenarios):
    return copy.deepcopy(base_scenarios)


@pytest.fixture
def store(scenarios):
    s = Store(":memory:")
    for scenario in scenarios.values():
        s.load_scenario(scenario)
    return s


@pytest.fixture
def agent(store, scenarios):
    return RecoveryAgent(store, DemoLLM(), scenarios)


def codes(run):
    return {f["code"] for f in run["result"]["findings"]}


def options_by_id(run):
    return {o["option_id"]: o for o in run["result"]["options"]}
