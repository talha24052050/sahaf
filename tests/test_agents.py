from sahaf_ai.agents import AGENT_NAMES, build_agents, load_prompt
from sahaf_ai.mcp_servers import allowed_tool_names


def test_all_agents_defined(settings):
    agents = build_agents(settings)
    assert set(agents) == set(AGENT_NAMES)
    assert len(agents) == 8


def test_agents_have_prompt_model_valid_tools(settings):
    valid = set(allowed_tool_names()) | {"Read"}
    for name, agent in build_agents(settings).items():
        assert agent.prompt.strip(), name
        assert agent.model == settings.worker_model
        assert agent.description
        assert agent.tools, name
        assert set(agent.tools) <= valid, (name, set(agent.tools) - valid)


def test_read_only_for_image_agents(settings):
    for name, agent in build_agents(settings).items():
        has_read = "Read" in agent.tools
        assert has_read == (name in {"goruntu", "vision"}), name


def test_load_prompt_all():
    for name in [*AGENT_NAMES, "orchestrator"]:
        assert len(load_prompt(name)) > 100
