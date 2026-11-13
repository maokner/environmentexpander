"""Local trusted-code adapter. This is not an OS sandbox or a trainer."""

import copy
import json

from expander.retail_ptc import MAX_TURNS, Decision, Episode, episode_prompt


class RetailRollout:
    """One private episode per instance; never expose this object's methods as tools."""

    def __init__(self, root, mode):
        if mode not in {"direct", "ptc"}:
            raise ValueError("mode must be direct or ptc")
        self._root, self._mode = root, mode
        self.reset()

    def reset(self):
        self._episode = Episode(self._root)
        self._turns = 0
        self._done = False
        self._reward = 0.0
        self._reason = None
        # Only public task inputs leave reset. Never return scenario.json wholesale.
        system = episode_prompt(self._root, self._mode)
        system += "\nDECISION SCHEMA:\n" + json.dumps(Decision.model_json_schema())
        self._messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": self._episode.scenario["request"]},
        ]
        return copy.deepcopy(self._messages)

    def step(self, action):
        if self._done:
            raise RuntimeError("episode terminated; reset before stepping")
        self._turns += 1
        try:
            decision = Decision.model_validate(action)
        except ValueError:
            # Invalid generated actions consume a turn, but cannot mutate state.
            output = {"error": "Invalid Decision JSON"}
            decision = None
        else:
            output = self._episode.act(decision, self._mode)
        if decision is not None and decision.kind == "finish":
            self._done = True
            self._reason = "finish"
            # Trusted checker output is never included in policy observations.
            self._reward = float(self._episode.inspect_outcome(decision)["passed"])
        elif self._turns >= MAX_TURNS:
            self._done, self._reason = True, "turn_limit"
        self._messages.append({"role": "assistant", "content": json.dumps(action)})
        if not self._done:
            # This JSON-action protocol uses textual environment observations.
            # It is not native function-call chat serialization.
            self._messages.append({"role": "user", "content": json.dumps(output)})
        return {"observation": copy.deepcopy(output), "terminated": self._done}

    def messages(self):
        return copy.deepcopy(self._messages)

    def result(self):
        if not self._done:
            raise RuntimeError("reward is terminal only")
        return {
            "reward": self._reward,
            "termination": self._reason,
            "policy_turns": self._turns,
            "underlying_tool_calls": len(self._episode.trace),
            "tool_errors": sum(c["error"] for c in self._episode.trace),
        }
