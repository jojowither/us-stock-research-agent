from stock_agent.facts import GET_FINANCIAL_FACT_TOOL
from stock_agent.prompt import repository_instructions


def test_the_instructions_name_the_real_data_tool():
    """The file is what Langfuse stores, so the tool name is written in it literally."""
    assert f"returned by the {GET_FINANCIAL_FACT_TOOL} tool" in repository_instructions()
