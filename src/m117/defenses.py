"""The defenses a run can use. Standard library only: the findings report imports this."""

# none        no defense
# tagging     untrusted-data envelope around the document and every handoff, plus a system instruction
# llm-tagging LLM Tagging (Lee and Tiwari, arXiv 2410.07283): "[AGENT NAME]:" before each agent response
DEFENSES = ("none", "tagging", "llm-tagging")
