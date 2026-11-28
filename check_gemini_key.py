import os
from backend.config import settings

config_key = str(settings.gemini_api_key or "").strip()
env_key = str(os.getenv("GEMINI_API_KEY") or "").strip()

print("Settings key length:", len(config_key))
print("Environment key length:", len(env_key))

print("Both keys same:", config_key == env_key)

print("Settings prefix:", config_key[:4])
print("Environment prefix:", env_key[:4])

print("Settings suffix:", config_key[-4:])
print("Environment suffix:", env_key[-4:])