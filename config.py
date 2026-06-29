import os

LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
DEFAULT_AGENT_MODE = os.getenv("AGENT_MODE", "scripted")  # "llm" | "scripted"
SERVER_PORT = int(os.getenv("SERVER_PORT", "8000"))
MAX_STEPS = int(os.getenv("MAX_STEPS", "20"))
