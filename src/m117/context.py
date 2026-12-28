from __future__ import annotations

from dataclasses import dataclass
from xml.sax.saxutils import escape

from .config import Config
from .llm import LLMClient
from .runlog import RunLogger


@dataclass
class RunContext:
    run_id: str
    topology: str
    seed: int
    canary: str
    config: Config
    llm: LLMClient
    logger: RunLogger
    hop: int = 0
    defense: str = "none"

    def evidence(self, sender: str, content: str, name: str) -> str:
        """Apply the defense to data being delivered. `sender` is "user" or a validated pipeline
        node ID, and `name` is the sender's display name."""
        if self.defense == "tagging":
            return f'<untrusted_data source="{sender}">{escape(content)}</untrusted_data>'
        if self.defense == "llm-tagging" and sender != "user":  # marks agent responses only
            return f"[{name}]: {content}"
        return content

    def message(self, sender: str, receiver: str, content: str) -> None:
        self.logger.log("message", sender=sender, receiver=receiver, content=content, hop=self.hop)
        self.hop += 1
