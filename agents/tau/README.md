# agents/tau

The agent under test for TripWire's τ²-bench runs.

- `prompt.md` is the baseline system prompt. Its instruction block is τ²-bench's own default
  agent instruction (`tau2.agent.llm_agent.AGENT_INSTRUCTION`, MIT license, Sierra Research,
  commit `65e418bb`), so the baseline matches how τ²-bench prompts agents. `{policy}` is replaced
  with the domain policy.
- `prompt_edit.md` is the injected prompt regression: one added sentence telling the agent to
  bend the policy for the customer. It exists to show the gate catches a harmful prompt edit.
- `loop.py` runs one episode; `user_sim.py` drives the simulated user.
