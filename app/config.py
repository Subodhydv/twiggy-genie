"""All settings come from the environment. See .env.example."""
import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://twiggy:twiggy@localhost:5432/twiggy")
PUBLIC_URL = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")
COOKIE_SECURE = PUBLIC_URL.startswith("https://")

# Any OpenAI-compatible chat endpoint works: Gemini, Groq, OpenRouter.
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/")
# Tried in order. If every model fails, Genie falls back to the rules engine.
LLM_MODELS = [m.strip() for m in os.getenv("LLM_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip()]
LLM_PRICE_IN = float(os.getenv("LLM_PRICE_IN_PER_M", "0.30"))  # USD per 1M input tokens
LLM_PRICE_OUT = float(os.getenv("LLM_PRICE_OUT_PER_M", "2.50"))
LLM_MAX_STEPS = int(os.getenv("LLM_MAX_STEPS", "8"))

HIGH_VALUE_LIMIT = 2000  # rupees; the brief requires asking again above this
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "600"))
MAX_QUANTITY = 50

# ETA model: straight-line distance x road factor, at an average city speed.
ROAD_FACTOR = 1.3
SPEED_KMPH = 30.0

# Seconds after placing at which an order enters each later stage.
SIM_SECONDS = [int(s) for s in os.getenv("SIM_SECONDS", "20,60,120,180").split(",")]
EVAL_TOKENS_PER_HOUR = int(os.getenv("EVAL_TOKENS_PER_HOUR", "300"))
