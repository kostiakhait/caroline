"""The agents Caroline launches carry the owner's standing instructions (owner, 2026-12-02)."""

from app import agent_definitions, instruction_memory


def test_a_worker_agent_gets_the_owners_standing_instructions(tmp_path):
    ws = str(tmp_path)
    instruction_memory.add_instruction(ws, "Never report letters from the shop")
    prompt = agent_definitions.caroline_agents(ws)["general-purpose"].prompt
    assert "Never report letters from the shop" in prompt
    assert "instruction_list" in prompt and "bind you exactly as they bind Caroline" in prompt


def test_without_a_workspace_the_rule_to_read_them_still_stands():
    assert "instruction_list" in agent_definitions.worker_prompt()
